"""Other sites' players in the frames of a title's page — what each of them gives openly (the owner, 04.11.2026:
hfshare — «этот сайт тоже добавить … сделать универсальный, который сможет с любого даже не из списка качать»).

A page whose video is only in other sites' players (a frame each: hentaimo, mp4upload…) offers its episodes through
them.  The player's own page (the frame's address, the title's page as the referrer) is read, and its video is taken
where that page names it openly:

* the player's settings — ``"sources": [{"src"|"file": …, "type": …}]`` (JSON or a script's object), ``player.src({src:
  …})``, ``file: "….mp4|.m3u8"``, ``<video src>``, ``<source src>``; an address with ``.m3u8`` or the type
  ``application/x-mpegURL`` is an HLS stream (``core/video_hls``), another one a file;
* the same settings packed by ``eval(function(p,a,c,k,e,d){…})`` — packed, not encrypted: unpacked as the browser does;
* the subtitle files the settings name (``"subtitles"|"tracks"``: .ass, .srt, .vtt) — written next to the episode as
  «Серия 01.ru.ass» (the series' page offers them in its menu: ``core/video_tracks``).

For players that expose the media after ordinary playback, the optional isolated browser can read that public
source. The episode's mirrors stay in their listed order for the download.

The list of the page:

* the DLE «VideoConstructor» (``RalodePlayer.init({...})``: players, each with its episodes — hfshare):
  discovery stops at the first usable player. Every listed episode keeps its own ordered list of mirrors;
* else the frames of the page (one video, its mirrors).

The addresses of such players live for hours (signed): each episode's is asked right before it is downloaded
(``Found.resolve`` — :class:`Resolver`).
"""
from __future__ import annotations

import html as html_lib
import json
import logging
import re
from collections.abc import Iterator
from contextlib import nullcontext
from dataclasses import dataclass, field, replace
from hashlib import sha256
from itertools import chain
from urllib.parse import urljoin, urlparse

from core import video_mirror_parts
from core.video_embed_http import RegionAttempt, region_of

_LOG = logging.getLogger("local_booru.video")
MAX_PAGE = 3 * 1024 * 1024       # bytes of a player's page read at most
MAX_SUB = 8 * 1024 * 1024        # bytes of a subtitle file
TIMEOUT = (10, 30)
SUB_EXTS = (".ass", ".ssa", ".srt", ".vtt")
# frames that are never a video's player (advertising, counters, comments, social widgets)
NOT_PLAYERS = ("googlesyndication", "doubleclick", "googletagmanager", "google.com/recaptcha", "facebook.com",
               "vk.com/widget", "t.me/", "telegram.org", "disqus", "yandex.ru/", "mc.yandex", "twitter.com",
               "instagram.com", "about:blank", "javascript:")


class EmbedError(Exception):
    """A player that gives no video openly — in words for the journal."""

    def __init__(self, detail: str, summary: str = "нет ссылки на видео"):
        super().__init__(detail)
        self.summary = summary


class EmbedRefused(EmbedError):
    """An explicit playback restriction that another extractor on this page must respect."""


class RegionRefused(EmbedRefused):
    """The provider's message and the route of the actual response, kept only in memory."""

    def __init__(self, reason, address, proxied):
        super().__init__(reason, reason)
        self.failure_region = (reason, address, proxied)


def player_access_denial(text: str) -> str:
    from core import video_meta, video_meta_import
    from core.video_region_reason import access_reason, regional_reason
    if video_meta_import.guard_of(200, text):
        return "плеер запросил проверку браузера"
    # Match phrases on the actual page, never JavaScript translations of a player's UI.
    soup = video_meta._soup(text)
    for hidden in soup.select("template, [hidden], [aria-hidden=true]"):
        hidden.decompose()
    visible = " ".join(soup.get_text(" ", strip=True)[:16000].casefold().split())
    return access_reason(visible) or regional_reason(text, content_type="text/html")


@dataclass
class Sub:
    lang: str                    # «ru», «en», "" when it does not say
    label: str                   # «Русские»
    url: str
    ext: str                     # «.ass»


@dataclass
class Source:
    """What a player's page gives: its video (a file or an HLS stream) and its subtitle files."""
    url: str
    kind: str                    # "file", "hls" or "dash"
    page: str                    # the player's page: the referrer of the video
    title: str = ""
    label: str = ""              # the player's name of the quality («Auto», «720p»)
    subs: list = field(default_factory=list)
    plan: object | None = None   # a browser-discovered HLS playlist already checked by the download engine
    file_ext: str = ""           # a platform download may join two formats into a different container
    file_size: int = 0
    duration: float = 0.0

    def describe(self, remote):
        if self.plan and not self.file_ext:
            remote.quality = self.plan.quality
            if self.kind == "hls" and not self.plan.media.ended:
                remote.size, remote.length = 0, 0
                remote.note += " · Прямой эфир — запись до остановки"
            else:
                remote.size, remote.length = self.plan.size, self.plan.media.duration
        else:
            remote.quality, remote.size, remote.length = self.label, self.file_size, self.duration


@dataclass
class Player:
    name: str                    # the page's name of it («GDP3», «Mp4player») or its site
    episodes: list               # [(label «Серия 1», the frame's address)], in their order


@dataclass
class _Attempts:
    remaining: Iterator[tuple[str, str]]
    failures: list[str] = field(default_factory=list)
    current: str = ""
    frame: str = ""
    route: RegionAttempt = field(default_factory=RegionAttempt)
    subtitle_session: object = None


def _source_ext(source: Source) -> str:
    if source.file_ext:
        return source.file_ext
    if source.plan:
        return source.plan.ext
    if source.kind == "hls":
        return ".ts"
    if source.kind == "file":
        from core.video_download import VIDEO_FILES
        suffix = urlparse(source.url).path.rsplit("/", 1)[-1].lower()
        return next((ext for ext in VIDEO_FILES if suffix.endswith(ext)), ".mp4")
    return ".mp4"


# ── the page's players ─────────────────────────────────────────────────────────────
def _absolute(address: str, base: str) -> str:
    address = html_lib.unescape(str(address or "").strip()).replace("\\/", "/")
    if address.startswith("//"):
        return "https:" + address
    try:
        return urljoin(base, address) if address else ""
    except ValueError:
        return ""


def _frame_of(code: str, base: str) -> str:
    """The frame's address of a player's code («ifr::https://…» or ``<iframe src=…>``)."""
    code = str(code or "")
    if code.startswith("ifr::"):
        return _absolute(code[5:], base)
    found = re.search(r"""<iframe[^>]+src\s*=\s*["']([^"']+)""", code, re.I)
    return _absolute(found.group(1), base) if found else ""


_EPISODE = r"(?:серия|эпизод|episode|ep\.?|part)"
_VOICE = r"(?:озвучка|дубляж|voice[- ]?over|dubbing|dub)"


def _field(row, *keys):
    for key in keys:
        value = row.get(key)
        if isinstance(value, dict):
            value = value.get("name") or value.get("title")
        if isinstance(value, (str, int, float)) and not isinstance(value, bool) and str(value).strip():
            return " ".join(str(value).split())
    return ""


def _episode_label(title, episode, season, voice):
    """Use every declared part of the identity, including a title alongside structured metadata."""
    parts = []
    if season:
        parts.append("Сезон " + season)
    if voice:
        parts.append(voice if re.match(_VOICE + r"\b", voice, re.I) else "Озвучка " + voice)
    simple = re.fullmatch(_EPISODE + r"\s*(\d+(?:\.\d+)?)", title, re.I)
    if simple and (episode or parts):
        title = "Серия " + simple[1]
    if episode and title.casefold() != ("Серия " + episode).casefold():
        parts.append("Серия " + episode)
    if title:
        parts.append(title)
    return " · ".join(parts) or "Видео"


def _ralode(page_html: str, base: str) -> list[Player]:
    """The players of a DLE «VideoConstructor» (``RalodePlayer.init({...})``)."""
    at = page_html.find("RalodePlayer.init(")
    if at < 0:
        return []
    try:
        data, _end = json.JSONDecoder().raw_decode(page_html[at + len("RalodePlayer.init("):])
    except ValueError:
        return []
    players = []
    for player in data.values() if isinstance(data, dict) else []:
        if not isinstance(player, dict) or not isinstance(player.get("items"), dict):
            continue
        items = [i for i in player["items"].values() if isinstance(i, dict)]
        items.sort(key=lambda i: (int(str(i.get("lssort") or 0)) if str(i.get("lssort") or "").isdigit() else 0))
        episodes = []
        name = _field(player, "name")
        season = _field(player, "season", "season_number")
        voice = _field(player, "dubbing", "voice", "voiceover", "translation", "studio")
        if not voice and re.match(_VOICE + r"\b[\s:–-]+\S", name, re.I):
            voice = name
        for item in items:
            frame = _frame_of(item.get("scode_begin") or "", base) or _frame_of(item.get("scode") or "", base)
            if _player_url(frame):
                label = _field(item, "sname").replace("Cерия", "Серия")
                episodes.append((_episode_label(label, _field(item, "episode", "episode_number"),
                                                _field(item, "season", "season_number") or season,
                                                _field(item, "dubbing", "voice", "voiceover", "translation", "studio") or voice), frame))
        if episodes:
            players.append(Player(name=name or _host(episodes[0][1]), episodes=episodes))
    return players


def _host(address: str) -> str:
    return (urlparse(address).hostname or "").removeprefix("www.")


def _player_url(address: str) -> bool:
    try:
        parsed = urlparse(address)
        return bool(parsed.scheme in ("https", "http") and parsed.hostname and parsed.username is None and
                    not any(mark in (parsed.hostname + parsed.path).lower() for mark in NOT_PLAYERS))
    except ValueError:
        return False


def _iframe_label(element) -> str:
    """Keep distinct episodes, seasons and voice-overs when the iframe itself identifies them."""
    titles = [_field(element, key) for key in ("title", "aria-label")]
    declared = [value for value in titles if re.search(r"\b(?:" + _EPISODE + r"|season|сезон)\s*\d|\b" + _VOICE
                                                       + r"\b", value, re.I)]
    return _episode_label(" · ".join(dict.fromkeys(declared)), _field(element, "data-episode"),
                          _field(element, "data-season"), _field(element, "data-dubbing", "data-voice"))


def players_of(page_html: str, page_url: str) -> list[Player]:
    """The page's episode lists, or one video with its iframe mirrors in document order."""
    players = _ralode(page_html, page_url)
    if players:
        return players
    if "<iframe" not in (page_html or "").lower():
        return []
    from core import video_download, video_meta
    frames = {}
    for element in video_meta._soup(page_html).find_all("iframe"):
        if video_download._advert(element):
            continue
        for attr in ("data-src", "data-lazy-src", "src"):
            frame = _absolute(element.get(attr), page_url)
            if _player_url(frame):
                label = _iframe_label(element)
                frames.setdefault((frame, label), Player(name=_host(frame), episodes=[(label, frame)]))
                break
    return list(frames.values())


# (v5.44.210) a page's own controls that choose its player — «Server 2», «EP 5», «Плеер 3» — on any site
_SWITCH = re.compile(r"(?:server|сервер|плеер|player|mirror|зеркало|источник|source|хост|host|ep|episode|эпизод|серия)"
                     r"\.?\s*[#№:]?\s*\d{1,5}(?:\.\d{1,3})?\s*:?", re.I)
SWITCHES = "переключатели плееров страницы"     # what found.frames names while their players are not read yet


def _has_player_buttons(page) -> bool:
    """The page chooses its player with its own buttons (servers, episodes): the window's browser clicks them and reads
    the players they put on the page (``ui/video_player_buttons.py``) — any site (until 5.44.209: JAVCL's markup)."""
    html = page.html or ""
    if not _SWITCH.search(html):
        return False
    from core import video_download, video_meta
    soup = video_meta._soup(html)
    for element in soup.select("button, [role=button], a, li, span, label"):
        if element.find_parent("form") is not None or element.find(["button", "a", "li", "iframe"]) is not None:
            continue
        if _SWITCH.fullmatch(element.get_text(" ", strip=True)) and not video_download._advert(element):
            return True
    return False


def _button_players(rows) -> list[Player]:
    servers = {}
    for row in rows or ():
        if not isinstance(row, dict):
            continue
        server = re.fullmatch(r"(?:Server\s+)?(\d{1,3})", str(row.get("server", "")), re.I)
        episode = str(row.get("episode", ""))
        address = row.get("frame")
        if not server or not re.fullmatch(r"\d{1,5}(?:\.\d{1,3})?", episode) or not isinstance(address, str):
            continue
        try:
            url = urlparse(address)
            host = (url.hostname or "").lower()
            if (url.scheme not in ("http", "https") or url.username is not None or url.port not in (None, 80, 443)
                    or not re.fullmatch(r"[a-z0-9.-]+\.[a-z]{2,63}", host)
                    or host.endswith((".local", ".localhost", ".internal")) or not _player_url(address)):
                continue
        except ValueError:
            continue
        name = f"Сервер {int(server.group(1))}"
        servers.setdefault(name, {}).setdefault(f"Серия {episode}", address)
    return [Player(name=name, episodes=list(episodes.items())) for name, episodes in servers.items()]


def _is_player_page(page) -> bool:
    """A pasted player URL can have its own video element or Play control and no iframe."""
    from core import video_download, video_meta
    soup = video_meta._soup(page.html)
    for el in soup.select("video, audio, button, [role=button], [data-player], #player, .video-js, .jwplayer"):
        if video_download._advert(el):
            continue
        if el.name in ("video", "audio"):
            address = _absolute(el.get("src"), page.url)
            if address and urlparse(address).path.lower().endswith(video_download._PICTURES) and not soup.find("script"):
                continue
            return True
        if el.name not in ("button", "a") and (el.has_attr("data-player") or el.get("id") == "player" or
                                                {"video-js", "jwplayer"}.intersection(el.get("class") or [])):
            return True
        words = " ".join((str(el.get("aria-label") or el.get("title") or ""), el.get_text(" ", strip=True)))
        if re.search(r"(?:\b(?:play|воспроизвести|смотреть)\b|▶)", words, re.I):
            return True
    return bool(re.search(r"/(?:embed|player|watch)(?:[/.]|$)", urlparse(page.url).path, re.I)
                and soup.select_one("script[src], script[type=module]"))


# ── what a player's page gives ───────────────────────────────────────────────────────
_DIGITS = "0123456789abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ"


def _unbase(word: str, radix: int) -> int:
    if radix <= 36:
        return int(word, radix)
    value = 0
    for char in word:
        value = value * radix + _DIGITS.index(char)
    return value


def unpack(text: str) -> list[str]:
    """The scripts packed by ``eval(function(p,a,c,k,e,d){…}('…',a,c,'…'.split('|')…))`` in ``text``, unpacked."""
    out = []
    for found in re.finditer(r"}\s*\(\s*'((?:[^'\\]|\\.)*)'\s*,\s*(\d+)\s*,\s*(\d+)\s*,\s*'((?:[^'\\]|\\.)*)'\.split\('\|'\)",
                             text or "", re.S):
        payload, radix, count, table = found.group(1), int(found.group(2)), int(found.group(3)), found.group(4).split("|")
        if not 2 <= radix <= 62 or count > 100000:
            continue

        def word(match, table=table, radix=radix):
            try:
                n = _unbase(match.group(0), radix)
            except ValueError:
                return match.group(0)
            return table[n] if n < len(table) and table[n] else match.group(0)
        out.append(re.sub(r"\b\w+\b", word, payload.replace("\\'", "'").replace('\\"', '"')))
    return out


def _is_hls(address: str, kind: str = "") -> bool:
    return urlparse(address).path.lower().endswith(".m3u8") or "mpegurl" in kind.lower() or kind.lower() == "hls"


def _stream_kind(address: str, kind: str = "") -> str:
    if _is_hls(address, kind):
        return "hls"
    if urlparse(address).path.lower().endswith(".mpd") or kind.lower() in ("application/dash+xml", "dash"):
        return "dash"
    return "file"


def _objects_after(text: str, key: str) -> list:
    """The JSON list after ``"key":`` in ``text`` (the player's settings written as JSON), each one."""
    out = []
    for found in re.finditer(r'"%s"\s*:\s*\[' % key, text):
        try:
            value, _end = json.JSONDecoder().raw_decode(text[found.end() - 1:])
        except ValueError:
            continue
        out += [v for v in value if isinstance(v, (dict, str))]
    return out


_MEDIA = r"""["']((?:https?:)?//[^"'\s<>]+?\.(?:m3u8|mpd|mp4|webm|mkv|mov|m4v)(?:\?[^"'\s<>]*)?)["']"""


def media_of(text: str, base: str) -> tuple[list, list, str]:
    """([(address, "hls"|"dash"|"file", label)], [Sub], title) a player's page names openly — its settings, its packed
    scripts, its ``<video>``."""
    from core import video_download, video_meta
    texts = [text] + unpack(text)
    sources, subs, title = [], [], ""

    def add(address, kind="", label=""):
        address = _absolute(address, base)
        if (not _player_url(address) or str(kind).lower().startswith("image/") or
                urlparse(address).path.lower().endswith(video_download._PICTURES)):
            return
        if all(s[0] != address for s in sources):
            sources.append((address, _stream_kind(address, str(kind or "")), str(label or "")))

    def add_sub(address, lang="", label="", kind=""):
        address = _absolute(address, base)
        if not address.startswith(("http://", "https://")) or any(s.url == address for s in subs):
            return
        kind = "." + str(kind or "").lower().strip(". ")
        ext = kind if kind in SUB_EXTS else next((e for e in SUB_EXTS if e in address.lower()), "")
        subs.append(Sub(lang=str(lang or "").strip().lower()[:8], label=str(label or "").strip(), url=address,
                        ext=ext or ".vtt"))
    for body in texts:
        for item in _objects_after(body, "sources"):
            if isinstance(item, str):
                add(item)
            else:
                add(item.get("src") or item.get("file") or item.get("url") or "", item.get("type") or "",
                    item.get("label") or item.get("res") or "")
        for key in ("subtitles", "tracks", "captions"):
            for item in _objects_after(body, key):
                if isinstance(item, dict) and str(item.get("kind") or "captions").lower() in ("captions", "subtitles"):
                    address = item.get("src") or item.get("file") or item.get("url") or ""
                    if address:
                        add_sub(address, item.get("lang") or item.get("srclang") or "", item.get("label") or "",
                                item.get("type") or item.get("format") or "")
        if not title:
            named = re.search(r'"title"\s*:\s*"([^"]{1,200})"', body)
            title = named.group(1) if named else ""
        for found in re.finditer(r"""(?:\.src\(\s*\{|sources\s*:\s*\[\s*\{|\{)\s*[^{}]{0,200}?\b(?:src|file)\s*:\s*["']([^"']+)["']""",
                                 body):
            address = found.group(1)
            if re.search(r"\.(?:m3u8|mpd|mp4|webm|mkv|mov|m4v)(?:\?|$)", address.split("#")[0], re.I):
                add(address)
        has_tags = re.search(r"<(?:video|audio|picture|source)\b", body, re.I)
        if has_tags:
            for el in video_meta._soup(body).select("video[src], audio[src], video source[src], audio source[src]"):
                if not video_download._advert(el):
                    add(el.get("src"), el.get("type") or "")
        if not sources and not has_tags:
            for found in re.finditer(_MEDIA, body):
                add(found.group(1))
    return sources, subs, html_lib.unescape(title)


def _why_none(text: str) -> str:
    """Why a player's page gives no video, in words."""
    low = (text or "").lower()
    if "<script" in low:
        return "в странице плеера есть скрипты, но открытый адрес видео не найден"
    return "в его странице нет открытой ссылки на видео"


def _rendered_source(session, frame, referer, render_source, stop) -> Source:
    from hashlib import sha256
    from core import site_camoufox, video_hls
    from core.video_region_reason import REGION_REASONS
    options = {"direct": True} if getattr(session, "lb_route", "") == "regional-direct" else {}
    try:
        frame_only = getattr(session, "lb_frame_referer", getattr(session, "pin_origin", False))
        result = render_source(frame, frame if frame_only else referer, stop, **options)
    except FileNotFoundError as exc:
        raise EmbedError("для чтения динамического плеера нужен Camoufox или установленный Edge / Chrome",
                         "нужен Camoufox, Edge или Chrome") from exc
    except site_camoufox.PlayerRestricted as exc:
        if str(exc) in REGION_REASONS:
            raise RegionRefused(str(exc), frame, getattr(exc, "proxied", None)) from exc
        raise EmbedRefused(str(exc), str(exc)) from exc
    except (RuntimeError, TimeoutError):
        result = ""
    if isinstance(result, dict) and result.get("reason") in REGION_REASONS:
        raise RegionRefused(result["reason"], frame, result.get("proxied"))
    if isinstance(result, dict) and result.get("reason") == "видео недоступно в этом плеере":
        raise EmbedRefused(result["reason"], result["reason"])
    address = result.get("url") if isinstance(result, dict) else result
    media_type = str(result.get("type") or "").split(";", 1)[0].strip().lower() if isinstance(result, dict) else ""
    if isinstance(address, str) and _player_url(address) and not (stop and stop()):
        kind = _stream_kind(address, media_type)
        if kind == "dash":
            from core import video_dash
            try:
                plan = video_dash.plan(session, address, frame, stop=stop)
            except video_hls.StreamError as exc:
                if "DRM" in str(exc):
                    raise EmbedRefused(str(exc), str(exc)) from exc
                raise EmbedError(str(exc), str(exc)) from exc
            return Source(url=address, kind=kind, page=frame, label=plan.quality, plan=plan)
        if kind == "file" and (media_type.startswith(("video/", "audio/")) or
                               re.search(r"\.(mp4|m4v|mkv|mov|webm)$", urlparse(address).path, re.I)):
            return Source(url=address, kind=kind, page=frame)
        if kind == "hls":
            try:
                plan = video_hls.plan(session, address, frame, try_others=True, stop=stop)
            except video_hls.StreamError as exc:
                if refusal := region_of(exc):
                    raise RegionRefused(*refusal) from exc
                status = re.search(r"сайт ответил (\d{3}) на список", str(exc))
                why = f"плейлист HLS вернул HTTP {status[1]}" if status else "не удалось прочитать плейлист HLS"
                raise EmbedError(why, why) from exc
            if plan.blocked:
                raise EmbedRefused(plan.blocked, plan.blocked)
            # The same episode can receive a fresh CDN path at every Play. Keep only a fingerprint in .part.hls.
            for role, track in (("video", plan), ("audio", plan.audio)):
                if track:
                    layout = [(s.duration, s.start, s.length) for s in track.media.segments]
                    identity = json.dumps([frame, role, plan.quality, layout]).encode("utf-8")
                    track.media.resume_key = "player/" + sha256(identity).hexdigest()
            return Source(url=address, kind="hls", page=frame, label=plan.quality, plan=plan)
    raise EmbedError("плеер не опубликовал доступный файл или поток")


# (v5.44.235) the sites whose players (or pages) the program's own reading found no video in and the installed yt-dlp
# did — until the program closes they are asked of yt-dlp first: an episode is asked again right before it is
# downloaded (:class:`Resolver`), and the own reading of such a page is a minute of an isolated browser's Play
_INSTALLED_FIRST: set = set()
# … and the pages that name no player, no switch and no file, offered to yt-dlp alone (:func:`fill`): the program has
# read them already and found nothing — they are not read by it again, and what yt-dlp says of them is the answer
_ONLY_INSTALLED: set = set()


def _by_installed(frame: str, stop, quality: str, *, tell: bool = False):
    """What the installed yt-dlp names for ``frame`` — None: it is not installed, the address is a known service's
    own (``video_extractor.player`` has asked it already) or it named nothing; :class:`EmbedRefused` — its site calls
    the video closed, live or protected: an answer nothing goes around.  ``tell`` — why it named nothing is raised
    (:class:`EmbedError`, in the program's words) instead of None."""
    from core import video_extractor, video_extractor_cli
    if video_extractor.supports(frame) or not video_extractor_cli.available():
        return None
    try:
        found = video_extractor.any_source(frame, stop=stop, quality=quality)
    except EmbedRefused:
        raise
    except EmbedError as exc:
        _LOG.info("yt-dlp named no video for %s: %s", _host(frame), exc)
        _INSTALLED_FIRST.discard(_host(frame))
        if tell:
            raise
        return None
    _INSTALLED_FIRST.add(_host(frame))
    return found


def open_player(session, frame: str, referer: str, *, render_source=None, stop=None, quality="", _seen=None, _depth=0,
                _public_page=None) -> Source:
    """What the player at ``frame`` gives (its page asked with ``referer``) — :class:`EmbedError` when nothing.

    (v5.44.235) The program's own reading first (:func:`_open_player`); a player it found no video in — the installed
    yt-dlp's reading of the same address (the owner, 29.11.2026: yt-dlp «для всех … которые будут с ним работать»).
    An explicit refusal (:class:`EmbedRefused`: a login, a subscription, DRM, a site that withholds its video from
    programs) is the answer — yt-dlp is not asked to go around it."""
    if frame in _ONLY_INSTALLED:                 # a page with no player: the program found nothing in it already
        found = _by_installed(frame, stop, quality, tell=True)
        if found is None:
            raise EmbedError("yt-dlp не установлен", "yt-dlp не установлен")
        return found
    asked = _host(frame) in _INSTALLED_FIRST and not (stop and stop())
    if asked:
        found = _by_installed(frame, stop, quality)
        if found is not None:
            return found
    try:
        return _open_player(session, frame, referer, render_source=render_source, stop=stop, quality=quality,
                            _seen=_seen, _depth=_depth, _public_page=_public_page)
    except EmbedRefused:
        raise
    except EmbedError:
        if asked or (stop and stop()):
            raise
        found = _by_installed(frame, stop, quality)
        if found is None:
            raise
        return found


def _open_player(session, frame: str, referer: str, *, render_source=None, stop=None, quality="", _seen=None,
                 _depth=0, _public_page=None) -> Source:
    import requests
    from core import video_extractor, video_hls, video_meta_import
    from core.video_embed_http import uses_proxy
    from core.video_region_reason import regional_reason
    from core.video_stream_http import SafeSession
    if not _player_url(frame) or (stop and stop()):
        raise EmbedError("плеер недоступен или поиск остановлен")
    strict_direct = getattr(session, "lb_route", "") == "regional-direct"
    if video_extractor.supports(frame) and not strict_direct:
        return video_extractor.player(frame, referer, render=render_source, stop=stop, quality=quality, page=_public_page)
    if not isinstance(session, SafeSession):
        with SafeSession(session, referer) as guarded:
            return _open_player(guarded, frame, referer, render_source=render_source, stop=stop, quality=quality)
    seen = set() if _seen is None else _seen
    if frame in seen or _depth >= 4:
        raise EmbedError("страница вложенного плеера повторяется или находится слишком глубоко")
    seen.add(frame)
    try:
        with session.get(frame, timeout=TIMEOUT, stream=True, allow_redirects=True,
                         headers={"Referer": referer, "Accept": "text/html,*/*"}) as answer:
            status = answer.status_code
            final = answer.url or frame
            header = answer.headers.get("Content-Type", "")
            content_type = header.split(";", 1)[0].strip().lower()
            kind = _stream_kind("", content_type)
            if status < 400 and kind != "file":
                return Source(url=final, kind=kind, page=referer)
            if status < 400 and content_type.startswith(("video/", "audio/")):
                return Source(url=final, kind="file", page=referer)
            body = bytearray()
            for chunk in answer.iter_content(64 * 1024):
                body += chunk
                if len(body) > MAX_PAGE:
                    break
            charset = re.search(r"""(?:^|;)\s*charset\s*=\s*["']?([\w-]+)""", header, re.I)
            text = video_meta_import.decode_html(bytes(body), charset[1] if charset else "")
    except requests.RequestException as exc:
        summary = "истекло время ожидания" if isinstance(exc, requests.Timeout) else "ошибка соединения"
        raise EmbedError("плеер не ответил: " + summary, summary) from exc
    except video_hls.StreamError as exc:
        from core.video_download import failure_text
        message = failure_text(exc)
        raise EmbedError(message, message) from exc
    region = regional_reason(text, status, content_type)
    if region:
        raise RegionRefused(region, final, uses_proxy(session, final, response=answer))
    if status >= 400:
        raise EmbedError(f"плеер ответил {status}", f"HTTP {status}")
    denied = player_access_denial(text)
    if denied:
        raise EmbedRefused(denied, denied)
    if video_extractor.supports(final) and not strict_direct:
        return video_extractor.player(final, referer, render=render_source, stop=stop, quality=quality)
    sources, subs, title = media_of(text, final)
    if not sources:
        seen.add(final)
        restricted = None
        for player in players_of(text, final):
            child = player.episodes[0][1]
            if child in seen or (stop and stop()):
                continue
            try:
                return _open_player(session, child, final, render_source=render_source, stop=stop,
                                    quality=quality, _seen=seen, _depth=_depth + 1)
            except EmbedRefused as exc:
                restricted = exc
            except EmbedError:
                continue
        if restricted is not None:
            raise restricted
        if render_source and not (stop and stop()):
            return _rendered_source(session, final, referer, render_source, stop)
        raise EmbedError(_why_none(text))
    best = next((s for s in sources if s[1] == "file"), sources[0])          # a whole file before a stream
    return Source(url=best[0], kind=best[1], page=final, title=title, label=best[2], subs=subs)


def render_play(frame: str, referer: str, stop=None, *, direct=False):
    """Observe the media requested by an ordinary Play in an isolated browser; nothing seen — the player's page in the
    browser with its own connection, for the media it asks its own site for (any player: until 5.44.209 that second
    way was Streamcl's from JAVCL only, and was tried first)."""
    from core import site_camoufox
    # Camoufox, or (5.44.200) the installed Edge or Chrome: until 5.44.210 only Camoufox was let in here, and the
    # Edge/Chrome way of public_player_source was never reached
    if not site_camoufox.public_player_available():
        raise FileNotFoundError("Camoufox")
    options = {"direct": True} if direct else {}
    observed = site_camoufox.public_player_source(frame, referer, stop_check=stop, **options)
    if observed or direct or (stop and stop()):
        return observed
    return site_camoufox.player_source(frame, referer, stop_check=stop) or observed


def find_source(session, frame: str, referer: str, *, stop=None) -> Source:
    """Resolve one published iframe from the YummyAnime catalogue, including an ordinary Play when needed."""
    return open_player(session, frame, referer, render_source=render_play, stop=stop)


# ── a title's page: its episodes through the players ───────────────────────────────
def _episode_frames(players):
    ambiguous = set()
    for player in players:
        first = {}
        for label, frame in player.episodes:
            if first.setdefault(label, frame) != frame:
                ambiguous.add(label)
    grouped = {}
    for player in players:
        for label, frame in player.episodes:
            # If one player uses a label for two editions, another player's same label proves no match.
            key = (label, frame if label in ambiguous else "")
            grouped.setdefault(key, {}).setdefault(frame, player.name)
    return grouped


def _episode_names(episodes, title):
    """Assign disk names independently of which player answered first during this search."""
    from core import video_download
    names, used = {}, set()
    for label, unique_frame in sorted(episodes):
        number = re.search(r"(?<![\d.])(\d{1,9})(\.\d{1,9})?\s*$", label)
        qualified = re.search(r"\b(?:сезон|season|" + _VOICE + r")\b", label, re.I)
        if unique_frame:
            distinct = sha256(unique_frame.encode()).hexdigest()[:12]
            stem = video_download.safe_name(label, 65) + " " + distinct
        elif number and not qualified:
            stem = f"Серия {int(number.group(1)):02d}{number.group(2) or ''}"
        elif len(episodes) == 1 and not qualified:
            stem = video_download.safe_name(title or label, 80)
        else:
            stem = video_download.safe_name(label, 80)
        base, suffix = stem or "Видео", 1
        stem = base
        while stem.casefold() in used:
            suffix += 1
            stem = f"{base} {suffix}"
        used.add(stem.casefold())
        names[(label, unique_frame)] = stem
    return names


def fill(found, *, session=None, say=None, stop=None, render_buttons=None, render_source=None) -> bool:
    """Find a usable player, then offer the listed episodes with their mirrors. Keep errors for unsuccessful finds."""
    from core import video_download, video_extractor
    say = say or (lambda _text: None)
    stop = stop or (lambda: False)
    page = found.page
    if video_extractor.supports(page.url):
        players = [Player(name=_host(page.url), episodes=[("Видео", page.url)])]
    else:
        players = players_of(getattr(page, "html", "") or "", page.url)
    buttons = _has_player_buttons(page)
    if buttons and not found.frames:
        found.frames = [SWITCHES]
    # only when the page names no player itself: reading the switches opens the page in the window's browser
    if buttons and not players and render_buttons and not stop() and not getattr(page, "origin", "").startswith("файл "):
        say("Открываю переключатели плееров на странице")
        try:
            rendered = _button_players(render_buttons(page.url, stop))
        except (RuntimeError, TimeoutError):
            rendered = []
            say("Окно программы не смогло прочитать плееры за переключателями страницы")
        if rendered:
            players = rendered
    if not players and not buttons and _player_url(page.url) and _is_player_page(page):
        players = [Player(name=_host(page.url), episodes=[("Видео", page.url)])]
    # (v5.44.235) a page that names no player, no switch and no file: the page itself, asked of the installed yt-dlp
    # (the program has read it already and found nothing — its own reading of it is not made again)
    from core import video_extractor_cli
    if players or buttons:                       # (the page has players now: they are read as always)
        _ONLY_INSTALLED.discard(page.url)
    if (not players and not buttons and _player_url(page.url) and not video_extractor.supports(page.url)
            and not getattr(page, "origin", "").startswith("файл ") and video_extractor_cli.available()):
        say("На странице не видно плеера — спрашиваю установленный yt-dlp")
        if len(_ONLY_INSTALLED) > 500:           # (addresses the person gave — a few a day; kept until the program
            _ONLY_INSTALLED.clear()              # closes, as the Resolver asks the episode again before downloading)
        _ONLY_INSTALLED.add(page.url)
        players = [Player(name=_host(page.url), episodes=[("Видео", page.url)])]
    alone = len(players) == 1 and players[0].episodes == [("Видео", page.url)] and page.url in _ONLY_INSTALLED
    hosts = [_host(player.episodes[0][1]) for player in players]
    if hosts:
        known = [host for host in found.frames if host != SWITCHES]
        found.frames = list(dict.fromkeys([*known, *hosts]))
    if not players or stop():
        return False
    from core.video_meta_import import _browser_session, _session
    from core.video_stream_http import SafeSession
    origin = getattr(page, "media_origin", "") or page.url or players[0].episodes[0][1]
    public_only = getattr(page, "public_media_only", False)
    if not alone:
        say(f"Плееры других сайтов на странице: {len(players)} — смотрю, какой отдаёт видео открыто")
    owned = nullcontext(session) if session is not None else (_browser_session() if public_only else _session(origin))
    with owned as raw:
        transport = (nullcontext(raw) if isinstance(raw, SafeSession) else
                     SafeSession(raw, origin, pin_origin=public_only))
        with transport as guarded:
            # Try each player's first episode first. A title can still offer later episodes when its first is gone.
            first_episodes = ((player, player.episodes[0]) for player in players)
            later_episodes = ((player, episode) for player in players for episode in player.episodes[1:])
            tried = set()
            for player, (_label, frame) in chain(first_episodes, later_episodes):
                if stop():
                    return False
                if frame in tried:
                    continue
                tried.add(frame)
                route = RegionAttempt()
                try:
                    source = route.run(lambda client: open_player(client, frame, page.url, render_source=render_source,
                                                                  stop=stop, _public_page=page), guarded, frame, say, stop)
                except EmbedError as exc:
                    if alone:                    # not a player: the page itself — yt-dlp's answer is the page's
                        found.asked_installed = exc.summary if isinstance(exc, EmbedRefused) else str(exc)
                        found.frames = [host for host in found.frames if host != _host(frame)]
                        say(found.asked_installed)
                        continue
                    found.frame_errors[_host(frame)] = route.detail(exc.summary, region_of(exc))
                    say(f"Плеер {player.name} ({_host(frame)}): {route.detail(exc, region_of(exc))}")
                    continue
                finally:
                    route.close()
                what = f"поток {source.kind.upper()}" if source.kind in ("hls", "dash") else "файл"
                langs = ", ".join(s.lang or s.label or "?" for s in source.subs)
                say((f"yt-dlp нашёл на странице видео: {what}" if alone else
                     f"Плеер {player.name} ({_host(frame)}): {what}") + (f", субтитры: {langs}" if langs else "")
                    + ("" if alone else f" — серий: {len(player.episodes)}"))
                main, first, first_frame = player, source, frame
                direct_frame = (frame, route.original) if route.original else None
                break
            else:
                return False
    if main.episodes == [("Видео", page.url)] and first.title:
        found.title = first.title
        if found.new_folder and not video_extractor.supports(page.url):
            found.folder, found.new_folder = video_download.target_folder(found.folder.parent, first.title, page.url)
    reserve = [player for player in players if player is not main]
    episode_frames = _episode_frames([main, *reserve])
    files, frames = [], {}
    names = _episode_names(episode_frames, first.title.rsplit(".", 1)[0] or found.title)
    from core.video_merge import SOURCE_VIDEO_EXTS
    for n, (key, mirrors) in enumerate(episode_frames.items()):
        label, _ = key
        frame, name = next(iter(mirrors.items()))
        stem = names[key]
        filename = video_mirror_parts.name_in(found.folder, stem, _source_ext(first), SOURCE_VIDEO_EXTS)
        remote = video_download.Remote(url=frame, name=filename, title=label, kind="video",
                                       stream="" if first.kind == "file" else first.kind, page=frame, note=f"Плеер: {name}")
        if first_frame in mirrors and first.plan and filename == stem + _source_ext(first):
            first.describe(remote)
        files.append(remote)
        frames[id(remote)] = [(mirror, address) for address, mirror in mirrors.items()]
    found.files = files
    found.frames = []
    found.frame_errors.clear()
    found.resolve = Resolver(found, frames, referer=page.url, render_source=render_source, direct_frame=direct_frame)
    video_download._look_at_folder(found.folder, found.files, found.had)
    if not alone:
        say(f"Серии берутся из плеера {main.name}" + (
            f"; если серия там не откроется — из {', '.join(p.name for p in reserve)}" if reserve else ""))
    return True


class Resolver:
    """``Found.resolve`` of a page's players: each episode's video asked of its player right before it is downloaded
    (signed addresses that live for hours), the next player when it gives nothing; its subtitle files after it."""

    def __init__(self, found, frames: dict, *, referer: str, render_source=None, direct_frame=None):
        self.found = found
        self.frames = frames                     # id(remote) -> [(player's name, frame)], the one to use first
        self.referer = referer
        self.origin = getattr(found.page, "media_origin", "") or referer or found.files[0].url
        self.render_source = render_source
        self.direct_frame = direct_frame
        self.subs: dict = {}                     # id(remote) -> [Sub] of the source used
        self.attempts = {}

    def media_session(self, remote, session):
        from core.video_embed_http import safe_public_session
        attempt = self.attempts.get(id(remote))
        if attempt and attempt.route.direct is not None:
            return attempt.route.direct
        return safe_public_session(session, origin=self.origin, public_only=getattr(self.found.page, "public_media_only", False))

    def for_playback(self, remote):
        """A cached title can be playing while the queue resolves the same episode for download."""
        copy = replace(remote, alts=list(remote.alts))
        frames = self.frames.get(id(remote)) or [(remote.note, remote.url)]
        return copy, Resolver(self.found, {id(copy): frames}, referer=self.referer, render_source=self.render_source,
                              direct_frame=self.direct_frame)

    def __call__(self, remote, *, session, quality="", say, stop, role=""):
        from core.video_download import target_of
        frames = self.frames.get(id(remote)) or [(remote.note, remote.url)]
        self.attempts[id(remote)] = _Attempts(iter(video_mirror_parts.resume_first(target_of(self.found.folder, remote), frames)))
        return self._take(remote, session, quality, say, stop)

    def prepare_transfer(self, remote, *, plan=None):
        from core.video_download import target_of
        attempt = self.attempts[id(remote)]
        # Rendered HLS can issue a fresh URL for a frame with the same validated track and layout.
        identity = getattr(getattr(plan, "media", None), "resume_key", "") or remote.url
        video_mirror_parts.prepare(target_of(self.found.folder, remote), "embed", attempt.frame, identity, remote.stream)

    def next_source(self, remote, reason, *, session, quality, say, stop, role):
        """A player may publish a valid URL whose file is unavailable when the downloader actually asks for it."""
        attempt = self.attempts.get(id(remote))
        if not attempt or not attempt.current:
            return False, None
        refusal = getattr(remote, "failure_region", None)
        if attempt.route.retry(refusal, session, attempt.frame, say, stop):
            attempt.remaining = chain([(attempt.current, attempt.frame)], attempt.remaining)
        else:
            attempt.failures.append(f"{attempt.current}: {attempt.route.detail(reason, refusal)}")
            attempt.route.close()
            attempt.route = RegionAttempt()
        plan = self._take(remote, session, quality, say, stop)
        say(f"{remote.title or remote.name}: плеер {attempt.current}")
        return True, plan

    def _take(self, remote, session, quality, say, stop):
        from core import video_download, video_hls
        from core.video_embed_http import safe_public_session
        session = safe_public_session(session, origin=self.origin, public_only=getattr(self.found.page, "public_media_only", False))
        attempt = self.attempts[id(remote)]
        for name, frame in attempt.remaining:
            if stop():
                raise video_download.DownloadError("остановлено")
            if self.direct_frame and self.direct_frame[0] == frame and attempt.route.direct is None:
                attempt.route.restore(self.direct_frame[1], session, frame)
            def resolve(client):
                source = open_player(client, frame, self.referer, render_source=self.render_source, stop=stop, quality=quality)
                if not source.plan and source.kind == "hls":
                    source.plan = video_hls.plan(client, source.url, source.page, try_others=True, stop=stop)
                elif not source.plan and source.kind == "dash":
                    from core import video_dash
                    source.plan = video_dash.plan(client, source.url, source.page, quality=quality, stop=stop)
                if getattr(source.plan, "blocked", ""):
                    raise EmbedError(source.plan.blocked)
                return source
            try:
                source = attempt.route.run(resolve, session, frame, say, stop)
            except (EmbedError, video_hls.StreamError) as exc:
                attempt.failures.append(f"{name}: {attempt.route.detail(exc, region_of(exc))}")
                attempt.route.close()
                attempt.route = RegionAttempt()
                continue
            remote.stream = "" if source.kind == "file" else source.kind
            remote.name = remote.name.rsplit(".", 1)[0] + _source_ext(source)
            remote.url, remote.page = source.url, source.page
            remote.note = f"Плеер: {name}"
            source.describe(remote)
            attempt.current = name
            attempt.frame = frame
            attempt.subtitle_session = attempt.route.direct or session
            self.subs[id(remote)] = source.subs
            return source.plan
        raise video_download.DownloadError("ни один плеер не отдал серию — " + "; ".join(attempt.failures))

    def finished(self, remote, state: str) -> None:
        """The subtitle files of an episode downloaded — next to it, «Серия 01.ru.ass» (once; a file there is kept)."""
        attempt = self.attempts.pop(id(remote), None)
        try:
            self._finish_subtitles(remote, state, attempt.subtitle_session if attempt else None)
        finally:
            if attempt:
                attempt.route.close()

    def _finish_subtitles(self, remote, state, session):
        from core import video_download
        subtitles = self.subs.pop(id(remote), [])
        if state not in ("done", "whole"):
            return
        target = video_download.target_of(self.found.folder, remote)
        from core.video_merge import SOURCE_VIDEO_EXTS
        video_mirror_parts.complete(target, SOURCE_VIDEO_EXTS)
        if session is None:
            return
        for sub in subtitles:
            lang = re.sub(r"[^a-z]", "", sub.lang) or "sub"
            place = target.with_name(f"{target.stem}.{lang}{sub.ext}")
            if place.exists():
                continue
            try:
                with session.get(sub.url, timeout=TIMEOUT, stream=True,
                                 headers={"Referer": remote.page or self.referer}) as answer:
                    if answer.status_code >= 400:
                        continue
                    data = bytearray()
                    for block in answer.iter_content(64 * 1024):
                        data.extend(block)
                        if len(data) > MAX_SUB:
                            break
            except Exception as exc:  # noqa: BLE001 - a subtitle failure does not invalidate an existing episode
                _LOG.info("subtitle download failed (%s)", type(exc).__name__)
                continue
            if data and len(data) <= MAX_SUB and not data.lstrip()[:15].lower().startswith((b"<!doctype", b"<html")):
                try:
                    place.write_bytes(data)
                except OSError as exc:
                    _LOG.info("subtitle write failed (%s)", type(exc).__name__)
