"""(v5.44.227) Where the program's windows were, kept between runs: the address of the page the main window showed
and the tabs of the window of tabs — the program opens there again (the owner, 29.11.2026: «при перезапуске галереи
откатывается на 1 страницу и выходит с той картинки на которой был»).

An address here is a path of the program's pages with its query («/post/77?i=5&tags=lake») — never the server's
host and port (another port at every start) and never the address that carries the session key («/auth»).  What is
kept goes into ``window_place.json`` of the settings folder a moment after the last change — written by one thread of
this module, not by the window's (a file busy for a moment is waited for there) — and at once when the window closes
(:func:`flush`); a program that was killed still has the place it wrote last.

The setting «Открывать там, где закрыли» (``window_restore_place``, on by default) is asked at the start only
(:func:`start_address`, :func:`start_tabs`): the place is remembered either way.
"""
from __future__ import annotations

import json
import logging
import threading
from pathlib import Path
from urllib.parse import parse_qsl, urlencode, urlsplit

_LOG = logging.getLogger("local_booru.window_place")

FILE = "window_place.json"
WRITE_AFTER = 1.0                 # seconds after the last change: a row of quick pages is one write
MAX_ADDRESS = 2000
MAX_TABS = 12                     # tabs opened again at the start (each is a page of its own)
MAX_TITLE = 120
# pages that are no place to come back to: the door with the session key, the answers of the program and its files,
# the phone's pages (the phone's own), a random card (another one every time)
_NOT_PLACES = ("/auth", "/api/", "/static/", "/media/", "/thumb/", "/m/", "/random", "/favicon")
# what an address says only of the moment it was opened at: «play it, on the whole screen» of an episode, and the
# word of this module — a page opened again at the start does not begin to play by itself (STILL)
_OF_THE_MOMENT = ("play", "full", "still")
STILL = "still"

_LOCK = threading.Lock()
_STATE = {"main": "", "tabs": []}
_LOADED = False
_DIRTY = threading.Event()
_WRITER: threading.Thread | None = None


def _file() -> Path:
    from core.paths import SETTINGS_DIR
    return Path(SETTINGS_DIR) / FILE


def place(address) -> str:
    """``address`` as a place to come back to — its path and query —, or "" when it is none: not a page of the
    program, the session's door, an answer of the program, a file."""
    value = str(address or "")
    if "://" in value.split("?", 1)[0]:                      # a whole address: its path and query
        parts = urlsplit(value)
        value = parts.path + ("?" + parts.query if parts.query else "")
    if (not value.startswith("/") or value.startswith("//") or "\\" in value or len(value) > MAX_ADDRESS
            or any(ord(ch) < 32 or ord(ch) == 127 for ch in value)):
        return ""
    path, _mark, query = value.partition("?")
    if path == "/" or any(path == skip.rstrip("/") or path.startswith(skip) for skip in _NOT_PLACES):
        return ""
    if query and any(name in query for name in _OF_THE_MOMENT):
        pairs = [(k, v) for k, v in parse_qsl(query, keep_blank_values=True) if k not in _OF_THE_MOMENT]
        query = urlencode(pairs)
    return path + ("?" + query if query else "")


def _load() -> None:
    global _LOADED
    with _LOCK:
        if _LOADED:
            return
        _LOADED = True
    from core import file_safety
    try:
        kept = file_safety.read_json_kept(_file(), dict, what="the place of the window") or {}
    except OSError as exc:
        _LOG.warning("the place of the window not read: %s", exc)
        kept = {}
    main = place(kept.get("main"))
    tabs = []
    for entry in kept.get("tabs") if isinstance(kept.get("tabs"), list) else []:
        if isinstance(entry, (list, tuple)) and entry and place(entry[0]):
            tabs.append([place(entry[0]), str(entry[1] if len(entry) > 1 else "")[:MAX_TITLE]])
    with _LOCK:
        if not _STATE["main"]:
            _STATE["main"] = main
        if not _STATE["tabs"]:
            _STATE["tabs"] = tabs[:MAX_TABS]


def kept() -> dict:
    """{"main": the main window's place ("" — none), "tabs": [[place, title], …]} as remembered now."""
    _load()
    with _LOCK:
        return {"main": _STATE["main"], "tabs": [list(entry) for entry in _STATE["tabs"]]}


def remember(address) -> bool:
    """The main window shows ``address`` now.  True — it is a place and it is kept."""
    found = place(address)
    if not found:
        return False
    _load()
    with _LOCK:
        if _STATE["main"] == found:
            return True
        _STATE["main"] = found
    _changed()
    return True


def remember_tabs(tabs) -> None:
    """The tabs of the window of tabs now: [(address, title), …] in their order ([] — the window is closed).  A tab
    that shows no place of the program is left out."""
    found = []
    for entry in tabs or ():
        where = place(entry[0] if isinstance(entry, (list, tuple)) else entry)
        if where:
            title = entry[1] if isinstance(entry, (list, tuple)) and len(entry) > 1 else ""
            found.append([where, str(title or "")[:MAX_TITLE]])
    found = found[:MAX_TABS]
    _load()
    with _LOCK:
        if _STATE["tabs"] == found:
            return
        _STATE["tabs"] = found
    _changed()


def enabled(settings: dict | None) -> bool:
    return bool((settings or {}).get("window_restore_place", True))


def start_address(settings: dict | None) -> str:
    """The page the main window opens at the start: where it was closed — with the word that its video does not
    begin by itself (``still=1``: booru.js, the page of a series) —, "" — the usual first page (nothing kept, or
    «Открывать там, где закрыли» is off)."""
    return still(kept()["main"]) if enabled(settings) else ""


def still(address: str) -> str:
    """``address`` with the word «opened again at the start: do not begin to play» ("" stays "")."""
    if not address:
        return ""
    return f"{address}{'&' if '?' in address else '?'}{STILL}=1"


def start_tabs(settings: dict | None) -> list:
    """[[place, title], …] — the tabs to open again at the start ([] — none, or the setting is off)."""
    return kept()["tabs"] if enabled(settings) else []


def _changed() -> None:
    global _WRITER
    _DIRTY.set()
    with _LOCK:
        if _WRITER is not None and _WRITER.is_alive():
            return
        _WRITER = threading.Thread(target=_write_loop, name="window-place", daemon=True)
        _WRITER.start()


def _write_loop() -> None:
    import time
    while True:
        _DIRTY.wait()
        time.sleep(WRITE_AFTER)
        _write()


def _write() -> None:
    if not _DIRTY.is_set():
        return
    _DIRTY.clear()
    with _LOCK:
        payload = {"main": _STATE["main"], "tabs": [list(entry) for entry in _STATE["tabs"]]}
    from core import file_safety
    try:
        file_safety.write_json_kept(_file(), json.dumps(payload, ensure_ascii=False, indent=1), dict)
    except OSError as exc:
        _DIRTY.set()                                  # the next change, or the exit, writes it
        _LOG.warning("the place of the window not written: %s", exc)


def flush() -> None:
    """Write what changed now (the window closes)."""
    _write()


def forget_for_tests() -> None:
    """As a program just started: nothing in memory, the file read anew."""
    global _LOADED
    with _LOCK:
        _STATE["main"], _STATE["tabs"] = "", []
        _LOADED = False
    _DIRTY.clear()
