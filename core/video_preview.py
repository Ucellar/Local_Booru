"""On-demand previews for episodes in the video folder: made by two decoders of the run, kept in the thumbnail cache.

(v5.44.211) A page waits for its frame :data:`_WAIT` seconds; the frame goes on being made after that and lands in the
cache, and the page asks again (:func:`making` — the web page answers «still being made»).  Till then (5.44.199) a
decoder that had not finished in 3 s was killed: on a busy computer (a parser, downloads, a long episode in H.265) a
frame never came, and every page asked for it anew.  One decoder run is bounded by :data:`_DECODE`; the decoders are
two threads made once a run, not a thread for every asked frame; a frame already in the cache is given at once, never
behind the ones being made."""
from __future__ import annotations

from collections import OrderedDict
from concurrent.futures import Future, TimeoutError
from contextlib import suppress
import logging
import os
from pathlib import Path
import queue
import subprocess
import sys
import threading
import time

_LOG = logging.getLogger("local_booru.video")
_JOBS = 48                     # frames asked and not made yet, at most (more: «not now» — the page asks later)
_WAIT = 4.0                    # s a page waits for its frame (it is made on after that)
_DECODE = 45.0                 # s one decoder run may take (a seek in a long episode on a busy computer)
_QUEUED = 180.0                # s a frame may wait for a decoder: asked of a page long gone — let go, not «failed»
_RETRY = 15.0
_FAILURES = 256
_SEEK_FRAMES = 480
_LINEAR_FRAMES = 120
_DECODERS = 2
_lock = threading.Lock()
_queue: "queue.Queue | None" = None
_pending: dict[tuple, Future] = {}
_failed: OrderedDict[Path, float] = OrderedDict()


def _decoders() -> "queue.Queue":
    """The queue of the two decoders of the run (rule 4: made once, not for every frame).  Their threads do not hold
    the program's exit (a pool of ``concurrent.futures`` would make every frame asked before it first)."""
    global _queue
    with _lock:
        if _queue is None:
            _queue = queue.Queue()
            for n in range(_DECODERS):
                threading.Thread(target=_decoder, args=(_queue,), daemon=True, name=f"episode-preview-{n + 1}").start()
        return _queue


def _decoder(jobs: "queue.Queue") -> None:
    while True:
        _make(*jobs.get())


def _out(source: str, width: int, height: int, index: int | None, slides: int) -> Path:
    from core.image_safe import _cache_name
    out = _cache_name(Path(source), width, height)
    if index is not None:
        out = out.with_name(f"{out.stem}-slide{index}of{slides}.jpg")
    return out


def _cached(source: str, out: Path) -> Path | None:
    from core.image_safe import _TOUCH_EVERY, _remember_thumb_source
    try:
        st = out.stat()
    except OSError:
        return None
    if st.st_size <= 0:
        return None
    if time.time() - st.st_mtime > _TOUCH_EVERY:
        with suppress(OSError):
            out.touch()
    _remember_thumb_source(out, Path(source))
    return out


def picture(source: str, width: int, height: int, index: int | None, slides: int) -> Path | None:
    """The frame from the cache, or made within :data:`_WAIT`; None — not made (yet: :func:`making`, or it cannot
    be: the video gives no picture there — asked again after :data:`_RETRY`)."""
    key = (os.path.abspath(source), width, height, index, slides)
    out = _out(*key)
    kept = _cached(key[0], out)
    if kept is not None:
        return kept
    with _lock:
        if _failed.get(out, 0) > time.monotonic():
            return None
        job = _pending.get(key)
        if job is None:
            if len(_pending) >= _JOBS:
                return None
            job = _pending[key] = Future()
            fresh = True
        else:
            fresh = False
    if fresh:
        _decoders().put((job, key, out, time.monotonic() + _QUEUED))
    try:
        return job.result(timeout=_WAIT)
    except TimeoutError:
        return None


def making(source: str, width: int, height: int, index: int | None, slides: int) -> bool:
    """The frame is being made (or waits for a decoder): the page may ask for it again in a moment."""
    with _lock:
        return (os.path.abspath(source), width, height, index, slides) in _pending


def _make(job: Future, key: tuple, out: Path, deadline: float) -> None:
    result = None
    try:
        if time.monotonic() <= deadline:
            result = _cached(key[0], out) or _decode(key, out)
    except Exception as exc:
        _LOG.debug("episode preview failed: %s", exc)
    finally:
        with _lock:
            _pending.pop(key, None)
        job.set_result(result)


def _decode(key: tuple, out: Path) -> Path | None:
    from core.image_safe import _remember_thumb_source, _temp_name, swap_in
    source, width, height, index, slides = key
    path = Path(source)
    tmp = _temp_name(out)
    started = time.monotonic()
    try:
        if _run_decoder(path, tmp, width, height, index, slides) and tmp.stat().st_size and swap_in(tmp, out):
            _remember_thumb_source(out, path)
            spent = time.monotonic() - started
            if spent > _WAIT:
                _LOG.info("episode preview of %s made in %.1f s", path.name, spent)
            return out
    except (OSError, subprocess.SubprocessError) as exc:
        _LOG.info("video preview of %s stopped: %s", path.name, exc)
    finally:
        with suppress(OSError):
            tmp.unlink(missing_ok=True)
    with _lock:
        _failed[out] = time.monotonic() + _RETRY
        _failed.move_to_end(out)
        while len(_failed) > _FAILURES:
            _failed.popitem(last=False)
    return None


def _run_decoder(path: Path, tmp: Path, width: int, height: int, index: int | None, slides: int) -> bool:
    if getattr(sys, "frozen", False):
        command = [sys.executable, "--episode-preview"]
        source = None
    else:
        from core.started_code import read_bytes

        # Use the running program's source snapshot if an update was copied in behind it.
        source = read_bytes(__file__)
        command = [sys.executable, "-I", "-c",
                   "import sys; exec(compile(sys.stdin.buffer.read(), '<episode-preview>', 'exec'))"]
    command += [str(path), str(tmp), str(width), str(height), str(-1 if index is None else index), str(slides)]
    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0) | getattr(subprocess, "BELOW_NORMAL_PRIORITY_CLASS", 0)
    result = subprocess.run(command, input=source, stdin=subprocess.DEVNULL if source is None else None,
                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=_DECODE,
                            creationflags=flags)
    return result.returncode == 0


def _frame(container, stream, index: int, slides: int, *, seek: bool):
    rate = stream.average_rate or stream.guessed_rate
    base = stream.time_base
    duration = float(stream.duration * base) if stream.duration and base else float(container.duration or 0) / 1e6
    count = stream.frames or (int(duration * rate + 0.5) if duration and rate else 0)
    if index >= 0 and count <= slides * 2:
        return None
    number = int(count * (index + 1) / (slides + 1)) if index >= 0 else count // 20
    if not number or not rate or not base:
        return next(container.decode(stream), None) if index < 0 else None
    start = stream.start_time or 0
    target = start + int(number / rate / base)
    try:
        if seek:
            container.seek(target, stream=stream, backward=True, any_frame=False)
        elif number > _LINEAR_FRAMES:
            return None
        limit = _SEEK_FRAMES if seek else _LINEAR_FRAMES
        for n, frame in enumerate(container.decode(stream)):
            if (frame.pts is not None and frame.pts >= target) or (not seek and n == number):
                return frame
            if n >= limit:
                break
    except (ValueError, OSError):
        pass
    return None


def decode(path: str, output: str, width: str, height: str, index: str, slides: str) -> int:
    """Subprocess entry point. Decode one preview with a single codec thread."""
    import av
    from PIL import Image

    width, height, index, slides = int(width), int(height), int(index), int(slides)
    # The supplied file object needs no FFmpeg protocol, including when the media contains a playlist.
    options = {"protocol_whitelist": "pipe", "max_pixels": "40000000",
               "probesize": "2000000", "analyzeduration": "2000000"}

    def read(*, seek: bool):
        with open(path, "rb") as source, av.open(source, options=options) as container:
            stream = next((s for s in container.streams.video if not s.disposition & s.disposition.attached_pic), None)
            if stream is None:
                return None
            stream.thread_count = 1
            stream.codec_context.options = {"max_pixels": "40000000"}
            if not seek and index < 0:
                return next(container.decode(stream), None)
            return _frame(container, stream, index, slides, seek=seek)

    try:
        frame = read(seek=True)
        if frame is None:
            frame = read(seek=False)
        if frame is None:
            return 1
        # PyAV gives the display matrix's counterclockwise rotation.
        turn = int(round(-(getattr(frame, "rotation", 0) or 0) / 90.0)) % 4 * 90
        if turn in (90, 270):
            width, height = height, width
        scale = min(width / frame.width, height / frame.height, 1.0)
        frame = frame.reformat(width=max(1, round(frame.width * scale)), height=max(1, round(frame.height * scale)),
                               format="rgb24")
        picture = frame.to_image()
        if turn:
            picture = picture.transpose({90: Image.Transpose.ROTATE_270, 180: Image.Transpose.ROTATE_180,
                                         270: Image.Transpose.ROTATE_90}[turn])
        picture.save(output, "JPEG", quality=94 if index < 0 else 88, optimize=True)
        return 0
    except (OSError, ValueError):
        return 1


if __name__ == "__main__":
    sys.exit(decode(*sys.argv[1:]))
