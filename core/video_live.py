"""Record complete HLS media segments from a sliding playlist until Stop or ENDLIST."""
from __future__ import annotations

import tempfile
import time
from pathlib import Path

from core import download_telemetry, video_hls

MAX_IDLE_POLLS = 30
PLAYLIST_TRIES = 3


def poll_interval(media) -> float:
    duration = media.target_duration or max((s.duration for s in media.segments), default=4)
    return min(15.0, max(0.5, duration / 2))


def _wait(seconds: float, stop) -> None:
    deadline = time.monotonic() + seconds
    while not stop():
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            break
        time.sleep(min(remaining, 0.2))


def _snapshot(session, address, referer, stop):
    for attempt in range(1, PLAYLIST_TRIES + 1):
        if stop():
            return None
        try:
            text, base = video_hls.playlist_text(session, address, referer)
        except video_hls.StreamError:
            if stop():
                return None
            if attempt == PLAYLIST_TRIES:
                raise
            _wait(attempt, stop)
            continue
        if video_hls.is_master(text):
            raise video_hls.StreamError("вместо списка частей эфира сайт прислал список качеств")
        media = video_hls.parse_media(text, base)
        checked = video_hls._check(video_hls.Plan(media=media))
        if checked.blocked:
            raise video_hls.StreamError(checked.blocked)
        return media


def record(session, plan, target: Path, referer: str, *, stop, pause_wait, progress, say) -> str:
    """Publish the recording on Stop/ENDLIST. A pause waits and then asks for the current window.

    The sequence cursor uses constant memory and counts a part only after its entire plaintext was written.
    Each recording gets its own staging file, separate from VOD resume data and earlier interrupted recordings.
    """
    from core.video_download import _rename

    if plan.audio or plan.blocked:
        raise video_hls.StreamError(plan.blocked or "у прямого эфира отдельная звуковая дорожка")
    next_sequence = None
    count = idle = 0
    header = None
    complete_size = 0
    key_cache = {}
    staging = tempfile.NamedTemporaryFile(mode="wb", prefix=target.stem[:32] + "-", suffix=".live.part",
                                          dir=target.parent, delete=False)
    part = Path(staging.name)
    try:
        with staging as out:
            while True:
                if stop():
                    if pause_wait is None or not pause_wait():
                        break
                    idle = 0
                window = _snapshot(session, plan.media.url, referer, stop)
                if window is None:
                    continue
                if window.mp4 != plan.media.mp4 or (count and window.init != header):
                    raise video_hls.StreamError("у частей эфира разные заголовки — в один файл они не складываются")
                if next_sequence is None:
                    next_sequence = window.sequence
                if window.sequence > next_sequence:
                    say(f"Окно эфира сдвинулось. Пропущено частей: {window.sequence - next_sequence}")
                    next_sequence = window.sequence
                before = count
                interrupted = False
                for offset in range(max(0, next_sequence - window.sequence), len(window.segments)):
                    piece = window.segments[offset]
                    if not count and window.init is not None:
                        head = video_hls.fetch_piece(session, window, window.init, referer, stop, key_cache)
                        if head is None:
                            interrupted = True
                            break
                    data = video_hls.fetch_piece(session, window, piece, referer, stop, key_cache)
                    if data is None:
                        interrupted = True
                        break
                    if not count and window.init is not None:
                        download_telemetry.record(disk=out.write(head))
                        del head
                    download_telemetry.record(disk=out.write(data))
                    del data
                    out.flush()
                    complete_size = out.tell()
                    count += 1
                    header = window.init
                    next_sequence = window.sequence + offset + 1
                    progress(count, 0, complete_size)
                if interrupted or stop():
                    continue
                if window.ended:
                    break
                idle = idle + 1 if before == count else 0
                if idle >= MAX_IDLE_POLLS:
                    raise video_hls.StreamError("плейлист эфира перестал обновляться")
                _wait(poll_interval(window), stop)
        if not count:
            if stop():
                return "stopped"
            raise video_hls.StreamError("эфир закончился до получения первой полной части")
        _rename(part, target)
        return "done"
    except (OSError, video_hls.StreamError):
        if complete_size:
            # Only disclose the recovery file after reducing it to its last complete segment on disk.
            with part.open("r+b") as saved:
                saved.truncate(complete_size)
            say(f"Запись до обрыва сохранена в {part.name}")
        raise
    finally:
        if not complete_size:
            part.unlink(missing_ok=True)
