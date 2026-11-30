"""A video a site plays as an HLS stream (``.m3u8``, «Скачать с сайта»): its parts downloaded one after another and
put together into one file — what the browser's player gets while it plays (hentaihaven and the like).

Clear segments and RFC 8216 identity AES-128 segments are supported. Each AES-128 key comes from the URI in
the playlist. SAMPLE-AES and license-based key formats are reported as unsupported.

How the file is made:

* the master playlist lists the qualities (``#EXT-X-STREAM-INF``): the largest picture is taken (of equal ones —
  H.264 before others, it plays everywhere), the rest stay in case the site does not give it; a site that names its
  qualities by addresses of their own (AniLiberty: ``hls_1080``, ``hls_720``…) — the same way, in its order
  (``plan_of``);
* its media playlist lists the parts (``#EXTINF``): fragments of MP4 after their header (``#EXT-X-MAP``) make one
  ``.mp4``; MPEG-TS parts make one ``.ts`` (the program plays it; nothing is re-encoded);
* a quality whose sound is a stream of its own (``#EXT-X-MEDIA TYPE=AUDIO`` with an address — the group's default one):
  both VOD tracks are downloaded and joined into one ``.mp4`` by ``core/video_hls_mux.py``;
* a live media playlist is recorded by ``core/video_live.py`` until the stream ends or the user presses Stop;
* the parts are appended to ``<name>.part`` one by one; how many are in is kept beside it (``<name>.part.hls``), so a
  download stopped or cut off goes on from the next part (the part file is checked against what was noted);
* subtitles of the stream (``TYPE=SUBTITLES``, WebVTT) are put together into ``<name>.<language>.vtt`` next to it.
"""
from __future__ import annotations

import json
import logging
import math
import re
from dataclasses import dataclass, field
from hashlib import sha256
from itertools import chain
from pathlib import Path
from urllib.parse import urljoin, urlparse

from core import download_telemetry
from core.file_safety import replace_retrying

_LOG = logging.getLogger("local_booru.video")

MAX_PLAYLIST = 4 * 1024 * 1024          # bytes of a playlist at most
MAX_PIECE = 64 * 1024 * 1024            # one fragment buffered for appending/decryption, no cap on the recording
MAX_PARTS = 20_000                      # parts of one stream at most
PART_TRIES = 4                          # a part cut off is asked again this many times
TIMEOUT = (15, 60)
CHUNK = 256 * 1024
MAX_REFUSAL = 16 * 1024


class StreamError(Exception):
    """Said to the person as it is."""


class RegionRefused(StreamError):
    """A provider's explicit response to one request. Only the reason belongs in a log."""

    def __init__(self, reason, address, proxied):
        super().__init__(reason)
        self.failure_region = (reason, address, proxied)


def _check_region(session, answer, body, header):
    if not body or re.search(rb"[\x00-\x08\x0b\x0e-\x1f\x7f]", body):
        return
    if body.removeprefix(b"\xef\xbb\xbf").lstrip().startswith((b"#EXTM3U", b"WEBVTT")):
        return
    from core.video_meta_import import decode_html
    from core.video_region_reason import access_reason, regional_reason
    charset = re.search(r"""(?:^|;)\s*charset\s*=\s*["']?([\w-]+)""", header, re.I)
    text = decode_html(body, charset[1] if charset else "")
    reason = regional_reason(text, answer.status_code, header)
    if reason:
        import requests
        from core.video_embed_http import uses_proxy
        from core.video_stream_http import SafeSession
        address = answer.url
        proxied = getattr(answer, "_lb_used_proxy", None)
        if proxied is None and address and isinstance(session, (SafeSession, requests.Session)):
            proxied = uses_proxy(session, address)
        raise RegionRefused(reason, address, proxied)
    if answer.status_code == 200 and header.partition(";")[0].strip().lower() == "text/plain":
        denied = access_reason(text)
        if denied:
            raise StreamError(denied)


def response_chunks(session, answer, size, stop=None):
    """Recognize small text error documents before writing media, preserving the byte stream otherwise."""
    import requests
    header = answer.headers.get("Content-Type", "")
    mime = header.partition(";")[0].strip().lower()
    document = mime in ("text/html", "text/plain", "application/xhtml+xml", "application/json") or mime.endswith("+json")
    length = answer.headers.get("Content-Length", "")
    if (not document or answer.status_code not in (200, 403, 451)
            or length and (not re.fullmatch(r"[0-9]{1,19}", length) or int(length) > MAX_REFUSAL)
            or stop and stop()):
        return answer.iter_content(size)

    # Some servers label playlists or actual media as text/plain. Replay every byte in that case.
    chunks = iter(answer.iter_content(min(size, 4096)))
    prefix = bytearray()
    try:
        for chunk in chunks:
            prefix.extend(chunk)
            if len(prefix) > MAX_REFUSAL or (stop and stop()):
                break
        else:
            _check_region(session, answer, bytes(prefix), header)
    except requests.RequestException:
        # A truncated error page still has its original HTTP status; it must not become a retryable network cut.
        if answer.status_code >= 400 or mime in ("text/html", "application/xhtml+xml"):
            return ()
        raise
    return chain((bytes(prefix),), chunks)


@dataclass
class Variant:
    url: str
    bandwidth: int = 0
    width: int = 0
    height: int = 0
    codecs: str = ""
    audio: str = ""                     # the group of its sound (#EXT-X-MEDIA TYPE=AUDIO)
    subtitles: str = ""                 # the group of its subtitles

    @property
    def quality(self) -> str:
        return f"{self.height}p" if self.height else (f"{self.bandwidth // 1000} кбит/с" if self.bandwidth else "")


@dataclass
class Rendition:
    kind: str                           # AUDIO, SUBTITLES, CLOSED-CAPTIONS, VIDEO
    group: str
    name: str = ""
    language: str = ""
    url: str = ""                       # "" — inside the parts of the quality itself
    default: bool = False
    autoselect: bool = False


@dataclass
class Segment:
    url: str
    duration: float = 0.0
    start: int = -1                     # a byte range of the address (#EXT-X-BYTERANGE), -1 — the whole of it
    length: int = 0
    key_url: str = field(default="", repr=False)
    iv: bytes | None = None


@dataclass
class Media:
    url: str
    segments: list = field(default_factory=list)
    init: Segment | None = None         # the header of MP4 fragments (#EXT-X-MAP)
    maps: int = 0                       # how many headers the playlist names (more than one: not one file)
    key: str = ""                       # an unsupported key method or format applying to this playlist
    ended: bool = True                  # #EXT-X-ENDLIST (a live stream never ends)
    breaks: int = 0                     # #EXT-X-DISCONTINUITY: joins of other pieces (an inserted advertisement?)
    resume_key: str = ""                # what the resume note knows the stream by, when its address is signed in its
                                        # path (Kodik — ``core/video_dubs.kodik_key``); "" — by the address
    sequence: int = 0                   # number of the first media segment (#EXT-X-MEDIA-SEQUENCE)
    target_duration: int = 0            # target segment duration advertised by a live playlist

    @property
    def duration(self) -> float:
        return sum(s.duration for s in self.segments)

    @property
    def mp4(self) -> bool:
        return self.init is not None


@dataclass
class Plan:
    """What will be downloaded for one stream."""
    media: Media
    variant: Variant | None = None
    others: list = field(default_factory=list)      # other qualities, the best first
    subtitles: list = field(default_factory=list)   # Rendition of the subtitles
    renditions: list = field(default_factory=list)  # all of the master playlist (for another quality)
    blocked: str = ""                                # why it cannot be downloaded ("" — it can)
    audio: "Plan | None" = None                      # the sound, a stream of its own (joined to the picture after)
    audio_name: str = ""                             # its name or language in the playlist

    @property
    def ext(self) -> str:
        return ".mp4" if self.media.mp4 or self.audio is not None else ".ts"

    @property
    def quality(self) -> str:
        return self.variant.quality if self.variant is not None else ""

    @property
    def size(self) -> int:
        """Bytes it will take, as the playlist says (its bit rate × its length); 0 — not said."""
        if self.media.ended and self.variant is not None and self.variant.bandwidth and self.media.duration:
            return int(self.variant.bandwidth * self.media.duration / 8)
        return 0


# ── reading playlists ──────────────────────────────────────────────────────────────
_ATTR = re.compile(r'([A-Z0-9-]+)=("(?:[^"]*)"|[^,]*)')


def _attrs(text: str) -> dict:
    return {m.group(1): m.group(2).strip('"') for m in _ATTR.finditer(text or "")}


def _lines(text: str) -> list[str]:
    if not str(text or "").lstrip("﻿").startswith("#EXTM3U"):
        raise StreamError("сайт прислал не список частей потока (нет #EXTM3U)")
    return [line.strip() for line in str(text).lstrip("﻿").splitlines() if line.strip()]


def is_master(text: str) -> bool:
    return "#EXT-X-STREAM-INF" in str(text or "")


def parse_master(text: str, base: str) -> tuple[list[Variant], list[Rendition]]:
    variants, renditions = [], []
    lines = _lines(text)
    for n, line in enumerate(lines):
        if line.startswith("#EXT-X-STREAM-INF:"):
            a = _attrs(line.split(":", 1)[1])
            uri = next((x for x in lines[n + 1:] if not x.startswith("#")), "")
            if not uri:
                continue
            width = height = 0
            size = re.match(r"(\d+)x(\d+)", a.get("RESOLUTION", ""))
            if size:
                width, height = int(size.group(1)), int(size.group(2))
            variants.append(Variant(url=urljoin(base, uri), bandwidth=int(a.get("BANDWIDTH", "0") or 0),
                                    width=width, height=height, codecs=a.get("CODECS", ""),
                                    audio=a.get("AUDIO", ""), subtitles=a.get("SUBTITLES", "")))
        elif line.startswith("#EXT-X-MEDIA:"):
            a = _attrs(line.split(":", 1)[1])
            renditions.append(Rendition(kind=a.get("TYPE", ""), group=a.get("GROUP-ID", ""), name=a.get("NAME", ""),
                                        language=a.get("LANGUAGE", ""),
                                        url=urljoin(base, a["URI"]) if a.get("URI") else "",
                                        default=a.get("DEFAULT", "").upper() == "YES",
                                        autoselect=a.get("AUTOSELECT", "").upper() == "YES"))
    return variants, renditions


def _key_method(attrs: dict) -> str:
    method = attrs.get("METHOD", "").upper()
    if attrs.get("KEYFORMAT", "identity") != "identity" or "1" not in attrs.get("KEYFORMATVERSIONS", "1").split("/"):
        return "DRM / KEYFORMAT"
    return method if re.fullmatch(r"[A-Z][A-Z0-9-]{0,31}", method) else "неизвестный метод"


def _session_key_block(text: str) -> str:
    for line in _lines(text):
        if line.startswith("#EXT-X-SESSION-KEY:"):
            method = _key_method(_attrs(line.split(":", 1)[1]))
            if method != "AES-128":
                return f"поток зашифрован (ключ на весь поток: {method})"
            # A supported session key is a preload hint. Each media playlist still declares its own keys.
    return ""


def _range(value: str, default_start: int) -> tuple[int, int]:
    match = re.fullmatch(r"([0-9]{1,20})(?:@([0-9]{1,20}))?", value)
    if match is None or int(match[1]) == 0:
        raise StreamError("некорректный диапазон байтов части HLS")
    return int(match[2]) if match[2] is not None else default_start, int(match[1])


def parse_media(text: str, base: str) -> Media:
    media = Media(url=base, ended=False)
    lines = _lines(text)
    key_frames_only = "#EXT-X-I-FRAMES-ONLY" in lines
    duration = 0.0
    byterange: tuple[int, int] | None = None
    next_start = 0
    key_url, iv = "", None
    for line in lines:
        if line.startswith("#EXTINF:"):
            try:
                duration = float(line.split(":", 1)[1].split(",", 1)[0] or 0)
            except ValueError:
                duration = 0.0
            if not math.isfinite(duration) or duration < 0:
                raise StreamError("некорректная длительность части HLS")
        elif line.startswith("#EXT-X-TARGETDURATION:"):
            raw = line.split(":", 1)[1]
            if not re.fullmatch(r"[0-9]{1,10}", raw) or not int(raw):
                raise StreamError("некорректная длительность обновления плейлиста HLS")
            media.target_duration = int(raw)
        elif line.startswith("#EXT-X-BYTERANGE:"):
            byterange = _range(line.split(":", 1)[1], next_start)
        elif line.startswith("#EXT-X-MEDIA-SEQUENCE:"):
            number = line.split(":", 1)[1]
            if media.segments or not re.fullmatch(r"[0-9]{1,20}", number) or int(number) >= 1 << 64:
                raise StreamError("некорректный начальный номер части HLS")
            media.sequence = int(number)
        elif line.startswith("#EXT-X-KEY:"):
            attrs = _attrs(line.split(":", 1)[1])
            method = _key_method(attrs)
            key_url, iv = "", None
            if method == "AES-128":
                if key_frames_only:
                    raise StreamError("это плейлист зашифрованных кадров перемотки HLS")
                if not attrs.get("URI"):
                    raise StreamError("в плейлисте HLS нет адреса ключа AES-128")
                key_url = urljoin(base, attrs["URI"])
                if "IV" in attrs:
                    if not re.fullmatch(r"0[xX][0-9a-fA-F]{1,32}", attrs["IV"]):
                        raise StreamError("в плейлисте HLS некорректный IV для AES-128")
                    iv = int(attrs["IV"], 16).to_bytes(16, "big")
            elif method != "NONE":
                media.key = method
        elif line.startswith("#EXT-X-SESSION-KEY:"):
            raise StreamError("EXT-X-SESSION-KEY указан в списке частей вместо главного плейлиста")
        elif line.startswith("#EXT-X-MAP:"):
            a = _attrs(line.split(":", 1)[1])
            media.maps += 1
            if not a.get("URI"):
                raise StreamError("в плейлисте HLS отсутствует адрес заголовка MP4")
            if media.init is None:
                start, length = -1, 0
                if a.get("BYTERANGE"):
                    start, length = _range(a["BYTERANGE"], 0)
                if key_url and iv is None:
                    raise StreamError("для заголовка MP4 в плейлисте HLS нужен явный IV для AES-128")
                media.init = Segment(url=urljoin(base, a["URI"]), start=start, length=length, key_url=key_url, iv=iv)
        elif line.startswith("#EXT-X-ENDLIST"):
            media.ended = True
        elif line.startswith("#EXT-X-DISCONTINUITY") and not line.startswith("#EXT-X-DISCONTINUITY-SEQUENCE"):
            media.breaks += 1
        elif not line.startswith("#"):
            start, length = byterange if byterange else (-1, 0)
            piece_iv = iv
            if key_url and iv is None:
                piece_iv = (media.sequence + len(media.segments)).to_bytes(16, "big")
            media.segments.append(Segment(url=urljoin(base, line), duration=duration, start=start, length=length,
                                          key_url=key_url, iv=piece_iv))
            next_start = start + length if byterange else 0
            duration, byterange = 0.0, None
            if len(media.segments) > MAX_PARTS:
                raise StreamError(f"в потоке больше {MAX_PARTS} частей")
    return media


def _rank(variant: Variant) -> tuple:
    h264 = variant.codecs.lower().startswith("avc1") or not variant.codecs
    return (variant.height, variant.width, 1 if h264 else 0, variant.bandwidth)


def choose(variants: list[Variant]) -> list[Variant]:
    """The qualities, the one to take first (the largest picture; of equal ones H.264, then the higher bit rate)."""
    return sorted(variants, key=_rank, reverse=True)


# ── the site ───────────────────────────────────────────────────────────────────────
def playlist_text(session, url: str, referer: str) -> tuple[str, str]:
    """Playlist body and its final URL, the base for relative keys, playlists and fragments."""
    import requests
    try:
        with session.get(url, timeout=TIMEOUT, stream=True, headers={"Referer": referer, "Accept": "*/*"}) as answer:
            chunks = response_chunks(session, answer, 64 * 1024)
            if answer.status_code >= 400:
                raise StreamError(f"сайт ответил {answer.status_code} на список частей потока")
            body = bytearray()
            for chunk in chunks:
                body += chunk
                if len(body) > MAX_PLAYLIST:
                    raise StreamError("список частей потока слишком большой")
            return bytes(body).decode("utf-8", "replace"), answer.url or url
    except requests.RequestException as exc:
        from core.redaction import sanitize_text
        raise StreamError(f"список частей потока не получен: {sanitize_text(str(exc))[:200]}") from exc


def plan(session, url: str, referer: str, *, try_others: bool = False, stop=None) -> Plan:
    """What the stream at ``url`` gives (its master playlist, or a media playlist itself)."""
    text, url = playlist_text(session, url, referer)
    if not is_master(text):
        media = parse_media(text, url)
        return _check(Plan(media=media))
    variants, renditions = parse_master(text, url)
    blocked = _session_key_block(text)
    if blocked:
        return Plan(media=Media(url=url), blocked=blocked)
    ordered = choose(variants)
    if not ordered:
        raise StreamError("в потоке нет ни одного качества")
    if not try_others:
        return for_variant(session, ordered[0], referer, others=ordered[1:], renditions=renditions)
    return _first_usable(session, ordered, referer, renditions, stop)


def _first_usable(session, ordered, referer, renditions, stop=None) -> Plan:
    failure = None
    for n, variant in enumerate(ordered):
        if stop and stop():
            raise StreamError("поиск остановлен")
        try:
            candidate = for_variant(session, variant, referer, others=ordered[n + 1:], renditions=renditions)
        except StreamError as exc:
            failure = exc
            continue
        if not candidate.blocked or n == len(ordered) - 1:
            return candidate
        failure = StreamError(candidate.blocked)
    raise failure or StreamError("ни один плейлист качества не открылся")


def sound_of(variant: Variant, renditions: list) -> Rendition | None:
    """The sound a player plays with this quality when it is a stream of its own: the group's default (else the one a
    player picks by itself, else the first); None — the sound is inside the picture's parts."""
    group = [r for r in renditions if r.kind == "AUDIO" and variant.audio and r.group == variant.audio]
    if not group:
        return None
    chosen = next((r for r in group if r.default), None) or next((r for r in group if r.autoselect), None) or group[0]
    return chosen if chosen.url else None


def for_variant(session, variant: Variant, referer: str, *, others: list, renditions: list, _depth: int = 0) -> Plan:
    """The plan of one quality of a master playlist (its media playlist read; its sound's too when it is apart).  A
    quality that is a master playlist itself (a site that names its qualities by addresses of their own — ``plan_of``)
    gives its best one, its others before the qualities after it."""
    text, base = playlist_text(session, variant.url, referer)
    if is_master(text):
        blocked = _session_key_block(text)
        if blocked:
            return Plan(media=Media(url=base), variant=variant, blocked=blocked)
        inner, inner_renditions = parse_master(text, base)
        ordered = choose(inner)
        if not ordered or _depth >= 2:
            raise StreamError("в потоке нет ни одного качества")
        best = ordered[0]
        if not best.height and variant.height:     # the site's name of the quality when the playlist says none
            best.height, best.width = variant.height, variant.width
        return for_variant(session, best, referer, others=ordered[1:] + list(others), renditions=inner_renditions,
                           _depth=_depth + 1)
    media = parse_media(text, base)
    subtitles = [r for r in renditions if r.kind == "SUBTITLES" and r.url
                 and (not variant.subtitles or r.group == variant.subtitles)]
    found = Plan(media=media, variant=variant, others=list(others), subtitles=subtitles, renditions=list(renditions))
    if _check(found).blocked:
        return found
    sound = sound_of(variant, renditions)
    if sound is not None:
        found.audio_name = sound.name or sound.language
        audio = _check(Plan(media=parse_media(*playlist_text(session, sound.url, referer))))
        if audio.blocked:
            found.blocked = "звук: " + audio.blocked
        elif not media.ended or not audio.media.ended:
            found.blocked = "у прямого эфира отдельная звуковая дорожка — запись такого эфира не поддерживается"
        else:
            found.audio = audio
    return found


def next_quality(session, found: Plan, referer: str) -> Plan | None:
    """The plan of the next quality of the stream (None — no other)."""
    if not found.others:
        return None
    return _first_usable(session, found.others, referer, found.renditions)


def height_of(label: str) -> int:
    """The picture's height a site's name of a quality says («1080p», «720») — 0 when it says none."""
    found = re.search(r"(\d{3,4})\s*[pP]?\b", str(label or ""))
    return int(found.group(1)) if found else 0


def plan_of(session, qualities: list, referer: str) -> Plan:
    """The plan of a stream a site gives in qualities of its own addresses, the best first ((label, address): AniLiberty
    — ``hls_1080``, ``hls_720``, ``hls_480``): the first that opens; the ones after it are the next qualities when it
    does not give its parts (``next_quality``)."""
    variants = [Variant(url=str(address), height=height_of(label)) for label, address in qualities if address]
    return _first_usable(session, variants, referer, [])


def _check(found: Plan) -> Plan:
    media = found.media
    if found.blocked:
        return found
    if media.key:
        found.blocked = f"поток зашифрован ({media.key}) — этот метод не поддерживается"
    elif media.maps > 1:
        found.blocked = "у частей потока разные заголовки — в один файл они не складываются"
    elif not media.segments and (media.ended or not media.target_duration):
        found.blocked = "в потоке нет ни одной части"
    return found


# ── downloading ────────────────────────────────────────────────────────────────────
def _state_file(part: Path) -> Path:
    return part.with_name(part.name + ".hls")


def _read_state(part: Path, media: Media) -> int:
    """How many parts are in ``part`` already (0 — start anew: no note, another stream, or the file is not as noted)."""
    try:
        state = json.loads(_state_file(part).read_text(encoding="utf-8"))
        identity = media.resume_key or _key(media.url)
        if state.get("playlist") not in (_note_key(identity), identity) or not part.is_file():
            return 0
        if part.stat().st_size != int(state.get("bytes") or -1):
            return 0
        return max(0, min(int(state.get("done") or 0), len(media.segments)))
    except (OSError, ValueError, TypeError):
        return 0


def _key(url: str) -> str:
    """A playlist's address without what changes between visits (a signature in the query)."""
    parsed = urlparse(url)
    return f"{parsed.netloc}{parsed.path}"


def _note_key(identity: str) -> str:
    # A CDN can put credentials in the path as well as the query. _begun only needs the provider label.
    prefix = next((name for name in ("kodik/", "aniliberty/") if identity.startswith(name)), "")
    return prefix + "sha256/" + sha256(identity.encode("utf-8")).hexdigest()


def _write_state(part: Path, media: Media, done: int) -> None:
    note = {"playlist": _note_key(media.resume_key or _key(media.url)), "done": done, "bytes": part.stat().st_size}
    tmp = _state_file(part).with_suffix(".tmp")
    tmp.write_text(json.dumps(note), encoding="utf-8")
    replace_retrying(tmp, _state_file(part))


def forget(part: Path) -> None:
    _state_file(part).unlink(missing_ok=True)


def _fetch_piece(session, piece: Segment, referer: str, stop) -> bytes | None:
    """The bytes of one part (None — stopped); raises StreamError after its tries."""
    import requests
    headers = {"Referer": referer, "Accept": "*/*", "Accept-Encoding": "identity"}
    too_large = f"одна часть HLS больше {MAX_PIECE // (1024 * 1024)} МиБ"
    if piece.start >= 0:
        if piece.length > MAX_PIECE:
            raise StreamError(too_large)
        headers["Range"] = f"bytes={piece.start}-{piece.start + piece.length - 1}"
    last = ""
    for _attempt in range(PART_TRIES):
        if stop():
            return None
        try:
            with session.get(piece.url, timeout=TIMEOUT, stream=True, headers=headers) as answer:
                chunks = response_chunks(session, answer, CHUNK, stop)
                if answer.status_code >= 400:
                    last = f"сайт ответил {answer.status_code}"
                    if answer.status_code in (401, 403, 404, 410):
                        break
                    continue
                mime = answer.headers.get("Content-Type", "").partition(";")[0].strip().lower()
                if mime in ("text/html", "application/xhtml+xml", "application/json") or mime.endswith("+json"):
                    raise StreamError("вместо части видео сайт прислал страницу (проверка на роботов или ошибка)")
                length = str(answer.headers.get("Content-Length") or "").strip()
                expected = int(length) if length.isascii() and length.isdecimal() and len(length) < 20 else 0
                if expected > MAX_PIECE:
                    raise StreamError(too_large)
                if piece.start >= 0:
                    if answer.status_code == 206:
                        expected_range = f"bytes {piece.start}-{piece.start + piece.length - 1}/"
                        if not answer.headers.get("Content-Range", "").lower().startswith(expected_range):
                            raise StreamError("сервер вернул другой диапазон байтов части HLS")
                    elif piece.start != 0:
                        raise StreamError("сервер не поддержал запрос диапазона байтов части HLS")
                body = bytearray()
                for chunk in chunks:
                    download_telemetry.record(net=len(chunk))
                    if stop():
                        return None
                    if len(body) + len(chunk) > MAX_PIECE:
                        raise StreamError(too_large)
                    body += chunk
                    if piece.start >= 0 and len(body) > piece.length:
                        raise StreamError("сервер вернул данные за пределами запрошенного диапазона HLS")
                if (expected and len(body) < expected) or (piece.start >= 0 and len(body) != piece.length):
                    last = "часть пришла не целиком"
                    continue
                if not body:
                    last = "часть пришла пустой"
                    continue
                return bytes(body)
        except requests.RequestException as exc:
            from core.redaction import sanitize_text
            last = sanitize_text(str(exc))[:160]
    raise StreamError(f"часть потока не скачалась: {last}")


def fetch_piece(session, media: Media, piece: Segment, referer: str, stop, key_cache: dict[str, bytes]) -> bytes | None:
    """Get one complete plaintext fragment. Keep only the current key, within a single download."""
    if media.key:
        raise StreamError(f"поток зашифрован ({media.key}) — этот метод не поддерживается")
    if not piece.key_url:
        key_cache.clear()
        return _fetch_piece(session, piece, referer, stop)
    if not piece.iv or len(piece.iv) != 16:
        raise StreamError("для части HLS не указан корректный IV для AES-128")
    from core.video_hls_key import read_key
    try:
        from cryptography.hazmat.primitives import padding
        from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes
    except ImportError as exc:
        raise StreamError("для HLS с AES-128 нужен пакет cryptography из зависимостей программы") from exc

    if piece.key_url not in key_cache:
        key = read_key(session, piece.key_url, media.url, referer, stop)
        if key is None:
            return None
        key_cache.clear()
        key_cache[piece.key_url] = key
    data = _fetch_piece(session, piece, referer, stop)
    if data is None:
        return None
    try:
        decrypt = Cipher(algorithms.AES(key_cache[piece.key_url]), modes.CBC(piece.iv)).decryptor()
        padded = decrypt.update(data) + decrypt.finalize()
        del data
        unpad = padding.PKCS7(128).unpadder()
        return unpad.update(padded) + unpad.finalize()
    except ValueError as exc:
        raise StreamError("часть HLS не расшифровалась: неверный ключ AES-128 или повреждённые данные") from exc


def download(session, found: Plan, part: Path, referer: str, *, stop, progress) -> str:
    """Append the stream's parts to ``part`` from where it stopped: "done" or "stopped"; raises StreamError."""
    media = found.media
    if found.blocked or media.key:
        raise StreamError(found.blocked or f"поток зашифрован ({media.key})")
    if not media.ended:
        raise StreamError("для прямого эфира нужна запись с обновлением плейлиста")
    key_cache = {}
    done = _read_state(part, media)
    if done == 0:
        part.unlink(missing_ok=True)
        if media.init is not None:
            head = fetch_piece(session, media, media.init, referer, stop, key_cache)
            if head is None:
                return "stopped"
            download_telemetry.record(disk=part.write_bytes(head))
        else:
            part.write_bytes(b"")
        _write_state(part, media, 0)
    total = len(media.segments)
    with open(part, "ab") as out:
        for n in range(done, total):
            data = fetch_piece(session, media, media.segments[n], referer, stop, key_cache)
            if data is None:
                return "stopped"
            download_telemetry.record(disk=out.write(data))
            out.flush()
            _write_state(part, media, n + 1)
            progress(n + 1, total, out.tell())
    return "done"


# ── subtitles ───────────────────────────────────────────────────────────────────────
def subtitles(session, found: Plan, referer: str, stop) -> list[tuple[str, str]]:
    """(language, WebVTT text) of each subtitle track of the stream, its parts put together."""
    out = []
    for track in found.subtitles:
        if stop():
            break
        try:
            text, base = playlist_text(session, track.url, referer)
            media = parse_media(text, base) if text.lstrip("\ufeff").startswith("#EXTM3U") else None
            if media and media.key:
                raise StreamError(f"поток субтитров зашифрован ({media.key})")
            pieces = media.segments if media else []
            cues: list[str] = []
            key_cache = {}
            for piece in pieces[:MAX_PARTS]:
                data = fetch_piece(session, media, piece, referer, stop, key_cache)
                if data is None:
                    return out
                for cue in _cues(data.decode("utf-8", "replace")):
                    if cue not in cues[-8:]:             # a cue that spans two parts is in both
                        cues.append(cue)
            if not pieces and "-->" in text:             # the track is one WebVTT file, not a playlist of parts
                cues = _cues(text)
            if cues:
                out.append((track.language or track.name or "und", "WEBVTT\n\n" + "\n\n".join(cues) + "\n"))
        except StreamError as exc:
            _LOG.info("subtitles %s not taken: %s", track.name or track.language, exc)
    return out


def _cues(text: str) -> list[str]:
    """The cues of one WebVTT part (its header and X-TIMESTAMP-MAP left out)."""
    blocks = re.split(r"\n\s*\n", text.replace("\r", "").strip())
    return [b.strip() for b in blocks if "-->" in b]
