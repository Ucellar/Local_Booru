"""Every voice-over of a title from YummyAnime: the episodes of each studio from the players the site shows (v5.41).

Every ordinary web player stays with the episode and voice-over for which YummyAnime listed it. The native
integrations resolve first; other frames are asked for their published media when that track is requested.

What is asked:

* YummyAnime's public API (``yummy_api_url`` — ``https://api.yani.tv``, no key; answers ``{"response": …}`` or
  ``{"error": …}``): ``/anime/<alias>`` — the title (description, poster, genres, numbers on Shikimori and MAL),
  ``/anime/<id>/videos`` — every episode of every voice-over in every player: ``number``, ``iframe_url``,
  ``data.player`` («Плеер Kodik»), ``data.dubbing`` («Озвучка AniLibria», «Субтитры Crunchyroll»).  The list of the
  page is made of this alone: no player is asked before «Скачать»;
* **Kodik** (``kodik*`` hosts, up to 720p): its player page (``var domain/d_sign/pd/pd_sign/ref/ref_sign``,
  ``vInfo.type/hash/id``) and its script (the address of its API — base64 in ``atob("…")``, ``/ftor`` in 2026); POST
  there → ``links`` per quality, each an address in ROT-18 + base64 (or open) → an HLS stream of MPEG-TS parts
  (``core/video_hls``) — a ``.ts`` file.  The address is signed in its path: the resume note of a stream is kept by
  ``Media.resume_key`` (the video and the quality), so a download cut off goes on with a fresh address;
* **CVH** (``/iframeCVH.html?dubbing_code=…&anime_id=…&episode=…`` on YummyAnime, up to 1080p): the publisher and the
  aggregator from the frame's script (``data-publisher-id``, ``data-aggregator``), the title's playlist
  (``<cvh>/playlist?pub&aggr&id`` — ``voiceStudio`` + ``episode`` → ``vkId``), the video (``<cvh>/video/<vkId>``) →
  MP4 files per quality (``mpegFullHdUrl``…) or a DASH manifest (``dashUrl``). Its addresses
  carry the asker's IP: the program that asks downloads.

The addresses of video live for hours, so each episode's are asked right before it is downloaded (``Found.resolve``
→ :func:`Resolver.__call__`), in the quality chosen on the page («Качество»: the best, or not above 1080/720/480/360):
the player that gives the most of it first (CVH before Kodik at equal), the other one when it fails.  An episode whose
``.part`` is there already goes on in the player that began it (its file's kind).

The episodes go to the sub-folder of the voice-over as YummyAnime names it («Озвучка AniLibria», «Субтитры») — tabs of
the series; numbered with a fraction (12.5) — «… — спецвыпуски».  The file is «Серия 01.ts» (Kodik) or «Серия
01.mp4» (CVH): an episode under either name is had.
"""
from __future__ import annotations

import base64
import json
import logging
import re
import threading
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import parse_qs, quote, unquote_plus, urljoin, urlparse

from core.video_yummy_catalog import (
    NAME, DEFAULT_API, SITE, HOSTS, QUALITIES, _ALIAS,
    DubError, enabled, api_of, _host, alias_of,
    alias_in, absolute, closed_voices, ids_of, ratings_of, title_page,
    number_of, _groups, _skips_of, _label, cap_of, within,
    _episode_count, _shared_runs, borrowed_of, _other_page, order_of, _what,
    _plural, _anilibria, aniliberty_release, ANILIBRIA,
)

from core import video_download, video_meta, video_mirror_parts, video_sources

_LOG = logging.getLogger("local_booru.video")

CVH_API = "https://plapi.cdnvideohub.com/api/v1/player/sv"
CVH_PUBLISHER, CVH_AGGREGATOR = "745", "mali"              # what the frame's script said on 30.10.2026: when it cannot
                                                           # be read
TIMEOUT = (15, 40)
MAX_ANSWER = 32 * 1024 * 1024     # bytes of one answer (the videos of a long series: thousands of rows)
MAX_PAGE = 4 * 1024 * 1024        # bytes of a player's page or script
PLAYERS = {"cvh": ("CVH", 1080), "aniliberty": ("AniLiberty", 1080),     # the players taken: name, the best
           "kodik": ("Kodik", 720)}                                       # they give
ORDER = ("cvh", "aniliberty", "kodik")       # of equal quality: a whole file before a stream
EXT_OF = {"cvh": ".mp4", "aniliberty": ".ts", "kodik": ".ts"}
FRAME_NAMES = {"alloha": "Alloha", "aksor": "Aksor", "sibnet": "Sibnet", "cdnvideohub": "CDN Video Hub"}
SOUND_EXT = ".aac"                         # a voice-over's sound alone (CVH, ``core/cvh_sound``) — for the merge only
SPECIALS = video_sources.SPECIALS
_CVH_SIZES = (("mpeg4kUrl", 2160), ("mpeg2kUrl", 1440), ("mpegQhdUrl", 1440), ("mpegFullHdUrl", 1080),
              ("mpegHighUrl", 720), ("mpegMediumUrl", 480), ("mpegLowUrl", 360), ("mpegLowestUrl", 240),
              ("mpegTinyUrl", 144))


_KODIK_PATH = re.compile(r"^/(?:serial|season|seria|video|film)/\d+/[0-9a-f]{16,}/\d{3,4}p(?:$|[/?])")


def is_yummy(address: str) -> bool:
    host = _host(address)
    return any(host == h or host.endswith("." + h) for h in HOSTS)


def player_name(player: str) -> str:
    key, _, number = player.partition("#")
    name = PLAYERS[key][0] if key in PLAYERS else FRAME_NAMES.get(key, key)
    return f"{name} ({number})" if number else name


def player_height(player: str) -> int:
    """The known maximum; a generic frame's available qualities are learned when opened."""
    key = player.partition("#")[0]
    return PLAYERS[key][1] if key in PLAYERS else 0


def _priority(player: str) -> int:
    key = player.partition("#")[0]
    return ORDER.index(key) if key in ORDER else len(ORDER)


def player_of(iframe: str) -> str:
    """"kodik", "cvh", or the generic player's host. Kodik — by its hosts or by the shape of its
    player's address (``/season/<id>/<hash>/720p`` — its other domains)."""
    address = absolute(iframe)
    host = _host(address)
    try:
        path = urlparse(address).path or ""
    except ValueError:
        path = ""
    if "kodik" in host or host.endswith("aniqit.com") or _KODIK_PATH.match(path):
        return "kodik"
    if "iframecvh" in address.lower():
        return "cvh"
    for mark in ("alloha", "aksor", "sibnet", "cdnvideohub"):
        if mark in host:
            return mark
    return host or "?"


# ── the way to the sites ─────────────────────────────────────────────────────────────
def direct(session):
    """YummyAnime, Kodik and CVH asked straight, not through the system's proxy (a VPN's «системный прокси»: its far
    exit is slow for them or not let in — the owner's computer, 31.10.2026: every request timed out through it, all
    answered straight; CVH's addresses are also bound to the address that asked for them).  When straight does not
    open, the proxy is taken from then on (``_read``).  The session itself, its way set once."""
    if session is not None and not getattr(session, "lb_route", ""):
        session.trust_env = False
        session.lb_route = "direct"
    return session


def _system_proxy(url: str) -> bool:
    """The system (Windows: «Параметры» → «Прокси», a VPN's) or the environment has a proxy for ``url``."""
    import requests
    try:
        return bool(requests.utils.get_environ_proxies(url))
    except (OSError, ValueError):
        return False


# ── YummyAnime's API ─────────────────────────────────────────────────────────────────
def _read(session, method: str, url: str, *, limit: int, what: str, **options) -> tuple[int, str, str]:
    """(status, text, content type) of one answer, at most ``limit`` bytes; :class:`DubError` when there is none.
    A session that goes straight (``direct``) and does not get through — through the system's proxy, once more."""
    import requests
    from core.redaction import sanitize_text
    from core.video_embed_http import uses_proxy
    from core.video_region_reason import regional_reason
    tried_direct = False
    for attempt in (1, 2):
        try:
            with session.request(method, url, timeout=TIMEOUT, stream=True, **options) as answer:
                body = bytearray()
                for chunk in answer.iter_content(64 * 1024):
                    body += chunk
                    if len(body) > limit:
                        raise DubError(f"{what} прислал слишком большой ответ")
                text = bytes(body).decode("utf-8", "replace")
                content_type = str(answer.headers.get("Content-Type") or "").lower()
                reason = regional_reason(text, answer.status_code, content_type) if what != NAME else ""
                if reason:
                    final = getattr(answer, "url", "") or url
                    if tried_direct:
                        reason = f"напрямую плеер не ответил. Через прокси — {reason}"
                    from core.video_embeds import RegionRefused
                    proxied = None if tried_direct else uses_proxy(session, final, response=answer)
                    raise DubError(reason) from RegionRefused(reason, final, proxied)
                return answer.status_code, text, content_type
        except (requests.ConnectionError, requests.Timeout) as exc:
            if attempt == 1 and getattr(session, "lb_route", "") == "direct" and _system_proxy(url):
                tried_direct = not uses_proxy(session, url)
                _LOG.info("%s: not reached straight (%s) — through the system's proxy from now on", what,
                          sanitize_text(str(exc))[:200])
                session.trust_env = True
                session.lb_route = "system"
                continue
            raise DubError(f"{what} не ответил: {sanitize_text(str(exc))[:200]}") from exc
        except requests.RequestException as exc:
            raise DubError(f"{what} не ответил: {sanitize_text(str(exc))[:200]}") from exc
    raise DubError(f"{what} не ответил")


def _json(text: str, what: str):
    try:
        return json.loads(text)
    except ValueError:
        raise DubError(f"{what} прислал непонятный ответ (не JSON)") from None


class Api:
    """YummyAnime's public API."""

    def __init__(self, base: str = DEFAULT_API, session=None):
        self.base = base.rstrip("/")
        self.session = session

    def _get(self, path: str):
        from core.video_meta_import import _session, guard_of
        if self.session is None:
            self.session = _session(self.base)
        direct(self.session)
        status, text, ctype = _read(self.session, "GET", self.base + path, limit=MAX_ANSWER, what=NAME,
                                    headers={"Accept": "application/json"})
        if status == 429:
            raise DubError(f"{NAME} просит подождать (слишком много запросов) — попробуйте через минуту")
        if "json" not in ctype and text.lstrip()[:1] not in ("{", "["):
            guard = guard_of(status, text)
            raise DubError(f"{NAME} ответил страницей вместо данных ("
                           + (f"проверка на роботов: {guard}" if guard else f"ответ {status}") + ")")
        data = _json(text, NAME)
        if isinstance(data, dict) and data.get("error"):
            if status == 404 or data.get("error_code") == 404:
                return None
            raise DubError(f"{NAME}: {str(data.get('error_title') or data.get('error'))[:200]}")
        if status == 404:
            return None
        if status >= 400:
            raise DubError(f"{NAME} ответил {status}")
        return data.get("response") if isinstance(data, dict) and "response" in data else data

    def anime(self, alias: str) -> dict | None:
        data = self._get("/anime/" + str(alias))
        return data if isinstance(data, dict) and data.get("anime_id") is not None else None

    def videos(self, anime_id) -> list[dict]:
        data = self._get(f"/anime/{int(anime_id)}/videos")
        return [v for v in data or [] if isinstance(v, dict)] if isinstance(data, list) else []


# ── the voice-overs ─────────────────────────────────────────────────────────────────
@dataclass
class Dub:
    name: str                                         # as YummyAnime names it: «Озвучка AniLibria», «Субтитры»
    episodes: dict = field(default_factory=dict)      # number -> {player: frame's address}
    first: int = 0                                    # its place in YummyAnime's list (the order of the page)
    skips: dict = field(default_factory=dict)         # number -> {player: {"opening": [s, e] | None, "ending": …}} —
                                                      # YummyAnime's people's times (``video_skips.hint``)

    @property
    def players(self) -> list[str]:
        found = dict.fromkeys(p for links in self.episodes.values() for p in links)
        return sorted(found, key=_priority)

    @property
    def best(self) -> int:
        return max((player_height(p) for p in self.players), default=0)


def dubs_of(videos: list) -> tuple[list[Dub], list[dict]]:
    """(voice-overs with web player links — fullest first, then catalogue order; listed voices with no web links).
    One studio's work named two ways in two players («Red Head
    Sound» in Kodik, «RedHeadSound» in CVH) — one voice-over with both players (``video_merge.dub_key``); a dubbing
    and a voice-over of one studio stay two."""
    from core.video_merge import dub_key
    taken: dict[str, Dub] = {}
    elsewhere: dict[str, set] = {}
    named: dict[str, str] = {}               # one voice-over under two names (``dub_key``): the name it goes by
    for video in videos:                     # «Озвучка X» before «Дубляж X»: its track is named «X» (``title_of``)
        data = video.get("data") if isinstance(video.get("data"), dict) else {}
        name = re.sub(r"\s+", " ", str(data.get("dubbing") or "")).strip() or "Без названия"
        key = dub_key(name)
        if key not in named or (name.lower().startswith("озвучка") and not named[key].lower().startswith("озвучка")):
            named[key] = name
    for place, video in enumerate(videos):
        data = video.get("data") if isinstance(video.get("data"), dict) else {}
        name = re.sub(r"\s+", " ", str(data.get("dubbing") or "")).strip() or "Без названия"
        name = named.get(dub_key(name), name)
        number = number_of(video.get("number"))
        iframe = absolute(video.get("iframe_url"))
        if number is None:
            continue
        player = player_of(iframe)
        if player == "cvh":
            declared_episode = parse_qs(urlparse(iframe).query).get("episode", [])
            if len(declared_episode) != 1 or number_of(declared_episode[0]) != number:
                continue
        if not iframe.startswith(("https://", "http://")) or not _host(iframe):
            elsewhere.setdefault(name, set()).add(str(data.get("player") or "Не указан").replace("Плеер ", ""))
            continue
        if player not in PLAYERS and player not in FRAME_NAMES:
            declared = str(data.get("player") or "").strip().casefold().removeprefix("плеер ").strip()
            player = next((p for p, label in FRAME_NAMES.items() if label.casefold() == declared), player)
        dub = taken.setdefault(name, Dub(name=name, first=place))
        links = dub.episodes.setdefault(number, {})
        if player in links and links[player] != iframe:
            # Keep multiple embeds offered by one provider, but only once per distinct iframe.
            key = player
            suffix = 2
            while key in links and links[key] != iframe:
                key = f"{player}#{suffix}"
                suffix += 1
            player = key
        links[player] = iframe
        given = _skips_of(video.get("skips"))
        if given:
            dub.skips.setdefault(number, {}).setdefault(player, given)
    dubs = sorted(taken.values(), key=lambda d: (-len(d.episodes), d.first))
    rest = [{"name": n, "players": sorted(p)} for n, p in elsewhere.items() if n not in taken]
    return dubs, rest


def _group(dub: Dub, number, groups: dict | None = None) -> str:
    group = (groups or {}).get(dub.name) or video_download.safe_name(dub.name, video_download.GROUP_MAX) or "Озвучка"
    return group + SPECIALS if isinstance(number, float) else group


def _name_in(folder: Path, group: str, stem: str, players: list[str]) -> str:
    """The episode's file name: the one in the folder (whole, then begun), else the one its best player makes."""
    from core.video_merge import SOURCE_EXTS
    return video_mirror_parts.name_in(folder / group, stem, EXT_OF.get(players[0].partition("#")[0], ".mp4"), SOURCE_EXTS)


def files_of(dubs: list[Dub], folder: Path) -> tuple[list, dict]:
    """The episodes of every voice-over as files to download (``video_download.Remote``) and what is needed to ask
    their video later: {id(remote): {"dub", "number", "links": {player: frame}}}."""
    files, entries = [], {}
    groups = _groups(dubs)
    for dub in dubs:
        for number in sorted(dub.episodes, key=float):
            links = dub.episodes[number]
            players = sorted(links, key=_priority)
            best = max(player_height(p) for p in players)
            group = _group(dub, number, groups)
            stem = f"Серия {_label(number)}"
            remote = video_download.Remote(
                url=links[players[0]], name=_name_in(folder, group, stem, players), title=f"Серия {number:g}",
                group=group, quality=f"до {best}p" if best else "",
                note="Плеер: " + ", ".join(player_name(p) for p in players), page=SITE + "/")
            files.append(remote)
            entries[id(remote)] = {"dub": dub.name, "number": number, "links": {p: links[p] for p in players},
                                   "skips": dict(dub.skips.get(number) or {})}
    return files, entries


# ── Kodik ──────────────────────────────────────────────────────────────────────────
_KODIK_API: dict = {}                 # player host -> the address of its API (read from its script once)
_KODIK_LOCK = threading.Lock()


def _rot(text: str, shift: int) -> str:
    out = []
    for c in text:
        if "a" <= c <= "z":
            out.append(chr((ord(c) - 97 + shift) % 26 + 97))
        elif "A" <= c <= "Z":
            out.append(chr((ord(c) - 65 + shift) % 26 + 65))
        else:
            out.append(c)
    return "".join(out)


def kodik_decode(src: str) -> str:
    """The address of a quality's stream: open as it is, else ROT-18 + base64 (another shift is tried when the player
    changes it); "" when it is neither."""
    src = str(src or "").strip()
    if src.startswith(("//", "https://", "http://")):
        return absolute(src)
    for shift in [18] + [k for k in range(1, 26) if k != 18]:
        coded = _rot(src, shift)
        coded += "=" * (-len(coded) % 4)
        try:
            address = base64.b64decode(coded, validate=False).decode("utf-8")
        except (ValueError, UnicodeDecodeError):
            continue
        if address.startswith(("//", "https://", "http://")) and ".m3u8" in address:
            return absolute(address)
    return ""


def kodik_key(address: str) -> str:
    """What stays of a stream's address between visits: the video and its quality (the signature is in its path)."""
    found = re.search(r"/s/m/([^/]+)/[^/]+/(\d{3,4})\.mp4", str(address or ""))
    return f"kodik/{found.group(1)}/{found.group(2)}" if found else ""


def _var(page: str, name: str) -> str:
    found = re.search(r"var\s+%s\s*=\s*['\"]([^'\"]*)['\"]\s*;" % re.escape(name), page)
    return found.group(1) if found else ""


def _vinfo(page: str, name: str) -> str:
    found = re.search(r"vInfo\.%s\s*=\s*['\"]([^'\"]*)['\"]\s*;" % re.escape(name), page)
    return found.group(1) if found else ""


def _kodik_api_path(session, origin: str, script: str, *, fresh: bool) -> str:
    host = urlparse(origin).netloc
    with _KODIK_LOCK:
        if not fresh and _KODIK_API.get(host):
            return _KODIK_API[host]
    status, text, _ctype = _read(session, "GET", origin + script, limit=MAX_PAGE, what="Kodik (скрипт плеера)")
    found = re.search(r"\$\.ajax\([^)]*?atob\(\s*['\"]([A-Za-z0-9+/=]+)['\"]\s*\)", text) if status < 400 else None
    path = ""
    if found:
        try:
            path = base64.b64decode(found.group(1)).decode("ascii")
        except (ValueError, UnicodeDecodeError):
            path = ""
    if not path.startswith("/"):
        _LOG.info("Kodik: the API's address not in its script (%s) — /ftor", script[:120])
        path = "/ftor"
    with _KODIK_LOCK:
        _KODIK_API[host] = path
    return path


def kodik_links(session, iframe: str) -> list[tuple[str, str]]:
    """[(«720p», stream address)…] of a Kodik player, the best first."""
    iframe = absolute(iframe)
    parsed = urlparse(iframe)
    origin = f"{parsed.scheme}://{parsed.netloc}"
    status, page, _ctype = _read(session, "GET", iframe, limit=MAX_PAGE, what="Kodik",
                                 headers={"Referer": SITE + "/"})
    if status in (401, 403):
        raise DubError(f"Kodik отказал в доступе (HTTP {status})")
    if "Видео не найдено" in page:
        raise DubError("Kodik: видео не найдено — его убрали из плеера")
    if status >= 400:
        raise DubError(f"Kodik ответил {status}")
    payload = {"d": _var(page, "domain"), "d_sign": _var(page, "d_sign"), "pd": _var(page, "pd"),
               "pd_sign": _var(page, "pd_sign"), "ref": _var(page, "ref"), "ref_sign": _var(page, "ref_sign"),
               "type": _vinfo(page, "type"), "hash": _vinfo(page, "hash"), "id": _vinfo(page, "id"),
               "bad_user": "false", "info": "{}", "cdn_is_working": "true"}
    script = re.search(r"""<script[^>]+src=["'](/assets/js/app\.[^"']+\.js)["']""", page)
    if not (payload["hash"] and payload["id"] and payload["d_sign"] and script):
        raise DubError("Kodik изменил страницу плеера — программе нужно обновление")
    headers = {"Origin": origin, "Referer": iframe, "Accept": "application/json, text/javascript, */*; q=0.01",
               "X-Requested-With": "XMLHttpRequest"}
    data = None
    for fresh in (False, True):                      # the address of its API changes now and then
        path = _kodik_api_path(session, origin, script.group(1), fresh=fresh)
        status, text, ctype = _read(session, "POST", origin + path, limit=MAX_PAGE, what="Kodik", data=payload,
                                    headers=headers)
        if status in (401, 403):
            raise DubError(f"Kodik отказал в доступе (HTTP {status})")
        if status < 400 and ("json" in ctype or text.lstrip().startswith("{")):
            data = _json(text, "Kodik")
            break
        if status == 500 and "html" in ctype:
            said = re.search(r'<div class="message">(.*?)</div>', text)
            raise DubError("Kodik: ошибка на его стороне" + (f" («{said.group(1)[:120]}»)" if said else "")
                           + " — попробуйте позже")
    if not isinstance(data, dict) or not isinstance(data.get("links"), dict):
        raise DubError("Kodik не отдал ссылки на видео — возможно, он изменил свой API")
    out = []
    for label, items in data["links"].items():
        if not (str(label).isdigit() and isinstance(items, list) and items and isinstance(items[0], dict)):
            continue
        address = kodik_decode(items[0].get("src"))
        if address:
            if label == "720" and "/480.mp4:" in address:          # its «720» named the 480p file once
                address = address.replace("/480.mp4:", "/720.mp4:")
            out.append((f"{label}p", address))
    if not out:
        raise DubError("Kodik прислал ссылки, которые программа не понимает — возможно, он изменил шифр")
    return sorted(out, key=lambda q: -int(q[0][:-1]))


# ── CVH ────────────────────────────────────────────────────────────────────────────
def _cvh_keys(session, iframe: str) -> tuple[str, str]:
    """The publisher and the aggregator from the frame's script (the known ones when it cannot be read)."""
    parsed = urlparse(absolute(iframe))
    origin = f"{parsed.scheme}://{parsed.netloc}"
    try:
        _status, page, _ctype = _read(session, "GET", absolute(iframe), limit=MAX_PAGE, what="CVH")
        found = re.search(r"""<script[^>]*type=["']module["'][^>]*src=["']([^"']+)["']""", page) or \
            re.search(r"""<script[^>]*src=["']([^"']+\.js)["']""", page)
        if found:
            address = found.group(1)
            address = origin + address if address.startswith("/") else absolute(address)
            _status, text, _ctype = _read(session, "GET", address, limit=MAX_PAGE, what="CVH")
            pub = re.search(r'"data-publisher-id"\s*:\s*"?(\d+)', text)
            aggr = re.search(r'"data-aggregator"\s*:\s*"([^"]+)"', text)
            if pub and aggr:
                return pub.group(1), aggr.group(1)
    except DubError as exc:
        from core.video_embeds import region_of
        if region_of(exc):
            raise
        _LOG.info("CVH: the frame's script not read (%s)", exc)
    _LOG.info("CVH: the publisher and the aggregator not in the frame's script — the known ones")
    return CVH_PUBLISHER, CVH_AGGREGATOR


def _cvh_get(session, path: str, params: dict | None = None):
    from urllib.parse import urlencode
    status, text, _ctype = _read(session, "GET", CVH_API + path + (f"?{urlencode(params)}" if params else ""),
                                 limit=MAX_ANSWER, what="CVH", headers={"Accept": "application/json, text/plain, */*"})
    if status in (401, 403):
        raise DubError(f"CVH не пускает (ответ {status})")
    if status == 404:
        return None
    if status >= 400:
        raise DubError(f"CVH ответил {status}")
    return _json(text, "CVH")


def _cvh_media(session, iframe: str, playlists: dict) -> tuple[list[tuple[str, str]], str]:
    """The selected release and episode's progressive MP4 qualities and published DASH manifest."""
    query = parse_qs(urlparse(absolute(iframe)).query)
    studio = (query.get("dubbing_code") or [""])[0].strip()
    anime = (query.get("anime_id") or [""])[0]
    episode = number_of((query.get("episode") or [""])[0])
    if not (studio and anime.isdigit() and episode is not None):
        raise DubError("CVH: в ссылке плеера нет озвучки, тайтла или серии")
    if anime not in playlists:
        pub, aggr = _cvh_keys(session, iframe)
        data = _cvh_get(session, "/playlist", {"pub": pub, "aggr": aggr, "id": anime})
        items = data.get("items") if isinstance(data, dict) else None
        playlists[anime] = [i for i in items if isinstance(i, dict)] if isinstance(items, list) else []
    match = [i for i in playlists[anime] if number_of(i.get("episode")) == episode
             and str(i.get("voiceStudio") or "").strip() == studio and i.get("vkId")]
    if not match:
        raise DubError(f"CVH: серии {episode:g} в озвучке {studio} у него нет")
    path = f"/video/{match[0]['vkId']}"
    data = _cvh_get(session, path)
    sources = data.get("sources") if isinstance(data, dict) and isinstance(data.get("sources"), dict) else {}
    out, seen = [], set()
    for key, height in _CVH_SIZES:
        address = str(sources.get(key) or "")
        if address.startswith(("https://", "http://")) and height not in seen:
            seen.add(height)
            out.append((f"{height}p", address))
    manifest = sources.get("dashUrl")
    try:
        manifest = urljoin(CVH_API + path, manifest.strip()) if isinstance(manifest, str) and manifest.strip() else ""
    except ValueError:
        manifest = ""
    if not manifest.startswith(("https://", "http://")):
        manifest = ""
    if not out and not manifest:
        raise DubError("CVH не отдал файлы этой серии")
    return out, manifest


def cvh_links(session, iframe: str, playlists: dict) -> list[tuple[str, str]]:
    """Progressive MP4s for probes that read the file headers to measure a release."""
    links, _manifest = _cvh_media(session, iframe, playlists)
    if not links:
        raise DubError("CVH отдал поток DASH без отдельного MP4 для замера")
    return links


# ── what a CVH file is: its length and its real size, from its first bytes ──────────────────
HEAD_BYTES = 64 * 1024       # an MP4 «faststart» has its moov — length and the picture's size — at the very start


def mp4_header(data: bytes, *, video_rate: bool = False):
    """(seconds, width, height) from the first bytes of an MP4 whose ``moov`` comes first; None when it is not there
    (``mdat`` first, not an MP4, cut too short)."""
    import struct

    def boxes(start: int, end: int):
        at = start
        while at + 8 <= end:
            size, kind = struct.unpack(">I4s", data[at:at + 8])
            head = 8
            if size == 1:
                if at + 16 > end:
                    return
                size, head = struct.unpack(">Q", data[at + 8:at + 16])[0], 16
            elif size == 0:
                size = end - at
            if size < head:
                return
            yield kind, at + head, min(at + size, end)
            at += size

    def encoding(start, end):
        codecs = {b"avc1": "h264", b"avc3": "h264", b"hvc1": "hevc", b"hev1": "hevc",
                  b"av01": "av1", b"vp09": "vp9", b"mp4v": "mpeg4"}
        mdia = next(((a, b) for tag, a, b in boxes(start, end) if tag == b"mdia"), None)
        if not mdia:
            return "", 0
        duration = 0
        parents = [mdia]
        for tag, a, b in boxes(*mdia):
            if tag == b"mdhd" and b - a >= 20 and (data[a] == 0 or b - a >= 32):
                scale, length = (struct.unpack_from(">IQ", data, a + 20) if data[a] == 1
                                 else struct.unpack_from(">II", data, a + 12))
                duration = length / scale if scale else 0
        for child in (b"minf", b"stbl"):
            parents = [(a, b) for lo, hi in parents for kind, a, b in boxes(lo, hi) if kind == child]
        codec, total = "", 0
        for lo, hi in parents:
            for kind, a, b in boxes(lo, hi):
                if kind == b"stsd":
                    for entry, begin, end in boxes(a + 8, b):
                        if entry not in codecs:
                            continue
                        codec = codecs[entry]
                        for tag, pos, limit in boxes(begin + 78, end):
                            if tag == b"btrt" and limit - pos == 12:
                                rate = struct.unpack_from(">I", data, pos + 8)[0]
                                if rate:
                                    return codec, rate
                if kind == b"stsz" and b - a >= 12:
                    size, count = struct.unpack_from(">II", data, a + 4)
                    if size:
                        total = size * count
                    elif b - a - 12 == count * 4:
                        total = sum(n for n, in struct.iter_unpack(">I", data[a + 12:b]))
        if codec and total and duration:
            return codec, int(total * 8 / duration)
        return "", 0

    codec, bitrate = "", 0
    seconds, width, height = None, 0, 0
    for kind, body, end in boxes(0, len(data)):
        if kind == b"mdat":
            return None
        if kind != b"moov":
            continue
        for inner, start, stop in boxes(body, end):
            if inner == b"mvhd" and stop - start >= 32:
                if data[start] == 1:
                    scale, length = struct.unpack(">IQ", data[start + 20:start + 32])
                else:
                    scale, length = struct.unpack(">II", data[start + 12:start + 20])
                seconds = length / scale if scale else None
            elif inner == b"trak" and not height:
                for leaf, a, b in boxes(start, stop):
                    if leaf == b"tkhd" and b - a >= 84:              # its last 8 bytes: width, height (16.16)
                        w, h = struct.unpack(">II", data[b - 8:b])
                        if w >> 16 and h >> 16:
                            width, height = w >> 16, h >> 16
                            if video_rate:
                                codec, bitrate = encoding(start, stop)
        break
    if not seconds:
        return None
    dimensions = (float(seconds), width, height)
    return (*dimensions, codec, bitrate) if video_rate else dimensions


def cvh_header(session, url: str):
    """(seconds, width, height, codec, video bitrate) of a CVH file by its first ``HEAD_BYTES`` — None when it does not tell."""
    import requests
    try:
        with session.get(url, headers={"Range": f"bytes=0-{HEAD_BYTES - 1}"}, timeout=TIMEOUT, stream=True) as answer:
            if answer.status_code not in (200, 206):
                return None
            data = bytearray()
            for chunk in answer.iter_content(16 * 1024):
                data += chunk
                if len(data) >= HEAD_BYTES:
                    break
    except (requests.RequestException, OSError) as exc:
        _LOG.info("CVH header of a file not read: %s", exc)
        return None
    return mp4_header(bytes(data), video_rate=True)


# ── asking the video right before an episode is downloaded ─────────────────────────────


SOUND_CAP = {"kodik": 360, "cvh": 480, "aniliberty": 480}   # a voice-over wanted for its sound only (its picture
                                         # is another's): the lowest picture that keeps the whole sound — Kodik's
                                         # sound is the same in every quality (~93 kbit/s), CVH's is cut in 360p (64)
                                         # but not in 480p (128), AniLiberty's lowest is 480p (~195 in each)


def order(players: list[str], cap: int, begun: str = "", *, sound: bool = False) -> list[str]:
    """The players to ask, in order: the one that began the file; then the one that gives the most within the
    quality chosen (CVH before Kodik at equal) — for the sound only: CVH (its sound alone, no picture —
    ``core/cvh_sound``: ~26 MB an episode), then Kodik (its sound is whole in 360p: ~80 MB)."""
    def rank(player: str):
        if sound:
            base = player.partition("#")[0]
            return (player != begun, base != "cvh", base != "kodik", _priority(player))
        best = player_height(player)
        return (player != begun, -(min(best, cap) if cap else best), _priority(player))
    return sorted(players, key=rank)


def _route(session, url: str, what: str) -> None:
    """The way to a stream's host settled before the stream is read (``video_hls`` asks with the session as it is):
    its playlist asked once by ``_read`` — straight, through the system's proxy when straight does not open."""
    status, _text, _ctype = _read(session, "GET", url, limit=MAX_PAGE, what=what)
    if status >= 400:
        raise DubError(f"{what} ответил {status}")


def _gives_bytes(session, url: str) -> bool:
    """A stream's part sends its first bytes within the wait (its headers alone tell nothing: on the owner's computer
    AniLiberty's parts answer a HEAD straight and never send their body — 01.11.2026)."""
    import requests
    try:
        with session.get(url, headers={"Range": "bytes=0-65535"}, timeout=(10, 15), stream=True) as answer:
            if answer.status_code >= 400:
                return False
            return bool(next(answer.iter_content(16 * 1024), b""))
    except (requests.RequestException, OSError):
        return False


def _adapter_by_host():
    import requests

    class ByHost(requests.adapters.HTTPAdapter):
        """The session's adapter: the hosts of ``proxied`` domains through their proxy, the others as they were (the
        session goes straight — ``direct``: Kodik and CVH time out through the owner's VPN, AniLiberty's parts do not
        come without it)."""

        def __init__(self):
            super().__init__()
            self.proxied: dict = {}              # a domain -> its proxies

        def send(self, request, **kwargs):
            host = (urlparse(request.url).hostname or "").lower()
            for domain, proxies in self.proxied.items():
                if host == domain or host.endswith("." + domain):
                    kwargs["proxies"] = proxies
                    break
            return super().send(request, **kwargs)
    return ByHost


def _domain(url: str) -> str:
    host = (urlparse(url).hostname or "").lower()
    return ".".join(host.split(".")[-2:]) if host.count(".") >= 1 else host


def stream_way(session, part: str, what: str, say=None) -> str:
    """The way to a stream's parts, once a session for its site: straight when its first part sends bytes straight;
    else, when the system has a proxy (a VPN), the parts of its domain through it — and only they ("system").
    "direct" otherwise (the download says what happens)."""
    import requests
    if getattr(session, "lb_route", "") == "regional-direct":
        return "direct"
    if getattr(session, "lb_route", "") == "system":
        return "system"                          # the whole session goes through the proxy already
    domain = _domain(part)
    ways = getattr(session, "lb_ways", None)
    if ways is None:
        ways = session.lb_ways = {}
    if domain in ways:
        return ways[domain]
    ways[domain] = "direct"
    if _gives_bytes(session, part):
        return "direct"
    try:
        proxies = requests.utils.get_environ_proxies(part)
    except (OSError, ValueError):
        proxies = {}
    if not proxies:
        return "direct"
    adapter = session.adapters.get("https://")
    if not hasattr(adapter, "proxied"):
        adapter = _adapter_by_host()()
        session.mount("https://", adapter)
        session.mount("http://", adapter)
    adapter.proxied[domain] = proxies
    ways[domain] = "system"
    _LOG.info("%s: its parts (%s) do not come straight — through the system's proxy", what, domain)
    if say is not None:
        say(f"{what} напрямую не отдаёт видео — его части идут через прокси системы (VPN), остальное — напрямую")
    return "system"


class SoundPlan:
    """``Found.resolve``'s plan of a voice-over's sound alone (``core/cvh_sound``): ``fetch`` downloads it — when CVH
    does not give it so (another kind of file, its hosts refuse), the whole 480p file is downloaded instead."""

    def __init__(self, sound_url: str, keys_url: str, folder: Path, player: str = "cvh", frame: str = ""):
        self.sound_url, self.keys_url, self.folder = sound_url, keys_url, folder
        self.player, self.frame = player, frame

    def fetch(self, session, remote, target: Path, *, say, stop, label: str, referer: str = "") -> str:
        from core import cvh_sound, video_download
        import requests

        def new_session():
            if getattr(session, "lb_route", "") == "regional-direct":
                from core.video_embed_http import direct_public_session
                return direct_public_session(session, origin=self.frame or self.sound_url)
            from core.booru_route import install
            fresh = requests.Session()
            install(fresh, getattr(getattr(session, 'session', session), 'lb_personal_route', None))
            fresh.headers.update({"User-Agent": session.headers.get("User-Agent", "Mozilla/5.0")})
            fresh.trust_env = bool(getattr(session, "trust_env", False))     # the way the session goes (``direct``)
            return fresh

        def meter(done, total, speed):
            video_download._set_meter(name=remote.name, done=done, total=total, speed=int(speed))
        try:
            return cvh_sound.download(new_session, self.sound_url, self.keys_url, target, folder=self.folder,
                                      say=say, stop=stop, label=label, meter=meter)
        except cvh_sound.SoundError as exc:
            if stop():
                return "stopped"
            say(f"{label}: звук отдельно не взять ({exc}) — качаю файл целиком")
            _LOG.info("%s: the sound alone not had: %s", remote.name, exc)
        for leftover in (target.with_name(target.name + ".part"), target.with_name(target.name + cvh_sound.NOTE)):
            leftover.unlink(missing_ok=True)
        remote.name = remote.name.rsplit(".", 1)[0] + EXT_OF["cvh"]
        remote.url, remote.quality = self.sound_url, "480p"
        video_mirror_parts.prepare(video_download.target_of(self.folder, remote), self.player, self.frame, self.sound_url, "")
        return video_download.download_file(session, remote, self.folder, referer or SITE + "/", say=say, stop=stop)


def _plain(address: str) -> str:
    """A stream's address without its query (AniLiberty's ``?countryIso=…`` changes, the stream does not)."""
    parts = urlparse(address)
    return f"{parts.netloc}{parts.path}"


def _begun(target: Path) -> str:
    """The player a begun ``.part`` of the episode is from: CVH's file is «.mp4» (its sound alone «.aac»); a stream
    («.ts») — Kodik's, or AniLiberty's when its resume note says so (one goes on with its own part; another's stream
    begins anew)."""
    part = target.with_name(target.name + ".part")
    player = video_mirror_parts.begun_player(target)
    if player:
        return player
    if not part.is_file():
        return ""
    if target.name.endswith((EXT_OF["cvh"], SOUND_EXT)):
        return "cvh"
    try:
        note = json.loads(part.with_name(part.name + ".hls").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return "kodik"
    return "aniliberty" if str((note or {}).get("playlist") or "").startswith("aniliberty/") else "kodik"


class Resolver:
    """``Found.resolve``: the episode's video asked of its players right before it is downloaded."""

    origin = SITE + "/"
    SLACK = 1.5                              # seconds two releases' lengths may differ by and be the same cut

    def __init__(self, entries: dict, folder: Path, files: list | None = None):
        self._local_picture_rates = {}    # per roles() call, once per episode across candidate releases
        self.entries = entries
        self.folder = folder
        self.files = list(files or [])
        self.playlists: dict = {}            # CVH: the title's playlist, asked once for all its episodes
        self.heights: dict = {}              # CVH, a voice-over's group: {its label: the real height} (2K and 4K
                                             # come under each other's names)
        self._measured_heights: dict = {}   # group -> {variant label: height read from its file header}
        self.survey: dict | None = None      # a voice-over's group: {"seconds", "clean"} — :meth:`look_over`
        self.reference: float | None = None  # the length of the original's cut of the episode looked at
        self.pictures: dict = {}             # an episode (its file's stem): the voice-over it takes its picture from
        self.releases: dict = {}             # AniLiberty: a release's address -> the release (asked once a search)
        self.used: dict = {}                 # id(remote) -> the player its file comes from
        self._attempts: dict = {}            # id(remote) -> tried player keys and their errors, for this transfer
        self._routes: dict = {}              # id(remote) -> optional direct connection for its current player
        self.donors: list = []               # (v5.44.150) files a download takes for their picture alone: releases
                                             # whose voice-over was not asked for (:meth:`roles`)

    @staticmethod
    def _subs(remote) -> bool:
        return str(remote.group or "").lower().startswith("субтитры")

    def real(self, group: str, links: list, session=None) -> list:
        """CVH's qualities of a voice-over named by their real heights (the best first): the ones above 1080p are
        read from the files' first bytes once for its group — CVH gives 2K as «2160p» and 4K as «1440p»."""
        from core.video_hls import height_of
        known = self.heights.setdefault(group, {})
        for label, url in links:
            if height_of(label) <= 1080:
                known.setdefault(label, height_of(label))
            elif label not in known and session is not None:
                head = cvh_header(session, url)
                known[label] = head[2] if head and head[2] else height_of(label)
                if head and head[2]:
                    self._measured_heights.setdefault(group, {})[label] = head[2]
        named = [(f"{known.get(label) or height_of(label)}p", url) for label, url in links]
        named.sort(key=lambda q: height_of(q[0]), reverse=True)
        return named

    def look_over(self, session, say=None, stop=None) -> dict:
        """Which voice-overs give the original's picture: each one's episode that most of them have — its length and
        its real sizes, read from the first bytes of its CVH files.  The length most of them share (a subtitles'
        release — the original with words on it — decides between equal ones) is the original's cut; a voice-over
        whose episode is longer or shorter than it is re-cut by its studio (its intro, its plates, its cuts) — it
        gives its sound only.  Once for the title.  (v5.44.150) A release in CVH without that episode (and the only
        one in CVH) — its real sizes all the same, by its own first episode: the page names each release's real
        quality (:meth:`release_facts`), and CVH's «до 1080p» was the player's best, not the release's."""
        from collections import Counter
        if self.survey is not None:
            return self.survey
        direct(session)
        say = say or (lambda _text: None)
        self.survey = {}
        cvh = [r for r in self.files if "cvh" in ((self.entries.get(id(r)) or {}).get("links") or {})]
        if len({r.group for r in cvh}) >= 2:
            stems = Counter(r.name.rsplit(".", 1)[0] for r in cvh)
            anchor = max(stems, key=lambda s: (stems[s], -len(s), s))
            group_of = {r.group: r for r in cvh if r.name.rsplit(".", 1)[0] == anchor}
            say(f"Сравниваю длительность и проверяю разрешение озвучек по "
                f"«{anchor}» ({len(group_of)} {_plural(len(group_of), ('релиз', 'релиза', 'релизов'))} в CVH)…")
            for group, remote in group_of.items():
                if stop is not None and stop():
                    break
                try:
                    links = cvh_links(session, self.entries[id(remote)]["links"]["cvh"], self.playlists)
                except DubError as exc:
                    _LOG.info("look over %s: %s", group, exc)
                    continue
                self.real(group, links, session)                      # its real sizes (above 1080p — read)
                head = cvh_header(session, links[-1][1])             # its length: every quality of it has the same
                if head is not None:
                    if head[2]:
                        label = links[-1][0]
                        self._measured_heights.setdefault(group, {})[label] = head[2]
                    self.survey[group] = {"seconds": head[0], "subs": self._subs(remote)}
        for remote in sorted(cvh, key=lambda r: r.name):              # the rest: their real sizes alone
            if remote.group in self.heights or (stop is not None and stop()):
                continue
            try:
                self.real(remote.group, cvh_links(session, self.entries[id(remote)]["links"]["cvh"], self.playlists),
                          session)
            except DubError as exc:
                _LOG.info("look over %s: %s", remote.group, exc)
                self.heights.setdefault(remote.group, {})
        lengths = {g: v["seconds"] for g, v in self.survey.items()}
        best = None
        for group, seconds in lengths.items():
            near = sorted(s for s in lengths.values() if abs(s - seconds) <= self.SLACK)
            key = (len(near), any(self.survey[g]["subs"] for g, s in lengths.items() if abs(s - seconds) <= self.SLACK))
            if best is None or key > best[0]:
                best = (key, near[len(near) // 2])
        if best is not None and (best[0][0] >= 2 or best[0][1]):
            self.reference = best[1]
        for group, item in self.survey.items():
            item["clean"] = None if self.reference is None else abs(item["seconds"] - self.reference) <= self.SLACK
        if self.reference is not None:
            clock = video_download._clock
            clean = [g for g, v in self.survey.items() if v["clean"] and not v["subs"]]
            recut = [f"{g} ({clock(v['seconds'])})" for g, v in self.survey.items() if not v["clean"] and not v["subs"]]
            say(f"По длительности похожи на оригинал ({clock(self.reference)}): " + (", ".join(clean) or "ни у одной озвучки")
                + (f". Длительность отличается — у них берётся только звук: {', '.join(recut)}" if recut else ""))
        return self.survey

    def measure(self, session) -> dict:
        """What an episode of the title weighs, for the page's estimate before «Скачать»: one episode of the voice-over
        in CVH with the most episodes — its length and each quality's size by the real height ({"seconds", "sizes":
        {height: bytes}}), read from the files' first bytes (``Content-Range``).  {} when it does not tell.  Once."""
        import requests
        from core.video_hls import height_of
        if getattr(self, "measured", None) is not None:
            return self.measured
        self.measured = {}
        direct(session)
        cvh = [r for r in self.files if "cvh" in ((self.entries.get(id(r)) or {}).get("links") or {})
               and not self._subs(r)]
        if not cvh:
            self.measured = self._measure_streams(session)
            return self.measured
        groups = {}
        for remote in cvh:
            groups.setdefault(remote.group, []).append(remote)
        # (v5.44.150) of the release whose picture is the best known (the original's cut, the largest: what an
        # episode's picture is taken from) — it was the one with the most episodes: its 720p said nothing of the
        # weight of another's 1080p
        def worth(group: str) -> tuple:
            item = (self.survey or {}).get(group)
            cut = item.get("clean") if item else None
            clean = 1 if cut is None else 2 if cut else 0
            return (clean, max((self.heights.get(group) or {}).values(), default=0), len(groups[group]))
        remote = sorted(groups[max(groups, key=worth)], key=lambda r: r.name)[0]
        try:
            links = cvh_links(session, self.entries[id(remote)]["links"]["cvh"], self.playlists)
        except DubError as exc:
            _LOG.info("measure: %s", exc)
            return self.measured
        sizes, seconds = {}, 0.0
        for label, url in links:
            try:
                with session.get(url, headers={"Range": f"bytes=0-{HEAD_BYTES - 1}"}, timeout=TIMEOUT,
                                 stream=True) as answer:
                    total = re.search(r"/(\d+)\s*$", str(answer.headers.get("Content-Range") or ""))
                    data = bytearray()
                    for chunk in answer.iter_content(16 * 1024):
                        data += chunk
                        if len(data) >= HEAD_BYTES:
                            break
            except (requests.RequestException, OSError) as exc:
                _LOG.info("measure %s: %s", label, exc)
                continue
            head = mp4_header(bytes(data))
            height = head[2] if head and head[2] else height_of(label)
            seconds = seconds or (head[0] if head else 0.0)
            if total:
                sizes[height] = int(total.group(1))
        if sizes and seconds:
            self.measured = {"seconds": round(seconds, 1), "sizes": {str(h): b for h, b in sorted(sizes.items())}}
        return self.measured

    def aniliberty_links(self, address: str, session=None) -> list[tuple[str, str]]:
        """[(«1080p», its stream)…] of an AniLiberty episode, the best first — its release asked once for the search
        (``address``: the release page with the episode's id after «#»)."""
        page, _sep, key = str(address or "").partition("#")
        parts = urlparse(page)
        site = f"{parts.scheme}://{parts.netloc}"
        alias = video_sources.release_alias(page, site)
        if not alias:
            raise DubError("AniLiberty: в адресе нет релиза")
        releases = {} if getattr(session, "lb_route", "") == "regional-direct" else self.releases
        if page not in releases:
            try:
                releases[page] = video_sources.AniLiberty(site, session=session).release(alias)
            except video_sources.SourceError as exc:
                raise DubError(f"AniLiberty: {exc}") from exc
        release = releases[page]
        if not isinstance(release, dict):
            raise DubError("AniLiberty: релиза больше нет")
        if release.get("is_blocked_by_copyrights") or release.get("is_blocked_by_geo"):
            try:
                video_sources._check_release(release)
            except video_sources.SourceError as exc:
                raise DubError(str(exc)) from exc
        key = unquote_plus(key)
        episodes = [e for e in release.get("episodes") or [] if isinstance(e, dict)]
        episode = next((e for e in episodes if str(e.get("id") or "") == key), None)
        if episode is None and key.startswith("n"):
            episode = next((e for e in episodes if number_of(e.get("ordinal")) == number_of(key[1:])), None)
        if episode is None:
            raise DubError("AniLiberty: этой серии в релизе больше нет")
        links = [(f"{q}p", video_sources._absolute(episode.get(f"hls_{q}"), site)) for q in video_sources.QUALITIES]
        links = [(label, url) for label, url in links if url]
        if not links:
            raise DubError("AniLiberty не даёт видео этой серии")
        return links

    def _measure_streams(self, session) -> dict:
        """:meth:`measure` of a title with no CVH: an AniLiberty episode — each quality's bytes a second from three
        of its parts (their sizes by ``HEAD``) × its length."""
        import requests
        from core import video_hls
        libria = [r for r in self.files if "aniliberty" in ((self.entries.get(id(r)) or {}).get("links") or {})]
        if not libria:
            return {}
        remote = sorted(libria, key=lambda r: r.name)[0]
        try:
            links = self.aniliberty_links(self.entries[id(remote)]["links"]["aniliberty"])
        except DubError as exc:
            _LOG.info("measure: %s", exc)
            return {}
        try:
            _route(session, links[0][1], "AniLiberty")
        except DubError as exc:
            _LOG.info("measure: %s", exc)
            return {}
        sizes, seconds = {}, 0.0
        for label, url in links:
            try:
                plan = video_hls.plan_of(session, [(label, url)], url)
            except video_hls.StreamError as exc:
                _LOG.info("measure %s: %s", label, exc)
                continue
            parts = plan.media.segments
            if parts and not seconds:            # the parts' way (the owner's: through the VPN) — before their sizes
                stream_way(session, parts[0].url, "AniLiberty")      # (straight, 40 s a part to time out: the page
            seconds = seconds or plan.media.duration                 # waited 87 s for its estimate — 02.11.2026)
            picked = [parts[len(parts) * k // 4] for k in (1, 2, 3)] if len(parts) >= 4 else list(parts)
            weight = took = 0.0
            for part in picked:
                try:
                    answer = session.head(part.url, timeout=(5, 10), allow_redirects=True)
                    length = int(answer.headers.get("Content-Length") or 0)
                except (requests.RequestException, OSError, ValueError) as exc:
                    _LOG.info("measure %s: %s", label, exc)
                    continue
                if length > 0 and part.duration > 0:
                    weight, took = weight + length, took + part.duration
            if weight and took and plan.media.duration:
                sizes[video_hls.height_of(label)] = int(weight / took * plan.media.duration)
        if sizes and seconds:
            return {"seconds": round(seconds, 1), "sizes": {str(h): b for h, b in sorted(sizes.items())}}
        return {}

    def release_facts(self) -> dict:
        """(v5.44.150) What is known of each release's picture, for the page (after :meth:`look_over`): {its
        sub-folder: {"height": its real best (CVH's real sizes; a player not looked at — the player's best),
        "known": the height was read from its files, "clean": True — the original's cut, False — re-cut by its
        studio, None — not known, "seconds": the length of its episode looked at}}.  Subtitles' releases too."""
        out = {}
        for remote in self.files:
            entry = self.entries.get(id(remote))
            if entry is None or remote.group in out:
                continue
            item = (self.survey or {}).get(remote.group)
            real = self.heights.get(remote.group) or {}
            measured = self._measured_heights.get(remote.group, {})
            heights = [(player_height(p), False) for p in entry["links"] if p != "cvh" or not real]
            heights.extend((measured.get(label, height), label in measured) for label, height in real.items())
            height, known = max(heights, default=(0, False))
            out[remote.group] = {"height": height, "known": known,
                                 "clean": item.get("clean") if item else None,
                                 "seconds": round(float(item["seconds"]), 1) if item else 0.0}
        return out

    def picture_for(self, groups: list, quality: str = "") -> dict:
        """(v5.44.150) Which release gives the picture when these voice-overs (their sub-folders) go into one file,
        within «Качество» — as :meth:`roles` decides it for an episode all of them have: {"group", "title",
        "height", "clean" (True / False / None), "lent" — a release not among them (its picture alone is
        downloaded)}; {} — none of them is a voice-over of the title."""
        from core.video_merge import title_of
        cap = cap_of(quality)
        first: dict = {}
        for remote in self.files:
            entry = self.entries.get(id(remote))
            if entry is not None and not self._subs(remote):
                first.setdefault(remote.group, (remote, entry))
        asked = [first[g] for g in dict.fromkeys(groups) if g in first]
        if not asked:
            return {}
        top = max(asked, key=lambda item: self._rank(item[0], item[1], cap))
        lender = self._lender([item for g, item in first.items() if g not in set(groups)], top, cap)
        pick = lender or top
        rank = self._rank(pick[0], pick[1], cap)
        measured = self._height_read(pick[0].group, rank[1])
        return {"group": pick[0].group, "title": title_of(pick[0].group), "height": measured or rank[1],
                "height_known": bool(measured),
                "clean": {2: True, 0: False}.get(rank[0]), "lent": lender is not None}

    def _height_read(self, group: str, height: int) -> int:
        advertised = self.heights.get(group, {})
        measured = self._measured_heights.get(group, {})
        return max((size for label, size in measured.items() if advertised.get(label) == height), default=0)

    def lower_in_folder(self, height: int) -> dict:
        """(v5.44.150) The episodes of the folder whose picture is lower than ``height``: {"episodes": how many,
        "height": the largest picture among them} — the ones put together («Серия NN.mkv») and the ones whose
        voice-overs wait in their sub-folders (their largest file with a picture).  A file's size is read once
        while the file is the same (the page asks at every tick: a season is 170 files)."""
        from core import video_merge
        if not height or not self.folder.is_dir() or not video_merge.available():
            return {"episodes": 0, "height": 0}
        kept = self.__dict__.setdefault("_file_heights", {})

        def height_of_file(path: Path) -> int:
            try:
                stat = path.stat()
            except OSError:
                return 0
            key = (stat.st_size, stat.st_mtime_ns)
            if kept.get(str(path), (None, 0))[0] != key:
                kept[str(path)] = (key, video_merge._height(path))
            return kept[str(path)][1]

        together: dict = {}                      # an episode put together: its file
        waiting: dict = {}                       # one that is not yet: its voice-overs' files with a picture
        try:
            for path in self.folder.iterdir():
                if path.is_file() and path.suffix.lower() == ".mkv":
                    together[path.stem] = [path]
            for sub in self.folder.iterdir():
                if not sub.is_dir() or sub.name.startswith(".") or sub.name.lower().startswith("субтитры"):
                    continue
                for path in sub.iterdir():
                    if path.suffix.lower() in video_merge.SOURCE_VIDEO_EXTS and path.stem not in together:
                        waiting.setdefault(path.stem, []).append(path)
        except OSError as exc:
            _LOG.info("the folder's pictures not looked at: %s", exc)
            return {"episodes": 0, "height": 0}
        lower = []
        for files in (*together.values(), *waiting.values()):
            best = max((height_of_file(path) for path in files), default=0)
            if 0 < best < height:
                lower.append(best)
        return {"episodes": len(lower), "height": max(lower, default=0)}

    def _rank(self, remote, entry, cap: int) -> tuple:
        """How good a voice-over's picture is for an episode: the original's cut (2), not known (1), re-cut (0); its
        real height within ``cap``; its length nearest the original's; its best player by ``ORDER`` (CVH — a whole
        file, then AniLiberty, then Kodik)."""
        item = (self.survey or {}).get(remote.group)
        cut = item.get("clean") if item else None
        clean = 1 if cut is None else 2 if cut else 0
        heights = []
        for player in entry["links"]:
            if player == "cvh" and self.heights.get(remote.group):
                heights += list(self.heights[remote.group].values())
            else:
                heights.append(player_height(player))
        fit = [h for h in heights if not cap or h <= cap] or [min(heights)]
        near = -abs(item["seconds"] - self.reference) if item and self.reference is not None else 0.0
        return (clean, max(fit), near, -min(_priority(p) for p in entry["links"]))

    def roles(self, remotes: list, quality: str = "", *, session=None, say=None, stop=None,
              repicture=None) -> dict:
        """When the voice-overs of each episode go into one file (``download(merge=True)``): {id(remote): role} —
        "picture" for the one the episode's picture is taken from (the original's cut in the best quality —
        :meth:`look_over`), "sound" for the others (their sound only).  An episode whose file has a picture as good
        already (as large, the original's length) — all "sound".  Subtitles' releases (they stay files of their own)
        — not here.  The episodes are remembered for :meth:`instead`, the pictures in :attr:`pictures` (``Merger``).

        (v5.44.150; the owner: «удалило весь видеоряд а оставило jam где всего 720p», «Чистая картинка в 1080p у
        тайтла есть — у Crunchyroll. добавляй тогда») The picture is the title's best, not the best of what was
        ticked: a release of the title that was not asked for lends it when its cut is the original's and it is
        better than every one asked for (:meth:`_lender`).  Its file of the episode joins the download
        (:attr:`donors`, role "picture") for the picture alone — noted in ``.lb/picture.json``
        (``video_merge.put_picture``), so its sound is not put into the episode's file.  ``repicture`` — the
        episodes of the folder (their stems) whose picture may be taken anew this way though nothing of them is
        downloaded."""
        from core import video_merge
        cap = cap_of(quality)
        if session is not None:
            self.look_over(session, say, stop)
        out, episodes, others = {}, {}, {}
        asked = {id(remote) for remote in remotes}
        noted = video_merge.read_pictures(self.folder)
        refused = {stem: item["group"] for stem, item in noted.items() if item["state"] == "refused"}
        wanted = {stem: item["group"] for stem, item in noted.items() if item["state"] == "wanted"}   # begun before
        for remote in remotes:
            entry = self.entries.get(id(remote))
            if entry is not None and not self._subs(remote):
                episodes.setdefault(remote.name.rsplit(".", 1)[0], []).append((remote, entry))
        # the title's other releases of an episode — what may lend its picture; not one whose file of the episode
        # lies in the folder already (downloaded before as a voice-over of its own: it goes into the episode's file
        # with its sound, as ever)
        there: dict = {}
        for remote in self.files:
            entry = self.entries.get(id(remote))
            if entry is None or id(remote) in asked or self._subs(remote):
                continue
            place = self.folder / remote.group if remote.group else self.folder
            if place not in there:
                try:
                    there[place] = {p.name.rsplit(".", 1)[0] for p in place.iterdir()
                                    if p.suffix.lower() in video_merge.SOURCE_EXTS} if place.is_dir() else set()
                except OSError:
                    there[place] = set()
            stem = remote.name.rsplit(".", 1)[0]
            if stem not in there[place] or remote.group == wanted.get(stem):
                others.setdefault(stem, []).append((remote, entry))
        self._local_picture_rates.clear()
        self._episodes, self._cap = episodes, cap
        self.pictures.clear()
        self.donors = []
        merger = video_merge.Merger(self.files, self.folder)
        for stem in [*episodes, *(s for s in sorted(repicture or ()) if s not in episodes and s in others)]:
            if stop is not None and stop():
                break
            items = sorted(episodes.get(stem, []), key=lambda item: self._rank(item[0], item[1], cap), reverse=True)
            top = items[0] if items else None
            lender = self._lender([o for o in others.get(stem, []) if o[0].group != refused.get(stem)], top, cap)
            if lender is not None and not self._better(stem, lender, cap, session):
                lender = None
            pick = lender or next((item for item in items if self._better(stem, item, cap, session)), None)
            if pick is None:
                for remote, _entry in items:
                    out[id(remote)] = "sound"
                continue
            self.pictures[stem] = pick[0]
            for remote, _entry in items:
                out[id(remote)] = "picture" if remote is pick[0] else "sound"
            if lender is not None:
                out[id(lender[0])] = "picture"
                self.donors.append(lender[0])
                if not merger.had(lender[0]):        # its voice-over is not in the episode's file: the picture alone
                    video_merge.put_picture(self.folder, stem, lender[0].group, "wanted")
        return out

    def _lender(self, others: list, top, cap: int):
        """The release not asked for that lends an episode its picture — (remote, entry), None when none is worth
        it: only one whose cut is known to be the original's (:meth:`look_over`: its length is the length most of
        the releases share), and only when it is better than the best one asked for (``top``): of the original's cut
        where that one is re-cut or not known, or larger within «Качество»."""
        clean = [item for item in others if self._rank(item[0], item[1], cap)[0] == 2]
        if not clean:
            return None
        best = max(clean, key=lambda item: self._rank(item[0], item[1], cap))
        if top is not None and self._rank(best[0], best[1], cap)[:2] <= self._rank(top[0], top[1], cap)[:2]:
            return None
        return best

    def lent_words(self) -> list:
        """What the journal says of the pictures lent in this download: a line a release."""
        from core.video_merge import title_of
        groups: dict = {}
        for remote in self.donors:
            groups.setdefault(remote.group, []).append(remote)
        out = []
        for group, remotes in groups.items():
            count = len(remotes)
            remote = remotes[0]
            height = self._height_read(group, self._rank(remote, self.entries[id(remote)], self._cap)[1])
            size = f"{height}p, " if height else ""
            out.append(f"Картинка {count} {_plural(count, ('серии', 'серий', 'серий'))} — от «{title_of(group)}»"
                       + f" ({size}по длительности похожа на оригинал)"
                       + ": её озвучку вы не отмечали — скачается ради картинки, её звук в файл серии не пойдёт")
        return out

    def _better(self, stem: str, top, cap: int, session) -> bool:
        """``top`` would give the episode a better picture than the one its MKV (or a voice-over's file there) has:
        larger, or of the original's cut where the one there is re-cut (its length is not the original's — the first
        bytes of ``top``'s CVH file tell this episode's)."""
        from core.video_merge import picture_info
        have = picture_info(self.folder, stem)
        if have is None:
            return True
        rank = self._rank(top[0], top[1], cap)
        sampled = self._height_read(top[0].group, rank[1])
        if rank[0] == 0 or max(rank[1], sampled) < have[0]:
            return False
        players = top[1]["links"]
        if session is None or "cvh" not in players:
            return have[0] < rank[1]
        try:
            links = cvh_links(session, players["cvh"], self.playlists)
        except DubError:
            return have[0] < rank[1]
        variants = within(self.real(top[0].group, links, session), cap)
        head = cvh_header(session, variants[0][1]) if variants else None
        if head is None or not head[2]:
            return have[0] < rank[1]
        if head[2] > have[0]:
            return True
        other_height = max((player_height(player) for player in players if player != "cvh"), default=0)
        if min(other_height, cap or other_height) > have[0]:
            return True
        if head[2] != have[0]:
            return False
        if abs(head[0] - have[1]) > self.SLACK:
            return rank[0] == 2
        if len(head) > 4 and head[4]:
            from core.video_merge import _picture_quality
            if stem not in self._local_picture_rates:
                self._local_picture_rates[stem] = _picture_quality(self.folder / f"{stem}.mkv", legacy=True)
            local = self._local_picture_rates[stem]
            return (not local.subtitles and head[1] == local.width and head[3] == local.codec and
                    local.bitrate > 0 and head[4] >= 1.35 * local.bitrate)
        return False

    def _best(self, entry) -> int:
        cap = getattr(self, "_cap", 0)
        return max(min(player_height(p), cap) if cap else player_height(p) for p in entry["links"])

    def instead(self, remote, roles: dict):
        """The episode's picture did not come (``remote`` failed or is empty on the site): the next best voice-over
        of the episode not downloaded yet gives it instead — its role "picture" now (``roles`` changed); None when
        there is none."""
        stem = remote.name.rsplit(".", 1)[0]
        left = [(r, e) for r, e in getattr(self, "_episodes", {}).get(stem, [])
                if r is not remote and roles.get(id(r)) == "sound" and not video_download.target_of(self.folder, r).is_file()]
        if not left:
            return None
        cap = getattr(self, "_cap", 0)
        chosen = max(left, key=lambda item: self._rank(item[0], item[1], cap))[0]
        roles[id(chosen)] = "picture"
        self.pictures[stem] = chosen
        return chosen

    def __call__(self, remote, *, session, quality: str = "", say=None, stop=None, role: str = ""):
        """Sets the episode's address, kind, qualities and file name; the HLS plan for a stream (None for a file).
        ``role`` "sound" — wanted for its sound only: the lowest picture that keeps the whole sound (``SOUND_CAP``).
        :class:`DubError` when no player gives it."""
        from core.video_embeds import RegionAttempt
        previous = self._routes.pop(id(remote), None)
        if previous is not None:
            previous.close()
        self._routes[id(remote)] = RegionAttempt()
        self._attempts[id(remote)] = {}
        return self._resolve(remote, session=session, quality=quality, say=say, stop=stop, role=role)

    def next_source(self, remote, reason, *, session, quality="", say=None, stop=None, role=""):
        """Continue this track's attempt when its resolved media, rather than its iframe, failed."""
        attempts = self._attempts.get(id(remote))
        used = self.used.get(id(remote))
        if not attempts or used not in attempts:
            return False, None
        detail = video_download.failure_text(reason) or "видеофайл не получен"
        name = player_name(used)
        from core.video_embeds import RegionAttempt
        route = self._routes[id(remote)]
        refusal = getattr(remote, "failure_region", None)
        if route.retry(refusal, session, self.entries[id(remote)]["links"][used], say, stop):
            plan = self._resolve(remote, session=session, quality=quality, say=say, stop=stop, role=role, repeat=used)
            return True, plan
        detail = route.detail(detail, refusal)
        route.close()
        self._routes[id(remote)] = RegionAttempt()
        attempts[used] = detail if detail.startswith(name) else f"{name}: {detail}"
        if all(p in attempts for p in self.entries[id(remote)]["links"]):
            remote.failure_reason = "; ".join(filter(None, attempts.values()))
            return False, None
        plan = self._resolve(remote, session=session, quality=quality, say=say, stop=stop, role=role)
        return True, plan

    def _resolve(self, remote, *, session, quality, say, stop, role, repeat=None):
        from core import video_hls
        from core.video_embeds import RegionAttempt, region_of
        entry = self.entries.get(id(remote))
        if entry is None:                   # not a voice-over's episode (another source's file)
            return None
        direct(session)                     # the players and their files: straight (``direct``)
        say = say or (lambda _text: None)

        def way_said():                     # once: straight did not get through, the system's proxy is taken
            if getattr(session, "lb_route", "") == "system" and not getattr(session, "lb_said", False):
                session.lb_said = True
                say("Напрямую плееры не ответили — дальше через прокси системы (VPN)")
        target = video_download.target_of(self.folder, remote)
        begun = _begun(target)
        sound = role == "sound"
        attempts = self._attempts[id(remote)]
        players = order(list(entry["links"]), cap_of(quality), begun, sound=sound)
        if repeat is not None:
            players = [repeat] + [player for player in players if player != repeat]
        for player in players:
            if stop is not None and stop():
                raise DubError("остановлено")
            if player in attempts and player != repeat:
                continue
            iframe = entry["links"][player]
            name = player_name(player)
            if attempts:
                say(f"{remote.group} / {remote.title}: пробую плеер {name}")
            attempts[player] = ""
            route = self._routes[id(remote)]

            def resolve(client):
                return self._resolve_player(remote, client, player, iframe, quality, sound, say, stop)
            try:
                plan = route.run(resolve, session, iframe, say, stop)
                if route.direct is None:
                    way_said()
                return plan
            except (DubError, video_hls.StreamError) as exc:
                said = route.detail(video_download.failure_text(exc), region_of(exc))
                attempts[player] = said if said.startswith(name) else f"{name}: {said}"
                say(f"{remote.group} / {remote.title}: {attempts[player]}")
            except (ValueError, TypeError, KeyError, AttributeError, IndexError) as exc:   # an answer of a shape
                attempts[player] = f"{name}: непонятный ответ плеера — возможно, он изменился"
                _LOG.warning("%s / %s: %s answered oddly: %s", remote.group, remote.title, name, video_download.failure_text(exc))
            except OSError as exc:                   # the note beside the part: the disk
                raise DubError(f"не записывается в папку — {exc}") from exc
            route.close()
            self._routes[id(remote)] = RegionAttempt()
        way_said()
        raise DubError("; ".join(filter(None, attempts.values())) or "нет доступных источников")

    def _resolve_player(self, remote, session, player, iframe, quality, sound, say, stop):
        from core import video_hls
        name = player_name(player)
        base = player.partition("#")[0]
        cap = cap_of(quality)
        if sound and base in SOUND_CAP:
            cap = min(SOUND_CAP[base], cap) if cap else SOUND_CAP[base]
        if base not in PLAYERS:
            plan = self._frame_source(remote, session, player, iframe, cap, stop)
            say(f"{remote.group} / {remote.title}: {name}" + (f", {remote.quality}" if remote.quality else ""))
            return plan
        if base == "aniliberty":
            links = within(self.aniliberty_links(iframe, session=session), cap)
            origin = "{0.scheme}://{0.netloc}/".format(urlparse(iframe))
            _route(session, links[0][1], "AniLiberty")
            plan = video_hls.plan_of(session, links, origin)
            if plan.blocked:
                raise DubError(plan.blocked)
            if plan.media.segments:
                stream_way(session, plan.media.segments[0].url, "AniLiberty", say)
            plan.media.resume_key = "aniliberty/" + _plain(plan.media.url)
            self._set(remote, player, links, page=origin, quality=plan.quality or links[0][0])
            remote.size = plan.size
            say(f"{remote.group} / {remote.title}: {name}, {remote.quality}" + (" (ради звука)" if sound else ""))
            return plan
        if base == "kodik":
            links = within(kodik_links(session, iframe), cap)
            plan = video_hls.plan_of(session, links, iframe)
            if plan.blocked:
                raise DubError(plan.blocked)
            plan.media.resume_key = kodik_key(plan.media.url)
            self._set(remote, player, links, page=iframe, quality=plan.quality or links[0][0])
            remote.size = plan.size
            say(f"{remote.group} / {remote.title}: {name}, {remote.quality}" + (" (ради звука)" if sound else ""))
            return plan
        playlists = {} if getattr(session, "lb_route", "") == "regional-direct" else self.playlists
        every, manifest = _cvh_media(session, iframe, playlists)
        if not every:
            from core import video_dash
            page = SITE + "/"
            plan = video_dash.plan(session, manifest, page, quality=str(cap) if cap else "", stop=stop)
            if plan.blocked:
                raise DubError(plan.blocked)
            # A merge aligns this dub using its own picture, even when the chosen role is sound.
            if plan.track_kind != "video":
                raise DubError("CVH: в потоке DASH этой серии нет видеодорожки")
            remote.name = remote.name.rsplit(".", 1)[0] + plan.ext
            remote.url, remote.page, remote.stream = manifest, page, "dash"
            remote.quality, remote.size, remote.length = plan.quality, plan.size, plan.media.duration
            remote.alts, remote.blocked = [], ""
            self.used[id(remote)] = player
            say(f"{remote.group} / {remote.title}: {name}, DASH" + (f", {plan.quality}" if plan.quality else ""))
            return plan
        if sound and self.sound_alone:          # its sound alone (no picture): ``core/cvh_sound``
            plan = self._sound_plan(remote, every, cap_of(quality), player=player, frame=iframe)
            if plan is not None:
                self.used[id(remote)] = player
                say(f"{remote.group} / {remote.title}: {name}, только звук (ради звука)")
                return plan
        links = self.real(remote.group, every,
                          session if not sound and (not cap or cap > 1080) else None)
        links = self._cvh_begun(remote, links, say) or within(links, cap)
        self._set(remote, player, links, page=SITE + "/", quality=links[0][0])
        note = self._note(remote)
        note.parent.mkdir(parents=True, exist_ok=True)
        note.write_text(links[0][0], encoding="utf-8")
        say(f"{remote.group} / {remote.title}: {name}, {remote.quality}" + (" (ради звука)" if sound else ""))
        return None

    def _frame_source(self, remote, session, player, iframe, cap, stop):
        """Ask just this studio's frame for the selected episode. Keep its final page as the media referrer."""
        from core.video_stream_http import SafeSession
        if isinstance(session, SafeSession):
            return self._frame_media(remote, session, player, iframe, cap, stop)
        with SafeSession(session, SITE + "/") as guarded:
            return self._frame_media(remote, guarded, player, iframe, cap, stop)

    def prepare_transfer(self, remote, *, plan=None):
        used = self.used.get(id(remote))
        if not used:
            return
        base = used.partition("#")[0]
        links = self.entries[id(remote)]["links"]
        target = video_download.target_of(self.folder, remote)
        native = base in PLAYERS
        identity = "" if native else (getattr(getattr(plan, "media", None), "resume_key", "") or remote.url)
        video_mirror_parts.prepare(target, used, links[used], identity,
                                   remote.stream, allow_legacy=native and not any(p.startswith(base + "#") for p in links),
                                   keep_cvh_quality=base == "cvh")

    def media_session(self, remote, session):
        """The catalogue's foreign media never inherits the native player's site credentials."""
        route = self._routes.get(id(remote))
        if route and route.direct is not None:
            return route.direct
        used = self.used.get(id(remote))
        if not used or used.partition("#")[0] in PLAYERS:
            return session
        from core.video_embed_http import safe_public_session
        return safe_public_session(session, origin=SITE + "/")

    def _frame_media(self, remote, session, player, iframe, cap, stop):
        from core import video_embeds, video_hls
        try:
            source = video_embeds.find_source(session, iframe, SITE + "/", stop=stop)
        except video_embeds.EmbedError as exc:
            raise DubError(str(exc)) from exc
        stream = ""
        ext = Path(urlparse(source.url).path).suffix.lower()
        ext = ext if ext in video_download.VIDEO_FILES else ".mp4"
        plan = source.plan
        if source.file_ext:
            stream, ext = ("" if source.kind == "file" else source.kind), source.file_ext
        elif source.kind == "hls":
            stream = "hls"
            plan = plan or video_hls.plan(session, source.url, source.page, try_others=True, stop=stop)
            if cap and plan.variant and video_hls.height_of(plan.quality) > cap and plan.others:
                candidates = [v for v in plan.others if 0 < video_hls.height_of(v.quality) <= cap] or [plan.others[-1]]
                plan = video_hls.for_variant(session, candidates[0], source.page, others=candidates[1:],
                                             renditions=plan.renditions)
            ext = plan.ext
        elif source.kind == "dash":
            from core import video_dash
            plan = video_dash.plan(session, source.url, source.page, quality=str(cap) if cap else "", stop=stop)
            if not plan.blocked and plan.track_kind != "video":
                raise DubError("в потоке DASH этой серии нет видеодорожки")
            stream, ext = "dash", plan.ext
        elif source.kind != "file":
            raise DubError("плеер не предоставил поддерживаемый формат")
        if plan and getattr(plan, "blocked", ""):
            raise DubError(plan.blocked)
        remote.name = remote.name.rsplit(".", 1)[0] + ext
        remote.url, remote.page, remote.stream = source.url, source.page, stream
        remote.alts, remote.blocked = [], ""
        remote.quality = getattr(plan, "quality", "") or source.label
        remote.size = source.file_size or getattr(plan, "size", 0)
        remote.length = source.duration or remote.length
        self.used[id(remote)] = player
        return plan

    sound_alone = True                       # a voice-over wanted for its sound: CVH's sound alone (no picture)

    def _sound_plan(self, remote, links: list, cap: int = 0, *, player: str = "cvh", frame: str = ""):
        """The plan of a voice-over's sound alone from CVH: the sound of its 480p (128 kbit/s; lower ones are
        poorer) — of the best within «Качество» below 480p — and the key frames of its smallest quality for the
        fitting; None when CVH gives none."""
        from core.video_hls import height_of
        heights = sorted(((height_of(label), url) for label, url in links), key=lambda q: q[0])
        if not heights:
            return None
        within_cap = [q for q in heights if q[0] <= cap] if cap and cap < 480 else []
        sound = within_cap[-1][1] if within_cap else next((url for h, url in heights if h >= 480), heights[-1][1])
        keys = heights[0][1]
        stem = remote.name.rsplit(".", 1)[0]
        remote.name = stem + SOUND_EXT
        remote.url, remote.quality, remote.page, remote.alts = sound, "звук", SITE + "/", []
        remote.stream, remote.size, remote.blocked = "", 0, ""
        self.used[id(remote)] = "cvh"
        return SoundPlan(sound, keys, self.folder, player, frame)

    def _note(self, remote) -> Path:
        """Beside a CVH file's ``.part``: the quality it was begun in (another quality's bytes never go on it)."""
        place = self.folder / remote.group if remote.group else self.folder
        return place / (remote.name.rsplit(".", 1)[0] + ".mp4.part.cvh")

    def _cvh_begun(self, remote, links: list, say) -> list:
        """The qualities to go on a begun ``.part`` with: its own quality first — or [] (begun anew: the part of
        another quality or of an unknown one is removed)."""
        note = self._note(remote)
        part = note.with_name(note.name[:-len(".cvh")])
        if not part.is_file():
            return []
        try:
            began = note.read_text(encoding="utf-8").strip()
        except OSError:
            began = ""
        same = [q for q in links if q[0] == began]
        if same:                             # the lower ones stay in case the site gives it empty
            from core.video_hls import height_of
            return same + [q for q in links if height_of(q[0]) < height_of(began)]
        say(f"{remote.group} / {remote.title}: начатая часть была в другом качестве ({began or 'неизвестном'}) — "
            "качаю заново")
        part.unlink(missing_ok=True)
        note.unlink(missing_ok=True)
        return []

    def finished(self, remote, state: str) -> None:
        """After the episode (``video_download.download``): a whole file leaves nothing of its other player beside it
        (its begun part, notes); a CVH file stopped or cut off notes the quality its part is in now (the next quality
        is taken when the site gives one empty)."""
        route = self._routes.pop(id(remote), None)
        if route:
            route.close()
        self._attempts.pop(id(remote), None)
        if id(remote) not in self.entries:
            return
        if state in ("failed", "dead") and any(remote is donor for donor in self.donors):
            from core import video_merge         # (v5.44.150) the picture it was to lend did not come: not waited for
            stem = remote.name.rsplit(".", 1)[0]
            if (video_merge.read_pictures(self.folder).get(stem) or {}).get("group") == remote.group:
                video_merge.put_picture(self.folder, stem)
        if state == "done":                      # YummyAnime's times of the episode in the player it came from
            player = self.used.get(id(remote)) or ("kodik" if remote.stream == "hls" else "cvh")
            given = self.entries[id(remote)].get("skips", {}).get(player) or {}
            if given:
                from core import video_skips
                try:
                    video_skips.hint(self.folder, video_download.target_of(self.folder, remote), **given)
                except OSError as exc:
                    _LOG.info("skips of %s not kept: %s", remote.name, exc)
        if state not in ("done", "whole"):
            note = self._note(remote)
            if self.used.get(id(remote), "").partition("#")[0] == "cvh" and not remote.stream and remote.quality and note.is_file():
                try:
                    note.write_text(remote.quality, encoding="utf-8")
                except OSError as exc:
                    _LOG.info("%s not written: %s", note, exc)
            return
        target = video_download.target_of(self.folder, remote)
        from core.video_merge import SOURCE_EXTS
        video_mirror_parts.complete(target, SOURCE_EXTS, legacy_extensions=(".mp4", ".ts", SOUND_EXT))

    def _set(self, remote, player: str, links: list, *, page: str, quality: str) -> None:
        stem = remote.name.rsplit(".", 1)[0]
        base = player.partition("#")[0]
        remote.name = stem + EXT_OF[base]
        remote.url, remote.quality, remote.page = links[0][1], quality, page
        remote.alts = [list(q) for q in links[1:]]
        remote.stream = "hls" if base in ("kodik", "aniliberty") else ""
        remote.size, remote.blocked = 0, ""
        self.used[id(remote)] = player


# ── a page → what to download ───────────────────────────────────────────────────────
def find_address(address: str, root: Path, *, settings: dict, say, stop_check=None) -> video_download.Found | None:
    """The voice-overs of a YummyAnime title by the address of its page (the page is not read: the API gives the
    title and its description) — None when the address is not such a page or the voice-overs are switched off."""
    if not address or not enabled(settings) or not is_yummy(address) or not alias_of(address):
        return None
    api = Api(api_of(settings))
    say(f"Страница {NAME} — беру тайтл, описание и все озвучки из API сайта")
    try:
        anime = api.anime(alias_of(address))
        if anime is None:
            raise DubError(f"У {NAME} нет тайтла «{alias_of(address)}» — проверьте ссылку")
        return _found(api, anime, title_page(anime, address), root, say=say, stop=stop_check or (lambda: False),
                      settings=settings)
    except (ValueError, TypeError, KeyError, AttributeError, IndexError) as exc:     # an answer of a shape not known
        _LOG.warning("%s API answered oddly: %r", NAME, exc)
        raise DubError(f"{NAME} прислал непонятный ответ — возможно, его API изменился") from exc


def find(page, root: Path, *, settings: dict, say, stop_check=None) -> video_download.Found | None:
    """The voice-overs of the title of a YummyAnime page read or saved — None when it is not one (or they are
    switched off)."""
    if not enabled(settings) or not video_download.is_frame_site(page.url, page.html):
        return None
    alias = alias_in(page)
    if not alias:
        return None
    api = Api(api_of(settings))
    say(f"Своего видео на странице нет — беру озвучки тайтла из API {NAME}…")
    try:
        anime = api.anime(alias)
        if anime is None:
            raise DubError(f"У {NAME} нет тайтла «{alias}»")
        return _found(api, anime, page, root, say=say, stop=stop_check or (lambda: False), settings=settings)
    except (ValueError, TypeError, KeyError, AttributeError, IndexError) as exc:     # an answer of a shape not known
        _LOG.warning("%s API answered oddly: %r", NAME, exc)
        raise DubError(f"{NAME} прислал непонятный ответ — возможно, его API изменился") from exc


def cvh_lists(session, dubs: list, *, stop) -> dict:
    """CVH's own list of the title's episodes, asked once at the search — the list every episode's file is taken from
    later (``cvh_links``: kept, not asked again).  YummyAnime keeps CVH in its list for titles CVH has none of
    («Shangri-La Frontier»: CVH's list is empty for both seasons) — the page promised «до 1080p» and the download gave
    Kodik's 720p.  -> {CVH's title id: its items}; a title whose list was not read is not in it (nothing known)."""
    frames = {}
    for dub in dubs:
        for links in dub.episodes.values():
            if "cvh" in links:
                aid = (parse_qs(urlparse(absolute(links["cvh"])).query).get("anime_id") or [""])[0]
                if aid.isdigit():
                    frames.setdefault(aid, links["cvh"])
    lists = {}
    for aid, iframe in frames.items():
        if stop():
            break
        try:
            pub, aggr = _cvh_keys(session, iframe)
            data = _cvh_get(session, "/playlist", {"pub": pub, "aggr": aggr, "id": aid})
        except DubError as exc:
            _LOG.info("CVH's list of %s not read at the search: %s", aid, exc)
            continue
        items = data.get("items") if isinstance(data, dict) else None
        if isinstance(items, list):          # an answer of another shape tells nothing: its episodes stay as listed
            lists[aid] = [i for i in items if isinstance(i, dict)]
    return lists


def without_missing_cvh(dubs: list, lists: dict) -> tuple[list, int]:
    """The voice-overs with only the CVH episodes CVH's list has (``cvh_lists``); an episode left with no player and a
    voice-over left with no episode go.  -> (the voice-overs, how many CVH episodes CVH has not)."""
    gone = 0
    for dub in dubs:
        for number in list(dub.episodes):
            links = dub.episodes[number]
            frame = links.get("cvh")
            if not frame:
                continue
            query = parse_qs(urlparse(absolute(frame)).query)
            aid = (query.get("anime_id") or [""])[0]
            if aid not in lists:
                continue
            studio = (query.get("dubbing_code") or [""])[0].strip()
            episode = number_of((query.get("episode") or [""])[0])
            if any(number_of(i.get("episode")) == episode and str(i.get("voiceStudio") or "").strip() == studio
                   and i.get("vkId") for i in lists[aid]):
                continue
            del links["cvh"]
            gone += 1
            if not links:
                del dub.episodes[number]
                dub.skips.pop(number, None)
    kept = [d for d in dubs if d.episodes]
    return sorted(kept, key=lambda d: (-len(d.episodes), d.first)), gone


def _aniliberty_skips(episode: dict) -> dict:
    """AniLiberty's own times of an episode's opening and ending ({"opening": [start, stop] | None, …})."""
    out = {}
    for kind in ("opening", "ending"):
        part = episode.get(kind) if isinstance(episode.get(kind), dict) else {}
        start, stop = part.get("start"), part.get("stop")
        if isinstance(start, (int, float)) and isinstance(stop, (int, float)) and 0 <= start < stop:
            out[kind] = [float(start), float(stop)]
        else:
            out[kind] = None
    return out if any(out.values()) else {}


def with_aniliberty(dubs: list, rest: list, release: dict, site: str) -> tuple[list, list, int]:
    """AniLibria's voice-over with the episodes of its AniLiberty release as one more player ("aniliberty": the
    release page's address with the episode's id — its streams are asked right before the episode, as the others').
    No AniLibria in Kodik or CVH — the voice-over is made of AniLiberty alone (and is not «only in other players»
    any more).  -> (the voice-overs, the others, how many episodes AniLiberty gives)."""
    alias = str(release.get("alias") or release.get("id") or "")
    page = video_sources.release_url(release, site)
    dub = next((d for d in dubs if _anilibria(d.name)), None)
    given = 0
    for episode in release.get("episodes") or []:
        if not isinstance(episode, dict) or not any(episode.get(f"hls_{q}") for q in video_sources.QUALITIES):
            continue
        number = number_of(episode.get("ordinal"))
        if number is None or not alias:
            continue
        if dub is None:
            dub = Dub(name=ANILIBRIA, first=len(dubs))
            dubs.append(dub)
        key = str(episode.get("id") or "") or f"n{number:g}"
        dub.episodes.setdefault(number, {})["aniliberty"] = f"{page}#{quote(key, safe='-_.')}"
        skips = _aniliberty_skips(episode)
        if skips:
            dub.skips.setdefault(number, {})["aniliberty"] = skips
        given += 1
    rest = [r for r in rest if not (given and _anilibria(r["name"]))]
    return sorted(dubs, key=lambda d: (-len(d.episodes), d.first)), rest, given


def _players_words(kodik: int, cvh: int, aniliberty: int = 0, generic=()) -> str:
    parts = [part for n, part in ((kodik, "Kodik (до 720p)"), (cvh, "CVH (до 1080p, у части — 2K и 4K)"),
                                  (aniliberty, "AniLiberty (озвучка AniLibria до 1080p)")) if n]
    parts.extend(generic)
    return ("плеер " if len(parts) == 1 else "плееры ") + (
        ", ".join(parts[:-1]) + " и " + parts[-1] if len(parts) > 1 else "".join(parts))


def _found(api: Api, anime: dict, page, root: Path, *, say, stop, settings: dict | None = None,
           allow_external_only: bool = False) -> video_download.Found:
    videos = api.videos(anime["anime_id"])
    if stop():
        raise DubError("Поиск остановлен")
    videos, borrowed = borrowed_of(api, anime, videos, stop=stop)
    if stop():
        raise DubError("Поиск остановлен")
    for other in borrowed:
        say(f"{NAME} приложил к этой странице видео другого тайтла — «{other['title']}» ({other['videos']}): их не беру")
    if borrowed and not videos:
        names = "; ".join(f"«{o['title']}» — {_other_page(page.url, o['alias'])}" for o in borrowed)
        raise DubError(f"Все видео на этой странице {NAME} — серии другого тайтла: {names}. Вставьте ссылку на него")
    listed = sorted({n for row in videos if row.get("iframe_url") and (n := number_of(row.get("number"))) is not None})
    dubs, rest = dubs_of(videos)
    lists = cvh_lists(api.session, dubs, stop=stop)
    dubs, gone = without_missing_cvh(dubs, lists)
    if gone:
        say(f"В CVH нет {gone} из серий, что {NAME} показывает в нём" if any("cvh" in d.players for d in dubs) else
            f"В CVH нет ни одной серии этого тайтла, хотя {NAME} показывает его плеер")
    release, site = aniliberty_release(anime, dubs, rest, settings or {}, say=say, stop=stop)
    if release is not None:
        dubs, rest, given = with_aniliberty(dubs, rest, release, site)
        if given:
            say(f"AniLibria — ещё и с AniLiberty, её собственного сайта: {given} "
                f"{_plural(given, ('серия', 'серии', 'серий'))} до 1080p")
    if stop():
        raise DubError("Поиск остановлен")
    elsewhere = ", ".join(sorted({p for r in rest for p in r["players"]}))
    if not dubs and not (allow_external_only and listed):
        raise DubError(f"В каталоге {NAME} не нашлось ссылок на плееры серий этого тайтла"
                       + (f" — только в {elsewhere}" if elsewhere else ""))
    meta = video_meta.parse_page(page.html, page.url)
    ids = meta.get("ids") or ids_of(anime)
    title = str(meta.get("title") or anime.get("title") or "").strip()
    folder, new = video_download.target_folder(root, title, page.url, ids=ids)
    source = {"site": NAME, "title": title, "exact": True, "about": "page", "listed": listed,
              "borrowed": [dict(o, address=_other_page(page.url, o["alias"])) for o in borrowed],
              "order": order_of(anime, page.url)}
    voices = [{"name": r["name"], "here": False, "players": r["players"]} for r in rest]
    if not dubs:
        return video_download.Found(page=page, title=title, folder=folder, new_folder=new, about=page,
                                    sources=[source], voices=voices, facts=video_download.facts_of(meta))
    files, entries = files_of(dubs, folder)
    kodik = sum(1 for d in dubs if "kodik" in d.players)
    cvh = sum(1 for d in dubs if "cvh" in d.players)
    libria = sum(1 for d in dubs if "aniliberty" in d.players)
    generic = list(dict.fromkeys(player_name(p) for d in dubs for p in d.players if p.partition("#")[0] not in PLAYERS))
    most = max(len(d.episodes) for d in dubs)
    status = anime.get("anime_status") if isinstance(anime.get("anime_status"), dict) else {}
    alias = str(status.get("alias") or "")
    ongoing = alias == "ongoing" or status.get("value") == 1
    follow_status = "ongoing" if ongoing else "finished" if alias == "released" else ""
    where = "; ".join(part for n, part in ((kodik, f"в Kodik — {kodik}, до 720p"),
                                           (cvh, f"в CVH — {cvh}, до 1080p, у части — 2K и 4K"),
                                           (libria, "AniLibria с AniLiberty — до 1080p")) if n)
    where = "; ".join(filter(None, (where, ", ".join(generic))))
    say(f"Озвучек и субтитров: {len(dubs)} ({where}); серий у самой полной: {most}" + (f". Ещё {len(rest)} без веб-ссылок: {elsewhere}"
                                           if rest else ""))
    source.update({"dub": "Озвучки",
              "what": _what(dubs),
              "how": _players_words(kodik, cvh, libria, generic) + "; ссылки на видео программа берёт перед скачиванием каждой серии, "
                     "в качестве, выбранном в «Качестве»",
              "episodes": most, "total": len(files), "ongoing": ongoing, "follow_source": "yummy",
              "follow_status": follow_status, "follow_total": _episode_count(anime),
              "dubs": [{"name": d.name, "episodes": len(d.episodes), "best": d.best,
                        "players": [player_name(p) for p in d.players]} for d in dubs]})
    from core.video_merge import Merger
    merger = Merger(files, folder)
    resolver = Resolver(entries, folder, files)
    resolver.playlists.update(lists)         # asked at the search: not again for the episodes
    merger.pictures = resolver.pictures      # the episode's picture: the voice-over chosen for it (``Resolver.roles``)
    found = video_download.Found(page=page, title=title, folder=folder, files=files, new_folder=new, about=page,
                                 sources=[source], voices=voices, facts=video_download.facts_of(meta),
                                 choose="dubs", resolve=resolver, had=merger.had, after=merger)
    video_download.complete(found, say, stop)
    return found
