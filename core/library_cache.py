"""(v5.44.228) What a library read from its folder, kept between runs.

The folders of manga and manhwa are read whole at every start of the program — every title's folder listed, every
archive opened: on the owner's disk 40 seconds for 172 manga and 21 for 27 manhwa (his journal of 28.11.2026), and the
first opening of «Манга» or «Манхва» waited for it.  Nothing was remembered: the next start read it all again.

Now a library writes what it read here (:func:`save` — after every reading of the folder) and at its first request of
a run takes it from here (:func:`load`): the page opens at once with the titles as they were when the program last
read the folder, while the folder is read again in the background as before — its news (a title put there while the
program was closed) comes when that reading is done.  «Обновить» of the page and a change the program makes itself
(``Library.invalidate``, ``refresh=True``) read the folder for real, as before.

The file is this program's own, in its cache folder: written whole or not at all, read back only by the same version
of the program (:data:`FORMAT` and the program's version are in it — a library whose classes changed never meets an
old file) and only for the same folder.  A file that cannot be read is no file: the folder is read.
"""
from __future__ import annotations

import hashlib
import logging
import pickle
import threading
import time
from pathlib import Path

_LOG = logging.getLogger("local_booru.library_cache")

FORMAT = 1
MAX_BYTES = 512 * 1024 * 1024         # a file larger than this is not this module's


def path(name: str) -> Path:
    from core.paths import CACHE_DIR
    return Path(CACHE_DIR) / f"library_{name}.bin"


def _version() -> str:
    try:
        from core.version import VERSION
        return str(VERSION)
    except ImportError:
        return ""


_SAVED: dict = {}                     # {name: (root, the digest of the items written last)} of this run
_SAVED_LOCK = threading.Lock()


def save(name: str, root: str, items: list) -> bool:
    """The library ``name`` («manga», «manhwa») as it was read from ``root`` just now.  True — it is in the file
    (written now, or the same as written before in this run: a folder read again and found as it was costs no
    writing)."""
    from core import file_safety
    try:
        body = pickle.dumps(items, protocol=pickle.HIGHEST_PROTOCOL)
        mark = (str(root), hashlib.blake2b(body, digest_size=16).hexdigest())
        with _SAVED_LOCK:
            if _SAVED.get(name) == mark:
                return True
        head = pickle.dumps({"format": FORMAT, "version": _version(), "root": str(root), "at": time.time(),
                             "titles": len(items)}, protocol=pickle.HIGHEST_PROTOCOL)
        file_safety.atomic_write_bytes(path(name), head + body)
        with _SAVED_LOCK:
            _SAVED[name] = mark
        return True
    except (OSError, pickle.PicklingError, TypeError, AttributeError, RecursionError) as exc:
        _LOG.warning("the %s library not kept for the next start: %s: %s", name, type(exc).__name__, exc)
        return False


def load(name: str, root: str) -> "list | None":
    """The library ``name`` as it was last read from ``root`` — None when nothing is kept for this folder by this
    version of the program, or the file cannot be read."""
    file = path(name)
    items = None
    try:
        if file.is_file() and file.stat().st_size <= MAX_BYTES:
            began = time.monotonic()
            with file.open("rb") as fh:
                head = pickle.load(fh)
                if (isinstance(head, dict) and head.get("format") == FORMAT and head.get("version") == _version()
                        and head.get("root") == str(root)):
                    items = pickle.load(fh)
    except Exception as exc:  # noqa: BLE001 - a file cut short, of other classes, not ours: the folder is read instead
        _LOG.info("the kept %s library not read (%s: %s): the folder is read", name, type(exc).__name__, exc)
        items = None
    if not isinstance(items, list):
        with _SAVED_LOCK:
            _SAVED.pop(name, None)        # whatever this run wrote before, the file is not it: the next reading writes
        return None
    _LOG.info("the %s library taken as it was read last time: %d title(s) in %.2f s (read %.0f min ago); "
              "the folder is read again in the background", name, len(items),
              time.monotonic() - began, max(0.0, time.time() - float(head.get("at") or 0)) / 60.0)
    return items


def forget(name: str) -> None:
    """Nothing kept for the library ``name`` (a check; a file that would mislead)."""
    with _SAVED_LOCK:
        _SAVED.pop(name, None)
    try:
        path(name).unlink(missing_ok=True)
    except OSError as exc:
        _LOG.debug("the kept %s library not removed: %s", name, exc)
