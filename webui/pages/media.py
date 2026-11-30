"""Picture files for the pages: thumbnails (made once, kept in the thumbnail cache) and originals.

The pages ask for them as ``/media/<id>?v=<version>`` (``data.media_url``): the version is the file's md5, so
the browser may keep such an answer for good — another file of the same card, or another card under a number
used before, is another address.  An address without the version, or with an old one, is answered with the
current file and not kept (a page opened before the file changed, a link from elsewhere).
"""
from __future__ import annotations

import mimetypes
import os
import threading
from pathlib import Path
from urllib.parse import quote

from core.video_probe import VIDEO_MIME_TYPES
from webui import data
from webui.server import Request, Response

# Decoding a big picture takes a lot of memory: a page of 40 new thumbnails must not decode 40 at once.
_MAKING = threading.BoundedSemaphore(max(2, min(6, (os.cpu_count() or 4) // 2)))

KEEP = "private, max-age=31536000, immutable"     # an address with the current version: the same bytes for good
FRESH = "no-cache"                                 # no version or an old one: asked again every time

for _ext, _type in ((".webp", "image/webp"), (".avif", "image/avif"), (".jxl", "image/jxl"), *VIDEO_MIME_TYPES.items()):
    mimetypes.add_type(_type, _ext)


def register(router) -> None:
    router.add("GET", r"/thumb/(?P<id>\d+)", thumb)
    router.add("GET", r"/media/(?P<id>\d+)", media)
    router.add("GET", r"/poster/(?P<id>\d+)", poster)


def _cache(req: Request, version: str) -> str:
    return KEEP if version and req.arg("v") == version else FRESH


def thumb(req: Request) -> Response:
    return _picture(req, thumbnail=True)


POSTER_SIZE = 1280


def poster(req: Request) -> Response:
    """A large frame of a video (or a large preview of a picture) for the post page."""
    return _picture(req, thumbnail=False)


def _picture(req: Request, *, thumbnail: bool) -> Response:
    source, version = data.file_and_version_of(req.settings, int(req.params["id"]), picture=True)
    if source is None:
        return _placeholder("нет файла")
    headers = {"Cache-Control": _cache(req, version)}
    if isinstance(source, tuple):
        body, content_type = source
        return Response(200, body, content_type, headers)
    from core.image_safe import cached_thumbnail_path, card_thumbnail_size, safe_thumbnail_path
    size = card_thumbnail_size(req.settings) if thumbnail else (POSTER_SIZE, POSTER_SIZE)
    made = cached_thumbnail_path(source, *size) if thumbnail else None
    if not made:
        with _MAKING:
            made = safe_thumbnail_path(str(source), *size)
    if not made or not Path(made).is_file():
        return _placeholder("нет превью" if thumbnail else "нет кадра")
    return Response(200, content_type="image/jpeg", file=Path(made), headers=headers)


def media(req: Request) -> Response:
    path, version = data.file_and_version_of(req.settings, int(req.params["id"]))
    if path is None:
        return Response.not_found("Файла этой карточки нет на диске")
    ctype = mimetypes.guess_type(path.name)[0] or "application/octet-stream"
    headers = {"Cache-Control": _cache(req, version)}
    if req.arg("download"):
        headers["Content-Disposition"] = f"attachment; filename*=UTF-8''{quote(path.name)}"
    return Response(200, content_type=ctype, file=path, headers=headers)


def _placeholder(text: str) -> Response:
    from html import escape
    svg = ('<svg xmlns="http://www.w3.org/2000/svg" width="150" height="150" viewBox="0 0 150 150">'
           '<rect width="150" height="150" fill="#8884"/>'
           '<text x="75" y="80" font-family="sans-serif" font-size="13" text-anchor="middle" fill="#888">'
           f'{escape(text)}</text></svg>')
    return Response(200, svg.encode("utf-8"), "image/svg+xml", {"Cache-Control": "no-cache"})
