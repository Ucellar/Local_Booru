"""Static MPEG-DASH manifest discovery and download for the video queue."""
from __future__ import annotations

import time
from contextlib import nullcontext

import requests

from core import video_hls
from core.video_stream_http import SafeSession


def _transport(session, origin: str):
    """An embedded player's resolver already bound its transport to the title's original site."""
    if getattr(session, "lb_public_media", False):
        return nullcontext(session)
    return SafeSession(session, origin)


def plan(session, url: str, referer: str, *, quality: str = "", stop=None) -> video_hls.Plan:
    """Read the MPD through its redirects; resolve relative segments against its final URL."""
    from core import video_dash_manifest
    if stop and stop():
        raise video_hls.StreamError("скачивание остановлено")
    headers = {"Referer": referer, "Accept": "application/dash+xml, application/xml;q=0.9, */*;q=0.5",
               "Accept-Encoding": "identity"}
    try:
        with _transport(session, referer or url) as guarded, \
                guarded.get(url, stream=True, timeout=video_hls.TIMEOUT, headers=headers) as response:
            chunks = video_hls.response_chunks(guarded, response, 64 * 1024, stop)
            if response.status_code != 200:
                raise video_hls.StreamError(f"сайт ответил {response.status_code} на запрос описания DASH")
            body = bytearray()
            for chunk in chunks:
                if stop and stop():
                    raise video_hls.StreamError("скачивание остановлено")
                if len(body) + len(chunk) > video_hls.MAX_PLAYLIST:
                    raise video_hls.StreamError("описание потока DASH слишком большое")
                body.extend(chunk)
            return video_dash_manifest.parse(bytes(body), response.url or url, quality)
    except requests.RequestException as exc:
        raise video_hls.StreamError("не удалось получить описание DASH с сайта") from exc


def download(session, remote, target, referer: str, *, known, quality: str, say, stop, label: str) -> str:
    from core import video_dash_fetch, video_download

    if remote.blocked:
        return video_download._file_error(remote, remote.blocked, say, label)
    if stop():
        return "stopped"
    started = time.monotonic()
    last = started
    initial_size = None

    def progress(done: int, total: int, size: int) -> None:
        nonlocal last, initial_size, started
        now = time.monotonic()
        if initial_size is None:
            initial_size, started = size, now
        if now - last >= video_download.METER_EVERY or done == total:
            last = now
            video_download._set_meter(name=remote.name, done=size, total=remote.size or 0,
                                      speed=int(max(0, size - initial_size) / max(0.001, now - started)))

    try:
        selected = known
        cap_text = str(quality or "").rstrip("p")
        cap = int(cap_text) if len(cap_text) <= 5 and cap_text.isascii() and cap_text.isdecimal() else 0
        if selected is None or (cap and selected.variant and selected.variant.height > cap):
            selected = plan(session, remote.url, referer, quality=quality, stop=stop)
        if selected.blocked:
            raise video_hls.StreamError(selected.blocked)
        remote.quality = selected.quality
        remote.size = selected.size
        audio = " со звуком" if selected.audio else ""
        say(f"{label}: скачиваю DASH{audio}" + (f", {selected.quality}" if selected.quality else ""))
        with _transport(session, referer or remote.url) as guarded:
            state = video_dash_fetch.fetch(guarded, selected, target, referer, stop=stop, progress=progress)
    except video_hls.StreamError as exc:
        if stop():
            return "stopped"
        return video_download._file_error(remote, exc, say, label)
    except (video_download.DownloadError, OSError) as exc:
        return video_download._file_error(remote, exc, say, label, local=True)
    if state == "done":
        say(f"{label}: готово — {video_download._mb(target.stat().st_size)}")
    return state
