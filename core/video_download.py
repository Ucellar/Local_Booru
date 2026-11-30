"""«Скачать с сайта» on the tab «Видео»: the video files a title's page links to directly, downloaded into the video
folder as a series, with its description and poster («Описание с сайта», ``core/video_meta_import``).

Media discovery starts with direct files, playlists, and the links provided by the page:

* the player's own list (``new Playerjs({file:[{file:"https://…/01.mp4", title:"Файл 1"}, …]})`` on DLE sites such
  as hentasis; ``file:"[720p]…mp4,[480p]…mp4"`` — the best one, the others kept in case the site does not give it);
* ``<video src>``, ``<source src>``, ``og:video``, the page's structured data (``VideoObject.contentUrl``), links to a
  video file;
* an HLS stream (``.m3u8``) — its playlist, audio, and segments are handled by ``core/video_hls``;
* a series whose episodes are pages of their own (hentaihaven): the episode pages it links to are read too
  (``core/video_episodes``); the page of one episode finds its sister episodes and the series' page, which describes
  the series.

A static DASH manifest (``.mpd``) supplies the selected video and audio tracks through ``core/video_dash``.

Where they go: the folder of the series whose description came from this page (info.json "source_url"), else a new
folder named after the title.  When the site says who voiced which file («Файл 1 - озвучка от …, файлы 2,3 - …»),
each voice-over gets a sub-folder — a tab over the episode buttons on the series page.  The site's file names are kept
(info.json "files" matches them).

How: one file after another, the way the browser plays them (the page as the referrer, the site's cookies from «Сайты
и ключи»), into ``<name>.part``: a download cut off is taken up again from where it stopped (Range), one stopped is
continued by the next «Скачать».  A file already in the folder is never written over; what a site answers instead of
a file (a robot check, an error page) is never kept as a video.  A file the site gives empty — an empty answer, or the
connection closed before the first byte (old files of hentasis: its own player says «Format error» too) — is asked
once more the way a browser's player asks (``Range: bytes=0-``), then in the player's other quality, if it has one;
else it is said in words that the site does not give this file, without the tries meant for a connection that breaks.
"""
from __future__ import annotations

import json
import logging
import os
import re
import shutil
import threading
import time
from collections import deque
from concurrent.futures import FIRST_COMPLETED, Future, ThreadPoolExecutor, wait
from contextlib import ExitStack, closing
from contextvars import ContextVar, copy_context
from dataclasses import asdict, dataclass, field
from pathlib import Path
from urllib.parse import parse_qsl, unquote, urljoin, urlparse, urlsplit

from core import download_telemetry, video_library, video_meta

_LOG = logging.getLogger("local_booru.video")

VIDEO_FILES = (".mp4", ".webm", ".mkv", ".m4v", ".mov")
AUDIO_FILES = (".mp3", ".m4a", ".ogg", ".opus", ".flac")
STREAMS = (".m3u8", ".mpd")
# players of other sites shown in a frame: they hide where the video is (said to the person, never worked around)
FRAME_PLAYERS = ("kodik", "aksor", "alloha", "sibnet", "video_ext", "videoembed", "youtube.com/embed", "rutube",
                 "csst.online", "cdnvideohub", "anilib", "libria", "vkvideo", "dzen.ru/embed", "ok.ru/video")
# sites whose players load the video from another site (no file of their own on the page) or hide its address (Jut.su:
# placeholders in place of the files, the real ones put in by the site's scrambled scripts) — never worked around
FRAME_SITES = ("yummyani", "yummy-anime", "yani.tv", "animego", "jut.su", "anilibria", "aniliberty")
# players named on the page (a block «Плеер Kodik», a frame titled so): the frame itself may be made by a script
_NAMED_PLAYERS = (("Kodik", re.compile(r"kodik", re.I)), ("Alloha", re.compile(r"alloha", re.I)),
                  ("Aksor", re.compile(r"aksor", re.I)), ("CDN Video Hub", re.compile(r"cdn\s*video\s*hub", re.I)),
                  ("Collaps", re.compile(r"collaps", re.I)), ("Sibnet", re.compile(r"sibnet", re.I)))
_PICTURES = (".png", ".gif", ".jpg", ".jpeg", ".webp", ".svg")
CHUNK = 256 * 1024             # bytes read at a time: «Остановить» and the progress bar answer within one
TIMEOUT = (15, 60)
TRIES = 4                      # a download cut off is taken up again (from where it stopped) this many times in a row
ATTEMPTS = 20_000             # requests for one file at most (a cut that brought bytes starts the tries anew; a site
                               # that gives a file in pieces is asked piece after piece)
EMPTY_TRIES = 2                # an empty answer: once more the way a browser's player asks, then given up
TITLE_MAX = 80                 # characters of a series folder's name
GROUP_MAX = 48
NAME_MAX = 120
PATH_MAX = 240                 # Windows: longer paths need «long paths» switched on
SPARE = 300 * 1024 * 1024      # bytes a download leaves free on the disk
SIZE_LOOKUPS = 40              # files whose size is asked when the page is read
METER_EVERY = 0.4              # seconds between updates of the progress bar


EPISODE_WORKERS = 2
EPISODE_STAGGER = 0.5          # maximum head start for the first episode of a title


def restorable_address(address: str) -> bool:
    """Private and signed addresses belong to the live download, never to its saved queue or history."""
    from core.redaction import is_secret_key
    from core.video_extractor import private_link
    if not address.startswith(("http://", "https://")):
        return False
    try:
        url = urlsplit(address)
        return bool(url.hostname) and url.username is None and not private_link(address) and not any(
            is_secret_key(key) or re.search(r"sig|session|expires|policy", key, re.I)
            for key, _ in parse_qsl(url.query, keep_blank_values=True)
        )
    except ValueError:
        return False


class DownloadError(Exception):
    """Said to the person as it is."""


class _Empty(DownloadError):
    """The site gave nothing for the file (an empty answer, or the connection closed before the first byte)."""


class _Unavailable(DownloadError):
    """A transient server failure before this quality supplied any bytes."""


class _DiskError(DownloadError):
    """Changing the source cannot help this local file or disk error."""


def failure_text(value) -> str:
    """Keep the diagnostic, dropping request credentials, signed URLs and absolute paths."""
    from core.redaction import sanitize_text
    if isinstance(value, OSError) and value.strerror:
        value = value.strerror
    text = re.sub(r"(?i)(?:\b[a-z][a-z0-9+.-]*:)?//\S+|\bwith url:\s*\S+", "[адрес скрыт]", str(value or ""))
    text = re.sub(r"""(?i)(?:\b[a-z]:[\\/]|\\\\[\w.-]+\\|(?<![\w/:])/(?![ /]))[^'"\r\n]*""", "[путь скрыт]", text)
    return " ".join(sanitize_text(text).split())


def _failure_label(title: str, group: str) -> str:
    title, group = failure_text(title)[:160], failure_text(group)[:120]
    return (title or "Файл") + (f" ({group})" if group else "")


def failure_item(title: str, group: str, reason: str) -> dict:
    """A single safe row for the video download history, including restored selections."""
    return {"label": _failure_label(title, group), "why": failure_text(reason)[:550] or "Причина не сохранилась"}


@dataclass
class Remote:
    """A file the page links to."""
    url: str
    name: str                      # the file's name in the folder (the site's, made safe)
    title: str = ""                # the site's name for it («Файл 2»)
    note: str = ""                 # who voiced it (the site's «Примечание»)
    kind: str = "video"            # "video" or "audio"
    group: str = ""                # the sub-folder it goes to ("" — the series folder)
    size: int = 0                  # bytes, when the site said
    have: str = ""                 # "whole" — in the folder already; "part" — a part is there; "other" — another file
    part: int = 0                  # bytes of the part already there
    quality: str = ""              # the player's name for this address («1080p»), when it has qualities
    alts: list = field(default_factory=list)   # [quality, address] of the player's other qualities, the best first
    stream: str = ""               # "hls" or "dash" — assemble a manifest's media into one file
    blocked: str = ""              # why it cannot be downloaded (an encrypted stream…) — "" when it can
    length: float = 0.0            # seconds (a stream says it)
    page: str = ""                 # the page it was found on (an episode's page): asked with it as the referrer
    failure_reason: str = field(default="", init=False, repr=False, compare=False)  # only this attempt
    failure_local: bool = field(default=False, init=False, repr=False, compare=False)
    failure_region: tuple[str, str, bool | None] | None = field(default=None, init=False, repr=False, compare=False)
    site_episode: int | None = None  # number of the episode page that supplied this file
    direct_reason: str = field(default="", init=False, repr=False, compare=False)  # source's proxy refusal, in memory


@dataclass
class Found:
    """What a title's page offers, and where it would go."""
    page: object                   # core.video_meta_import.SavedPage
    title: str
    folder: Path
    files: list = field(default_factory=list)
    streams: int = 0               # streams (.m3u8) on the page — not downloaded
    hidden: int = 0                # links the player keeps encoded — not downloaded
    frames: list = field(default_factory=list)     # hosts of other sites' players in frames
    frame_site: bool = False       # a site whose videos are all other sites' players (YummyAnime)
    new_folder: bool = True
    series_url: str = ""           # the series' page when this one is an episode's
    about: object = None           # the page that describes the series (the series' page, else ``page``)
    episodes: int = 0              # pages of episodes read
    plans: dict = field(default_factory=dict)      # a stream's address -> video_hls.Plan
    sources: list = field(default_factory=list)    # other sites the files come from (``core/video_sources``), each
                                                   # {"site", "dub", "what", "how", "exact", "about", "episodes", …}
    voices: list = field(default_factory=list)     # the page's voice-overs of the title: {"name", "here"} — "here":
                                                   # the one a source gives
    facts: dict = field(default_factory=dict)      # what the page says of the title, for its card on the page
    poster: tuple | None = None                    # (bytes, extension, where from) — shown with the list, then written
    choose: str = ""                               # "dubs" — many voice-overs (``core/video_dubs``): nothing is ticked
                                                   # at first, the page offers «Качество»
    resolve: object = None                         # (remote, *, session, quality, say, stop) -> HLS plan | None: the
                                                   # file's address asked right before it is downloaded (signed
                                                   # addresses that live for hours — ``video_dubs.Resolver``)
    had: object = None                             # (remote) -> bool: the file is in the folder in another shape
                                                   # (a voice-over put into the episode's MKV — ``video_dubs.Merger``)
    after: object = None                           # (*, say, stop) -> dict: done after «Скачать» when asked
                                                   # (``download(merge=True)``: the voice-overs into one file)

    frame_errors: dict = field(default_factory=dict)  # host -> short reason, without URLs or request data
    single: bool | None = None                      # standalone video for the regular library, from the full offer
    card_source: str = ""                           # public requested URL, before redirects
    card_existing: Path | None = None               # canonical file if an earlier import merged or moved it
    poster_key: str = ""                            # cover already cached during discovery
    yummy_cover: bool = False                      # only verified YummyAnime artwork may be written automatically

    cover_source: str = ""                         # durable lookup key for official art arriving after discovery
    asked_installed: str = ""                      # (v5.44.235) why the installed yt-dlp named no video of the page
                                                   # itself (a page with no player — ``video_embeds.fill``): words
    listing: int = 0                               # (v5.44.239) the videos of a list of the site (``video_listing``):
                                                   # its sets — each a folder of its own under ``folder`` (the root)
    set_pages: dict = field(default_factory=dict)  # a set's folder -> (its title, the page of one of its videos):
                                                   # the folder's description

    def public(self, root: Path) -> dict:
        _look_at_folder(self.folder, self.files, self.had)  # what is in the folder now (a download may have run)
        if self.single:
            if self.card_existing and self.card_existing.is_file():
                self.files[0].have = "whole"
            elif self.files[0].have == "whole":  # completed bytes still waiting for gallery registration
                self.files[0].have = ""
        try:
            where = str(self.folder.relative_to(root))
        except ValueError:
            where = str(self.folder)
        files = []
        labels = tile_labels(self.files)
        for n, remote in enumerate(self.files):
            item = asdict(remote)
            item.pop("site_episode")   # shown as the tile's label
            item.pop("failure_reason")  # errors belong to the completed job, not the next selection of this file
            item.pop("failure_local")
            item.pop("failure_region")
            item.pop("direct_reason")
            item.pop("url")                # the page needs the names; the addresses stay here
            item.pop("page")
            item["alts"] = len(item.pop("alts") or [])
            files.append(dict(item, i=n, label=labels[n]))
        # (v5.44.142) «новая» — while it is not there: a list shown again after a download into it says «уже есть»
        new = self.new_folder and not self.folder.is_dir()
        from core import video_dubs          # (v5.44.152) the voice-overs of players not taken: by player, with why
        return {"title": self.title, "folder": "Длинные видео" if self.single else where, "single": bool(self.single),
                "new_folder": new, "page_url": self.page.url if restorable_address(self.page.url or "") else "",
                "streams": self.streams, "hidden": self.hidden, "frames": self.frames, "frame_site": self.frame_site,
                "episodes": self.episodes, "files": files, "sources": [dict(x) for x in self.sources],
                "voices": [dict(v) for v in self.voices], "closed": video_dubs.closed_voices(self.voices),
                "facts": dict(self.facts), "poster": self.poster is not None,
                "choose": self.choose, "listing": self.listing}


_TITLE_NUMBER = re.compile(r"(\d{1,4}(?:\.\d{1,2})?)\s*$")


def tile_labels(files: list) -> list[str]:
    """What each file is called on its tile of the list: the number of its episode as the series' page will number it
    (``video_library.episode_labels`` of the names in its sub-folder; in the series' own folder — the site's number
    of it, «Файл 3» → 3, when every file there has one); a sound — «♪»."""
    labels = [""] * len(files)
    groups: dict = {}
    for n, remote in enumerate(files):
        if remote.kind == "audio":
            labels[n] = "♪"
        elif remote.site_episode is not None:
            labels[n] = str(remote.site_episode)
        else:
            groups.setdefault(remote.group, []).append(n)
    for group, places in groups.items():
        numbers = [_TITLE_NUMBER.search(str(files[n].title or "")) for n in places]
        if not group and all(numbers) and len({m.group(1) for m in numbers}) == len(numbers):
            values = [m.group(1) for m in numbers]
        else:
            values = video_library.episode_labels([Path(files[n].name).stem for n in places])
        for n, value in zip(places, values):
            labels[n] = value
    return labels


def facts_of(meta: dict) -> dict:
    """What the card of the title on the page shows: its year, type, number of episodes, other titles, genres."""
    def text(key: str) -> str:
        value = meta.get(key)
        return str(value[0] if isinstance(value, list) and value else value or "").strip()[:80]
    about = str(meta.get("description") or "").strip()
    about = re.split(r"\n\s*\n", about, 1)[0].strip()             # its first paragraph, for a few lines on the card
    return {"year": text("year"), "type": text("type"), "episodes": text("episodes"),
            "alt": [str(t)[:120] for t in (meta.get("alt_titles") or [])[:2]],
            "genres": [str(g)[:40] for g in (meta.get("genres") or [])[:6]],
            "about": about[:600] + ("…" if len(about) > 600 else "")}


# ── names ─────────────────────────────────────────────────────────────────────────
_BAD = re.compile(r'[<>:"/\\|?*\x00-\x1f\x7f]')
_RESERVED = {"con", "prn", "aux", "nul", *(f"com{n}" for n in range(1, 10)), *(f"lpt{n}" for n in range(1, 10))}


def safe_name(text, limit: int = NAME_MAX, *, keep_ext: bool = False) -> str:
    """A name Windows takes for a file or folder: no ``<>:"/\\|?*``, no dots or spaces at the ends, not ``CON``…,
    at most ``limit`` characters (a file keeps its extension)."""
    text = re.sub(r"\s+", " ", _BAD.sub(" ", str(text or ""))).strip(" .")
    stem, ext = text, ""
    if keep_ext:
        found = re.match(r"^(.*?)(\.[A-Za-z0-9]{1,5})$", text)
        if found:
            stem, ext = found.group(1).strip(" ."), found.group(2).lower()
    if len(stem) + len(ext) > limit:
        stem = stem[:max(1, limit - len(ext))].rstrip(" .")
        cut = stem.rfind(" ")
        if cut > limit // 2:
            stem = stem[:cut].rstrip(" .")
    if not stem:
        return ""
    if stem.split(".")[0].lower() in _RESERVED:
        stem = "_" + stem
    return stem + ext


def _group_name(note: str) -> str:
    text = safe_name(note, GROUP_MAX)
    return text[:1].upper() + text[1:] if text else ""


def _absolute(address: str, page_url: str) -> str:
    address = str(address or "").strip().replace("\\/", "/")
    if not address or address.startswith(("data:", "blob:", "javascript:")):
        return ""
    if address.startswith("//"):
        address = "https:" + address
    elif not address.startswith(("http://", "https://")):
        if not page_url.startswith(("http://", "https://")):
            return ""
        address = urljoin(page_url, address)
    return address if urlparse(address).hostname else ""


def _ext_of(address: str) -> str:
    return Path(unquote(urlparse(address).path)).suffix.lower()


# ── what the page offers ─────────────────────────────────────────────────────────────
_PLAYER_FILE = re.compile(r"""[{,]\s*["']?file["']?\s*:\s*["']([^"']+)["']""")
_QUALITY = re.compile(r"\[([^\]]*)\]\s*([^,\[\s]+)")


def _qualities(value: str) -> list[tuple[str, str]]:
    """(quality, address) of a player's value, the one to take first: Playerjs ``[720p]a.mp4,[480p]b.mp4`` — the
    best first; ``a.mp4 or b.mp4`` — in their order; else the value itself."""
    pairs = _QUALITY.findall(value)
    if pairs:
        def rank(pair):
            number = re.search(r"\d+", pair[0])
            return int(number.group()) if number else 0
        return [(label.strip(), address) for label, address in sorted(pairs, key=rank, reverse=True)]
    if " or " in value:
        return [("", part.strip()) for part in value.split(" or ") if part.strip()]
    return [("", value)]


_SIZE_IN_NAME = re.compile(r"(?<!\d)(\d{3,4})\s*[x×]\s*(\d{3,4})(?!\d)|(?<!\d)(\d{3,4})p(?![a-z])|(?<![a-z0-9])([248])k(?![a-z])",
                           re.I)
_GENERIC_STEM = re.compile(r"(?i)(?:video|movie|file|clip|index|master|sample|play|stream)?[-_ .]*"
                           r"(?:\d{3,4}\s*[x×]\s*\d{3,4}|\d{3,4}p|[248]k)?")


def _height_of(text: str) -> int:
    """The height a quality's words or a file's address say («3840x2160» → 2160, «1080p», «4K»); 0 — none."""
    best = 0
    for m in _SIZE_IN_NAME.finditer(str(text or "")):
        if m.group(2):
            best = max(best, min(int(m.group(1)), int(m.group(2))))
        elif m.group(3):
            best = max(best, int(m.group(3)))
        elif m.group(4):
            best = max(best, {"2": 1440, "4": 2160, "8": 4320}[m.group(4)])
    return best


def _source_qualities(sources: list, page_url: str) -> list[tuple[str, str]]:
    """(quality, address) of one player's ``<source>`` — the best first: by what the source says of itself
    (``size``, ``label``, ``res``, ``data-quality``, ``title``), else by its address; not by ``width`` (the size the
    player is drawn at)."""
    out = []
    for n, source in enumerate(sources):
        address = source.get("src") or source.get("data-src") or ""
        said = " ".join(str(source.get(key) or "") for key in ("size", "label", "res", "data-res", "data-quality",
                                                                "title", "data-label"))
        height = _height_of(said) or (int(said.strip()) if said.strip().isdigit() else 0) or \
            _height_of(unquote(urlparse(_absolute(address, page_url)).path.rsplit("/", 1)[-1]))
        out.append((-height, n, f"{height}p" if height else "", address))
    out.sort()
    return [(quality, address) for _h, _n, quality, address in out]


def _player_entries(html: str) -> list[tuple[int, str, str]]:
    """(place, address, title) of the files of the page's player."""
    out = [(m.start(), m.group(1), m.group(2)) for m in video_meta._FILE_RE.finditer(html or "")]
    out += [(m.start(), m.group(2), m.group(1)) for m in video_meta._FILE_RE_TITLE_FIRST.finditer(html or "")]
    taken = {address for _at, address, _title in out}
    for m in _PLAYER_FILE.finditer(html or ""):
        if m.group(1) not in taken:
            out.append((m.start(), m.group(1), ""))
    return sorted(out)


def _unique(name: str, files: list) -> str:
    """``name`` (with its extension), or «name 2», «name 3»… when a file of the list has it."""
    stem, ext = (name.rsplit(".", 1)[0], "." + name.rsplit(".", 1)[1]) if "." in name else (name, "")
    taken = {f.name.lower() for f in files}
    n, out = 1, name
    while out.lower() in taken:
        n += 1
        out = f"{stem} {n}{ext}"
    return out


def _stream_name(title: str, address: str) -> str:
    """A file's name for a stream: its title, else the part of its address before ``playlist.m3u8`` (``.mp4`` until
    the stream says what it is — ``_plan_streams``)."""
    stem = safe_name(title, NAME_MAX - 4)
    if not stem:
        parts = [p for p in unquote(urlparse(address).path).split("/") if p]
        stem = safe_name(parts[-2] if len(parts) > 1 else "видео", NAME_MAX - 4) or "видео"
    return stem + ".mp4"


def _ld_videos(soup) -> list[tuple[str, str]]:
    """(address, name) of the videos the page's structured data names (``VideoObject.contentUrl``)."""
    out = []
    for script in soup.find_all("script", type="application/ld+json"):
        try:
            data = json.loads(script.string or script.get_text() or "")
        except ValueError:
            continue
        for item in video_meta._ld_items(data):
            kind = item.get("@type")
            if "VideoObject" in (kind if isinstance(kind, list) else [kind]) and isinstance(item.get("contentUrl"), str):
                out.append((item["contentUrl"], video_meta._ld_text(item.get("name"))))
    return out


_AD_WORDS = re.compile(r"реклам|advert|sponsor|(?:^|[\s_-])ads?(?:$|[\s_-])|novaads|banner|promo", re.I)


def _advert(el) -> bool:
    """A video that is not the title's: an advertisement (inside a block marked as one — «Реклама», ``ads``,
    ``banner``), a preview of a link (inside ``<a href>``: the series' episodes play their previews on hover), a
    background clip (``loop`` with ``autoplay`` or ``muted``, or hidden from readers — ``aria-hidden``)."""
    video = el if el.name == "video" else el.find_parent("video")
    if video is not None and video.has_attr("loop") and (video.has_attr("autoplay") or video.has_attr("muted")):
        return True
    node = el
    for _level in range(8):
        if node is None or getattr(node, "name", None) in (None, "body", "html", "[document]"):
            return False
        marks = " ".join([str(node.get("aria-label") or ""), " ".join(node.get("class") or []), str(node.get("id") or "")])
        if _AD_WORDS.search(marks) or str(node.get("aria-hidden") or "") == "true":
            return True
        if node.name == "a" and node.get("href"):
            return True
        node = node.parent
    return False


def find_files(page, *, meta: dict | None = None) -> tuple[list, int, int, list]:
    """(files, streams, hidden, frames) of a page (``SavedPage``): the files it links to directly."""
    html, page_url = page.html or "", page.url or ""
    files: list[Remote] = []
    hidden = 0
    seen: set = set()
    meta = meta if meta is not None else video_meta.parse_page(html, page_url)

    def add(address: str, title: str = "", content_type: str = "", choices=None) -> None:
        nonlocal hidden
        address = str(address or "").strip()
        if address.startswith("#"):                  # Playerjs keeps the address encoded: not ours to open
            hidden += 1
            return
        options = []                                 # (quality, address) of one file, the one to take first
        manifests = []                               # (quality, URL, protocol), in quality order
        mime = str(content_type).partition(";")[0].strip().lower()
        for quality, one in choices or _qualities(address):
            one = _absolute(one, page_url)
            if not one:
                continue
            ext = _ext_of(one)
            if ext in STREAMS or mime in ("application/dash+xml", "application/vnd.apple.mpegurl", "application/x-mpegurl"):
                if one not in seen:
                    seen.add(one)
                    protocol = "dash" if ext == ".mpd" or mime == "application/dash+xml" else "hls"
                    manifests.append((quality, one, protocol))
                continue
            if ext not in VIDEO_FILES + AUDIO_FILES or (one in seen and not choices):
                continue
            seen.add(one)
            options.append((quality, one))
        if not options and manifests:                # the manifest lists its own qualities
            quality, one, protocol = manifests[0]
            name = _unique(_stream_name(title or str(meta.get("title") or ""), one), files)
            files.append(Remote(url=one, name=name, title=video_meta._clean(title), quality=quality, stream=protocol,
                                page=page_url))
            return
        if not options:
            return
        quality, one = options[0]
        ext = _ext_of(one)
        name = safe_name(unquote(urlparse(one).path.rsplit("/", 1)[-1]), NAME_MAX, keep_ext=True)
        if choices and len(options) > 1 and _GENERIC_STEM.fullmatch(Path(name).stem or ""):
            # (v5.44.239) «video-3840x2160.mp4» of a player's qualities: the file is named after the page
            name = safe_name(f"{meta.get('title') or ''}{ext}", NAME_MAX, keep_ext=True) or name
        if choices:                                  # the same video named before (structured data, og:video) in
            mine = {a for _q, a in options}          # one of its qualities: the player's qualities stand for it
            files[:] = [f for f in files if f.url not in mine]
        if not name or any(f.name.lower() == name.lower() for f in files):
            return
        files.append(Remote(url=one, name=name, title=video_meta._clean(title), quality=quality,
                            alts=[[q, a] for q, a in options[1:]], kind="audio" if ext in AUDIO_FILES else "video"))

    for _at, address, title in _player_entries(html):
        add(address, title)
    soup = video_meta._soup(html)
    for address, name in _ld_videos(soup):
        add(address, name)
    described = {f.url for f in files}               # what the page's structured data names (often its trailer)
    for el in soup.find_all(["video", "audio"]):
        if _advert(el):
            continue
        # (v5.44.239) the <source> of one player are one video in its qualities (960x540 … 3840x2160): one file,
        # the best first, the others kept in case the site does not give it — not four files
        own = el.get("src") or el.get("data-src") or ""
        if own:
            add(own, content_type=el.get("type") or "")
        sources = []
        for source in el.find_all("source"):
            address = source.get("src") or source.get("data-src") or ""
            if _advert(source) or not address:
                continue
            if _ext_of(_absolute(address, page_url)) in _PICTURES:
                hidden += 1                          # a picture in place of the file: the player puts the real one
                continue                             # in itself (Jut.su) — its address is hidden
            sources.append(source)
        files_of = [s for s in sources if _ext_of(_absolute(s.get("src") or s.get("data-src") or "", page_url))
                    in VIDEO_FILES + AUDIO_FILES]
        if len(files_of) > 1:
            add("", choices=_source_qualities(files_of, page_url))
            sources = [s for s in sources if s not in files_of]
        for source in sources:
            add(source.get("src") or source.get("data-src") or "", content_type=source.get("type") or "")
    for el in soup.find_all("source"):               # a <source> outside any player
        if el.find_parent(["video", "audio"]) is None and not _advert(el):
            address = el.get("src") or el.get("data-src") or ""
            if _ext_of(_absolute(address, page_url)) in _PICTURES:
                hidden += 1
                continue
            add(address, content_type=el.get("type") or "")
    for el in soup.find_all("meta"):
        if str(el.get("property") or el.get("name") or "").lower() in ("og:video", "og:video:url", "og:video:secure_url"):
            add(el.get("content") or "")
    for el in soup.find_all("a", href=True):
        if _ext_of(_absolute(el["href"], page_url)) in VIDEO_FILES + AUDIO_FILES + STREAMS:
            add(el["href"], el.get_text(" ", strip=True)[:80])
    frames = []
    for el in soup.find_all("iframe"):
        src = _absolute(el.get("src") or el.get("data-src") or "", page_url)
        if src and any(mark in src.lower() for mark in FRAME_PLAYERS):
            host = (urlparse(src).hostname or "").removeprefix("www.")
            if host and host not in frames:
                frames.append(host)
    named = " ".join(str(el.get("data-player-title") or "") for el in soup.find_all(attrs={"data-player-title": True}))
    named += " " + " ".join(str(el.get("title") or "") for el in soup.find_all("iframe"))
    for label, mark in _NAMED_PLAYERS:               # JAM club: «Плеер Alloha», «Плеер Kodik» — frames made by script
        if mark.search(named) and not any(mark.search(host) for host in frames):
            frames.append(label)
    if any(f.alts and f.url not in described for f in files):
        # (v5.44.239) a player with its qualities on the page: the video the structured data names besides it is the
        # site's preview for search engines (czech-site members' pages: another episode's trailer) — not the page's
        files[:] = [f for f in files if f.url not in described or f.alts]
    _notes_and_groups(files, meta)
    for remote in files:
        remote.page = remote.page or page_url
        remote.direct_reason = getattr(page, "direct_reason", "")
    return files, 0, hidden, frames                 # Direct DASH and HLS offers are included in files.


def _notes_and_groups(files: list, meta: dict) -> None:
    """The site's notes («Файл 2 — озвучка от …») go to the files of the same name; when the videos have two voice-overs
    or more, each goes to a sub-folder of its own."""
    by_name = {str(f.get("name") or "").lower(): f for f in meta.get("files") or [] if isinstance(f, dict)}
    for remote in files:
        known = by_name.get(remote.name.lower())
        if known:
            remote.title = remote.title or video_meta._clean(known.get("title"))
            remote.note = video_meta._clean(known.get("note"))
    numbered = [{"title": f.title} for f in files]              # «файл 6 - хента-трек» for a song too
    video_meta._file_notes(numbered, meta.get("notes") or [])
    for remote, item in zip(files, numbered):
        if not remote.note and item.get("note"):
            remote.note = video_meta._clean(item["note"])
    notes = {f.note for f in files if f.kind == "video" and f.note}
    if len(notes) > 1:
        for remote in files:
            if remote.kind == "video" and remote.note:
                remote.group = _group_name(remote.note)


# ── where they go ────────────────────────────────────────────────────────────────────
def _same_page(a, b) -> bool:
    from core.video_extractor import canonical_url
    left, right = canonical_url(a), canonical_url(b)
    if left or right:
        return left == right

    def key(address):
        parsed = urlparse(str(address or "").strip())
        return (parsed.hostname or "").removeprefix("www."), parsed.path.rstrip("/")
    return bool(a) and bool(b) and key(a) == key(b) and key(a)[0] != ""


def same_title(ids, other) -> bool:
    """Two descriptions name one title: the same number on Shikimori or on MyAnimeList (``info.json`` "ids")."""
    if not isinstance(ids, dict) or not isinstance(other, dict):
        return False
    return any(isinstance(ids.get(key), int) and ids.get(key) == other.get(key) for key in ("shikimori", "mal"))


def target_folder(root: Path, title: str, page_url: str, also: str = "", ids: dict | None = None) -> tuple[Path, bool]:
    """(folder, is it new): the series this page (or ``also`` — the series' page of an episode's page) described
    before, else the series whose description names the same title (``ids`` — its numbers on Shikimori and
    MyAnimeList: the title's page on another address, another site), else a folder named after the title."""
    everything = [s for s in video_library.LIBRARY.items(str(root), refresh=True) if not s.single] if root.is_dir() else []
    for series in everything:
        known = series.info.get("source_url")
        if _same_page(known, page_url) or _same_page(known, also):
            return Path(series.path), False
    for series in everything:
        if same_title(series.info.get("ids"), ids):
            return Path(series.path), False
    name = safe_name(title, TITLE_MAX) or safe_name((urlparse(page_url).hostname or "").removeprefix("www."), TITLE_MAX)
    folder = root / (name or "Видео с сайта")
    return folder, not folder.is_dir()


def _fit(folder: Path, remote: Remote) -> None:
    """Shorten the sub-folder and the name when the whole path would be longer than Windows takes."""
    def length() -> int:
        return len(str(folder / remote.group / remote.name if remote.group else folder / remote.name))
    if length() > PATH_MAX and remote.group:
        remote.group = safe_name(remote.group, max(12, GROUP_MAX - (length() - PATH_MAX)))
    if length() > PATH_MAX:
        remote.name = safe_name(remote.name, max(24, len(remote.name) - (length() - PATH_MAX)), keep_ext=True)


def target_of(folder: Path, remote: Remote) -> Path:
    return folder / remote.group / remote.name if remote.group else folder / remote.name


def _look_at_folder(folder: Path, files: list, had=None) -> None:
    for remote in files:
        _fit(folder, remote)
        remote.have, remote.part = "", 0
        target = target_of(folder, remote)
        part = target.with_name(target.name + ".part")
        dash_part = target.with_name(target.name + ".dash.part")
        try:
            if dash_part.is_file() and (remote.stream == "dash" or not part.is_file()):
                part = dash_part
            if target.is_file():                     # a stream's size is only an estimate: its file is the stream's
                same = remote.stream or not remote.size or target.stat().st_size == remote.size
                remote.have = "whole" if same else "other"
            elif part.is_file():
                remote.have, remote.part = "part", part.stat().st_size
            elif had is not None and had(remote):    # in another shape (a voice-over in the episode's MKV)
                remote.have = "whole"
        except OSError:
            continue


# ── reading the page ─────────────────────────────────────────────────────────────────
def is_frame_site(page_url: str, html: str = "") -> bool:
    host = (urlparse(str(page_url or "")).hostname or "").lower()
    return any(mark in host for mark in FRAME_SITES) or 'name="anime_alias"' in (html or "")[:20000]


def look(page, root: Path, *, say=None, stop_check=None, fetch=None) -> Found:
    """What the page offers and where it goes (the sizes asked of the site, what is in the folder already).
    ``fetch(address)`` → a page (``SavedPage``): the pages of the series' episodes and its own page are read with it
    (without it only this page is looked at)."""
    from core import video_episodes
    say = say or (lambda _text: None)
    stop = stop_check or (lambda: False)
    meta = video_meta.parse_page(page.html, page.url)
    files, streams, hidden, frames = find_files(page, meta=meta)
    described = meta
    series_url = video_episodes.series_url(page.url)
    about = page
    episodes = {}
    if fetch is not None and not stop():
        episodes.update(video_episodes.links(video_meta._soup(page.html), page.url))
        if series_url and not stop():
            index = _read(fetch, series_url, "Страница сериала", say)
            if index is not None and _same_page(index.url, series_url):
                about = index
                described = video_meta.parse_page(index.html, index.url)
                episodes.update(video_episodes.links(video_meta._soup(index.html), index.url, series_index=True))
    title = str(described.get("title") or meta.get("title") or "").strip()
    read = 0
    if episodes:
        current = video_episodes.episode_number(page.url)
        if current is not None:
            episodes[current] = page.url             # the index may omit this episode or link to it under an alias
        say(f"Серий на сайте: {len(episodes)}")
        ordered: list[Remote] = []
        seen_urls = set()
        used_paths = set()
        for position, (number, link) in enumerate(sorted(episodes.items()), 1):
            if stop():
                break
            if number == current:
                theirs = files
            else:
                label = f"Серия {number} ({position}/{len(episodes)})"
                child = _read(fetch, link, label, say)
                if child is None:
                    continue
                child_series = video_episodes.series_url(child.url)
                if child_series and (not _same_page(child_series, series_url or page.url) or
                                     video_episodes.episode_number(child.url) != number):
                    say(f"{label}: ссылка открыла другую серию")
                    continue
                theirs, more_streams, more_hidden, more_frames = find_files(child)
                streams, hidden = streams + more_streams, hidden + more_hidden
                frames += [f for f in more_frames if f not in frames]
            read += 1
            result = f"файлов {len(theirs)}" if theirs else "видео на странице нет"
            if any(r.stream for r in theirs):
                result = "поток видео"
            say(f"Серия {number}: {result} ({position}/{len(episodes)})")
            for remote in theirs:
                if remote.url in seen_urls:
                    continue
                seen_urls.add(remote.url)
                remote.site_episode = number
                group = remote.group.casefold()
                if remote.stream:                    # its name: the episode, without the series' title
                    stem = safe_name(video_episodes.episode_name(remote.title, title, number), NAME_MAX - 4)
                    remote.name = _unique((stem or f"Серия {number}") + ".mp4", ordered)
                elif (group, remote.name.casefold()) in used_paths:
                    # Separate episodes can both link to a file called video.mp4.
                    name = safe_name(f"Серия {number} — {remote.name}", NAME_MAX, keep_ext=True)
                    remote.name = _unique(name, [r for r in ordered if r.group.casefold() == group])
                used_paths.add((group, remote.name.casefold()))
                ordered.append(remote)
        files = ordered + [f for f in files if f.url not in seen_urls]
    folder, new = target_folder(root, title, page.url, also=series_url, ids=meta.get("ids"))
    found = Found(page=page, title=title, folder=folder, files=files, streams=streams, hidden=hidden, frames=frames,
                  frame_site=is_frame_site(page.url, page.html), new_folder=new, series_url=series_url, about=about,
                  episodes=read, facts=facts_of(described))
    return complete(found, say, stop)


def complete(found: Found, say, stop) -> Found:
    """The sizes of the files asked, the streams read (quality, length, why one cannot be taken), what of it is in the
    folder already — for a list of files from the page or from another site (``core/video_sources``)."""
    if found.files and found.resolve is None:      # addresses asked later have nothing to ask now
        from core.video_meta_import import media_session
        origin = getattr(found.page, "media_origin", "")
        public_only = getattr(found.page, "public_media_only", False)
        files = [f for f in found.files if not f.stream]
        if files:
            with media_session(files[0].url, origin, public_only=public_only) as session:
                _sizes(session, files, found.page.url, say, stop)
        streams = [f for f in found.files if f.stream in ("hls", "dash")]
        if streams:
            with media_session(streams[0].url, origin, public_only=public_only) as session:
                _plan_streams(session, found, streams, say, stop)
    _look_at_folder(found.folder, found.files, found.had)
    return found


def _read(fetch, address: str, what: str, say):
    """A page by ``fetch`` (None — it did not open: said in the journal)."""
    from core.video_meta_import import MetaImportError
    try:
        return fetch(address)
    except MetaImportError as exc:
        say(f"{what}: страница не открылась — {exc}")
        return None


def _plan_stream(session, found, remote, stop, quality=""):
    from core import video_hls
    referer = remote.page or found.page.url
    if remote.stream == "dash":
        from core import video_dash
        plan = video_dash.plan(session, remote.url, referer, quality=quality, stop=stop)
    elif remote.alts:
        plan = video_hls.plan_of(session, [(remote.quality, remote.url)] + [tuple(a) for a in remote.alts], referer)
    else:
        plan = video_hls.plan(session, remote.url, referer, try_others=True, stop=stop)
    previous = found.plans.get(remote.url)
    found.plans[remote.url] = plan
    remote.quality = plan.quality or remote.quality
    remote.size, remote.length, remote.blocked = plan.size, plan.media.duration, plan.blocked
    if remote.stream == "dash":
        remote.kind = plan.track_kind
    elif not plan.media.ended:
        remote.length = 0
        live_note = "Прямой эфир — запись до остановки"
        if not plan.blocked and live_note not in remote.note:
            remote.note = " · ".join(filter(None, (remote.note, live_note)))
    previous_ext = previous.ext if previous else ".mp4"
    if plan.ext != previous_ext and remote.name.lower().endswith(previous_ext):
        remote.name = _unique(remote.name[:-len(previous_ext)] + plan.ext, [f for f in found.files if f is not remote])
    return plan


def _plan_streams(session, found: Found, streams: list, say, stop) -> None:
    """Record each HLS or DASH manifest's quality, length, size, file extension and any download error."""
    from core import video_hls
    from core.video_embed_http import RegionAttempt, region_of
    for remote in streams:
        if stop():
            return
        if remote.blocked:                           # the site gives no stream for it (said by the source)
            continue
        with closing(RegionAttempt()) as route:
            route.restore(remote.direct_reason, session, remote.url)
            try:
                route.run(lambda client: _plan_stream(client, found, remote, stop), session, remote.url, say, stop)
                if remote.blocked:
                    remote.blocked = route.detail(remote.blocked)
            except video_hls.StreamError as exc:
                remote.blocked = route.detail(exc, region_of(exc))
            remote.direct_reason = route.original
    usable = [f for f in streams if not f.blocked]
    protocols = ", ".join(dict.fromkeys(f.stream.upper() for f in streams))
    say(f"Потоков ({protocols}): {len(streams)}" + (f", скачать можно {len(usable)}" if len(usable) != len(streams) else ""))
    apart = [f for f in usable if found.plans.get(f.url) is not None and found.plans[f.url].audio is not None]
    if apart:
        say(f"Звук у {'потока' if len(apart) == 1 else 'потоков'} идёт отдельной дорожкой — программа скачает его и "
            "соберёт с видео в один файл")
    joined = [f for f in usable if found.plans.get(f.url) is not None and found.plans[f.url].media.breaks]
    if joined:
        say(f"{'Поток' if len(joined) == 1 else f'Потоки {len(joined)} файлов'} склеен{'' if len(joined) == 1 else 'ы'} "
            "из разных кусков (#EXT-X-DISCONTINUITY) — так сайт может вставлять рекламу; программа скачивает поток "
            "как он есть")
    for remote in streams:
        if remote.blocked:
            say(f"{remote.name}: {remote.blocked}")


def _sizes(session, files: list, referer: str, say, stop) -> None:
    from core.video_embed_http import RegionAttempt
    from core.video_hls import StreamError
    import requests
    for remote in files[:SIZE_LOOKUPS]:
        if stop():
            return
        try:
            with closing(RegionAttempt()) as route:
                route.restore(remote.direct_reason, session, remote.url)
                client = route.direct or session
                with client.head(remote.url, timeout=(10, 20), allow_redirects=True, headers={"Referer": referer}) as answer:
                    if answer.status_code < 400 and "text/html" not in str(answer.headers.get("Content-Type") or ""):
                        remote.size = int(answer.headers.get("Content-Length") or 0)
        except (requests.RequestException, StreamError, ValueError) as exc:
            _LOG.debug("size of %s: %s", failure_text(remote.name), failure_text(exc))
    known = sum(1 for f in files if f.size)
    if known:
        say(f"Размеры файлов: {known} из {len(files)} (всего {_mb(sum(f.size for f in files))})")


# ── downloading ─────────────────────────────────────────────────────────────────────
_METER_LOCK = threading.Lock()
_METER: dict = {}
_FILE_PROGRESS = ContextVar("video_file_progress", default=None)
_ACTIVE_PROGRESS: dict = {}
_BUSY: list = []                    # one item while ``download`` runs (work in the background waits for its end)
_PAUSE = threading.Event()          # «Пауза» of the download going (one at a time; the owner, 02.11.2026: «паузы нет на
                                    # скачивании»): its file stops where it is, the download waits; «Продолжить» goes
                                    # on with the same file from the same place (its ``.part``)


def pause() -> None:
    _PAUSE.set()


def resume() -> None:
    _PAUSE.clear()


def paused() -> bool:
    return _PAUSE.is_set()


def _halt_words(have_text: str) -> str:
    """What a file stopped half-way says: on a pause it goes on from here; else from the next «Скачать»."""
    if _PAUSE.is_set():
        return f"пауза на {have_text} — продолжится с этого места по «Продолжить»"
    return f"остановлено на {have_text} — продолжится со следующего «Скачать»"


def busy() -> bool:
    """A download (and its putting together) goes on now: the files of the series folder are being written."""
    return bool(_BUSY)


# (v5.44.225) What a download going now has still to write: run -> {"folder": the series folder, "stems": the episodes
# (file names without the extension, case-folded)} — downloaded, or put together with their voice-overs (the file is
# replaced then).  The openings of the episode the person watches are looked for while a download goes on
# (``video_skips.now_round``), and these files are not read meanwhile.
_WRITING: dict = {}
_WRITING_LOCK = threading.Lock()


def _same_folder(one, other) -> bool:
    return os.path.normcase(os.path.abspath(str(one))) == os.path.normcase(os.path.abspath(str(other)))


def writing(folder) -> set:
    """The episodes a download going now has still to write into the series ``folder`` (their file names without
    the extension, case-folded; empty — none)."""
    with _WRITING_LOCK:
        return {stem for run in _WRITING.values() if _same_folder(run["folder"], folder) for stem in run["stems"]}


def _will_write(run, folder, stems) -> None:
    if folder is None:
        return
    with _WRITING_LOCK:
        _WRITING[id(run)] = {"folder": str(folder), "stems": {str(s).casefold() for s in stems}}


def _written(run, stem=None) -> None:
    """An episode of the run is written (``stem``), or the run is over (None)."""
    with _WRITING_LOCK:
        if stem is None:
            _WRITING.pop(id(run), None)
        elif id(run) in _WRITING:
            _WRITING[id(run)]["stems"].discard(str(stem).casefold())


def meter() -> dict:
    """How the download in progress goes (for the progress bar): file n of count, its name, bytes, speed."""
    with _METER_LOCK:
        return dict(_METER)


def _set_meter(**values) -> None:
    with _METER_LOCK:
        if values.get("clear"):
            _METER.clear()
            _ACTIVE_PROGRESS.clear()
            return
        progress = _FILE_PROGRESS.get()
        if progress is not None and "name" in values:
            progress.update(values)
            _ACTIVE_PROGRESS[progress["file"]] = progress
            _METER.update(min(_ACTIVE_PROGRESS.values(), key=lambda item: item["index"]))
        else:
            _METER.update(values)


def _finish_progress(place):
    with _METER_LOCK:
        _ACTIVE_PROGRESS.pop(place, None)
        if _ACTIVE_PROGRESS:
            _METER.update(min(_ACTIVE_PROGRESS.values(), key=lambda item: item["index"]))
        else:
            _METER["speed"] = 0


def _mb(size: float) -> str:
    size = float(size or 0)
    if size < 1024:
        return f"{int(size)} байт"
    if size >= 1024 ** 3:
        return f"{size / 1024 ** 3:.2f} ГБ".replace(".", ",")
    return f"{size / 1024 ** 2:.0f} МБ" if size >= 1024 ** 2 else f"{size / 1024:.0f} КБ"


def _total_of(content_range: str) -> int:
    found = re.search(r"/\s*(\d+)\s*$", str(content_range or ""))
    return int(found.group(1)) if found else 0


def _free(folder: Path) -> int:
    try:
        return int(shutil.disk_usage(folder).free)
    except OSError:
        return -1


def _rename(part: Path, target: Path) -> None:
    """``.part`` → the file, waiting a moment while an antivirus holds the new file (Windows)."""
    for attempt in range(20):
        try:
            if target.exists():
                raise DownloadError(f"В папке уже появился файл {target.name} — скачанное оставлено как {part.name}")
            part.replace(target)
            return
        except PermissionError:
            if attempt == 19:
                raise
            time.sleep(0.25)


def _fetch(session, remote: Remote, part: Path, referer: str, stop, progress, *,
           browser_range: bool = False) -> tuple[str, int, int]:
    """One request for the rest of the file into ``part``: ("done"|"stopped"|"cut", bytes there, bytes in all).
    ``browser_range`` — the whole file asked the way a browser's player asks (``Range: bytes=0-``)."""
    import requests
    from core.video_hls import RegionRefused, StreamError, response_chunks
    have = part.stat().st_size if part.is_file() else 0
    headers = {"Referer": referer, "Accept": "*/*", "Accept-Encoding": "identity"}
    if have:
        headers["Range"] = f"bytes={have}-"
    elif browser_range:
        headers["Range"] = "bytes=0-"
    try:
        with session.get(remote.url, stream=True, timeout=TIMEOUT, headers=headers, allow_redirects=True) as answer:
            status = answer.status_code
            chunks = response_chunks(session, answer, CHUNK, stop)
            if status == 416:                                   # asked from the end: the part may be the whole file
                total = _total_of(answer.headers.get("Content-Range"))
                if have and total and total == have:
                    return "done", have, total
                if not have:
                    return "done", 0, total                     # «bytes=0-» is past the end: the file is empty
                part.unlink(missing_ok=True)                    # a part that is not of this file: anew
                return "cut", 0, 0
            if status >= 400:
                if status in (500, 502, 503, 504) and not have:
                    raise _Unavailable(f"сайт ответил {status}")
                raise DownloadError(f"сайт ответил {status}" + (" — нет такого файла" if status == 404 else
                                                                 " — не отдаёт файл программе" if status in (401, 403) else ""))
            mime = answer.headers.get("Content-Type", "").partition(";")[0].strip().lower()
            if mime in ("text/html", "application/xhtml+xml", "application/json") or mime.endswith("+json"):
                raise DownloadError("вместо видео сайт прислал страницу (проверка на роботов или ошибка) — "
                                    "скачайте этот файл браузером и положите в папку")
            if status == 206:                                   # the rest asked, or the whole one as a browser asks
                total = _total_of(answer.headers.get("Content-Range")) or (have + int(answer.headers.get("Content-Length") or 0))
                mode = "ab" if have else "wb"
            else:
                have, mode = 0, "wb"
                total = int(answer.headers.get("Content-Length") or 0)
            free = _free(part.parent)
            if total and free >= 0 and free < (total - have) + SPARE:
                raise _DiskError(f"на диске мало места: нужно {_mb(total - have)}, свободно {_mb(free)}")
            with open(part, mode) as out:
                for chunk in chunks:
                    download_telemetry.record(net=len(chunk))
                    if stop():
                        return "stopped", have, total
                    if chunk:
                        download_telemetry.record(disk=out.write(chunk))
                        have += len(chunk)
                        progress(have, total)
    except RegionRefused:
        raise
    except StreamError as exc:
        raise DownloadError(str(exc)) from exc
    except requests.RequestException as exc:
        _LOG.info("download of %s cut off: %s", failure_text(remote.name), failure_text(exc)[:300])
        remaining = part.stat().st_size if part.is_file() else 0
        if isinstance(exc, requests.Timeout) and remote.alts and not remaining:
            raise _Unavailable("сайт не ответил вовремя") from exc
        return "cut", remaining, 0
    if total and have < total:                          # a piece of it as asked (206) — the next one; else cut off
        return ("more" if status == 206 else "cut"), have, total
    return "done", have, total


def _file_error(remote: Remote, reason, say, label: str, *, state: str = "failed", local: bool = False) -> str:
    remote.failure_reason = failure_text(reason) or "Источник не сообщил причину"
    remote.failure_local = local
    remote.failure_region = getattr(reason, "failure_region", None)
    say(f"{failure_text(label)}: не скачан — {remote.failure_reason}")
    return state


def download_file(session, remote: Remote, folder: Path, referer: str, *, say, stop, number: str = "",
                  plan=None, quality: str = "", pause_wait=None) -> str:
    """Download one file into its place: "done", "whole" (it was there), "other", "stopped", "failed" or "dead" (the
    site gives it empty).  An HLS stream (``remote.stream``) — its parts by ``_download_stream`` (``plan`` — what
    ``look`` read of it)."""
    from core.video_hls import RegionRefused
    remote.failure_reason = ""
    remote.failure_local = False
    remote.failure_region = None
    target = target_of(folder, remote)
    part = target.with_name(target.name + ".part")
    label = f"{number}{remote.name}"
    referer = remote.page or referer       # the page it was found on (an episode's, another site's player's)
    if plan is not None and callable(getattr(plan, "fetch", None)) and not target.is_file():
        return plan.fetch(session, remote, target, say=say, stop=stop, label=label, referer=remote.page or referer)
    if remote.stream == "dash" and not target.is_file():
        from core import video_dash
        return video_dash.download(session, remote, target, referer, known=plan, quality=quality, say=say, stop=stop,
                                   label=label)
    if remote.stream == "hls" and not target.is_file():
        return _download_stream(session, remote, target, remote.page or referer, plan, say=say, stop=stop, label=label,
                                pause_wait=pause_wait)
    if target.is_file():
        size = target.stat().st_size
        if remote.size and size != remote.size and not remote.stream:
            say(f"{label}: в папке уже есть свой файл с этим именем ({_mb(size)}, на сайте {_mb(remote.size)}) — не трогаю")
            return "other"
        say(f"{label}: уже есть")
        return "whole"
    target.parent.mkdir(parents=True, exist_ok=True)
    started, last = time.monotonic(), 0.0
    start_bytes = part.stat().st_size if part.is_file() else 0
    say(f"{label}" + (f" ({_mb(remote.size)})" if remote.size else "") + (f" — докачиваю с {_mb(start_bytes)}" if start_bytes else ""))

    def progress(have: int, total: int) -> None:
        nonlocal last
        now = time.monotonic()
        if now - last >= METER_EVERY:
            last = now
            speed = (have - start_bytes) / max(0.001, now - started)
            _set_meter(name=remote.name, done=have, total=total or remote.size, speed=int(max(0.0, speed)))

    tries = attempts = empty = 0

    def switch_quality(reason) -> bool:
        nonlocal empty, tries
        if not remote.alts or stop():
            return False
        quality, address = remote.alts[0]
        # The native CVH resolver uses this note to identify resumed bytes after a restart.
        note = target.with_name(target.name + ".part.cvh")
        if note.is_file():
            note.write_text(quality, encoding="utf-8")
        remote.alts.pop(0)
        say(f"{label}: {reason}" + (f" в {remote.quality}" if remote.quality else "")
            + f" — беру {quality or 'другую ссылку плеера'}")
        remote.url, remote.quality, empty, tries = address, quality, 0, 0
        return True

    while True:
        attempts += 1
        before = part.stat().st_size if part.is_file() else 0
        try:
            state, have, total = _fetch(session, remote, part, referer, stop, progress, browser_range=empty > 0)
            if state == "done" and have <= 0:
                raise _Empty("сайт прислал пустой файл")
            if state == "cut" and have <= 0 and before <= 0:
                raise _Empty("сайт закрывает связь, не прислав ни байта")
        except (_Empty, _Unavailable) as exc:
            no_content = isinstance(exc, _Empty)
            if no_content:
                part.unlink(missing_ok=True)
                empty += 1
                if empty < EMPTY_TRIES:
                    say(f"{label}: {exc} — прошу ещё раз, как просит плеер браузера")
                    if stop():
                        return "stopped"
                    continue
            try:
                if switch_quality(exc):
                    continue
            except OSError as disk:
                return _file_error(remote, f"не записалась пометка качества — {failure_text(disk)}",
                                   say, label, local=True)
            if no_content:
                return _file_error(remote, f"{exc}. Похоже, у сайта этот файл не работает", say, label, state="dead")
            return _file_error(remote, exc, say, label)
        except (DownloadError, RegionRefused) as exc:
            if part.is_file() and part.stat().st_size == 0:
                part.unlink(missing_ok=True)
            return _file_error(remote, exc, say, label, local=isinstance(exc, _DiskError))
        except OSError as exc:                        # the disk: full, gone, not writable
            return _file_error(remote, f"не записался в папку — {failure_text(exc)}", say, label, local=True)
        if state == "stopped":
            say(f"{label}: " + _halt_words(_mb(have) + (f" из {_mb(total)}" if total else "")))
            return "stopped"
        if state == "done":
            break
        if have > before:
            tries = 0                                 # bytes came: the connection breaks, the file is there
        if state == "more" and have > before and attempts < ATTEMPTS:
            continue                                  # the site gives the file in pieces: the next one at once
        tries += 1
        if tries >= TRIES or attempts >= ATTEMPTS:
            reason = f"связь обрывается — скачано {_mb(have)}" + (f" из {_mb(total)}" if total else "")
            return _file_error(remote, reason + "; нажмите «Скачать» ещё раз, файл докачается", say, label)
        say(f"{label}: оборвалось на {_mb(have)} — продолжаю")
        if stop():
            return "stopped"
        time.sleep(min(2.0 * tries, 6.0))
    try:
        _rename(part, target)
    except (DownloadError, OSError) as exc:
        return _file_error(remote, f"не удалось переименовать скачанный файл — {failure_text(exc)}", say, label, local=True)
    seconds = max(0.001, time.monotonic() - started)
    say(f"{label}: готово — {_mb(have)} за {int(seconds // 60)}:{int(seconds % 60):02d}")
    return "done"


def _download_stream(session, remote: Remote, target: Path, referer: str, plan, *, say, stop, label: str,
                     pause_wait=None, require_audio=False) -> str:
    """An HLS stream into ``target``: its parts appended to ``<name>.part`` from where they stopped, the next quality
    when the site does not give one, its sound when it comes apart (``_join_sound``), its subtitles next to it
    (``<name>.<language>.vtt``)."""
    from core import video_hls
    part = target.with_name(target.name + ".part")
    if remote.blocked:
        return _file_error(remote, remote.blocked, say, label)
    try:
        plan = plan or video_hls.plan(session, remote.url, referer, try_others=True, stop=stop)
    except video_hls.StreamError as exc:
        return _file_error(remote, exc, say, label)
    target.parent.mkdir(parents=True, exist_ok=True)
    started, last = time.monotonic(), 0.0
    while True:
        if plan.blocked:
            return _file_error(remote, plan.blocked, say, label)
        def progress(done: int, total: int, size: int) -> None:
            nonlocal last
            now = time.monotonic()
            if now - last >= METER_EVERY or done == total:
                last = now
                _set_meter(name=remote.name, done=size, total=int(size * total / max(1, done)),
                           speed=int(size / max(0.001, now - started)))
        try:
            if not plan.media.ended:
                from core import video_live
                say(f"{label}: записываю прямой эфир. «Остановить» сохранит полученные части")
                state = video_live.record(session, plan, target, referer, stop=stop, pause_wait=pause_wait,
                                          progress=progress, say=say)
                if state == "done":
                    say(f"{label}: запись эфира сохранена — {_mb(target.stat().st_size)}")
                else:
                    say(f"{label}: запись остановлена до получения первой полной части")
                return state
            parts = len(plan.media.segments)
            say(f"{label}: поток" + (f" {plan.quality}" if plan.quality else "") + f", частей {parts}"
                + (f", {_clock(plan.media.duration)}" if plan.media.duration else ""))
            state = video_hls.download(session, plan, part, referer, stop=stop, progress=progress)
            break
        except video_hls.StreamError as exc:
            following = None
            try:
                following = video_hls.next_quality(session, plan, referer)
            except video_hls.StreamError as more:
                if isinstance(exc, video_hls.RegionRefused) or isinstance(more, video_hls.RegionRefused):
                    return _file_error(remote, more, say, label)
                _LOG.info("next quality of %s not read: %s", failure_text(remote.name), failure_text(more))
            if following is None:
                return _file_error(remote, exc, say, label)
            say(f"{label}: {failure_text(exc)} в {plan.quality or 'этом качестве'} — беру {following.quality or 'другое качество'}")
            if plan.media.ended:
                video_hls.forget(part)
                part.unlink(missing_ok=True)
            if following.ext != plan.ext and target.suffix.lower() == plan.ext:
                target = target.with_suffix(following.ext)
                remote.name = target.name
                part = target.with_name(target.name + ".part")
                if target.is_file():
                    say(f"{target.name}: уже есть")
                    return "whole"
            remote.quality, remote.size = following.quality, following.size
            plan = following
        except (DownloadError, OSError) as exc:      # the disk: full, gone, not writable
            return _file_error(remote, f"не записался в папку — {failure_text(exc)}", say, label, local=True)
    if state == "stopped":
        have = part.stat().st_size if part.is_file() else 0
        say(f"{label}: " + _halt_words(_mb(have)))
        return "stopped"
    final = part
    if plan.audio is not None:
        final, state = _join_sound(session, plan, part, referer, say=say, stop=stop, label=label, remote=remote)
        if final is None:
            return state
    if require_audio:
        from core.video_extractor_tracks import verify_av
        try:
            if not verify_av(final, stop=stop, format=target.suffix):
                return "stopped"
        except DownloadError as exc:
            for staged in (final, part, part.with_name(part.name + ".audio")):
                video_hls.forget(staged)
                staged.unlink(missing_ok=True)
            return _file_error(remote, exc, say, label)
    try:
        _rename(final, target)
    except (DownloadError, OSError) as exc:
        return _file_error(remote, f"не удалось переименовать скачанный файл — {failure_text(exc)}", say, label,
                           local=True)
    video_hls.forget(part)
    if final is not part:                            # the picture and the sound are in the file now
        for kept in (part, part.with_name(part.name + ".audio")):
            video_hls.forget(kept)
            kept.unlink(missing_ok=True)
    for language, text in video_hls.subtitles(session, plan, referer, stop):
        place = target.with_name(f"{target.stem}.{safe_name(language, 16) or 'und'}.vtt")
        if not place.exists():
            try:
                place.write_text(text, encoding="utf-8")
                say(f"{label}: субтитры {language} — {place.name}")
            except OSError as exc:
                say(f"{label}: субтитры {language} не записались — {exc}")
    seconds = max(0.001, time.monotonic() - started)
    say(f"{label}: готово — {_mb(target.stat().st_size)} за {int(seconds // 60)}:{int(seconds % 60):02d}")
    return "done"


def _join_sound(session, plan, part: Path, referer: str, *, say, stop, label: str, remote: Remote):
    """The sound of a stream that comes apart: downloaded next to its picture (``<part>.audio``, from where it stopped)
    and joined with it into ``<part>.joined`` (``core/fmp4_mux``).  (that file, "done") — or (None, "stopped" |
    "failed"), said in words."""
    from core import fmp4_mux, video_hls, video_hls_mux
    sound = part.with_name(part.name + ".audio")
    joined = part.with_name(part.name + ".joined")
    say(f"{label}: звук идёт отдельной дорожкой" + (f" ({plan.audio_name})" if plan.audio_name else "")
        + " — качаю его и собираю с видео в один файл")
    started, last = time.monotonic(), 0.0

    def progress(done: int, total: int, size: int) -> None:
        nonlocal last
        now = time.monotonic()
        if now - last >= METER_EVERY or done == total:
            last = now
            _set_meter(name=f"{remote.name} — звук", done=size, total=int(size * total / max(1, done)),
                       speed=int(size / max(0.001, now - started)))
    try:
        state = video_hls.download(session, plan.audio, sound, referer, stop=stop, progress=progress)
    except video_hls.RegionRefused as exc:
        return None, _file_error(remote, exc, say, label)
    except video_hls.StreamError as exc:
        return None, _file_error(remote, f"звук: {exc}", say, label)
    except OSError as exc:
        return None, _file_error(remote, f"звук не записался в папку — {failure_text(exc)}", say, label, local=True)
    if state == "stopped":
        say(f"{label}: видео скачано, звук остановлен — продолжится со следующего «Скачать»")
        return None, "stopped"
    try:
        state = video_hls_mux.mux(plan, part, sound, joined, stop=stop)
    except fmp4_mux.MuxError as exc:
        joined.unlink(missing_ok=True)
        return None, _file_error(remote, f"видео и звук скачаны, но в один файл не собрались — {exc}", say, label,
                                 local=True)
    except OSError as exc:
        joined.unlink(missing_ok=True)
        return None, _file_error(remote, f"видео и звук не собрались в один файл — {failure_text(exc)}", say, label,
                                 local=True)
    if state != "done":
        joined.unlink(missing_ok=True)
        say(f"{label}: остановлено, когда собирались видео и звук — соберутся со следующего «Скачать»")
        return None, "stopped"
    return joined, "done"


def _clock(seconds: float) -> str:
    seconds = int(seconds or 0)
    return f"{seconds // 3600}:{seconds % 3600 // 60:02d}:{seconds % 60:02d}" if seconds >= 3600 else \
        f"{seconds // 60}:{seconds % 60:02d}"


def _describe(found: Found, say, stop) -> None:
    """The description and the poster of the series, before its files: it shows on the tab at once — from the series'
    own page when the page was an episode's (its address is the series' then)."""
    from core import video_meta_import as I
    folder = found.folder
    info = video_library._read_info(folder / video_library.INFO_NAME)
    poster = I.preferred_poster(video_library.series_poster_names(folder), info)
    series = video_library.Series(id="", title=found.title or folder.name, path=str(folder),
                                  poster=poster, folder_title=folder.name)
    try:
        I.import_into(series, found.about or found.page, progress=say, stop_check=stop, chosen_poster=found.poster,
                      fetch_poster=not found.yummy_cover)
    except I.MetaImportError as exc:
        say(f"Описание не записано: {exc}")


def _describe_sets(found: Found, files: list, say, stop) -> None:
    """(v5.44.239) The videos of a list: each set's folder described by the page of one of its videos, under the
    set's name — before its files, so its tile shows at once."""
    from core import video_meta_import as I
    for group in dict.fromkeys(remote.group for remote in files):
        if stop():
            return
        whole, page = found.set_pages.get(group) or ("", None)
        if page is None:
            continue
        folder = found.folder / group
        try:
            folder.mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            say(f"Папка «{group}» не создаётся: {failure_text(exc)}")
            continue
        info = video_library._read_info(folder / video_library.INFO_NAME)
        poster = I.preferred_poster(video_library.series_poster_names(folder), info)
        series = video_library.Series(id="", title=whole or group, path=str(folder), poster=poster, folder_title=group)
        say(f"Папка: {folder}")
        try:
            I.import_into(series, page, progress=say, stop_check=stop, title=whole or group)
        except I.MetaImportError as exc:
            say(f"Описание «{group}» не записано: {exc}")


def download(found: Found, chosen: list, root: Path, *, say, stop_check, quality: str = "", merge: bool = False,
             start_paused: bool = False, repicture: bool = False, planned=None, settings: dict | None = None) -> dict:
    """Download the chosen files of a page into the series folder: {"done", "whole", "failed", "folder", "series"}.
    ``quality`` — «Качество» of the page for addresses asked right before a file (``Found.resolve``); ``merge`` — then
    ``Found.after`` (the voice-overs of each episode into one file); ``start_paused`` — begun on «Пауза» (one paused
    when the program closed).  (v5.44.150) With ``merge`` the picture of an episode is the title's best, lent by a
    release that was not asked for when it has a better one (``Resolver.roles``: its file joins the download for
    the picture alone); ``repicture`` — the episodes already in the folder get it too (their picture taken anew;
    nothing need be chosen then); ``planned`` — called with the places of every file the download takes, the lent
    pictures among them (the page of the series shows them on its tiles)."""
    from core.video_meta_import import media_session
    places = [n for n in dict.fromkeys(chosen) if isinstance(n, int) and 0 <= n < len(found.files)]
    files = [found.files[n] for n in places]
    repicture = bool(repicture and merge and found.after is not None and found.resolve is not None
                     and hasattr(found.resolve, "roles"))
    if not files and not repicture:
        return {"failed": "Не выбрано ни одного файла"}
    if stop_check():
        return {"stopped": True, "states": {str(n): "stopped" for n in places}}
    if settings is not None:
        from core import video_card_import
        video_card_import.prepare(found, settings)
    origin = getattr(found.page, "media_origin", "")
    address = (getattr(found.resolve, "origin", "") or origin or (files[0].url if files else found.page.url)
               or "https://site.yummyani.me/")
    def new_session():
        return media_session(address, origin if found.resolve is None else "",
                             public_only=getattr(found.page, "public_media_only", False))

    with new_session() as session:
        return _download_selected(session, found, places, files, root, say, stop_check, quality, merge,
                                  start_paused, repicture, planned, settings, new_session)


def _download_direct(session, found, remote, plan, *, quality, say, stop, number, **options):
    """Keep discovery and transfer on the selected route and discard a different route's staging before writing."""
    from core import video_mirror_parts
    from core.video_embed_http import RegionAttempt, region_of
    from core.video_hls import StreamError

    with closing(RegionAttempt()) as route:
        route.restore(remote.direct_reason, session, remote.url)
        if remote.stream == "dash":
            options["quality"] = quality
        while True:
            target = target_of(found.folder, remote)
            marker = target.with_name(target.name + ".part.mirror")
            if not target.is_file() and (route.direct or marker.is_file()):
                owner = "regional-direct" if route.direct else "configured"
                video_mirror_parts.prepare(target, owner, remote.url, remote.url, remote.stream)
            state = download_file(route.direct or session, remote, found.folder, found.page.url,
                                  say=say, stop=stop, number=number, plan=plan, **options)
            if state == "done" and marker.is_file():
                video_mirror_parts.complete(target, (target.suffix,))
            if state == "done":
                route.opened(remote.url)             # (v5.44.218) its VLESS server — the site's for its next files
            if state not in ("failed", "dead") or remote.failure_local:
                return state
            if stop():
                return "stopped"
            if not route.retry(remote.failure_region, session, remote.url, say, stop):
                remote.failure_reason = route.detail(remote.failure_reason, remote.failure_region)
                return state
            remote.direct_reason = route.original
            if remote.stream:
                # The direct response may use another CDN, a new signed playlist or a different audio rendition.
                try:
                    plan = _plan_stream(route.direct, found, remote, stop, quality)
                except StreamError as exc:
                    found.plans.pop(remote.url, None)
                    if stop():
                        return "stopped"
                    return _file_error(remote, route.detail(exc, region_of(exc)), say, number + remote.name)
                if target != target_of(found.folder, remote) and video_mirror_parts.partial(target):
                    video_mirror_parts.discard(target)


def _download_selected(session, found, places, files, root, say, stop_check, quality, merge, start_paused, repicture,
                       planned, settings, new_session):
    chosen_count = len(places)
    single = settings is not None and found.single
    states = {n: "queued" for n in places}         # each file's state for its tile: queued, active, then its end
    try:
        found.folder.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        return {"failed": f"Папка для видео не создаётся: {failure_text(exc)}"}
    if found.yummy_cover and found.cover_source and not found.poster:
        from core import title_covers, video_download_covers
        official = video_download_covers.cached_anime_picture(found.cover_source)
        if official:
            found.poster = (official[0], title_covers.picture_ext(official[0]), "YummyAnime")
    if single:
        say("Видео будет добавлено в «Видео → Длинные видео»")
    elif found.listing:
        _describe_sets(found, files, say, stop_check)
    else:
        say(f"Папка: {found.folder}")
        _describe(found, say, stop_check)
    video_library.LIBRARY.invalidate()
    roles = _merge_roles(session, found, places, files, states, quality=quality, merge=merge, repicture=repicture,
                         say=say, stop_check=stop_check)
    if planned is not None and len(places) != chosen_count:
        planned(list(places))
    if not files:                                  # nothing chosen, and no picture of the folder to take anew
        say("Картинку серий в папке заменить нечем: лучше, чем есть, у тайтла нет")
        return {"done": 0, "whole": 0, "failed_files": 0, "folder": str(found.folder),
                "series": video_library._id_for(root, found.folder), "stopped": False, "states": {}}
    merger = found.after if merge and found.after is not None and callable(getattr(found.after, "waiting", None)) else None
    if merger is not None:
        from core import video_merge
        if not video_merge.available():
            merger = None
    left = []
    if merger is not None:
        # The picture comes first in each episode so another voice-over can replace a failed picture.
        order = {stem: n for n, stem in enumerate(dict.fromkeys(merger.stem(remote) for remote in files))}
        pairs = sorted(zip(places, files), key=lambda pair: (order[merger.stem(pair[1])],
                                                            roles.get(id(pair[1])) == "sound"))
        places, files = [place for place, _remote in pairs], [remote for _place, remote in pairs]
        pending = {merger.stem(remote) for remote in files if merger.takes(remote)}
        left = sorted(merger.waiting() - pending, key=video_library.natural_key)
    return _SelectedRun(session, found, places, files, root, say=say, stop_check=stop_check, quality=quality,
                        merge=merge, start_paused=start_paused, settings=settings, new_session=new_session,
                        single=single, states=states, roles=roles, merger=merger, left=left).go()


def _merge_roles(session, found, places: list, files: list, states: dict, *, quality, merge, repicture, say,
                 stop_check) -> dict:
    """Into one file: which voice-overs give the episode's picture and which are wanted for their sound only (lower
    quality) — {id(remote): "picture" | "sound"}; a picture another release lends joins ``places``/``files`` (changed
    in place).  Without PyAV nothing is put together: every file as chosen ({})."""
    roles = {}
    if merge and found.after is not None and found.resolve is not None and hasattr(found.resolve, "roles"):
        from core import video_merge
        if video_merge.available():
            again = None                           # (v5.44.150) the episodes of the folder whose picture may be
            if repicture:                          # taken anew: the ones put together and the ones waiting for it
                waiting = found.after.waiting() if callable(getattr(found.after, "waiting", None)) else set()
                again = {p.stem for p in found.folder.glob("*.mkv")} | set(waiting)
            if hasattr(found.resolve, "donors"):   # (a resolver of another source lends no pictures)
                roles = found.resolve.roles(files, quality, session=session, say=say, stop=stop_check,
                                            repicture=again)
            else:
                roles = found.resolve.roles(files, quality, session=session, say=say, stop=stop_check)
            for remote in getattr(found.resolve, "donors", None) or []:
                place = next((n for n, f in enumerate(found.files) if f is remote), None)
                if place is not None and place not in places:      # a picture lent: its file joins the download
                    places.append(place)
                    files.append(remote)
                    states[place] = "queued"
            for line in (found.resolve.lent_words() if hasattr(found.resolve, "lent_words") else []):
                say(line)
        sound = sum(1 for role in roles.values() if role == "sound")
        if sound:
            say(f"Озвучки собираются в один файл: картинку серии даёт одна озвучка, остальные ({sound}) качаются "
                "ради звука — у CVH только звук (без картинки), у Kodik в 360p: звук тот же, скачивать в разы меньше. "
                "По сериям: сначала картинка серии, потом звук. Пока серия собирается, качается следующая.")
    return roles


class _SelectedRun:
    """The files chosen of a title, downloaded (:func:`_download_selected`): one at a time or two episodes at once,
    each episode put together (``merger``) in a worker of its own while the next one comes; «Пауза» and «Остановить»
    between and inside files; the tiles' states and the meter; the result for the page."""

    def __init__(self, session, found, places, files, root, *, say, stop_check, quality, merge, start_paused,
                 settings, new_session, single, states, roles, merger, left):
        self.session, self.found, self.places, self.files, self.root = session, found, places, files, root
        self.say, self.stop_check, self.quality, self.merge = say, stop_check, quality, merge
        self.settings, self.new_session, self.single = settings, new_session, single
        self.states, self.roles, self.merger, self.left = states, roles, merger, left
        self.card_id = 0
        self.counts = {"done": 0, "whole": 0, "other": 0, "failed": 0, "dead": 0, "stopped": 0, "merged": 0}
        self.failures: list = []
        self.worker = ThreadPoolExecutor(max_workers=1, thread_name_prefix="video-merge") if merger is not None else None
        self.merges = deque()
        self.empty_folders: set[Path] = set()
        self.leaving = threading.Event()
        _set_meter(clear=True)
        _BUSY.append(1)
        if start_paused:                           # paused when the program closed: paused again
            _PAUSE.set()
            say("ПАУЗА с прошлого запуска — «Продолжить», чтобы качать дальше")
        else:
            _PAUSE.clear()                         # a download begins going (a pause of one before is not its)
        self.state_lock = threading.Lock()
        self.transfer_clients = ExitStack()
        self.thread_client = threading.local()

    # ── stops, pauses, the tiles ──────────────────────────────────────────────
    def mark(self, place, state, **values):
        with self.state_lock:
            self.states[place] = state
            _set_meter(states=dict(self.states), **values)

    def halt(self) -> bool:                        # what stops a file half-way: «Остановить» or «Пауза»
        return self.leaving.is_set() or self.stop_check() or _PAUSE.is_set()

    def stop_merge(self) -> bool:
        return self.leaving.is_set() or self.stop_check()

    def wait_paused(self, place) -> bool:
        """While «Пауза»: the file's tile «пауза», the meter says it; True — «Продолжить», False — «Остановить»."""
        self.mark(place, "paused", paused=True, speed=0)
        while _PAUSE.is_set() and not self.stop_merge():
            time.sleep(0.25)
        _set_meter(paused=False)
        return not self.stop_merge()

    def resume_live(self, place) -> bool:
        if _PAUSE.is_set() and not self.stop_merge():
            self.wait_paused(place)
        if self.stop_merge():
            return False
        self.mark(place, "active", paused=False)
        return True

    # ── putting episodes together ─────────────────────────────────────────────
    def process_episode(self, stem: str) -> int:
        # Pausing lets an active merge finish. A queued episode waits for resume.
        while _PAUSE.is_set() and not self.stop_merge():
            self.leaving.wait(0.25)
        if self.stop_merge():
            return 0
        _set_meter(processing=stem)
        try:
            return int((self.merger(say=self.say, stop=self.stop_merge, stems={stem},
                                    empty_folders=self.empty_folders) or {}).get("episodes") or 0)
        finally:
            _set_meter(processing="")
            _written(self, stem)

    def collect_episode(self) -> None:
        self.counts["merged"] += self.merges.popleft().result()

    def submit_episode(self, stem: str) -> None:
        # One episode can wait behind the worker. Downloading more would grow the unmerged files on disk.
        while self.merges and (self.merges[0].done() or len(self.merges) >= 2):
            self.collect_episode()
        if not self.stop_merge():
            self.merges.append(self.worker.submit(copy_context().run, self.process_episode, stem))

    def ready(self, items):
        if self.merger:
            for stem in dict.fromkeys(self.merger.stem(remote) for _, _, remote in items if self.merger.takes(remote)):
                self.submit_episode(stem)

    # ── one file ─────────────────────────────────────────────────────────────
    def one(self, session, n: int, place: int, remote) -> str:
        """One file: its address asked (``Found.resolve``), then its bytes — its end ("done", "stopped" …)."""
        found, say, files, roles = self.found, self.say, self.files, self.roles
        self.mark(place, "active")
        remote.failure_reason = ""
        remote.failure_local = False
        remote.failure_region = None
        _set_meter(index=n, count=len(files), name=remote.name, file=place, done=remote.part,
                   total=remote.size, speed=0)
        number = f"{n}/{len(files)} " if len(files) > 1 else ""
        label = number + _failure_label(remote.title or remote.name, remote.group)
        state = ""
        if found.had is not None and not target_of(found.folder, remote).is_file() and found.had(remote) \
                and roles.get(id(remote)) != "picture":   # its sound is in the file, its picture is wanted
            say(f"{number}{remote.title or remote.name}" + (f" ({remote.group})" if remote.group else "")
                + ": уже есть в общем файле серии")
            state = "whole"
        state = self._tries(session, place, remote, number, label, state)
        if found.resolve is not None and hasattr(found.resolve, "finished"):
            found.resolve.finished(remote, state)
        if roles.get(id(remote)) == "picture" and state in ("failed", "dead") and hasattr(found.resolve, "instead"):
            other = found.resolve.instead(remote, roles)
            if other is not None:
                say(f"{remote.title or remote.name}: картинку серии даст {other.group or other.name} — "
                    "она скачается в выбранном качестве")
        return state

    def _tries(self, session, place, remote, number: str, label: str, state: str) -> str:
        """A file's bytes from its source, then from the next ones the resolver has while one fails (the same
        dub)."""
        from core.video_hls import StreamError
        found, say, quality, halt = self.found, self.say, self.quality, self.halt
        plan = found.plans.get(remote.url)
        resolver = found.resolve
        options = dict(session=session, quality=quality, say=say, stop=halt, role=self.roles.get(id(remote), ""))
        try:
            needs_resolution = resolver is not None and not state and not target_of(found.folder, remote).is_file()
            if needs_resolution:
                plan = resolver(remote, **options) or found.plans.get(remote.url)
            while not state:
                media_session = session
                if needs_resolution and not target_of(found.folder, remote).is_file():
                    if hasattr(resolver, "prepare_transfer"):
                        resolver.prepare_transfer(remote, plan=plan)
                    if hasattr(resolver, "media_session"):
                        media_session = resolver.media_session(remote, session)
                transfer_options = {}
                if remote.stream == "hls":
                    transfer_options["pause_wait"] = lambda: self.resume_live(place)
                elif remote.stream == "dash" and resolver is not None:
                    transfer_options["quality"] = quality
                try:
                    if resolver is None:
                        state = _download_direct(session, found, remote, plan, quality=quality, say=say, stop=halt,
                                                 number=number, **transfer_options)
                    else:
                        state = download_file(media_session, remote, found.folder, found.page.url, say=say, stop=halt,
                                              number=number, plan=plan, **transfer_options)
                except (DownloadError, StreamError) as exc:
                    state = _file_error(remote, exc, say, label, local=isinstance(exc, _DiskError))
                if state not in ("failed", "dead") or remote.failure_local:
                    break
                if halt():
                    state = "stopped"
                    break
                if not needs_resolution or not hasattr(resolver, "next_source"):
                    break
                available, plan = resolver.next_source(remote, remote.failure_reason, **options)
                if available:
                    state = ""
        except (DownloadError, StreamError, OSError) as exc:
            if halt():
                state = "stopped"
                say(label + (": пауза" if _PAUSE.is_set() else ": остановлено"))
            else:
                state = _file_error(remote, exc, say, label)
        return state

    # ── an episode's files ───────────────────────────────────────────────────
    def transfer_episode(self, session, items, first_file=None):
        found, say, single = self.found, self.say, self.single
        for n, place, remote in items:
            _FILE_PROGRESS.set({"file": place, "index": n})
            if _PAUSE.is_set() and not self.stop_merge():   # «Пауза» between two files
                self.wait_paused(place)
            if self.stop_merge():
                return False
            existing = found.card_existing if single and found.card_existing and found.card_existing.is_file() else None
            if existing:
                say(f"{remote.title or remote.name}: уже есть в медиатеке")
                state = "whole"
            else:
                state = self.one(session, n, place, remote)
            while state == "stopped" and _PAUSE.is_set() and not self.stop_merge():
                if not self.wait_paused(place):             # «Остановить» while paused
                    break
                say(f"{remote.title or remote.name}" + (f" ({remote.group})" if remote.group else "")
                    + ": продолжаю с того же места")
                state = self.one(session, n, place, remote)
            if single and state in ("done", "whole"):
                from core import video_card_import
                try:
                    path = existing or target_of(found.folder, remote)
                    self.card_id = video_card_import.register(found, remote, self.settings, path)
                except Exception as exc:  # A completed file can be registered again after a failed library write.
                    state = _file_error(remote, str(exc) if isinstance(exc, DownloadError) else
                                        f"Не удалось добавить видео в медиатеку: {failure_text(exc)}",
                                        say, remote.title or remote.name)
            self.mark(place, state)
            _finish_progress(place)
            if self.merger is None or not self.merger.takes(remote):     # (else: written when it is put together)
                _written(self, self.merger.stem(remote) if self.merger else Path(remote.name).stem)
            if first_file is not None:
                first_file.set_result(None)
                first_file = None
            with self.state_lock:
                self.counts[state] += 1
                if state in ("failed", "dead"):
                    self.failures.append(failure_item(remote.title or remote.name, remote.group,
                                                      remote.failure_reason))
            if state in ("done", "whole"):
                video_library.LIBRARY.invalidate()
            if state == "stopped":
                return False
        return True

    def fetch_episode(self, items, first_file=None):
        if not hasattr(self.thread_client, "session"):
            with self.state_lock:
                self.thread_client.session = self.transfer_clients.enter_context(self.new_session())
        return self.transfer_episode(self.thread_client.session, items, first_file)

    # ── the run ──────────────────────────────────────────────────────────────
    def go(self) -> dict:
        merger, places, files, left = self.merger, self.places, self.files, self.left
        groups = {}
        for n, (place, remote) in enumerate(zip(places, files), 1):
            stem = merger.stem(remote) if merger else Path(remote.name).stem
            groups.setdefault(stem.casefold(), []).append((n, place, remote))
        _will_write(self, getattr(self.found, "folder", None), list(groups) + list(left or []))
        parallel = not self.single and len(groups) > 1 and sum(remote.kind == "video" for remote in files) >= 2
        transfers = ThreadPoolExecutor(max_workers=EPISODE_WORKERS, thread_name_prefix="video-episode") \
            if parallel else None
        try:
            if left:
                self.say(f"Возобновляю сборку серий, оставшихся с прошлого раза: {len(left)}")
                self.submit_episode(left[0])
            if transfers:
                self._two_at_once(transfers, groups)
            else:
                batches = groups.values() if merger else [[(n, place, remote)]
                            for n, (place, remote) in enumerate(zip(places, files), 1)]
                for items in batches:
                    if not copy_context().run(self.transfer_episode, self.session, items):
                        break
                    self.ready(items)
            self._after_files()
        finally:
            self.leaving.set()
            if transfers is not None:
                transfers.shutdown(wait=True, cancel_futures=True)
                self.transfer_clients.close()
            if self.worker is not None:
                from core import video_merge
                self.worker.shutdown(wait=True, cancel_futures=True)
                for folder in self.empty_folders:
                    video_merge.prune_empty_folder(folder)
            _BUSY.pop()
            _written(self)
            _PAUSE.clear()
            _set_meter(clear=True)
            video_library.LIBRARY.invalidate()
        return self._result()

    def _two_at_once(self, transfers, groups: dict) -> None:
        # At most two active episode transfers, one active mux, and one episode queued for mux.
        queued = deque(groups.values())
        running = {}
        # Give only the first picture a head start. A slow subsequent dub must leave the other slot usable.
        first_file = Future()
        first_start = None
        while (queued or running) and not self.stop_merge():
            delay = max(0.0, first_start + EPISODE_STAGGER - time.monotonic()) if (
                running and first_start is not None and not first_file.done()) else 0.0
            can_start = bool(queued) and len(running) < EPISODE_WORKERS and not paused()
            if can_start and not delay:
                items = queued.popleft()
                signal = first_file if first_start is None else None
                if first_start is None:
                    first_start = time.monotonic()
                running[transfers.submit(copy_context().run, self.fetch_episode, items, signal)] = items
                continue
            timeout = min(0.25, delay) if can_start else 0.25
            if not running:
                self.wait_paused(queued[0][0][1])
                continue
            watched = [*running, first_file] if can_start and delay else running
            done, _ = wait(watched, timeout=timeout, return_when=FIRST_COMPLETED)
            for future in done.intersection(running):
                items = running.pop(future)
                if future.result():
                    self.ready(items)
                else:
                    self.leaving.set()

    def _after_files(self) -> None:
        """The files are done: the episodes still waiting put together (or the folder's, when there is no worker)."""
        counts, merger, found = self.counts, self.merger, self.found
        if not self.stop_merge() and not counts["stopped"]:
            _set_meter(download_complete=True, speed=0)
        if merger is not None:
            if counts["stopped"] or self.stop_check():
                self.leaving.set()
            else:
                _set_meter(merging=bool(self.merges or self.left), speed=0)
                for stem in self.left[1:]:
                    self.submit_episode(stem)
            while self.merges:
                self.collect_episode()
        elif self.merge and found.after is not None and not counts["stopped"] and not self.stop_merge():
            _set_meter(clear=True)
            merged = found.after(say=self.say, stop=self.stop_check) or {}
            counts["merged"] += int(merged.get("episodes") or 0)

    def _result(self) -> dict:
        counts, failures, found = self.counts, self.failures, self.found
        summary = [f"скачано {counts['done']}"]
        if counts["whole"]:
            summary.append(f"уже были {counts['whole']}")
        if counts["other"]:
            summary.append(f"не тронуты (свои файлы) {counts['other']}")
        if counts["failed"]:
            summary.append(f"не скачаны {counts['failed']}")
        if counts["dead"]:
            summary.append(f"пустые на сайте {counts['dead']}")
        if counts["merged"]:
            summary.append(f"собрано в общие файлы серий {counts['merged']}")
        self.say("Итог: " + ", ".join(summary))
        folder = found.folder / self.files[0].group if found.listing and self.files else found.folder
        series_id = "" if self.single else video_library._id_for(self.root, folder)   # a list's: its first set
        result = {"done": counts["done"], "whole": counts["whole"], "failed_files": counts["failed"] + counts["dead"],
                  "folder": str(folder), "series": series_id,
                  "stopped": bool(counts["stopped"] or self.stop_check()),
                  "states": {str(n): state for n, state in self.states.items()}}
        if self.single:
            result["card_id"] = self.card_id
        if counts["merged"]:
            result["merged"] = counts["merged"]
        if failures:
            result["fails"] = failures
        if (counts["failed"] or counts["dead"]) and not counts["done"] and not counts["whole"] and not result["stopped"]:
            result["failed"] = ("Сайт не отдаёт эти файлы: они пустые, и его плеер на странице их тоже не покажет — "
                                "поищите тайтл на другом сайте" if not counts["failed"] else
                                "Ни один файл не скачался")
            if counts["failed"] and len({item["why"] for item in failures}) == 1:
                result["failed"] += ": " + failures[0]["why"]
        return result
