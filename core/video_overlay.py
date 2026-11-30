"""(v5.44.208) What is burned into a picture that another encode of the same episode has not: a studio's logo, a
watermark, hardsubs.  Two releases of one episode in one size were equal for ``video_merge`` unless the video stream
said HARDSUB/WATERMARK itself (sites never say it) or one had 35 % more bitrate — the picture with a voice-over
studio's logo in the corner could stay over a clean one (docs/memory/todo.md, 23.11.2026).

Each file is looked at once (:func:`look`, kept beside the prints in ``.lb/prints``): ``SAMPLES`` key frames spread
over the episode, each one's brightness made ``WIDTH`` × ``HEIGHT``, its gradients summed in cells of ``CELL`` pixels:

* **steady** — the gradients summed with their signs: what moves (the episode itself) cancels out over many frames, a
  thing that stands still on the picture (a logo, a watermark, a channel's mark) adds up;
* **busy** — the gradients' strength: lines of hardsubs come and go but are there in many frames at the same place.

:func:`dirtier` compares two looks of pictures of the same size: the cells where one has a steady thing the other has
not, or is much busier than the other after the two are made equal overall (one encode sharper than the other
everywhere is not a mark).  Nothing here decides: ``video_merge`` keeps the cleaner picture of a size, and an MKV's
picture that is dirtier than a new one of its size is replaced (the same cut is checked there as for any replacement).
"""
from __future__ import annotations

import logging
from dataclasses import dataclass
from pathlib import Path

_LOG = logging.getLogger("local_booru.video")

VERSION = 1                 # how a look is made; kept looks of another way are made anew
SAMPLES = 64                # key frames looked at, spread over the episode
FROM, TO = 0.06, 0.94       # … between these parts of its length
WIDTH, HEIGHT = 320, 180    # each frame's brightness at this size (any picture of 16:9, others stretched alike)
CELL = 8                    # pixels of a cell
STEADY_ABS = 7.0            # a steady cell: the summed gradient this much stronger than the other picture's …
STEADY_TIMES = 2.5          # … and this many times
BUSY_TIMES = 2.2            # a busy cell: this many times the other's strength (after the two are made equal) …
BUSY_ABS = 9.0              # … and this much more
MIN_CELLS = 2               # a mark is at least this many cells (one is a flicker of the encoding)
MIN_FRAMES = 12             # fewer key frames found: no look (too short, unreadable)


@dataclass
class Look:
    steady: object          # numpy float32 (rows × columns): |mean signed gradient| of each cell
    busy: object            # numpy float32: mean gradient strength of each cell
    frames: int


def look(path: Path, *, stop=None, cache: Path | None = None) -> Look | None:
    """The look of a file's picture (None: not enough key frames read); kept in ``cache`` by the file's size and time."""
    import numpy as np
    path = Path(path)
    stat = path.stat()
    key = f"{VERSION}:{stat.st_size}:{stat.st_mtime_ns}"
    if cache is not None and cache.is_file():
        try:
            with np.load(cache) as kept:
                if str(kept["key"]) == key:
                    return Look(kept["steady"], kept["busy"], int(kept["frames"]))
        except Exception as exc:  # noqa: BLE001 - a cut-short or foreign file (BadZipFile, EOFError …): made anew
            _LOG.info("overlay look of %s not read from %s: %s: %s", path.name, cache, type(exc).__name__, exc)
    found = _measure(path, stop=stop)
    if found is not None and cache is not None:
        from core.video_merge import save_kept
        save_kept(cache, key=key, steady=found.steady, busy=found.busy, frames=found.frames)
    return found


def _measure(path: Path, *, stop=None) -> Look | None:
    import av
    import numpy as np
    from core.video_merge import MergeError
    rows, columns = (HEIGHT - 1) // CELL, (WIDTH - 1) // CELL
    signed_x = np.zeros((HEIGHT - 1, WIDTH - 1), dtype=np.float64)
    signed_y = np.zeros_like(signed_x)
    strength = np.zeros_like(signed_x)
    frames = 0
    seen: set = set()
    try:
        with av.open(str(path)) as box:
            if not box.streams.video:
                return None
            stream = box.streams.video[0]
            stream.thread_type = "AUTO"
            stream.codec_context.skip_frame = "NONKEY"
            seconds = float(stream.duration * stream.time_base) if stream.duration else \
                float(box.duration / av.time_base) if box.duration else 0.0
            if seconds <= 0:
                return None
            start = float(stream.start_time * stream.time_base) if stream.start_time else 0.0
            for n in range(SAMPLES):
                if stop is not None and stop():
                    raise MergeError("остановлено")
                at = start + seconds * (FROM + (TO - FROM) * n / max(1, SAMPLES - 1))
                try:
                    box.seek(int(at / stream.time_base), stream=stream)
                    frame = next(box.decode(stream), None)
                except (av.FFmpegError, StopIteration):
                    continue
                if frame is None or frame.time is None or round(frame.time, 3) in seen:
                    continue            # long gaps between key frames: the same one again
                seen.add(round(frame.time, 3))
                grey = frame.to_ndarray(format="gray", width=WIDTH, height=HEIGHT).astype(np.float32)
                dx = np.diff(grey, axis=1)[:-1, :]
                dy = np.diff(grey, axis=0)[:, :-1]
                signed_x += dx
                signed_y += dy
                strength += np.abs(dx) + np.abs(dy)
                frames += 1
    except av.FFmpegError as exc:
        _LOG.info("overlay look of %s: %s", path.name, exc)
        return None
    if frames < MIN_FRAMES:
        return None

    def cells(values):
        cut = values[:rows * CELL, :columns * CELL]
        return cut.reshape(rows, CELL, columns, CELL).mean(axis=(1, 3)).astype(np.float32)

    steady = cells((np.abs(signed_x) + np.abs(signed_y)) / frames)
    busy = cells(strength / frames)
    return Look(steady, busy, frames)


def marked_cells(one: Look, other: Look):
    """The cells where ``one`` carries something ``other`` has not (numpy bool, rows × columns)."""
    import numpy as np
    steady = (one.steady - other.steady > STEADY_ABS) & (one.steady > STEADY_TIMES * other.steady)
    # one encode sharper or brighter than the other everywhere: the two are made equal by their middle cell's ratio
    ratio = float(np.median((one.busy + 1.0) / (other.busy + 1.0)))
    level = other.busy * ratio
    busy = (one.busy > BUSY_TIMES * level) & (one.busy - level > BUSY_ABS)
    return steady | busy


def dirtier(one: Look | None, other: Look | None) -> int:
    """1: ``one`` has a mark ``other`` has not, and not the other way; -1: the other way; 0: no telling (no look, both
    clean, both marked)."""
    if one is None or other is None or one.steady.shape != other.steady.shape:
        return 0
    mine = int(marked_cells(one, other).sum()) >= MIN_CELLS
    theirs = int(marked_cells(other, one).sum()) >= MIN_CELLS
    return int(mine) - int(theirs)


def where(one: Look, other: Look) -> str:
    """Where on the picture ``one``'s mark is, in words (for the journal)."""
    import numpy as np
    marked = marked_cells(one, other)
    if not marked.any():
        return ""
    rows, columns = np.nonzero(marked)
    vertical = ("сверху", "посередине", "снизу")[min(2, int(3 * rows.mean() / marked.shape[0]))]
    side = ("слева", "в центре", "справа")[min(2, int(3 * columns.mean() / marked.shape[1]))]
    return f"{vertical} {side}"
