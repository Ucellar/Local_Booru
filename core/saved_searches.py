"""(v5.44.230) The searches of the gallery kept by the person: «Сохранить этот поиск» — and the search is a link in
the gallery's side column from then on (the owner chose it from the list of ideas, 29.11.2026).

A kept search is what the gallery's address says of it — the tags, the section, the site, the order — under a name
(the tags themselves unless another is given).  They live in ``saved_searches.json`` of the settings folder (written
whole or not at all, the last good copy kept: ``core.file_safety``), the newest first, :data:`LIMIT` at most.
"""
from __future__ import annotations

import json
import secrets
import threading
import time
from pathlib import Path

FILE = "saved_searches.json"
LIMIT = 60
MAX_TAGS = 1000
MAX_NAME = 80
_LOCK = threading.Lock()
_FIELDS = ("tags", "section", "source", "order")
_DEFAULTS = {"section": "all", "source": "all", "order": "newest"}


def _file() -> Path:
    from core.paths import SETTINGS_DIR
    return Path(SETTINGS_DIR) / FILE


def _clean(entry) -> "dict | None":
    if not isinstance(entry, dict):
        return None
    tags = " ".join(str(entry.get("tags") or "").split())[:MAX_TAGS]
    out = {"tags": tags}
    for key, default in _DEFAULTS.items():
        value = str(entry.get(key) or default).strip()[:120] or default
        out[key] = value
    if not tags and all(out[key] == default for key, default in _DEFAULTS.items()):
        return None                                   # the whole gallery is no search
    out["name"] = " ".join(str(entry.get("name") or "").split())[:MAX_NAME] or tags or out["section"]
    out["id"] = str(entry.get("id") or "") or secrets.token_hex(4)
    try:
        out["at"] = float(entry.get("at") or 0) or time.time()
    except (TypeError, ValueError):
        out["at"] = time.time()
    return out


def _same(one: dict, other: dict) -> bool:
    return all(one.get(key) == other.get(key) for key in _FIELDS)


def _read() -> list:
    from core import file_safety
    kept = file_safety.read_json_kept(_file(), list, what="saved searches") or []
    out = []
    for entry in kept:
        clean = _clean(entry)
        if clean is not None and not any(_same(clean, known) for known in out):
            out.append(clean)
    return out[:LIMIT]


def _write(entries: list) -> None:
    from core import file_safety
    file_safety.write_json_kept(_file(), json.dumps(entries[:LIMIT], ensure_ascii=False, indent=1), list)


def listed() -> list:
    """The kept searches, the newest first: [{"id", "name", "tags", "section", "source", "order", "at"}]."""
    with _LOCK:
        try:
            return _read()
        except OSError:
            return []


def find(search: dict) -> "dict | None":
    """The kept search that is ``search`` (the same tags, section, site and order), or None."""
    wanted = _clean({**search, "name": "x"})
    if wanted is None:
        return None
    return next((entry for entry in listed() if _same(entry, wanted)), None)


def save(search: dict) -> "dict | None":
    """Keep ``search`` ({"tags", "section", "source", "order", "name"}); the one kept already gets the new name and
    comes first.  None — nothing to keep (no tags and the whole gallery)."""
    entry = _clean({**search, "id": "", "at": time.time()})
    if entry is None:
        return None
    with _LOCK:
        entries = _read()
        for known in entries:
            if _same(known, entry):
                entry["id"] = known["id"]
        entries = [entry] + [known for known in entries if known["id"] != entry["id"]]
        _write(entries)
    return entry


def remove(search_id: str) -> bool:
    """Forget the kept search ``search_id``.  True — it was there."""
    with _LOCK:
        entries = _read()
        left = [entry for entry in entries if entry["id"] != str(search_id)]
        if len(left) == len(entries):
            return False
        _write(left)
    return True
