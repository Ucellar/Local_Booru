"""Previews and samples of grabber cards through the local server, with a disk cache.

Only pictures of cards of a search are fetched: addresses the sites gave, never one from the page,
with the site's session (its cookies, User-Agent) and the post page as the Referer, at most
:data:`PER_HOST` at a time per host.  Only common picture and video types are served — an SVG
or HTML answer is refused (an SVG opened as a page would run its script on the gallery's address).
The cache (``cache/grabber_web``) keeps the size set by ``grabber_cache_limit_mb``; the oldest
files go first.

(v5.44.10) A copy the site does not give (the sample refused, no preview) — another copy of the same picture is
shown (the sample: the original, then the preview); a file server that names every file «octet-stream» — the first
bytes say whether it is a picture; a refusal is written to the log once in a while per site (the page of a part of a
сборка showed nothing and said nothing).

(v5.44.204) A host that refuses the program's own request (HTTP 401/403, a page instead of a picture — a check for
browsers) is asked once more by the window's browser (``core/site_browser.fetch_bytes``: the browser's cookies, its
pass and its connection), for any site; a host that answered the browser so is asked by it first for the rest of the
search (``GrabberSearch.media_via_browser``).
"""
from __future__ import annotations

import hashlib
import logging
import threading
from collections import defaultdict
from io import BytesIO
from pathlib import Path
from time import monotonic
from urllib.parse import urlparse

from .cards import VIDEO_EXTS, _ext_of

_LOG = logging.getLogger("local_booru.grabber_media")

PREVIEW_MAX = 6 * 1024 * 1024
PREVIEW_MAX_PIXELS = 16_000_000
SAMPLE_MAX = 60 * 1024 * 1024
PREVIEW_BUDGET = 18.0
PREVIEW_TIMEOUT = 6.0
PER_HOST = 6
BROWSER_AT_ONCE = 2                   # pictures asked by the window's browser at a time (each is a page of its own)
BROWSER_QUEUE_WAIT = 60.0             # a preview waits this long for its turn in the window's browser
TYPES = {"image/jpeg": "jpg", "image/png": "png", "image/gif": "gif", "image/webp": "webp", "image/avif": "avif",
         "image/bmp": "bmp", "video/mp4": "mp4", "video/webm": "webm"}
PICTURE_FORMATS = {"image/jpeg": "JPEG", "image/png": "PNG", "image/gif": "GIF", "image/webp": "WEBP",
                   "image/avif": "AVIF", "image/bmp": "BMP"}
_SLOTS: dict = defaultdict(lambda: threading.BoundedSemaphore(PER_HOST))
_SLOTS_LOCK = threading.Lock()
_BROWSER_SLOTS = threading.BoundedSemaphore(BROWSER_AT_ONCE)
_PRUNE_LOCK = threading.Lock()
_STATE: dict = {"total": None}            # bytes in the cache, counted at the first write of a run


class MediaError(Exception):
    """``refused`` — the host answered, but not to the program (401/403, a page instead of the picture): its browser
    may be let in."""

    def __init__(self, status: int, message: str, *, refused: bool = False):
        super().__init__(message)
        self.status = status
        self.refused = refused


def cache_dir() -> Path:
    from core.paths import CACHE_DIR
    return Path(CACHE_DIR) / "grabber_web"


def _slot(host: str) -> threading.BoundedSemaphore:
    with _SLOTS_LOCK:
        return _SLOTS[host]


def _cache_path(url: str) -> Path:
    digest = hashlib.sha1(url.encode("utf-8")).hexdigest()
    return cache_dir() / digest[:2] / digest


def _cached(url: str, limit: int, still: bool) -> tuple[bytes, str] | None:
    base = _cache_path(url)
    for ext in TYPES.values():
        path = base.with_name(f"{base.name}.{ext}")
        try:
            if path.stat().st_size > limit:
                continue
            with path.open("rb") as stream:
                data = stream.read(limit + 1)
        except OSError:
            continue
        ctype = _sniffed(data[:128])
        if len(data) > limit or not ctype or still and not _decodable_preview(data, ctype):
            continue
        try:
            path.touch()                       # the oldest unused go first
        except OSError:
            pass
        return data, ctype
    return None


def _store(url: str, data: bytes, ctype: str, settings: dict) -> None:
    base = _cache_path(url)
    path = base.with_name(f"{base.name}.{TYPES[ctype]}")
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_name(path.name + f".{threading.get_ident()}.tmp")
        tmp.write_bytes(data)
        tmp.replace(path)
    except OSError:
        return                                  # a cache: the picture was served anyway
    with _PRUNE_LOCK:
        total = _STATE["total"]
        due = total is None or total + len(data) > _limit(settings)
        if not due:
            _STATE["total"] = total + len(data)
    if due:
        prune(settings)


def _limit(settings: dict) -> int:
    try:
        return max(20, int(settings.get("grabber_cache_limit_mb", 200) or 200)) * 1024 * 1024
    except (TypeError, ValueError):
        return 200 * 1024 * 1024


def prune(settings: dict) -> int:
    """Delete the oldest cached files over ``grabber_cache_limit_mb`` (down to 80 % of it); the
    running total of the cache is counted again."""
    limit = _limit(settings)
    files = []
    for path in cache_dir().glob("*/*"):
        try:
            st = path.stat()
        except OSError:
            continue
        files.append((st.st_mtime, st.st_size, path))
    total = sum(size for _m, size, _p in files)
    removed = 0
    if total > limit:
        for _mtime, size, path in sorted(files):
            if total <= limit * 0.8:
                break
            try:
                path.unlink()
                total -= size
                removed += 1
            except OSError:
                continue
    with _PRUNE_LOCK:
        _STATE["total"] = total
    return removed


def _tries(card: dict, variant: str) -> list:
    """[(entry, URL, limit)] to try for a card's picture, the wanted one first: (v5.44.10) a site that does not give
    one copy (a sample refused, a preview missing) still shows the post — the other copies of the same picture."""
    out, seen = [], set()

    preview = variant == "preview"
    order = ("preview", "thumbnails", "sample", "larger_copies", "original") if preview else (
        "sample", "larger_copies", "original", "preview", "thumbnails")
    for field in order:
        for item in card["entries"]:
            urls = item.get(field) or ()
            for url in (urls,) if isinstance(urls, str) else urls:
                if url in seen or item.get("video") and (field == "original" or preview and url == item.get("original")):
                    continue
                if preview and _ext_of(url) in VIDEO_EXTS:
                    continue
                seen.add(url)
                limit = PREVIEW_MAX if preview or field in ("preview", "thumbnails") else SAMPLE_MAX
                out.append((item, url, limit))
    return out


def media(search, key: str, variant: str) -> tuple[bytes, str]:
    """(bytes, content type) of a card's preview (``variant`` "preview") or sample ("sample") — or of another copy of
    the same picture when the site does not give that one (the first refusal is said when none comes)."""
    card = search.card(key)
    if card is None:
        raise MediaError(404, "такой карточки нет в этом поиске")
    still = variant == "preview"
    tries = _tries(card, "preview" if still else "sample")
    if not tries:
        raise MediaError(404, "сайт не указал ссылку на подходящую картинку")
    deadline = monotonic() + PREVIEW_BUDGET if still else None
    by_browser = getattr(search, "media_via_browser", None)       # hosts that let in only the browser, this search
    first = None
    for item, url, limit in tries:
        referer = item.get("url") or f"https://{item['site']}/"
        host = (urlparse(url).hostname or "").lower()
        browser_first = by_browser is not None and host in by_browser
        try:
            return fetch_picture(search.http, item["site"], url, referer, search.settings, limit=limit,
                                 deadline=deadline, via_browser=browser_first)
        except MediaError as exc:
            if (exc.refused and not browser_first and by_browser is not None and _browser_may_ask(item["site"], host)
                    and window_browser()):
                try:
                    found = fetch_picture(search.http, item["site"], url, referer, search.settings, limit=limit,
                                          deadline=deadline, via_browser=True)
                except MediaError as again:
                    exc = MediaError(again.status, f"{exc}; браузер окна: {again}", refused=again.refused)
                else:
                    by_browser.add(host)
                    return found
            first = first or exc
            _note_refusal(str(item.get("site") or "?"), exc)
    raise first


def _browser_may_ask(site: str, host: str) -> bool:
    """The window's browser carries the person's cookies of every site: it is asked only for the card's own site (its
    servers: «cdn.donmai.us» of «danbooru.donmai.us»), never for an address on another site a post named, and never for
    e621's or Danbooru's servers (their rules for programs: never a browser's User-Agent — CLAUDE.md, rule 18)."""
    from core import site_agent, site_browser
    return (bool(host) and site_browser.site_of(host) == site_browser.site_of(site)
            and not site_agent.is_own(host) and not site_agent.is_own(site))


def window_browser() -> bool:
    """The window's browser can be asked (the program's window is open, or a check gave its own)."""
    from core import site_browser
    if site_browser.BYTES is not None:
        return True
    from webui import service
    return service.bridge() is not None


_NOTED: dict = {}                       # host -> time.monotonic() its refusal was last written to the log
NOTE_EVERY = 10 * 60


def _note_refusal(site: str, exc: Exception) -> None:
    """A site's picture not given — in the log, once in a while per site (a page of tiles is not a page of lines)."""
    import time
    now = time.monotonic()
    if now - _NOTED.get(site, -NOTE_EVERY) < NOTE_EVERY:
        return
    _NOTED[site] = now
    _LOG.info("picture of %s not shown: %s", site, exc)


_UNNAMED = {"", "application/octet-stream", "binary/octet-stream", "application/binary"}


def _sniffed(head: bytes) -> str:
    """The type of a picture or a video by its first bytes ("" — none of :data:`TYPES`): for a site's file server that
    sends every file as «octet-stream» (never an SVG or a page: those are not among them)."""
    if head.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    if head.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if head[:6] in (b"GIF87a", b"GIF89a"):
        return "image/gif"
    if head[:4] == b"RIFF" and head[8:12] == b"WEBP":
        return "image/webp"
    if head[4:8] == b"ftyp":
        avif = (b"avif", b"avis")
        end = min(len(head), int.from_bytes(head[:4], "big"))
        if head[8:12] in avif or any(head[n:n + 4] in avif for n in range(16, end - 3, 4)):
            return "image/avif"
        return "video/mp4"
    if head.startswith(b"\x1a\x45\xdf\xa3"):
        return "video/webm"
    if head.startswith(b"BM"):
        return "image/bmp"
    return ""


def _decodable_preview(data: bytes, ctype: str) -> bool:
    from PIL import Image

    fmt = PICTURE_FORMATS.get(ctype)
    if not fmt:
        return False
    try:
        with Image.open(BytesIO(data), formats=[fmt]) as image:
            if image.width * image.height > PREVIEW_MAX_PIXELS:
                return False
            # Test the first frame. Serve the original bytes so animations keep playing.
            image.load()
    except (Image.DecompressionBombError, OSError, SyntaxError, ValueError, EOFError, OverflowError):
        return False
    return True


def fetch_picture(http, site: str, url: str, referer: str, settings: dict, *, limit: int = PREVIEW_MAX,
                  deadline: float | None = None, via_browser: bool = False) -> tuple[bytes, str]:
    """(bytes, content type) of a site's picture (an address the site gave — never one from a page), from the cache or
    with the site's session (``http`` — the parser's client) and the post's page as the Referer; ``via_browser`` —
    asked by the window's browser instead (:func:`_through_browser`)."""
    hit = _cached(url, limit, deadline is not None)
    if hit is not None:
        return hit
    if via_browser:
        data, ctype = _through_browser(url, referer, limit, still=deadline is not None)
    else:
        data, ctype = _download(http, site, url, referer, limit, deadline)
    _store(url, data, ctype, settings)
    return data, ctype


def _through_browser(url: str, referer: str, limit: int, *, still: bool) -> tuple[bytes, str]:
    """A picture asked by the window's browser (its cookies and connection): for a host whose check for browsers lets
    in nothing but the browser.  The same checks of the answer as :func:`_download`."""
    from core import site_browser
    from core.network import PermanentlyDisabledHostError, assert_url_allowed
    try:
        assert_url_allowed(url)
    except PermanentlyDisabledHostError as exc:
        raise MediaError(403, str(exc)) from exc
    host = (urlparse(url).hostname or "").lower()
    if not _BROWSER_SLOTS.acquire(timeout=BROWSER_QUEUE_WAIT):
        raise MediaError(503, "браузер окна занят другими картинками")
    try:
        status, data, ctype = site_browser.fetch_bytes(url, referer, limit)
    except site_browser.BrowserError as exc:
        raise MediaError(502, str(exc)) from exc
    finally:
        _BROWSER_SLOTS.release()
    if status in (401, 403):
        raise MediaError(403, f"{host} не отдал картинку и браузеру окна (HTTP {status})", refused=True)
    if not 200 <= status < 300:
        raise MediaError(502, f"{host} ответил браузеру окна {status or 'без статуса'}")
    if len(data) > limit:
        raise MediaError(502, "файл слишком большой для просмотра")
    kind = _sniffed(data[:128])
    if str(ctype or "").split(";")[0].strip().lower() in ("text/html", "application/xhtml+xml") and not kind:
        raise MediaError(502, "Сайт вернул браузеру окна страницу вместо изображения", refused=True)
    if not kind or still and kind.startswith("video/"):
        raise MediaError(502, f"{host} прислал браузеру окна не картинку для показа")
    if still and not _decodable_preview(data, kind):
        raise MediaError(502, f"{host}: не удалось прочитать превью")
    return data, kind


def _download(http, site: str, url: str, referer: str, limit: int, deadline: float | None) -> tuple[bytes, str]:
    import requests
    from core.network import PermanentlyDisabledHostError, assert_url_allowed
    try:
        assert_url_allowed(url)
    except PermanentlyDisabledHostError as exc:
        raise MediaError(403, str(exc)) from exc
    host = (urlparse(url).hostname or "").lower()
    slot = _slot(host)
    wait = None if deadline is None else max(0.0, deadline - monotonic())
    if not slot.acquire(timeout=wait):
        raise MediaError(503, "сайт занят другими превью")
    try:
        timeout = (10, 40)
        if deadline is not None:
            remaining = deadline - monotonic()
            if remaining <= 0:
                raise MediaError(504, "время загрузки превью истекло")
            timeout = (min(PREVIEW_TIMEOUT, remaining),) * 2
        from core import site_agent
        session = http.session(site)
        headers = {"Referer": referer, "Accept": "image/avif,image/webp,image/*,video/*;q=0.9,*/*;q=0.5"}
        if site_agent.is_own(site) and site_agent.family(site) != site_agent.family(host):
            headers["User-Agent"] = site_agent.PRODUCT
        try:
            response = session.get(url, headers=headers, timeout=timeout, stream=True)
        except requests.RequestException as exc:
            raise MediaError(502, f"{host}: нет ответа ({type(exc).__name__})") from exc
        try:
            if response.status_code in (401, 403):
                raise MediaError(403, f"{host} ограничил доступ к картинке (HTTP {response.status_code})",
                                 refused=True)
            if response.status_code >= 400:
                raise MediaError(502, f"{host} ответил {response.status_code}")
            ctype = str(response.headers.get("content-type") or "").split(";")[0].strip().lower()
            if ctype == "image/jpg":
                ctype = "image/jpeg"
            if ctype in ("text/html", "application/xhtml+xml"):
                raise MediaError(502, "Сайт вернул страницу вместо изображения", refused=True)
            if ctype not in TYPES and ctype not in _UNNAMED:
                raise MediaError(502, f"{host} прислал не картинку ({ctype or 'без типа'})")
            if deadline is not None and ctype.startswith("video/"):
                raise MediaError(502, f"{host} прислал видео вместо превью")
            try:
                announced = int(response.headers.get("content-length") or 0)
            except ValueError:
                announced = 0
            if announced > limit:
                raise MediaError(502, "файл слишком большой для просмотра")
            chunks, size = [], 0
            for chunk in response.iter_content(128 * 1024):
                if deadline is not None and monotonic() >= deadline:
                    raise MediaError(504, "время загрузки превью истекло")
                if not chunk:
                    continue
                size += len(chunk)
                if size > limit:
                    raise MediaError(502, "файл слишком большой для просмотра")
                chunks.append(chunk)
            data = b"".join(chunks)
            ctype = _sniffed(data[:128])
            if not ctype or deadline is not None and ctype.startswith("video/"):
                raise MediaError(502, f"{host} прислал не картинку для показа")
            if deadline is not None:
                if monotonic() >= deadline:
                    raise MediaError(504, "время загрузки превью истекло")
                if not _decodable_preview(data, ctype):
                    raise MediaError(502, f"{host}: не удалось прочитать превью")
            return data, ctype
        except requests.RequestException as exc:
            raise MediaError(502, f"{host}: связь оборвалась ({type(exc).__name__})") from exc
        finally:
            response.close()
    finally:
        slot.release()
