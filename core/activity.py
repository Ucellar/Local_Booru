"""(v5.44.231) What was watched and read, by days — for «Статистика» (the owner, 29.11.2026: «статистика как в
Steam: часы просмотра, прочитанные главы — имба делай»).

The memories of reading and watching keep where a title was left and what was finished — not when, and not for how
long: there was nothing to count hours from.  From this version on the program writes a small journal of its own,
``activity.json`` of the settings folder: for each day — the seconds each series was watched and the chapters of each
title read to their end.  Nothing of before this version is in it.

* :func:`watched` — the player told where an episode is (``video_library.record_file``, every few seconds while it
  plays): the time of the clock since its last word is added to the day when the place moved on meanwhile (a pause,
  a page left open, a jump back count nothing; a jump forward counts as the clock went, not as the place moved).
* :func:`read` — a chapter was read to its end for the first time (``Progress.record``).
* :func:`summary` — the totals, the last two weeks, the days of the last month, the titles by time and by chapters.

Kept in memory and written a little later by one thread of this module (and at once by :func:`flush` — the exit).
"""
from __future__ import annotations

import datetime
import json
import logging
import threading
import time
from pathlib import Path

_LOG = logging.getLogger("local_booru.activity")

FILE = "activity.json"
KEEP_DAYS = 800                    # days kept (older ones are dropped at a write)
WRITE_AFTER = 20.0                 # seconds after a change: an episode playing is one write in that time
GAP = 90.0                         # seconds between two words of the player that still count as watching
MAX_NAME = 160

_LOCK = threading.Lock()
_STATE: dict = {"loaded": False, "days": {}, "names": {}}
_LAST: dict = {}                   # series key -> (unit, place, clock) of the player's last word
_DIRTY = threading.Event()
_WRITER: "threading.Thread | None" = None


def _file() -> Path:
    from core.paths import SETTINGS_DIR
    return Path(SETTINGS_DIR) / FILE


def today(now: float | None = None) -> str:
    return datetime.date.fromtimestamp(now if now is not None else time.time()).isoformat()


def _load() -> None:
    with _LOCK:
        if _STATE["loaded"]:
            return
        _STATE["loaded"] = True
    from core import file_safety
    try:
        kept = file_safety.read_json_kept(_file(), dict, what="the journal of what was watched and read") or {}
    except OSError as exc:
        _LOG.warning("the journal of what was watched and read not read: %s", exc)
        kept = {}
    days = {}
    for day, entry in (kept.get("days") or {}).items() if isinstance(kept.get("days"), dict) else ():
        if not isinstance(entry, dict):
            continue
        clean = {}
        for kind in ("watch", "read"):
            part = entry.get(kind)
            if isinstance(part, dict):
                clean[kind] = {str(k): float(v) for k, v in part.items() if isinstance(v, (int, float)) and v > 0}
        if clean:
            days[str(day)] = clean
    names = {str(k): str(v)[:MAX_NAME] for k, v in (kept.get("names") or {}).items()} \
        if isinstance(kept.get("names"), dict) else {}
    with _LOCK:
        for day, entry in days.items():                # what this run added before the file was read stays added
            mine = _STATE["days"].setdefault(day, {})
            for kind, part in entry.items():
                box = mine.setdefault(kind, {})
                for key, value in part.items():
                    box[key] = box.get(key, 0.0) + value
        for key, name in names.items():
            _STATE["names"].setdefault(key, name)


def _add(kind: str, key: str, amount: float, name: str = "", now: float | None = None) -> None:
    _load()
    with _LOCK:
        box = _STATE["days"].setdefault(today(now), {}).setdefault(kind, {})
        box[key] = box.get(key, 0.0) + amount
        if name:
            _STATE["names"][key] = str(name)[:MAX_NAME]
    _changed()


def watched(series: str, unit: str, place: float, *, name: str = "", now: float | None = None) -> float:
    """The player's word: the episode ``unit`` of ``series`` is at ``place`` seconds.  The seconds added to today
    (0 — the first word of this play, a pause, a jump back, a word after a long silence)."""
    clock = now if now is not None else time.time()
    try:
        place = float(place or 0)
    except (TypeError, ValueError):
        return 0.0
    if name:
        _load()
    with _LOCK:
        last = _LAST.get(series)
        _LAST[series] = (str(unit), place, clock)
        if name:                                       # its name by now, whenever the player says it
            _STATE["names"][str(series)] = str(name)[:MAX_NAME]
    if last is None or last[0] != str(unit):
        return 0.0
    passed, moved = clock - last[2], place - last[1]
    if not (0 < passed <= GAP) or moved < 0.5:
        return 0.0
    _add("watch", str(series), passed, name, clock)
    return passed


def read(kind: str, title: str, *, name: str = "", now: float | None = None) -> None:
    """A chapter of the title (``kind`` — "manga" or "manhwa") was read to its end for the first time."""
    _add("read", f"{kind}:{title}", 1.0, name, now)


def summary(*, now: float | None = None, recent: int = 14, chart: int = 30, top: int = 30) -> dict:
    """{"since": the first day of the journal ("" — empty), "watch_all", "watch_recent" — seconds, "read_all",
    "read_recent" — chapters, "days": [{"day", "watch", "read"}] of the last ``chart`` days (the oldest first),
    "series": [{"key", "name", "all", "recent"}] by seconds, "titles": [{"key", "kind", "id", "name", "all",
    "recent"}] by chapters} — ``recent``: the last ``recent`` days."""
    _load()
    clock = now if now is not None else time.time()
    with _LOCK:
        days = {day: {kind: dict(part) for kind, part in entry.items()} for day, entry in _STATE["days"].items()}
        names = dict(_STATE["names"])
    edge = today(clock - (recent - 1) * 86400.0)
    series: dict = {}
    titles: dict = {}
    for day, entry in days.items():
        fresh = day >= edge
        for key, seconds in (entry.get("watch") or {}).items():
            item = series.setdefault(key, {"key": key, "name": names.get(key, ""), "all": 0.0, "recent": 0.0})
            item["all"] += seconds
            item["recent"] += seconds if fresh else 0.0
        for key, count in (entry.get("read") or {}).items():
            kind, _mark, ident = key.partition(":")
            item = titles.setdefault(key, {"key": key, "kind": kind, "id": ident, "name": names.get(key, ""),
                                           "all": 0, "recent": 0})
            item["all"] += int(count)
            item["recent"] += int(count) if fresh else 0
    line = []
    for back in range(chart - 1, -1, -1):
        day = today(clock - back * 86400.0)
        entry = days.get(day) or {}
        line.append({"day": day, "watch": sum((entry.get("watch") or {}).values()),
                     "read": int(sum((entry.get("read") or {}).values()))})
    return {"since": min(days) if days else "",
            "watch_all": sum(item["all"] for item in series.values()),
            "watch_recent": sum(item["recent"] for item in series.values()),
            "read_all": sum(item["all"] for item in titles.values()),
            "read_recent": sum(item["recent"] for item in titles.values()),
            "days": line,
            "series": sorted(series.values(), key=lambda item: (-item["all"], item["name"]))[:top],
            "titles": sorted(titles.values(), key=lambda item: (-item["all"], item["name"]))[:top]}


def of_series(series: str, *, now: float | None = None, recent: int = 14) -> tuple:
    """(seconds watched in all, in the last ``recent`` days) of one series."""
    _load()
    edge = today((now if now is not None else time.time()) - (recent - 1) * 86400.0)
    total = fresh = 0.0
    with _LOCK:
        for day, entry in _STATE["days"].items():
            seconds = (entry.get("watch") or {}).get(str(series), 0.0)
            total += seconds
            fresh += seconds if day >= edge else 0.0
    return total, fresh


def _changed() -> None:
    global _WRITER
    _DIRTY.set()
    with _LOCK:
        if _WRITER is not None and _WRITER.is_alive():
            return
        _WRITER = threading.Thread(target=_write_loop, name="activity-journal", daemon=True)
        _WRITER.start()


def _write_loop() -> None:
    while True:
        _DIRTY.wait()
        time.sleep(WRITE_AFTER)
        _write()


def _write() -> None:
    if not _DIRTY.is_set():
        return
    _DIRTY.clear()
    edge = today(time.time() - KEEP_DAYS * 86400.0)
    with _LOCK:
        for day in [day for day in _STATE["days"] if day < edge]:
            del _STATE["days"][day]
        used = {key for entry in _STATE["days"].values() for part in entry.values() for key in part}
        payload = {"v": 1,
                   "days": {day: {kind: {k: round(v, 1) for k, v in part.items()} for kind, part in entry.items()}
                            for day, entry in sorted(_STATE["days"].items())},
                   "names": {key: name for key, name in _STATE["names"].items() if key in used}}
    from core import file_safety
    try:
        file_safety.write_json_kept(_file(), json.dumps(payload, ensure_ascii=False), dict)
    except OSError as exc:
        _DIRTY.set()                                   # the next change, or the exit, writes it
        _LOG.warning("the journal of what was watched and read not written: %s", exc)


def flush() -> None:
    """Write what changed now (the program closes)."""
    _write()


def forget_for_tests() -> None:
    with _LOCK:
        _STATE.update(loaded=False, days={}, names={})
        _LAST.clear()
    _DIRTY.clear()
