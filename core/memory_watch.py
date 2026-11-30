"""(v5.44.204) What the program's memory is made of when it keeps growing — the owner's parser hang at 25 GB
(``docs/memory/todo.md``), whose cause nobody saw: limits were added in 5.44.201 by guess, nothing measured it.

A thread of the program looks at its own memory every :data:`EVERY` seconds (``core/memory_guard``: on Windows the
private bytes — what the program holds, paged out or not).  At each step of :data:`STEPS_MB` it writes once a report to
the program's logs (``logs/memory_<time>.txt``), and a line to its journal:

* what was running (the parser and its queues, the page tasks), the threads by name;
* from :data:`TRACE_FROM_MB` on (memory no program of this kind needs): the Python heap — :mod:`tracemalloc` follows
  new allocations, the next report names the lines of code that grew most; when the heap is small and the process big,
  the growth is native (pictures, video, models, SQLite) — the report says which of those objects are alive and how
  large (the objects by type, the large ``bytes``, numpy arrays and PIL pictures among them).

(v5.44.210) Following every allocation slows every line of Python, and a walk of all objects stops the program while
it lasts: 5.44.205 began both at 1.5 GB — which the owner's archive holds in ordinary work — and left the following on
until the program closed: the whole program lagged («очень сильно лагает прога», 24.11.2026).  Now the light report
at every step, the heavy look only from :data:`TRACE_FROM_MB`, for :data:`TRACE_FOR` seconds at most (or until the
memory is back under it), the walk of the objects bounded by :data:`OBJECT_SCAN_SECONDS` and without a collection.

When the program holds more than :data:`PAUSE_SHARE` of the computer's memory and the parser runs, the parser is
paused (its pause button: the files in work are finished, new ones wait) before the computer hangs, with a line of its
journal pointing to the report; «Продолжить» goes on.  This does not cure the cause: the report is the way to it.

Never raises into the program; the report holds names of code and counts, not file names or addresses.
"""
from __future__ import annotations

import gc
import logging
import sys
import threading
import time
from collections import Counter
from pathlib import Path

_LOG = logging.getLogger("local_booru.memory_watch")

EVERY = 15.0
STEPS_MB = (3072, 6144, 12288, 24576)
TRACE_FROM_MB = 6144            # the heavy look (allocations followed, the objects walked) — never in ordinary work
TRACE_FOR = 600.0               # …for this many seconds at most
PAUSE_SHARE = 0.6               # of the computer's memory held by the program → the parser waits
PAUSE_FLOOR_MB = 6144           # …never below this (a small computer: the steps above say it first)
TRACE_FRAMES = 3
TOP = 25
OBJECT_SCAN_BLOCKS = 20_000_000  # more Python blocks than this: the objects are not walked
OBJECT_SCAN_SECONDS = 5.0

_STATE: dict = {"thread": None, "stop": None, "done": set(), "baseline": None, "paused_at": 0.0, "traced_at": 0.0}
_LOCK = threading.Lock()


def held_bytes(snapshot: dict) -> int:
    """What the program holds: private bytes where the system says them, else its resident set."""
    return int(snapshot.get("private_bytes") or snapshot.get("rss_bytes") or 0)


def start(*, snapshot=None, folder: Path | None = None, every: float = EVERY) -> None:
    """Begin watching (once a run of the program; the checks give their own ``snapshot`` and ``folder``)."""
    with _LOCK:
        if _STATE["thread"] is not None and _STATE["thread"].is_alive():
            return
        stop = threading.Event()
        _STATE.update(stop=stop, done=set(), baseline=None, paused_at=0.0, traced_at=0.0)
        thread = threading.Thread(target=_watch, args=(stop, snapshot, folder, every), name="memory-watch", daemon=True)
        _STATE["thread"] = thread
        thread.start()


def stop() -> None:
    with _LOCK:
        if _STATE["stop"] is not None:
            _STATE["stop"].set()
        thread = _STATE["thread"]
    if thread is not None and thread is not threading.current_thread():
        thread.join(5)


def _watch(stop: threading.Event, snapshot, folder, every: float) -> None:
    while not stop.wait(every):
        try:
            check(snapshot=snapshot, folder=folder)
        except Exception:  # noqa: BLE001 - the watch must never take the program down; it says why once
            from core.quiet import passed
            passed("core.memory_watch._watch")


def check(*, snapshot=None, folder: Path | None = None) -> Path | None:
    """One look: a report when a new step is passed (its path), the parser paused when the program holds too much."""
    from core.memory_guard import process_memory_snapshot
    now = (snapshot or process_memory_snapshot)()
    held = held_bytes(now)
    total = int(now.get("total_bytes") or 0)
    report = None
    heavy = held >= TRACE_FROM_MB * 1024 * 1024
    passed = [step for step in STEPS_MB if held >= step * 1024 * 1024 and step not in _STATE["done"]]
    if passed:
        _STATE["done"].update(passed)
        report = write_report(now, folder=folder, step=max(passed))
    limit = max(PAUSE_FLOOR_MB * 1024 * 1024, int(total * PAUSE_SHARE)) if total else 0
    job = _running_parser() if limit and held >= limit else None
    if job is not None:
        if report is None:                    # the pause always comes with what the memory was made of
            report = write_report(now, folder=folder, step=held // (1024 * 1024))
        _pause_parser(job, held, report)
    if not heavy and _STATE["traced_at"] < 0:
        _STATE["traced_at"] = 0.0             # back under it: a later rise may be followed again
    if heavy and not tracing() and not _STATE["traced_at"]:
        _begin_trace()                        # the next report names the lines that grew from here
    elif tracing() and (not heavy or time.monotonic() - _STATE["traced_at"] > TRACE_FOR):
        if heavy and _STATE["baseline"] is not None:
            report = write_report(now, folder=folder, step=held // (1024 * 1024)) or report
        _end_trace()
    return report


def tracing() -> bool:
    import tracemalloc
    return tracemalloc.is_tracing()


def _begin_trace() -> None:
    import tracemalloc
    tracemalloc.start(TRACE_FRAMES)
    _STATE["baseline"] = tracemalloc.take_snapshot()
    _STATE["traced_at"] = time.monotonic()


def _end_trace() -> None:
    """The allocations no longer followed (every line of Python at its speed again); a later step may follow again
    only after the memory was back under :data:`TRACE_FROM_MB`."""
    import tracemalloc
    tracemalloc.stop()
    _STATE["baseline"] = None
    if _STATE["traced_at"] and time.monotonic() - _STATE["traced_at"] > TRACE_FOR:
        _STATE["traced_at"] = -1.0            # followed for its time: not again in this run while it stays high
    else:
        _STATE["traced_at"] = 0.0


def _running_parser():
    try:
        from core.parser import jobs
    except ImportError:
        return None
    job = jobs.current()
    return job if job is not None and job.status == "running" else None


def _pause_parser(job, held: int, report: Path | None) -> None:
    job.pause()
    _STATE["paused_at"] = time.time()
    where = f" Отчёт: {report.name}." if report is not None else ""
    job._on_log(f"ПАУЗА ПО ПАМЯТИ: программа держит {held / 2**30:.1f} ГБ — парсер ждёт, чтобы компьютер не завис."
                f"{where} «Продолжить» — дальше.")
    _LOG.warning("parser paused: the program holds %.1f GB", held / 2**30)


# ── the report ────────────────────────────────────────────────────────────────
def write_report(now: dict, *, folder: Path | None = None, step: int = 0) -> Path | None:
    lines = [f"Local Booru — память программы ({time.strftime('%d.%m.%Y %H:%M:%S')}), шаг {step} МБ", ""]
    for title, part in (("Память", _numbers), ("Что работало", _work), ("Потоки", _threads),
                        ("Куча Python", _heap), ("Объекты", _objects)):
        lines.append(f"== {title} ==")
        try:
            lines.extend(part(now))
        except Exception as exc:  # noqa: BLE001 - one part that fails leaves the rest of the report
            lines.append(f"(не собрано: {type(exc).__name__})")
        lines.append("")
    text = "\n".join(lines)
    try:
        if folder is None:
            from core.paths import LOGS_DIR
            folder = Path(LOGS_DIR)
        folder.mkdir(parents=True, exist_ok=True)
        path = folder / f"memory_{time.strftime('%Y%m%d_%H%M%S')}_{step}.txt"
        path.write_text(text, encoding="utf-8")
    except OSError as exc:
        _LOG.warning("memory report not written: %s", exc)
        return None
    _LOG.warning("memory: the program holds %.1f GB — report %s", held_bytes(now) / 2**30, path.name)
    return path


def _numbers(now: dict) -> list:
    mb = 1024 * 1024
    return [f"держит (private): {int(now.get('private_bytes') or 0) // mb} МБ",
            f"в памяти (resident): {int(now.get('rss_bytes') or 0) // mb} МБ",
            f"свободно в системе: {int(now.get('available_bytes') or 0) // mb} из {int(now.get('total_bytes') or 0) // mb} МБ"]


def _work(_now: dict) -> list:
    out = []
    try:
        from core.parser import jobs
        job = jobs.current()
    except ImportError:
        job = None
    if job is not None:
        out.append(f"парсер: {job.status}, файлов {job.done}/{job.total}")
        runner = getattr(job, "_runner", None)
        if runner is not None:
            out.append(f"  открытых файлов в работе: {len(getattr(runner, '_open_now', {}) or {})}")
            spool = getattr(runner, "_spool", None)
            if spool is not None:
                out.append(f"  в очереди обратного поиска на диске: {_size_of(spool)}")
            for lane in [*(getattr(runner, "_lanes", None) or []), *(getattr(runner, "_rlanes", None) or [])]:
                owner = getattr(lane, "site", None) or getattr(lane, "service", None)
                name = getattr(owner, "host", None) or getattr(owner, "name", None) or "?"
                out.append(f"  очередь {name}: {_size_of(getattr(lane, '_queue', None))}")
    else:
        out.append("парсер не запущен")
    from core import page_jobs
    for task in page_jobs.running():
        out.append(f"задача: {task.kind}")
    return out


def _size_of(value) -> str:
    for name in ("qsize", "__len__", "count"):
        method = getattr(value, name, None)
        if callable(method):
            try:
                return str(method())
            except TypeError:
                continue
    return "?"


def _threads(_now: dict) -> list:
    names = Counter(_family(t.name) for t in threading.enumerate())
    return [f"всего: {sum(names.values())}"] + [f"{count:5d}  {name}" for name, count in names.most_common(TOP)]


def _family(name: str) -> str:
    """«parser-site_3» → «parser-site»: threads of one pool together."""
    base = name.rstrip("0123456789").rstrip("_-")
    return base or name


def _heap(_now: dict) -> list:
    import tracemalloc
    if not tracemalloc.is_tracing():
        return ["(не отслеживалась)"]
    current, peak = tracemalloc.get_traced_memory()
    out = [f"отслеживается с первого шага: сейчас {current // 2**20} МБ, пик {peak // 2**20} МБ",
           "больше всего выросло с первого шага (строка кода: прирост, число блоков):"]
    snap = tracemalloc.take_snapshot().filter_traces((tracemalloc.Filter(False, tracemalloc.__file__),))
    base = _STATE.get("baseline")
    stats = snap.compare_to(base, "traceback") if base is not None else snap.statistics("traceback")
    for stat in stats[:TOP]:
        grown = getattr(stat, "size_diff", stat.size)
        if grown <= 0:
            continue
        frames = [f"{_code(frame.filename)}:{frame.lineno}" for frame in stat.traceback][-3:]
        out.append(f"  +{grown // 1024} КБ  ×{getattr(stat, 'count_diff', stat.count)}  {' ← '.join(reversed(frames))}")
    return out


def _code(filename: str) -> str:
    """A file of the program as its path in the project; any other — its name only (no user's folders)."""
    path = Path(filename)
    parts = path.parts
    for root in ("core", "webui", "ui", "tools"):
        if root in parts:
            return "/".join(parts[parts.index(root):])
    return path.name


def _objects(_now: dict) -> list:
    blocks = sys.getallocatedblocks()
    if not tracing():                          # the heavy look only (TRACE_FROM_MB): a walk stops the program meanwhile
        return [f"блоков памяти Python: {blocks} — обход объектов только от {TRACE_FROM_MB // 1024} ГБ"]
    if blocks > OBJECT_SCAN_BLOCKS:            # the walk would itself take gigabytes and minutes: the heap says enough
        return [f"блоков памяти Python: {blocks} — обход объектов пропущен (слишком много)"]
    kinds = Counter()
    big_bytes, big_bytes_size = 0, 0
    arrays, arrays_size = 0, 0
    pictures, pictures_size = 0, 0
    numpy = sys.modules.get("numpy")
    pil = sys.modules.get("PIL.Image")
    # (24.11.2026) «>=»: the clock of Windows goes in steps of milliseconds — a walk given no time went on to its end
    deadline = time.monotonic() + OBJECT_SCAN_SECONDS
    for n, obj in enumerate(gc.get_objects()):
        if n % 20000 == 0 and time.monotonic() >= deadline:
            kinds["(обход прерван по времени)"] += 1
            break
        kind = type(obj)
        kinds[f"{kind.__module__}.{kind.__qualname__}"] += 1
        if numpy is not None and isinstance(obj, numpy.ndarray):
            arrays += 1
            arrays_size += int(obj.nbytes)
        elif pil is not None and isinstance(obj, pil.Image):
            pictures += 1
            pictures_size += int(obj.width) * int(obj.height) * max(1, len(obj.getbands()))
    seen: set = set()
    deadline = time.monotonic() + OBJECT_SCAN_SECONDS
    for holder in gc.get_objects():           # bytes are not followed by the collector: those its objects hold
        if time.monotonic() >= deadline:
            break
        for obj in gc.get_referents(holder):
            if isinstance(obj, (bytes, bytearray)) and len(obj) >= 1 << 20 and id(obj) not in seen:
                seen.add(id(obj))
                big_bytes += 1
                big_bytes_size += len(obj)
    out = [f"блоков памяти Python: {blocks}",
           f"массивы numpy: {arrays}, {arrays_size // 2**20} МБ",
           f"картинки PIL: {pictures}, ~{pictures_size // 2**20} МБ",
           f"байты больше 1 МБ: {big_bytes}, {big_bytes_size // 2**20} МБ",
           "больше всего объектов:"]
    out += [f"  {count:9d}  {name}" for name, count in kinds.most_common(TOP)]
    return out
