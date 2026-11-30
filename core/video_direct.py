"""Identify direct download links from the headers of the same response used to discover a video page."""
from __future__ import annotations

import hashlib
from dataclasses import dataclass
from email.message import Message
from html import escape
from pathlib import Path, PurePosixPath
from urllib.parse import unquote, urldefrag, urlsplit

from core.video_probe import VIDEO_EXTS


_FORMATS = {
    "video/mp4": ".mp4", "video/webm": ".webm", "video/x-matroska": ".mkv", "video/quicktime": ".mov",
    "video/x-msvideo": ".avi", "video/mp2t": ".ts", "video/mpeg": ".mpeg", "video/ogg": ".ogv",
    "video/x-m4v": ".m4v", "video/x-flv": ".flv", "video/x-ms-wmv": ".wmv", "video/3gpp": ".3gp",
    "audio/mpeg": ".mp3", "audio/mp4": ".m4a", "audio/ogg": ".ogg", "audio/opus": ".opus",
    "audio/flac": ".flac", "audio/x-flac": ".flac", "audio/wav": ".wav", "audio/x-wav": ".wav",
    "audio/webm": ".webm", "audio/aac": ".aac", "audio/x-matroska": ".mka",
    "application/vnd.apple.mpegurl": ".m3u8", "application/x-mpegurl": ".m3u8",
    "application/mpegurl": ".m3u8", "audio/mpegurl": ".m3u8", "audio/x-mpegurl": ".m3u8",
    "application/dash+xml": ".mpd",
}
_AUDIO = {".mp3", ".m4a", ".ogg", ".opus", ".flac", ".wav", ".aac", ".mka"}
_PLAYLIST = {".m3u8": "hls", ".mpd": "dash"}
_EXTENSIONS = VIDEO_EXTS | _AUDIO | _PLAYLIST.keys()


def _leaf(name: str) -> str:
    return PurePosixPath(name.replace("\\", "/")).name


@dataclass
class MediaLink:
    name: str
    ext: str
    kind: str
    size: int
    direct_reason: str = ""

    def found(self, address: str, root: Path, say, stop):
        from core import video_download as D
        from core.video_meta_import import SavedPage
        path = PurePosixPath(self.name)
        title = path.stem if path.suffix.lower() in _EXTENSIONS | {".php", ".asp", ".aspx"} else self.name
        title = D.safe_name(title, D.TITLE_MAX) or "Медиафайл"
        name = D.safe_name(title + (".mp4" if self.ext in _PLAYLIST else self.ext), keep_ext=True)
        # Many unrelated CDNs use "video.mp4" or "master.m3u8"; even two queued before the first writes must differ.
        address = urldefrag(address).url
        identity = hashlib.sha256(address.encode("utf-8")).hexdigest()[:12]
        folder = root / f"{title} [{identity}]"
        public = address if D.restorable_address(address) else ""
        parsed = urlsplit(address)
        page = SavedPage(html=f"<title>{escape(title)}</title>", url=public, origin="прямая ссылка",
                         media_origin=f"{parsed.scheme}://{parsed.netloc}/")
        stream = _PLAYLIST.get(self.ext, "")
        # Reopen the entered address to renew redirect cookies/signatures. Each playlist reader resolves its
        # relative links against the final response URL, even when the CDN changes between requests.
        file = D.Remote(address, name=name, title=title, kind=self.kind, stream=stream,
                        size=0 if stream else self.size)
        file.direct_reason = self.direct_reason
        found = D.Found(page=page, title=title, folder=folder, files=[file], new_folder=not folder.is_dir())
        if stream:
            D.complete(found, lambda message: say(D.failure_text(message)), stop)
            file.blocked = D.failure_text(file.blocked)
        else:
            D._look_at_folder(folder, found.files)
        return found


def from_response(answer, address: str) -> MediaLink | None:
    """Recognize a successful HTTP media response without reading any of a potentially huge file."""
    if not 200 <= answer.status_code < 300:
        return None
    ctype = answer.headers.get("Content-Type", "").partition(";")[0].strip().lower()
    disposition = Message()
    disposition["Content-Disposition"] = answer.headers.get("Content-Disposition", "")
    attachment = _leaf(disposition.get_filename() or "")
    origin = urlsplit(address)
    original_name = _leaf(unquote(origin.path))
    redirected_name = _leaf(unquote(urlsplit(answer.url).path))
    suffixes = (PurePosixPath(name).suffix.lower() for name in (attachment, redirected_name, original_name))
    ext = next((suffix for suffix in suffixes if suffix in _EXTENSIONS), "")
    detected = _FORMATS.get(ctype, "")
    if detected:
        # Preserve a compatible suffix, e.g. m4v for video/mp4, rather than treating a redirect's .php as its type.
        if (ext, detected) not in {(".m4v", ".mp4"), (".opus", ".ogg"), (".mpg", ".mpeg")}:
            ext = detected
    elif ctype and not ctype.startswith(("audio/", "video/")):
        neutral = ctype in ("application/octet-stream", "binary/octet-stream", "application/force-download")
        text_manifest = ext in _PLAYLIST and ctype in ("text/plain", "text/xml", "application/xml")
        if not (neutral or text_manifest):
            return None
    if not ext:
        return None
    # CDN filenames can change each time the same stable link is opened. A retry uses the same local name.
    name = attachment or original_name or origin.hostname or "Медиафайл"
    length = answer.headers.get("Content-Length", "")
    if answer.status_code == 206:
        length = answer.headers.get("Content-Range", "").rpartition("/")[2]
    if answer.headers.get("Content-Encoding", "").lower() not in ("", "identity"):
        length = ""
    size = int(length) if length.isascii() and length.isdigit() and len(length) < 20 else 0
    kind = "audio" if ext in _AUDIO or (ctype.startswith("audio/") and ext not in _PLAYLIST) else "video"
    return MediaLink(name, ext, kind, size)
