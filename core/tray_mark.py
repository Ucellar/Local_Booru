"""(v5.44.231) The program put away to the clock («значок возле часов»): the mark another copy of it reads.

A window hidden to the system tray is not seen, and the person starts the program once more — two copies on one
archive.  So a copy that hides its window leaves a mark here (its process number), and a copy that starts and finds
the mark of a living process asks that copy to show its window (:func:`ask_show`: a small file the first copy looks
for every second — :func:`show_asked`) and ends, instead of opening the archive a second time.  The mark goes when the
window is shown again and when the program ends; the mark of a process that is gone means nothing.

Files of the settings folder; no window, no Qt here.
"""
from __future__ import annotations

import json
import os
import time
from pathlib import Path

MARK = "tray_hidden.json"
ASK = "tray_show.ask"
ASK_WAIT = 5.0                    # seconds the second copy waits for the first to take the request


def _dir() -> Path:
    from core.paths import SETTINGS_DIR
    return Path(SETTINGS_DIR)


def hidden(pid: int | None = None) -> None:
    """This copy hid its window to the clock."""
    try:
        (_dir() / MARK).write_text(json.dumps({"pid": int(pid or os.getpid()), "at": time.time()}), encoding="utf-8")
    except OSError:
        pass                      # no mark: a second copy opens as before this version


def shown() -> None:
    """This copy shows its window again, or ends."""
    for name in (MARK, ASK):
        try:
            (_dir() / name).unlink(missing_ok=True)
        except OSError:
            pass


def other_copy(alive=None) -> int:
    """The process number of another copy of the program that sits by the clock now — 0 for none (no mark, this
    process's own, a process that is gone)."""
    try:
        kept = json.loads((_dir() / MARK).read_text(encoding="utf-8"))
        pid = int(kept.get("pid") or 0)
    except (OSError, ValueError, AttributeError, TypeError):
        return 0
    if pid <= 0 or pid == os.getpid():
        return 0
    if alive is None:
        from ui.program_window import _process_alive as alive
    try:
        return pid if alive(pid) else 0
    except OSError:
        return 0


def ask_show(wait: float = ASK_WAIT) -> bool:
    """Ask the copy by the clock to show its window.  True — it took the request (the file is gone)."""
    ask = _dir() / ASK
    try:
        ask.write_text(str(os.getpid()), encoding="utf-8")
    except OSError:
        return False
    deadline = time.monotonic() + wait
    while time.monotonic() < deadline:
        if not ask.exists():
            return True
        time.sleep(0.1)
    try:
        ask.unlink(missing_ok=True)
    except OSError:
        pass
    return False


def show_asked() -> bool:
    """The copy by the clock looks: another copy asked it to show its window (the request is taken)."""
    ask = _dir() / ASK
    try:
        if not ask.exists():
            return False
        ask.unlink()
        return True
    except OSError:
        return False
