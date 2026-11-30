"""Where an episode's opening and ending are (v5.43): «Пропустить опенинг» / «Пропустить эндинг» on the series page,
their stretches marked on the player's bar.

The owner asked for it (31.10.2026): the buttons as anime sites have them — the opening's on the left, the ending's on
the right, shown only while it plays; the stretches on the bar in the look's colour; only for series.

**Found by the sound, episode against episode** (:func:`find_series`): an opening and an ending are the same song in
every episode, the rest is not.  Each episode's sound is a row of 32-bit prints (``sound_prints``: 8 kHz, a print
every 64 ms — the signs of the energy's change between 33 bands from 300 Hz to 2 kHz, from one moment to the next, as
music recognisers make them; the same song gives the same prints whatever is laid over it lightly).  Two episodes
are compared (:func:`common`): prints that are exactly alike vote for a shift between them; along each shift with
many votes the prints are compared bit by bit (2-second average under ``MAX_BER``), and a stretch alike for
``MIN_LEN`` to ``MAX_LEN`` seconds is one they have in common.  An episode is compared with up to ``PEERS`` others of
other episode numbers. Only matching portions in corresponding parts of distinct episodes qualify. A recurring
prologue and visually confirmed footage replayed from the preceding episode can be marked separately before the OP.
Ambiguous songs and unmatched portions of the timeline remain unmarked.

**And by the picture** (:func:`picture_common`): a studio may lay something over the song (AniStar's «Фрирен» —
the ending's sound is not alike from episode to episode, its picture is), so the key frames of two episodes are
matched too (``video_merge``'s prints and anchors): a run of one shift for ``MIN_LEN`` seconds is a stretch in common,
its ends made exact frame by frame (``_edges``).  The stretches of both are taken together.

**YummyAnime's own times** (``hint``) — given by its people for a part of the episodes and players, to the second, now
and then wrong (an opening «from 0» in an episode without one) — are taken only for what the sound did not find
(v5.44.221: one kind at a time, never crossing what it found); (v5.44.222) only when as long as the songs the sound
found in the series (``_plausible``), and first of all as the place to look: a song only one peer has, near the
site's time, is that kind (``choose``'s ``hint``: in a long series the opening changes every dozen episodes, and the
episode on the border has one peer of its song).

Kept in the series folder: ``.lb/skips.json`` (by the episode's path, size and time: a file changed is looked at
again; (v5.44.222) with the stretches measured — ``rows`` — so that a new ``VERSION`` of ``choose`` classifies them
again at once; an episode measured otherwise shows what was found before, ``was``, until looked at again), the prints
of the sound — ``.lb/sound/`` (the library skips the folder ``.lb``).  The background duty ``skips`` looks at a few
series a round (``background_round``) — only while nobody is at the computer; the page asks :func:`skips_of`.
"""
from __future__ import annotations

import copy
import hashlib
import json
import logging
import math
import threading
import time
from pathlib import Path

_LOG = logging.getLogger("local_booru.video")

RATE = 8000                  # the sound is looked at in 8 kHz mono
WINDOW = 2048                # samples of one look (0.256 s)
HOP = 512                    # samples between looks: a print every 64 ms
BANDS = 33                   # 300 Hz … 2 kHz, the same width on a log scale: 32 bits a print
LOW, HIGH = 300.0, 2000.0
MAX_BER = 0.33               # bits of 32 two prints of the same music may differ by, on a 2-second average
MIN_LEN = 25.0               # seconds a stretch in common needs (a jingle is shorter, a song is longer)
MAX_LEN = 200.0              # … at most (more: the same episode, another voice-over of it)
VOTES = 25                   # prints exactly alike a shift needs to be looked along
COMMON_VALUE = 60            # a print found this often in an episode tells nothing (silence, a held note)
PEERS = 4                    # other episodes an episode is compared with
SUPPORT = 2                  # of them that must have the stretch (1 when the series has two episodes)
OPENING_IN = 0.35            # the opening begins in this share of the episode
ENDING_FROM = 0.55           # the ending begins after this share
SMOOTH = 32                  # prints in the bit error average (~2 s)
CHUNK = 2048                 # looks put through the FFT at once (~2 min of sound, ~35 MB)
THREADS = 1                  # the decoder's threads: the work goes on in the background, the computer is the
                             # person's.  (v5.44.151; was 4) Measured on the owner's computer, three episodes of 12
                             # minutes: 45.5 s and 1.25 processors with four, 51.9 s and 1.06 with one — the making of
                             # prints, not the decoder, takes the time; one more thread bought nothing
SAME_SHIFT = 2.0             # seconds two stretches of one peer may be apart in shift and still be one song
PRINTS_VERSION = 1
VERSION = 8                  # (v5.44.221) 6: the sound heard alike by three peers, the stretch as wide as its peers saw;
                             # (v5.44.222) 7: one peer is enough near YummyAnime's time, the measured stretches kept
                             # (v5.44.232) 8: the last episode's scenes that follow the opening are a recap too
AFTER_SONG = 12.0            # (v5.44.232) seconds between the opening's end and the recap that follows it at most
MEASURED = 1                 # (v5.44.222) how ``find_series`` measures the stretches: an episode measured so keeps them
                             # (``rows``), and a new ``VERSION`` of ``choose`` alone classifies them again at once —
                             # without reading its file again, while the person watches
KEEP_BOTH_FROM = 6           # (v5.44.222) an episode of a note of this version or later with its opening and ending found
                             # keeps them as they are (this ``choose`` only adds a kind found nowhere; measured the same
                             # way since 6) — raise it when a new ``choose`` changes what was found
HEARD_NEED = 3               # (v5.44.221) peers that must hear a stretch alike when their pictures do not confirm it
HINT_NEAR = 30.0             # (v5.44.222) seconds around YummyAnime's time a stretch of one peer may be taken in
HINT_SLACK = 20.0            # (v5.44.222) seconds YummyAnime's time may differ in length from the series' found ones
NOW_AHEAD = 3                # (v5.44.225) episodes looked at from the one the person has opened: it and the next two
NOW_FOR = 3 * 3600.0         # seconds an opened episode is remembered (``opened``)
NOTE = "skips.json"
_LOCK = threading.Lock()


def available() -> bool:
    try:
        import av  # noqa: F401
        import numpy  # noqa: F401 - the prints are numpy arrays
    except ImportError:
        return False
    return True


# ── prints of the sound ──────────────────────────────────────────────────────────────
def _bands():
    import numpy as np
    freqs = np.fft.rfftfreq(WINDOW, 1 / RATE)
    edges = np.geomspace(LOW, HIGH, BANDS + 1)
    return [(int(np.searchsorted(freqs, edges[k])), max(int(np.searchsorted(freqs, edges[k + 1])),
                                                         int(np.searchsorted(freqs, edges[k])) + 1))
            for k in range(BANDS)]


def _check(stop) -> None:
    if stop is not None and stop():
        raise InterruptedError


class _SoundPrints:
    """A bounded piece of decoded sound, with the overlap and last energy kept between pieces."""
    def __init__(self, stop=None):
        import numpy as np
        self.stop = stop
        self.pieces, self.prints = [], []
        self.samples = self.count = 0
        self.previous = None
        self.window, self.bands = np.hanning(WINDOW).astype(np.float32), _bands()
        self.weights = (1 << np.arange(31, -1, -1, dtype=np.uint64)).astype(np.uint64)

    def add(self, samples) -> None:
        import numpy as np
        _check(self.stop)
        samples = np.ascontiguousarray(samples, dtype=np.float32)
        for at in range(0, len(samples), CHUNK * HOP):
            piece = samples[at:at + CHUNK * HOP]
            self.pieces.append(piece)
            self.samples += len(piece)
            if self.samples >= CHUNK * HOP + WINDOW - HOP:
                self._take()

    def _take(self) -> None:
        import numpy as np
        _check(self.stop)
        if self.samples < WINDOW:
            return
        samples = np.concatenate(self.pieces)
        count = (len(samples) - WINDOW) // HOP + 1
        frames = np.lib.stride_tricks.as_strided(samples, shape=(count, WINDOW),
                                                strides=(samples.strides[0] * HOP, samples.strides[0]))
        for at in range(0, count, CHUNK):
            _check(self.stop)
            spectrum = np.abs(np.fft.rfft(frames[at:at + CHUNK] * self.window, axis=1)) ** 2
            # The old full-track buffer was float64, even when FFT returns complex64 (NumPy 2).
            energy = np.stack([spectrum[:, a:b].sum(1) for a, b in self.bands], axis=1).astype(np.float64)
            across = energy[:, :-1] - energy[:, 1:]
            if self.previous is not None:
                across = np.concatenate([self.previous[None, :], across])
            bits = (across[1:] - across[:-1]) > 0
            self.prints.append((bits.astype(np.uint64) @ self.weights).astype(np.uint32))
            self.previous = across[-1].copy()
        self.count += count
        tail = samples[count * HOP:].copy()
        self.pieces, self.samples = [tail], len(tail)

    def finish(self):
        import numpy as np
        self._take()
        _check(self.stop)
        return np.concatenate(self.prints) if self.count >= 3 else np.zeros(0, dtype=np.uint32)


def prints_from(samples, *, stop=None):
    """32-bit prints of 8 kHz mono samples: same windows across bounded pieces, one per ``HOP``."""
    maker = _SoundPrints(stop)
    maker.add(samples)
    return maker.finish()


def sound_prints(path: Path, *, stop=None, cache: Path | None = None):
    """(the time of the first print on the file's clock, the prints) of a file's first sound track."""
    import av
    import numpy as np
    _check(stop)
    path = Path(path)
    stat = path.stat()
    key = f"{stat.st_size}-{int(stat.st_mtime)}-{PRINTS_VERSION}"
    if cache is not None and cache.is_file():
        try:
            with np.load(cache) as kept:
                if str(kept["key"]) == key:
                    return float(kept["start"]), kept["prints"]
        except Exception as exc:   # noqa: BLE001 - a cut-short or foreign file (BadZipFile, EOFError …): made anew
            _LOG.info("sound prints of %s not read: %s: %s", path.name, type(exc).__name__, exc)
    maker, start = _SoundPrints(stop), None
    with av.open(str(path)) as box:
        if not box.streams.audio:
            return 0.0, np.zeros(0, dtype=np.uint32)
        stream = box.streams.audio[0]
        stream.thread_count = THREADS
        resampler = av.AudioResampler(format="flt", layout="mono", rate=RATE)
        for frame in box.decode(stream):
            _check(stop)
            if start is None and frame.time is not None:
                start = float(frame.time)
            for out in resampler.resample(frame):
                maker.add(out.to_ndarray().reshape(-1))
    prints = maker.finish()
    start = (start or 0.0) + WINDOW / 2 / RATE
    if cache is not None:
        from core.video_merge import save_kept
        _check(stop)
        save_kept(cache, key=key, start=start, prints=prints)
    return start, prints


# ── what two episodes have in common ─────────────────────────────────────────────────
_POP = None


def _popcount(values):
    import numpy as np
    global _POP
    if _POP is None:
        _POP = np.array([bin(k).count("1") for k in range(1 << 16)], dtype=np.uint8)
    values = values.astype(np.uint32)
    return _POP[values & 0xFFFF] + _POP[values >> 16]


def _partial_shifts(a, b, stop):
    """Propose shifts using 16 bits across two times; only full 32-bit comparisons accept a run."""
    import numpy as np
    # Two 8-bit subsets separated in time survive small encoding or frame-clock differences.
    # Cap each key's frequency and each batch's expansion even for silence or repeated noise.
    votes = np.zeros(len(a) + len(b), dtype=np.int32)
    for first, second in ((0x11111111, 0x44444444), (0x22222222, 0x88888888)):
        _check(stop)
        keys = (b[:-4] & first) | (b[4:] & second)
        order = np.argsort(keys, kind="stable")
        sorted_keys = keys[order]
        for start in range(0, len(a) - 4, 1024):
            _check(stop)
            at = np.arange(start, min(start + 1024, len(a) - 4), 2)
            key = (a[at] & first) | (a[at + 4] & second)
            lo = np.searchsorted(sorted_keys, key)
            count = np.searchsorted(sorted_keys, key, side="right") - lo
            keep = (count > 0) & (count <= COMMON_VALUE)
            at, lo, count = at[keep], lo[keep], count[keep]
            total = int(count.sum())
            if total:
                index = np.arange(total) + np.repeat(lo - np.cumsum(count) + count, count)
                shifts = order[index] - np.repeat(at, count) + len(a)
                np.add.at(votes, shifts, 1)
    top = []
    for _ in range(12):
        i = int(votes.argmax())
        if votes[i] < 6:
            break
        top.append(i - len(a))
        # Adjacent hops for one fixed passage otherwise occupy every candidate slot.
        votes[max(0, i - 16):i + 17] = 0
    return top


def common(a, b, *, stop=None) -> list[tuple[float, float, float]]:
    """Stretches the two rows of prints have in common: (start in a, end in a, shift — b's place minus a's), in
    seconds of print steps (``HOP / RATE``)."""
    import numpy as np
    _check(stop)
    if len(a) < SMOOTH * 2 or len(b) < SMOOTH * 2:
        return []
    step = HOP / RATE
    values, where = np.unique(b, return_inverse=True)
    counts = np.bincount(where)
    order = np.argsort(where, kind="stable")
    starts = np.concatenate([[0], np.cumsum(counts)])
    found = np.searchsorted(values, a)
    found = np.clip(found, 0, len(values) - 1)
    hit = (values[found] == a)
    votes: dict = {}
    for n, i in enumerate(np.nonzero(hit)[0]):
        if n % 256 == 0:
            _check(stop)
        k = found[i]
        if counts[k] > COMMON_VALUE:
            continue
        for j in order[starts[k]:starts[k + 1]]:
            shift = int(j) - int(i)
            votes[shift] = votes.get(shift, 0) + 1
    tops = [s for _v, s in sorted((v, s) for s, v in votes.items() if v >= VOTES)[::-1][:12]]
    tops.extend(_partial_shifts(a, b, stop))
    out, seen = [], []
    kernel = np.ones(SMOOTH, dtype=np.float32) / SMOOTH
    for shift in tops:
        _check(stop)
        if any(abs(shift - s) <= 4 for s in seen):
            continue
        seen.append(shift)
        lo, hi = max(0, -shift), min(len(a), len(b) - shift)
        if hi - lo < SMOOTH * 2:
            continue
        errors = _popcount(a[lo:hi] ^ b[lo + shift:hi + shift]).astype(np.float32) / 32
        alike = np.convolve(errors, kernel, mode="same") < MAX_BER
        edges = np.diff(np.concatenate([[0], alike.astype(np.int8), [0]]))
        for begin, end in zip(np.nonzero(edges == 1)[0], np.nonzero(edges == -1)[0]):
            length = (end - begin) * step
            if MIN_LEN <= length <= MAX_LEN:
                out.append(((lo + begin) * step, (lo + end) * step, shift * step))
    return out


# ── what two episodes' pictures have in common ──────────────────────────────────────────
RUN_GAP = 10.0               # seconds between two key frames of one run at most
RUN_TOL = 0.5                # seconds two anchors' shifts may differ by in one run
EDGE = 20.0                  # seconds before a run's first anchor (after its last) looked at a time for its true end
EDGE_MISS = 0.6              # seconds of frames not alike that end a stretch


def picture_common(a, b, *, stop=None, recap_window=None) -> list[tuple[float, float, float]]:
    """Stretches the key frames of two episodes (``video_merge.Prints``) have in common: (start in a, end in a,
    shift — b's time minus a's), from the first anchor to the last of a run (``_edges`` makes them exact)."""
    from core import video_merge as G
    _check(stop)
    try:
        anchors = sorted(G._anchors(b, a, stop=stop))
    except G.MergeError as exc:
        if str(exc) == "остановлено":
            raise InterruptedError from exc
        raise
    out, run = [], []
    for u, t in anchors + [(float("inf"), float("inf"))]:
        _check(stop)
        if run and abs((t - u) - (run[-1][1] - run[-1][0])) <= RUN_TOL and u - run[-1][0] <= RUN_GAP:
            run.append((u, t))
            continue
        # Short cuts are useful only in the early montage from the preceding episode.
        minimum, anchors_needed = MIN_LEN * 0.6, 4
        if run and recap_window:
            early_end, body_start, body_end = recap_window
            if run[-1][0] <= early_end and body_start <= run[0][1] < run[-1][1] <= body_end:
                minimum, anchors_needed = 2.0, 2
        if len(run) >= anchors_needed and run[-1][0] - run[0][0] >= minimum:
            shifts = sorted(t - u for u, t in run)
            out.append((run[0][0], run[-1][0], shifts[len(shifts) // 2]))
        run = [(u, t)]
    return out


class Frames:
    """Every frame's print of stretches of files (``video_merge.prints_of``), read in pieces of ``PIECE`` seconds once
    for a look at a series: an episode's opening and ending are compared with four others, and each of them with its
    own four — read once, not eight times."""
    PIECE = 20.0

    def __init__(self, stop=None, folder: Path | None = None):
        self.stop = stop
        self.folder = folder                 # the series folder: the prints of its MKVs kept by their putting together
        self.pieces: dict = {}               # (path, number) → (times, bits) | None (nothing there, does not read)
        self.whole: dict = {}                # path → its every frame's prints kept already (``video_merge``) | None

    def get(self, path: Path, lo: float, hi: float):
        """(times, bits) of the frames of ``path`` from ``lo`` to ``hi`` (its clock) — None when there are none.  An
        episode's MKV whose voice-overs were put together here has every frame's prints kept already: not read."""
        import numpy as np
        from core import video_merge as G
        _check(self.stop)
        lo = max(0.0, lo)
        if hi < lo:
            return None
        if str(path) not in self.whole:
            self.whole[str(path)] = G.kept_prints(G._prints_place(Path(self.folder), Path(path)), Path(path)) \
                if self.folder is not None else None
        whole = self.whole[str(path)]
        if whole is not None:
            kept = (whole.times >= lo) & (whole.times <= hi)
            return (whole.times[kept], whole.bits[kept]) if kept.any() else None
        times, bits = [], []
        for k in range(int(lo // self.PIECE), int(hi // self.PIECE) + 1):
            _check(self.stop)
            key = (str(path), k)
            if key not in self.pieces:
                try:
                    got = G.prints_of(path, stop=self.stop, start=k * self.PIECE, end=(k + 1) * self.PIECE,
                                      threads=THREADS)
                    self.pieces[key] = (got.times, got.bits)
                except G.MergeError as exc:
                    if str(exc) == "остановлено":       # stopped: the episode is not kept as looked at
                        raise InterruptedError from exc
                    self.pieces[key] = None
            if self.pieces[key] is not None:
                times.append(self.pieces[key][0])
                bits.append(self.pieces[key][1])
        if not times:
            return None
        found, first = np.unique(np.concatenate(times), return_index=True)     # a frame on two pieces' border: once
        kept = (found >= lo) & (found <= hi)
        return (found[kept], np.concatenate(bits)[first][kept]) if kept.any() else None


def _same_scenes(path_a, path_b, start, end, shift, stop):
    """Three small decoded windows at one offset must show matching, distinct pictures."""
    import numpy as np
    from core import video_merge as G
    # Audio and video tracks in two encodes may differ by several frames.
    offsets = np.arange(-0.25, 0.251, 0.04)
    possible = np.ones(len(offsets), dtype=bool)
    samples = []
    for at in (start + 3, (start + end) / 2, end - 4):
        _check(stop)
        a = G.prints_of(path_a, start=max(0, at), end=at + 0.7, threads=THREADS, stop=stop)
        b = G.prints_of(path_b, start=max(0, at + shift - 0.4), end=at + shift + 1.1,
                        threads=THREADS, stop=stop)
        if len(a.times) < 3 or len(b.times) < 3:
            return False
        samples.append(a.bits[len(a.bits) // 2])
        for i in np.flatnonzero(possible):
            expected = a.times + shift + offsets[i]
            right = np.clip(np.searchsorted(b.times, expected), 0, len(b.times) - 1)
            left = np.maximum(0, right - 1)
            near = np.where(abs(b.times[left] - expected) < abs(b.times[right] - expected), left, right)
            dist = np.unpackbits(a.bits ^ b.bits[near], axis=1).sum(axis=1)
            possible[i] = ((abs(b.times[near] - expected) <= 0.12) & (dist <= G.MAX_DIST)).mean() >= 0.65
        if not possible.any():
            return False
    # A held logo, a black screen or the same static layout cannot confirm a song.
    return any(np.unpackbits(x ^ y).sum() > 2 * G.MAX_DIST
               for i, x in enumerate(samples) for y in samples[i + 1:])


def _alike_times(path_a, path_b, shift, lo, hi, frames, stop):
    import numpy as np
    from core import video_merge as G
    _check(stop)
    pa = frames.get(path_a, lo, hi)
    pb = frames.get(path_b, lo + shift - 1, hi + shift + 1)
    if pa is None or pb is None:
        return None, None
    (ta, ba), (tb, bb) = pa, pb
    da = np.unpackbits(ba, axis=1).astype(np.int16)
    db = np.unpackbits(bb, axis=1).astype(np.int16)
    near = np.clip(np.searchsorted(tb, ta + shift), 0, len(tb) - 1)
    before = np.clip(near - 1, 0, len(tb) - 1)
    near = np.where(np.abs(tb[before] - ta - shift) < np.abs(tb[near] - ta - shift), before, near)
    return ta, np.abs(da - db[near]).sum(1) <= G.MAX_DIST


def _replayed_cuts(path_a, path_b, shift, start, end, frames, stop):
    """Check the interior too: keyframes at the same shift can straddle a replacement scene."""
    import numpy as np
    first = last = None
    lo = start
    while lo < end:
        hi = min(end, lo + EDGE)
        times, alike = _alike_times(path_a, path_b, shift, lo, hi, frames, stop)
        if times is not None and len(times) >= 2:
            step = min(0.2, float(np.median(np.diff(times))))
            for at in times[alike]:
                if last is None or at > last + min(step / 2, 0.1):
                    if first is not None and last - first >= 6:
                        yield first, last
                    first = float(at)
                last = min(end, float(at) + step)
        lo = hi
    if first is not None and last - first >= 6:
        yield first, last


SEEN_SLIP = 1.2               # seconds the pictures' shift may differ from the sound's (a dub fitted to the picture)


def _seen_edges(path_a: Path, path_b: Path, start: float, end: float, shift: float, stop=None,
                frames: Frames | None = None) -> tuple[float, float]:
    """(v5.44.221) A stretch heard alike and seen alike (``_same_scenes``) as wide as its pictures stay alike — the
    sound is not alike where a studio reads its credits over the song («Чёрный клевер» 47: the opening's sound alike
    for 57 s of its 90, 48 — the ending's for 67 s, its pictures from 22 s before).  The pictures' shift is looked for
    within ``SEEN_SLIP`` of the sound's (a dub fitted to the picture keeps it a second off); none alike — as heard.
    Never wider than ``MAX_LEN``."""
    import numpy as np
    frames = frames if frames is not None else Frames(stop)
    middle = (start + end) / 2
    best, score = shift, 0.0
    for slip in np.arange(-SEEN_SLIP, SEEN_SLIP + 0.001, 0.08):
        times, alike = _alike_times(path_a, path_b, shift + float(slip), middle - 3, middle + 3, frames, stop)
        if times is not None and len(times) and float(alike.mean()) > score + 1e-9:
            best, score = shift + float(slip), float(alike.mean())
    if score < 0.5:
        return start, end
    a, b = _edges(path_a, path_b, start, end, best, stop, frames)
    a, b = min(a, start), max(b, end)
    return (a, b) if b - a <= MAX_LEN else (start, end)


def _edges(path_a: Path, path_b: Path, start: float, end: float, shift: float, stop=None,
           frames: Frames | None = None) -> tuple[float, float]:
    """A stretch's true ends: the frames of ``path_a`` before ``start`` (after ``end``) still alike to ``path_b``'s
    at ``shift`` — read frame by frame around them (``frames``: the pieces already read)."""
    import numpy as np
    frames = frames if frames is not None else Frames(stop)

    # back from the first anchor, a window of EDGE seconds at a time while the frames are still alike at its
    # beginning (the first key frames of a song may be far from its start); forward the same
    for _ in range(int(MAX_LEN // EDGE) + 1):
        _check(stop)
        times, alike = _alike_times(path_a, path_b, shift, start - EDGE, start + 1, frames, stop)
        if times is None or not len(times):
            break
        k = int(np.searchsorted(times, start))
        last, ended = start, False
        for n in range(min(k, len(times) - 1), -1, -1):
            if alike[n]:
                last = float(times[n])
            elif last - float(times[n]) > EDGE_MISS:
                ended = True
                break
        moved = last < start - 0.01
        start = min(start, last)
        if ended or not moved:
            break
    for _ in range(int(MAX_LEN // EDGE) + 1):
        _check(stop)
        times, alike = _alike_times(path_a, path_b, shift, end - 1, end + EDGE, frames, stop)
        if times is None or not len(times):
            break
        k = int(np.searchsorted(times, end))
        step = float(times[1] - times[0]) if len(times) > 1 else 0.04
        last, ended = end, False
        for n in range(max(0, k - 1), len(times)):
            if alike[n]:
                last = float(times[n]) + step
            elif float(times[n]) - last > EDGE_MISS:
                ended = True
                break
        moved = last > end + 0.01
        end = max(end, last)
        if ended or not moved:
            break
    return start, end


# ── an episode's opening and ending ──────────────────────────────────────────────────
def _united(stretches: list) -> list[tuple]:
    """Each peer's stretches that overlap at one shift (its sound and its picture saw parts of one song) — one: their
    union; (start, end, peer, where).  Stretches at other shifts that only touch stay apart: a scene of the episode
    before repeated just before the opening («previously») is not the opening.  ``stretches``: (start, end, peer[,
    shift[, where — its start in the peer, a share of the peer's length]])."""
    out, shifts = [], []
    for peer in sorted({s[2] for s in stretches}):
        mine = sorted((s[0], s[1], s[3] if len(s) > 3 else None, s[4] if len(s) > 4 else None)
                      for s in stretches if s[2] == peer)
        for a, b, shift, where in mine:
            same = shift is None or shifts[-1] is None or abs(shift - shifts[-1]) <= SAME_SHIFT if out else False
            if out and out[-1][2] == peer and a < out[-1][1] and same:
                out[-1] = (out[-1][0], max(out[-1][1], b), peer, out[-1][3] if out[-1][3] is not None else where)
            else:
                out.append((a, b, peer, where))
                shifts.append(shift)
    return out


def _supported(stretches: list, need: int) -> list[dict]:
    """Keep only contiguous time covered by enough distinct episode numbers."""
    events = []
    for start, end, peer, _where in _united(stretches):
        events.extend(((start, 1, peer), (end, -1, peer)))
    active = {}
    runs = []
    start = None
    for at, change, peer in sorted(events):
        active[peer] = active.get(peer, 0) + change
        if not active[peer]:
            del active[peer]
        if len(active) >= need and start is None:
            start = at
        elif len(active) < need and start is not None:
            if MIN_LEN <= at - start <= MAX_LEN:
                runs.append({"start": start, "end": at})
            start = None
    return runs


def _widened(groups: list, rows: list) -> list[dict]:
    """(v5.44.221) Each group (the time ``need`` peers saw together) as wide as the peers that saw it saw at its sides:
    one peer's stretch may begin before the others' (the song over the last scene, its pictures seen by one peer
    only — «Чёрный клевер» 45: the ending's line began 10–15 s after the song).  Only stretches whose ends are the
    pictures' widen it ("picture", "seen"): a stretch of the sound alone ends where its 2-second average does, a
    second or two off.  Groups that come to overlap — one; wider than ``MAX_LEN`` — left as they were."""
    united = _united([s for s in rows if len(s) >= 6 and s[5] in ("picture", "seen")])
    out = []
    for group in groups:
        a, b = group["start"], group["end"]
        for start, end, _peer, _where in united:
            if start < group["end"] and end > group["start"]:
                a, b = min(a, start), max(b, end)
        wide = {"start": a, "end": b} if b - a <= MAX_LEN else dict(group)
        if out and wide["start"] < out[-1]["end"]:
            joined = {"start": out[-1]["start"], "end": max(out[-1]["end"], wide["end"])}
            out[-1] = joined if joined["end"] - joined["start"] <= MAX_LEN else out[-1]
        else:
            out.append(wide)
    return out


def choose(stretches: list, length: float, peers: int, *, previous=None, hint: dict | None = None) -> dict:
    """Classify measured matches on the episode clock. Leave ambiguous material unmarked.  ``hint`` — YummyAnime's
    times of the episode (``source_ranges``): a kind found nowhere else is the one song-long stretch of a single peer
    near its time (v5.44.222)."""
    out = {"opening": None, "ending": None}
    need = 1 if peers == 1 else SUPPORT
    every = [s for s in stretches if 0 <= s[0] < s[1] <= length + 1 and s[1] - s[0] <= MAX_LEN]
    valid = [s for s in every if not (len(s) >= 6 and s[5] == "heard")]

    def matches(start, end, rows=None, enough=None):
        rows = valid if rows is None else rows
        enough = need if enough is None else enough
        same_part = [s for s in rows if start <= s[0] / length < end
                     and (len(s) < 5 or start <= s[4] < end)]
        groups = _widened(_supported(same_part, enough), same_part)
        seen = [s for s in same_part if len(s) >= 6 and s[5] == "picture"]
        pictures = _widened(_supported(seen, enough), seen)
        for group in groups:
            for picture in pictures:
                # The smoothed audio measurement can bleed into the next shot.
                if all(abs(group[key] - picture[key]) <= 2 for key in ("start", "end")):
                    group.update(picture)
                    break
        return groups

    def span(group):
        return [round(group["start"], 2), round(min(group["end"], length), 2)]

    if length <= 0:
        return out
    first = matches(0, OPENING_IN)
    # On a normal-length episode a short studio ident or narrated prologue alone
    # cannot establish an opening. Scale down for short-form series.
    song_min = max(MIN_LEN, min(60.0, length * 7 / 100))
    songs = [g for g in first if g["end"] <= ENDING_FROM * length and g["end"] - g["start"] >= song_min]
    # Prior-episode picture evidence can distinguish a longer recurring prologue
    # from the song after the recap. A shared musical score alone cannot.
    replays = _united([s for s in valid if len(s) >= 6 and s[5] == "picture"
                       and s[2] == previous and 0.45 <= s[4] < 0.85])
    # Keep the contiguous, measured suffix of a montage. A gap may contain
    # new dialogue or a title card. Never extend a button across that gap.
    montage = []
    for a, b, _peer, _where in sorted(replays):
        if montage and a <= montage[-1][1] + 0.1:
            montage[-1][1] = max(montage[-1][1], b)
        else:
            montage.append([a, b])

    def before_song(song, after):
        return [(a, b) for a, b in montage if after - 0.1 <= a
                and -0.1 <= song["start"] - b <= 3 and MIN_LEN <= b - a <= MAX_LEN]

    def after_song(song):
        # (v5.44.232) «В предыдущих сериях» that follows the opening («Ван-Пис»: the opening at 0:00, the last
        # episode's scenes after it; «Чёрный клевер»: the narrated prologue, the song, the last episode): the
        # measured montage that begins where the song ends — a title card or a sponsor's of ``AFTER_SONG`` seconds
        # may stand between them, and the button is of the montage alone (the card is not skipped with it); a song's
        # end heard, not seen, may be a moment late (``matches``) — the montage is from the song's end then
        return [(max(a, song["end"]), b) for a, b in montage if -3 <= a - song["end"] <= AFTER_SONG
                and MIN_LEN <= b - max(a, song["end"]) <= MAX_LEN and b <= ENDING_FROM * length]

    if len(songs) == 2 and songs[0]["start"] <= 3 and before_song(songs[1], songs[0]["end"]):
        songs = songs[1:]
    if not songs and peers >= HEARD_NEED:
        # (v5.44.221) none seen and heard: the song heard alike by ``HEARD_NEED`` peers whose pictures differ
        songs = [g for g in matches(0, OPENING_IN, every, HEARD_NEED)
                 if g["end"] <= ENDING_FROM * length and g["end"] - g["start"] >= song_min]
    if len(songs) == 1:
        opening = songs[0]
        # (v5.44.208) One song-long stretch fixed to the start of the episodes is the opening too: an opening at 0:00
        # in every episode («Ван-Пис»), or a voice-over studio's jingle joined to it at the same shift.  At least
        # ``song_min`` of the same sound and picture in every episode is what the button is for, song or narration;
        # a shorter prologue never is (``song_min``), and a prologue with a song after it is two stretches (above).
        # (5.44.203 wanted a cold open in another episode first — a series whose opening never moves had no button.)
        out["opening"] = span(opening)
        prologues = [g for g in first if g["start"] <= 3 and g["end"] <= opening["start"]]
        if need >= SUPPORT and len(prologues) == 1:
            out["intro"] = span(prologues[0])
        runs = before_song(opening, out.get("intro", [0, 0])[1])
        later = after_song(opening)
        if len(runs) == 1:
            a, b = runs[0]
            out["recap"] = [round(a, 2), round(min(b, opening["start"]), 2)]
        elif not runs and len(later) == 1:
            out["recap"] = [round(later[0][0], 2), round(min(later[0][1], length), 2)]
    last = [g for g in matches(ENDING_FROM, 1) if g["end"] >= 0.8 * length
            and g["end"] - g["start"] >= song_min]
    if not last and peers >= HEARD_NEED:
        last = [g for g in matches(ENDING_FROM, 1, every, HEARD_NEED) if g["end"] >= 0.8 * length
                and g["end"] - g["start"] >= song_min]
    if len(last) == 1:
        out["ending"] = span(last[0])
    for kind, (lo, hi) in (("opening", (0, OPENING_IN)), ("ending", (ENDING_FROM, 1))):
        given = (hint or {}).get(kind)
        if out[kind] is not None or not given:
            continue
        # (v5.44.222) the song heard or seen by one peer only (its other peers sang another one: the opening changes
        # every dozen episodes in a long series) — where YummyAnime's people say it is, give or take ``HINT_NEAR``
        near = [g for g in matches(lo, hi, every, 1) if g["end"] - g["start"] >= song_min
                and g["start"] < given[1] + HINT_NEAR and g["end"] > given[0] - HINT_NEAR
                and (g["end"] <= ENDING_FROM * length if kind == "opening" else g["end"] >= 0.8 * length)]
        other = out["ending" if kind == "opening" else "opening"]
        near = [g for g in near if not other or (g["end"] <= other[0] if kind == "opening" else g["start"] >= other[1])]
        if len(near) == 1:
            out[kind] = span(near[0])
    for kind, (lo, hi) in (("opening", (0, OPENING_IN)), ("ending", (ENDING_FROM, 1))):
        if out[kind] is not None or peers < 2:
            continue
        # (v5.44.222) the last episodes of a long series after its opening changed: only one of them has the new song
        # («Чёрный клевер» 65–66 of 49–66 — 66 compared with 65, 64, 63, 62) — one peer's song seen and heard alike,
        # the only one there, is that kind; heard alone it is not (``valid``: «heard» are not there)
        alike = [s for s in valid if len(s) >= 6 and s[5] in ("picture", "seen")]
        alone = [g for g in matches(lo, hi, alike, 1) if g["end"] - g["start"] >= song_min
                 and (g["end"] <= ENDING_FROM * length if kind == "opening" else g["end"] >= 0.8 * length)]
        other = out["ending" if kind == "opening" else "opening"]
        alone = [g for g in alone if not other or (g["end"] <= other[0] if kind == "opening" else g["start"] >= other[1])]
        if len(alone) == 1:
            out[kind] = span(alone[0])
    return out


def _peers_of(episodes: list, n: int) -> list[int]:
    """Up to ``PEERS`` other episodes to compare episode ``n`` with — the nearest by place, of other numbers."""
    label = episodes[n].label
    others = [k for k in range(len(episodes)) if k != n and episodes[k].label != label]
    others.sort(key=lambda k: (abs(k - n), k))
    selected = []
    seen = {label}
    for k in others:
        if episodes[k].label not in seen:
            seen.add(episodes[k].label)
            selected.append(k)
            if len(selected) == PEERS:
                break
    return selected


# ── kept in the series folder ────────────────────────────────────────────────────────
def _note_path(folder: Path) -> Path:
    return Path(folder) / ".lb" / NOTE


_UPGRADED: dict = {}         # (v5.44.222) note path → (its file's stamp, the note of an earlier VERSION made this one's)


def read_note(folder: Path) -> dict:
    from core.file_safety import read_json_kept
    place = _note_path(folder)
    data = read_json_kept(place, dict, what="skips") if place.is_file() else None
    if isinstance(data, dict) and data.get("version") == VERSION and isinstance(data.get("episodes"), dict):
        return data
    if isinstance(data, dict) and type(data.get("version")) is int and 1 <= data["version"] < VERSION \
            and isinstance(data.get("episodes"), dict):
        try:
            stat = place.stat()
            stamp = (stat.st_size, stat.st_mtime_ns)
        except OSError:
            stamp = None
        kept = _UPGRADED.get(str(place))
        if stamp is None or kept is None or kept[0] != stamp:
            kept = (stamp, {"version": VERSION, "episodes": {key: _upgraded(item, data["version"]) for key, item
                                                             in data["episodes"].items() if isinstance(item, dict)}})
            _UPGRADED[str(place)] = kept
        return copy.deepcopy(kept[1])
    return {"version": VERSION, "episodes": {}}


def _upgraded(item: dict, version: int = 0) -> dict:
    """(v5.44.222) An episode's entry of a note of an earlier ``VERSION``: its sites' times stay; measured as now
    (``MEASURED``) — its kept stretches classified again by this ``choose``; both kinds found since
    ``KEEP_BOTH_FROM`` — as it is; otherwise — waits to be looked at again (no ``stamp``), what was found before shown
    meanwhile (``was``: the update does not leave the bar without marks for the hours the background needs to go
    through a long series again)."""
    out = {"hint": item["hint"]} if isinstance(item.get("hint"), dict) else {}
    stamp, rows = item.get("stamp"), item.get("rows")
    found = item.get("found")
    if stamp and version >= KEEP_BOTH_FROM and not isinstance(rows, list) and isinstance(found, dict) \
            and found.get("opening") and found.get("ending"):
        return dict(item)
    if stamp and item.get("measured") == MEASURED and isinstance(rows, list):
        try:
            length = float(item.get("length") or 0)
            found = choose([tuple(row) for row in rows], length, int(item.get("peers") or 0),
                           previous=item.get("previous"), hint=_given(out.get("hint"), stamp, length))
        except (TypeError, ValueError, IndexError, KeyError) as exc:
            _LOG.info("skips: kept stretches not classified again: %s: %s", type(exc).__name__, exc)
        else:
            return {**{k: v for k, v in item.items() if k != "was"}, "found": found}
    found = item.get("found")
    if stamp and isinstance(found, dict) and (found.get("opening") or found.get("ending")):
        out["was"] = {"found": found, "stamp": stamp, "length": item.get("length") or 0}
    elif isinstance(item.get("was"), dict):
        out["was"] = item["was"]
    return out


def _given(hint, stamp: str, length: float = 0.0) -> dict:
    """YummyAnime's times of an episode when they are of its file as it is (``stamp``) — {} otherwise."""
    if not stamp or not isinstance(hint, dict) or hint.get("stamp") != stamp:
        return {}
    return source_ranges(hint, length)


def _write_note(folder: Path, data: dict) -> None:
    from core.file_safety import write_json_kept
    place = _note_path(folder)
    place.parent.mkdir(parents=True, exist_ok=True)
    # (v5.44.222) one line: the measured stretches of every episode are kept now (hundreds of rows a series)
    write_json_kept(place, json.dumps(data, ensure_ascii=False, separators=(",", ":")), dict)


def _stamp(path: Path) -> str:
    try:
        stat = path.stat()
        return f"{stat.st_size}-{int(stat.st_mtime)}"
    except OSError:
        return ""


def _key(folder: Path, path: Path) -> str:
    try:
        return Path(path).relative_to(folder).as_posix()
    except ValueError:
        return Path(path).name


def hint(folder: Path, path: Path, opening=None, ending=None) -> None:
    """YummyAnime's times for an episode file (seconds of its clock: [start, end]) — taken when the sound finds
    nothing."""
    if not opening and not ending:
        return
    with _LOCK:
        data = read_note(folder)
        item = data["episodes"].setdefault(_key(folder, path), {})
        item["hint"] = {"opening": opening, "ending": ending, "stamp": _stamp(path)}
        _write_note(folder, data)


def source_ranges(given: dict, length: float = 0.0) -> dict:
    """Validate site-provided skip times for both streaming and downloaded episodes."""
    accepted = {}
    for kind in ("opening", "ending"):
        pair = given.get(kind)
        if not isinstance(pair, (list, tuple)) or len(pair) != 2:
            continue
        try:
            a, b = map(float, pair)
        except (TypeError, ValueError, OverflowError):
            continue
        if math.isfinite(a) and a >= 0 and 0 < b - a <= MAX_LEN and (not length or b <= length + 1):
            accepted[kind] = [a, b]
    if len(accepted) == 2 and accepted["opening"][1] > accepted["ending"][0]:
        return {}
    return accepted


def _plausible(given: dict, data: dict) -> dict:
    """(v5.44.222) YummyAnime's times as long as the series' songs the sound found: at least three episodes found
    with that kind, their middle length — the site's differing by more than ``HINT_SLACK`` is not that song («Чёрный
    клевер» 43–48: openings «0–164», «0–114», «0–174», the song 90 s from 1:34, 2:58, 1:43; endings of 14, 44 and 64 s
    — the song is 95).  Fewer found — the site's times as they are."""
    out = {}
    for kind, span in given.items():
        lengths = []
        for item in data["episodes"].values():
            if not isinstance(item, dict):
                continue
            for found in (item.get("found"), (item.get("was") or {}).get("found")):
                got = found.get(kind) if isinstance(found, dict) else None
                if isinstance(got, (list, tuple)) and len(got) == 2:
                    lengths.append(float(got[1]) - float(got[0]))
                    break
        lengths.sort()
        if len(lengths) < 3 or abs((span[1] - span[0]) - lengths[len(lengths) // 2]) <= HINT_SLACK:
            out[kind] = span
    return out


def skips_of(folder: Path, path: Path) -> dict:
    """{"opening": [start, end] | None, "ending": …, "how": "звук" | "YummyAnime" | "", "length": seconds | 0} of an
    episode file (its clock, seconds) — what is known now (nothing for a file changed since); its length when its
    sound was looked at (the player's bar is marked before it plays)."""
    data = read_note(folder)
    item = data["episodes"].get(_key(folder, path)) or {}
    stamp = _stamp(path)
    out = {"opening": None, "ending": None, "how": "", "length": 0.0}
    was = item.get("was") if isinstance(item.get("was"), dict) else {}
    if stamp and item.get("stamp") == stamp:
        found, length = item.get("found"), item.get("length")
    elif stamp and was.get("stamp") == stamp and isinstance(was.get("found"), dict):
        # (v5.44.222) found before the update, until looked at again — what this version would never take, not
        found, length = dict(was["found"]), was.get("length")
        sane = source_ranges(found, float(length or 0) if isinstance(length, (int, float)) else 0.0)
        found.update({kind: sane.get(kind) for kind in ("opening", "ending")})
    else:
        found, length = None, 0
    found = found if isinstance(found, dict) else None
    try:
        out["length"] = max(0.0, float(length or 0))
    except (TypeError, ValueError):
        pass
    accepted = _plausible(_given(item.get("hint"), stamp, out["length"]), data)
    if found and (found.get("opening") or found.get("ending")):
        out.update(opening=found.get("opening"), ending=found.get("ending"), how="звук")
        out.update({kind: found[kind] for kind in ("intro", "recap") if found.get(kind)})
        # (v5.44.221) what the sound did not find, YummyAnime's time does (when it does not cross what was found):
        # «Чёрный клевер» 46 — the ending by the sound, its opening nowhere, though the site gives one
        for kind, other in (("opening", "ending"), ("ending", "opening")):
            span, theirs = accepted.get(kind), out.get(other)
            if out[kind] is None and span and not (theirs and span[0] < theirs[1] and theirs[0] < span[1]) \
                    and (kind == "ending" or not theirs or span[1] <= theirs[0]) \
                    and (kind == "opening" or not theirs or span[0] >= theirs[1]):
                out[kind] = span
                out["how"] = "звук и YummyAnime"
        return out
    if accepted:
        out.update(accepted, how="YummyAnime")
    return out


def _sound_cache(folder: Path, path: Path) -> Path:
    name = hashlib.sha1(_key(folder, path).encode("utf-8")).hexdigest()[:16]
    return Path(folder) / ".lb" / "sound" / f"{name}.npz"


def waiting(series) -> list:
    """The episodes of a series not looked at since their files changed, or with fewer episodes to compare with than
    it has now (none when it has one episode)."""
    if series.single or len(series.episodes) < 2:
        return []
    data = read_note(Path(series.path))
    episodes = list(series.episodes)
    out = []
    for n, episode in enumerate(episodes):
        item = data["episodes"].get(_key(Path(series.path), Path(episode.path))) or {}
        if item.get("stamp") != _stamp(Path(episode.path)):
            out.append(episode)
        elif int(item.get("peers") or 0) < len(_peers_of(episodes, n)):   # more episodes to compare with now
            out.append(episode)
    return out


def find_series(series, *, stop=None, deadline: float | None = None, first: str = "", only=None) -> int:
    """Look at the episodes of a series that wait (``waiting``): their openings and endings by their sound, kept.
    The round's ``deadline`` is soft, between completed episodes; ``stop()`` interrupts inside calculations too.
    A slow episode must be allowed to finish while idle, rather than repeat its beginning forever. ``first`` — the number
    of the episode the person stopped at: the ones from it on are looked at before the ones watched already.
    ``only`` — the files (their paths) to look at, of those that wait (``now_round``)."""
    import numpy as np
    if (stop is not None and stop()) or (deadline is not None and time.monotonic() >= deadline):
        return 0
    folder = Path(series.path)
    episodes = list(series.episodes)
    todo = {id(e) for e in waiting(series) if only is None or str(e.path) in only}
    begin = next((k for k, e in enumerate(episodes) if first and e.label == str(first)), 0)
    order = list(range(begin, len(episodes))) + list(range(begin))
    prints: dict = {}

    pictures: dict = {}
    frames = Frames(stop, folder)            # the pieces of frames read for the edges, shared by all the comparisons

    def of(k: int):
        _check(stop)
        if k not in prints:
            path = Path(episodes[k].path)
            prints[k] = sound_prints(path, stop=stop, cache=_sound_cache(folder, path))
        return prints[k]

    def picture_of(k: int):
        _check(stop)
        from core import video_merge as G
        if k not in pictures:
            path = Path(episodes[k].path)
            try:
                pictures[k] = G.prints_of(path, stop=stop, keys=True, threads=THREADS,
                                          cache=_sound_cache(folder, path).with_suffix(".keys.npz"))
            except G.MergeError as exc:
                if str(exc) == "остановлено":
                    raise InterruptedError from exc
                pictures[k] = None
        return pictures[k]
    done = 0
    for n in order:
        episode = episodes[n]
        if id(episode) not in todo:
            continue
        if (stop is not None and stop()) or (deadline is not None and time.monotonic() >= deadline):
            break
        peers = _peers_of(episodes, n)
        label = str(episode.label)
        previous = next((k for k in peers if label.isdecimal() and str(episodes[k].label).isdecimal()
                         and int(episodes[k].label) == int(label) - 1), None)
        # Reuse overlapping neighbours, release the rest even on a long idle round.
        active = {n, *peers}
        paths = {str(Path(episodes[k].path)) for k in active}
        for cache in (prints, pictures):
            for k in cache.keys() - active:
                del cache[k]
        for path in frames.whole.keys() - paths:
            del frames.whole[path]
        for key in [key for key in frames.pieces if key[0] not in paths]:
            del frames.pieces[key]
        try:
            start, mine = of(n)
            origin = _origin(Path(episode.path))
            stretches = []
            for k in peers:
                try:
                    _check(stop)
                    their_start, theirs = of(k)
                    their_origin = _origin(Path(episodes[k].path))
                    their_end = their_start + len(theirs) * HOP / RATE          # its clock
                    their_length = max(1.0, their_end - their_origin)

                    def where(at: float) -> float:   # a moment of the peer (its clock): a share of its length
                        return (at - their_origin) / their_length
                    audio = common(mine, theirs, stop=stop)
                    duration = max(1.0, start + len(mine) * HOP / RATE - origin)
                    visual = []
                    pa, pb = picture_of(n), picture_of(k)
                    if pa is not None and pb is not None and len(pa.times) and len(pb.times):
                        recap_window = None
                        if k == previous:
                            recap_window = (origin + OPENING_IN * duration, their_origin + 0.45 * their_length,
                                            their_origin + 0.85 * their_length)
                        for a, b, shift in picture_common(pa, pb, stop=stop, recap_window=recap_window):
                            _check(stop)
                            a, b = _edges(Path(episode.path), Path(episodes[k].path), a, b, shift, stop, frames)
                            if b - a > MAX_LEN:
                                continue
                            if recap_window and a <= recap_window[0] and 0.45 <= where(a + shift) < 0.85:
                                cuts = _replayed_cuts(Path(episode.path), Path(episodes[k].path),
                                                      shift, a, b, frames, stop)
                            else:
                                cuts = [(a, b)] if b - a >= MIN_LEN else []
                            for left, right in cuts:
                                # A keyframe alignment can precede the peer's presentation
                                # origin by a frame. Keep the actual overlap on both clocks.
                                left = max(left, origin, their_origin - shift)
                                right = min(right, their_end - shift)
                                if right <= left:
                                    continue
                                visual.append((left - origin, right - origin, k, shift,
                                                  where(left + shift), "picture"))
                    stretches.extend(visual)
                    probes = 0
                    for a, b, delta in sorted(audio, key=lambda r: r[1] - r[0], reverse=True):
                        left, right = start + a - origin, start + b - origin
                        shift = delta + their_start - start
                        peer_at = where(their_start + a + delta)
                        if not ((left / duration < OPENING_IN and 0 <= peer_at < OPENING_IN)
                                or (left / duration >= ENDING_FROM and ENDING_FROM <= peer_at < 1)):
                            continue
                        covered = any(v[0] <= left + 2 and v[1] >= right - 2
                                      and abs(v[3] - shift) <= SAME_SHIFT for v in visual)
                        how = "sound"
                        if not covered:
                            # (v5.44.221) the picture did not confirm it: kept as only heard — ``choose`` takes it
                            # when ``HEARD_NEED`` peers hear it (an ending whose pictures change from episode to
                            # episode — «ДжоДжо»: the song alike in three peers, each of them dropped)
                            if probes >= 4 or not _same_scenes(Path(episode.path), Path(episodes[k].path),
                                                               start + a, start + b, shift, stop):
                                how = "heard"
                            else:
                                wide = _seen_edges(Path(episode.path), Path(episodes[k].path), start + a,
                                                   start + b, shift, stop, frames)
                                if wide != (start + a, start + b):         # its ends are the pictures' now
                                    how = "seen"
                                left, right = max(0.0, wide[0] - origin), min(wide[1], their_end - shift) - origin
                            probes += 1
                        stretches.append((left, right, k, shift, peer_at, how))
                except (InterruptedError, MemoryError):
                    raise
                except Exception as exc:   # noqa: BLE001 - a peer that does not read: the others are enough
                    _LOG.info("skips: %s not compared with %s: %s: %s", episode.path, episodes[k].path,
                              type(exc).__name__, exc)
        except InterruptedError:
            break
        except MemoryError:                # not this file's fault: looked at again later
            _LOG.warning("skips of %s: out of memory", episode.path)
            break
        except Exception as exc:   # noqa: BLE001 - a file that does not read: said, the series goes on
            _LOG.info("skips of %s not found: %s: %s", episode.path, type(exc).__name__, exc)
            stretches, mine, start = [], np.zeros(0), 0.0
        length = start + len(mine) * HOP / RATE - (origin if len(mine) else 0.0)
        # (v5.44.222) the peers by their numbers, not their places in the list (a new episode moves the places): the
        # stretches are kept, and a later ``choose`` classifies them again by them
        rows = [[round(float(s[0]), 2), round(float(s[1]), 2), str(episodes[s[2]].label), round(float(s[3]), 3),
                 round(float(s[4]), 4), s[5]] for s in stretches]
        before = previous if previous is None else str(episodes[previous].label)
        stamp = _stamp(Path(episode.path))
        given = _given((read_note(folder)["episodes"].get(_key(folder, Path(episode.path))) or {}).get("hint"),
                       stamp, length)
        found = choose([tuple(row) for row in rows], length, len(peers), previous=before, hint=given)
        if stop is not None and stop():  # never remember an unfinished comparison as «no opening»
            break
        try:
            with _LOCK:
                if stop is not None and stop():
                    break
                data = read_note(folder)
                _prune(folder, data)
                item = data["episodes"].setdefault(_key(folder, Path(episode.path)), {})
                item.update(stamp=stamp, found=found, length=round(max(0.0, length), 2), peers=len(peers),
                            rows=rows, previous=before, measured=MEASURED)
                item.pop("was", None)
                _write_note(folder, data)
            _UNWRITABLE.pop(str(folder), None)
        except OSError as exc:             # a folder that cannot be written: left for a while, the others go on
            _LOG.info("skips of %s not kept: %s", folder, exc)
            _UNWRITABLE[str(folder)] = time.monotonic()
            break
        done += 1
    return done


_UNWRITABLE: dict = {}       # series folders whose note could not be written: when (``time.monotonic()``)
UNWRITABLE_WAIT = 3600.0     # seconds before such a folder is tried again


def _prune(folder: Path, data: dict) -> None:
    """Entries of files that are gone (put into an episode's MKV, removed) — out of the note."""
    for key in [k for k in data["episodes"] if not (Path(folder) / k).exists()]:
        del data["episodes"][key]


def stamp_of(path: Path) -> str:
    """What an episode file is known by here (its size and time) — before it is changed (``kept_after_merge``)."""
    return _stamp(Path(path))


def kept_after_merge(folder: Path, path: Path, before: str) -> None:
    """An episode's MKV got another voice-over's track — its picture and its first track are as they were: what was
    found in it (its opening and ending) and what was read of it (its sound's and key frames' prints) stay, under the
    file's new stamp; it is not looked at again."""
    from core import video_merge as G
    now = _stamp(Path(path))
    if not before or not now or before == now:
        return
    with _LOCK:
        data = read_note(folder)
        item = data["episodes"].get(_key(folder, Path(path))) or {}
        hint = item.get("hint")
        found_matches = item.get("stamp") == before
        hint_matches = isinstance(hint, dict) and hint.get("stamp") == before
        was = item.get("was")
        was_matches = isinstance(was, dict) and was.get("stamp") == before
        if found_matches:
            item["stamp"] = now
        if hint_matches:
            hint["stamp"] = now
        if was_matches:
            was["stamp"] = now
        if found_matches or hint_matches or was_matches:
            _write_note(folder, data)
    cache = _sound_cache(folder, Path(path))
    G.restamp(cache, f"{before}-{PRINTS_VERSION}", f"{now}-{PRINTS_VERSION}")
    G.restamp(cache.with_suffix(".keys.npz"), f"{before}-k{G.PRINTS_VERSION}", f"{now}-k{G.PRINTS_VERSION}")


def carry(folder: Path, sources: list, target: Path) -> None:
    """YummyAnime's times of the file a new MKV took its picture from (``sources``: the first of them that has
    some) — the MKV's now (its picture is that file's, frame for frame; another voice-over's times are of its own
    picture, not taken); the entries of the files gone — out."""
    with _LOCK:
        data = read_note(folder)
        given = None
        for source in sources:
            if not source:
                continue
            item = data["episodes"].get(_key(folder, Path(source))) or {}
            if (item.get("hint") or {}).get("opening") or (item.get("hint") or {}).get("ending"):
                given = item["hint"]
                break
        _prune(folder, data)
        if given is not None:
            item = data["episodes"].setdefault(_key(folder, Path(target)), {})
            if not ((item.get("hint") or {}).get("stamp") == _stamp(Path(target))):
                item["hint"] = {"opening": given.get("opening"), "ending": given.get("ending"),
                                "stamp": _stamp(Path(target))}
        _write_note(folder, data)


# ── the episode opened now ───────────────────────────────────────────────────────────
# (v5.44.225) The owner (28.11.2026): «опенинги и эдининги вообще перестали определяться 80-100 серии … гдето
# определялись эдининги но опенинг нет».  Those episodes had not been looked at at all: the search works only while
# nobody is at the computer, no video plays and nothing downloads (v5.44.151 — it took every processor), and he watched
# the new episodes as they were downloaded; what showed meanwhile were YummyAnime's times, the plausible ones (some
# endings; its openings «from 0:00» are not taken).  Run over the same episodes (78–94 of «Чёрный клевер», on the
# virtual machine), the search finds every opening (90 s) and 16 endings of 17, ~10 s an episode.  So the episode the
# person has opened and the next ones (``NOW_AHEAD``) are looked at at once, whoever is at the computer, whatever plays
# or downloads: with the one thread of the decoder (``THREADS``), at the usual priority (a lower one would let a busy
# processor stop it while it holds Python's lock — and with it the window); the files a download has still to write
# are not read (``video_download.writing``).  The rest of the series waits for the person to leave, as before.
_NOW: dict = {}              # {"folder", "path" — the episode opened last, "at" — time.monotonic()}


def opened(folder: Path, path: Path) -> None:
    """(a page: an episode of a series put in its player, or asked about by it) The person is about to watch it."""
    with _LOCK:
        _NOW.update(folder=str(folder), path=str(path), at=time.monotonic())


def _now_task(every: list):
    """(the series — without the episodes a download has still to write —, the paths of its files to look at now):
    the episode opened last (``opened``) and the next ``NOW_AHEAD`` - 1 episodes of other numbers, those of them that
    wait; None — nothing to look at now."""
    from dataclasses import replace

    from core import video_download
    with _LOCK:
        now = dict(_NOW)
    if not now or time.monotonic() - now["at"] > NOW_FOR:
        return None
    series = next((x for x in every if str(x.path) == now["folder"]), None)
    if series is None or series.single:
        return None
    busy = video_download.writing(series.path)
    if busy:                                 # (nor are they compared with: their files are read for that too)
        series = replace(series, episodes=[e for e in series.episodes if Path(e.path).stem.casefold() not in busy])
    episodes = list(series.episodes)
    begin = next((k for k, e in enumerate(episodes) if str(e.path) == now["path"]), None)
    if begin is None:
        return None
    labels, wanted = [], set()
    for episode in episodes[begin:]:
        if episode.label not in labels:
            if len(labels) == NOW_AHEAD:
                break
            labels.append(episode.label)
        wanted.add(str(episode.path))
    paths = {str(e.path) for e in waiting(series)} & wanted
    return (series, paths) if paths else None


def waits_now(series, episode) -> bool:
    """The episode has not been looked at since its file changed (or has more episodes to compare with now), and can
    be: the player's page asks again in a while (``webui/pages/videos.py`` ``_skips`` — "wait")."""
    if not available() or series.single:
        return False
    try:
        return str(episode.path) in {str(e.path) for e in waiting(series)}
    except (OSError, ValueError):
        return False


def now_round(settings: dict, *, stop=None, seconds: float = 45.0) -> dict:
    """The duty's round while the person is at the computer, watches or downloads: the episode opened last and the ones
    after it (``_now_task``), ``seconds`` at most between episodes.  {"done": episodes looked at, "more": bool}."""
    from core import video_library
    if not available():
        return {"done": 0, "more": False}
    root = Path(video_library.video_root(settings))
    if not root.is_dir():
        return {"done": 0, "more": False}
    every = video_library.LIBRARY.items(str(root))
    task = _now_task(every)
    if task is None:
        return {"done": 0, "more": False}
    series, paths = task
    failed_at = _UNWRITABLE.get(str(series.path))
    if failed_at is not None and time.monotonic() - failed_at < UNWRITABLE_WAIT:
        return {"done": 0, "more": False}
    with _LOCK:
        first = next((e.label for e in series.episodes if str(e.path) == _NOW.get("path")), "")
    try:
        done = find_series(series, stop=stop, deadline=time.monotonic() + seconds, first=first, only=paths)
    except Exception as exc:   # noqa: BLE001 - a series that fails is left for a while, as in the usual round
        _LOG.warning("skips of %s (opened now): %s: %s", series.path, type(exc).__name__, exc)
        _UNWRITABLE[str(series.path)] = time.monotonic()
        return {"done": 0, "more": False}
    return {"done": done, "more": _now_task(every) is not None and str(series.path) not in _UNWRITABLE}


def _origin(path: Path) -> float:
    """The file's first moment on its own clock (an MPEG-TS begins at 1.4 s or so): the player counts from it."""
    import av
    try:
        with av.open(str(path)) as box:
            return float(box.start_time / av.time_base) if box.start_time else 0.0
    except (av.FFmpegError, OSError):
        return 0.0


def _in_order(every: list) -> list:
    """(v5.44.151) [(series, the episode it was stopped at — "" when never watched)] — the series watched last
    first, then the ones whose files are the newest: with one thread a long series takes an hour, and the marks are
    wanted where the person watches."""
    from core import video_library as V
    out = []
    for series in every:
        at, last = 0, ""
        try:
            keys = V.memory_keys(series)
            at = int(V.PROGRESS.last_at(keys) or 0)
            last = str((V.PROGRESS.view(keys) or {}).get("last") or "") if at else ""
        except Exception as exc:  # noqa: BLE001 - the memory of what was watched is not read: the folder's order
            _LOG.debug("skips: what was watched of %s not read: %s", series.path, exc)
        if "/" in last:                                  # an episode of a season's sub-folder: by the series' order
            last = ""
        out.append((-at, -float(series.mtime or 0.0), len(out), series, last))
    return [(series, last) for _at, _mtime, _n, series, last in sorted(out, key=lambda row: row[:3])]


def background_round(settings: dict, *, stop=None, seconds: float = 45.0) -> dict:
    """The background duty: the series of the video folder whose episodes wait, looked at for ``seconds`` at most.
    {"done": episodes looked at, "more": bool}."""
    from core import video_library
    if not available():
        return {"done": 0, "more": False}
    root = Path(video_library.video_root(settings))
    if not root.is_dir():
        return {"done": 0, "more": False}
    deadline = time.monotonic() + seconds
    done, more = 0, False
    for series, last in _in_order(video_library.LIBRARY.items(str(root))):
        if stop is not None and stop():
            return {"done": done, "more": True}
        failed_at = _UNWRITABLE.get(str(series.path))
        if failed_at is not None and time.monotonic() - failed_at < UNWRITABLE_WAIT:
            continue
        try:
            if not waiting(series):
                continue
            if time.monotonic() >= deadline:
                more = True
                break
            done += find_series(series, stop=stop, deadline=deadline, first=last)
            more = more or (bool(waiting(series)) and str(series.path) not in _UNWRITABLE)
        except Exception as exc:   # noqa: BLE001 - one series that fails does not hold the others up
            _LOG.warning("skips of %s: %s: %s", series.path, type(exc).__name__, exc)
            _UNWRITABLE[str(series.path)] = time.monotonic()
    return {"done": done, "more": more}
