"""(v5.44.232) «Мой список»: the titles of the sites the person marked — «В планах», «Читаю» / «Смотрю»,
«Прочитано» / «Просмотрено», «Брошено» — without downloading them (the owner chose it from the list of ideas,
29.11.2026: «новое делай все»).

A title here is known by its site's own name of it (``ident``: «remanga:<dir>», «nhentai:<number>», «yummy:<alias>» —
the page that marks it knows it: two addresses of one title are one line), and kept with what its page showed when it
was marked: the address, the names, the site, whether it is hentai (the mode hides it as it hides its page), and a
small copy of its cover (the covers of «Лента» are remembered until the program closes only).  The list lives in
``my_list.json`` of the settings folder (written whole or not at all, the last good copy kept —
``core.file_safety``), the covers — in ``my_list/`` beside it.

Nothing here asks a site or the program's gates: the pages do (``webui/pages/mylist.py``).
"""
from __future__ import annotations

import hashlib
import json
import logging
import threading
import time
from pathlib import Path

_LOG = logging.getLogger("local_booru.my_list")

FILE = "my_list.json"
COVERS = "my_list"
KINDS = ("manga", "manhwa", "video")
STATES = ("plan", "now", "done", "dropped")
# the words of a state: of a title that is read, of one that is watched
WORDS = {"plan": ("В планах", "В планах"), "now": ("Читаю", "Смотрю"), "done": ("Прочитано", "Просмотрено"),
         "dropped": ("Брошено", "Брошено")}
LIMIT = 5000
MAX_URL = 2000
MAX_NAME = 300
MAX_NAMES = 12

_LOCK = threading.RLock()
_ENTRIES: "dict | None" = None


def words(state: str, kind: str) -> str:
    """«Читаю» of a manga, «Смотрю» of a series ("" — not a state)."""
    pair = WORDS.get(state)
    return pair[1 if kind == "video" else 0] if pair else ""


def _file() -> Path:
    from core.paths import SETTINGS_DIR
    return Path(SETTINGS_DIR) / FILE


def covers_dir() -> Path:
    from core.paths import SETTINGS_DIR
    return Path(SETTINGS_DIR) / COVERS


def cover_name(ident: str) -> str:
    """The file of a title's cover in :func:`covers_dir`."""
    return hashlib.sha1(str(ident).encode("utf-8")).hexdigest()[:16] + ".jpg"


def _clean(entry) -> "dict | None":
    if not isinstance(entry, dict):
        return None
    ident = str(entry.get("ident") or "").strip()[:400]
    url = str(entry.get("url") or "").strip()[:MAX_URL]
    kind, state = str(entry.get("kind") or ""), str(entry.get("state") or "")
    if not ident or kind not in KINDS or state not in STATES or not url.startswith(("http://", "https://")):
        return None
    names = [" ".join(str(x).split())[:MAX_NAME] for x in entry.get("names") or [] if isinstance(x, str)]
    names = [x for n, x in enumerate(names) if x and x not in names[:n]][:MAX_NAMES]
    name = " ".join(str(entry.get("name") or "").split())[:MAX_NAME] or (names[0] if names else "")
    if not name:
        return None
    out = {"ident": ident, "url": url, "kind": kind, "state": state, "name": name,
           "names": names if names else [name], "site": str(entry.get("site") or "")[:80],
           "source": str(entry.get("source") or "")[:80], "hentai": bool(entry.get("hentai")),
           "cover": bool(entry.get("cover"))}
    for key in ("at", "added"):
        try:
            out[key] = float(entry.get(key) or 0) or time.time()
        except (TypeError, ValueError):
            out[key] = time.time()
    return out


def _load() -> dict:
    global _ENTRIES
    if _ENTRIES is None:
        from core import file_safety
        try:
            kept = file_safety.read_json_kept(_file(), list, what="my list") or []
        except OSError as exc:
            _LOG.warning("my list not read: %s", exc)
            kept = []
        entries = {}
        for entry in kept:
            clean = _clean(entry)
            if clean is not None:
                entries[clean["ident"]] = clean
        _ENTRIES = entries
    return _ENTRIES


def _write() -> None:
    from core import file_safety
    rows = sorted(_load().values(), key=lambda e: -e["at"])[:LIMIT]
    file_safety.write_json_kept(_file(), json.dumps(rows, ensure_ascii=False, indent=1), list)


def get(ident: str) -> "dict | None":
    """The line of the title ``ident`` — None: not in the list."""
    with _LOCK:
        entry = _load().get(str(ident))
        return dict(entry) if entry else None


def put(ident: str, state: str, *, url: str, kind: str, name: str, names=(), site: str = "", source: str = "",
        hentai: bool = False, picture: "bytes | None" = None, now: "float | None" = None) -> dict:
    """The title is in the list as ``state`` from now on (marked again — its line changed, its day of adding kept).
    ``picture`` — JPEG bytes of its cover (none — the one kept before stays).  ValueError — not a line of the list
    (no name, not a state, not an address); OSError — not written (the list is as it was)."""
    when = float(now if now is not None else time.time())
    with _LOCK:
        entries = _load()
        before = entries.get(str(ident))
        entry = _clean({"ident": ident, "url": url, "kind": kind, "state": state, "name": name,
                        "names": [name, *names], "site": site, "source": source, "hentai": hentai,
                        "cover": bool(picture) or bool(before and before.get("cover")),
                        "at": when, "added": before["added"] if before else when})
        if entry is None:
            raise ValueError("not a line of the list")
        if picture:
            folder = covers_dir()
            try:
                folder.mkdir(parents=True, exist_ok=True)
                target = folder / cover_name(entry["ident"])
                part = target.with_suffix(".part")
                part.write_bytes(picture)
                part.replace(target)
            except OSError as exc:                        # the line is worth more than its picture
                _LOG.info("my list: the cover of %s not kept: %s", entry["ident"], exc)
                entry["cover"] = bool(before and before.get("cover"))
        entries[entry["ident"]] = entry
        try:
            _write()
        except OSError:
            if before is None:
                entries.pop(entry["ident"], None)
            else:
                entries[entry["ident"]] = before
            raise
        return dict(entry)


def remove(ident: str) -> bool:
    """The title is out of the list (its cover's copy too).  True — it was there."""
    with _LOCK:
        entries = _load()
        before = entries.pop(str(ident), None)
        if before is None:
            return False
        try:
            _write()
        except OSError:
            entries[before["ident"]] = before
            raise
        try:
            (covers_dir() / cover_name(before["ident"])).unlink(missing_ok=True)
        except OSError as exc:
            _LOG.info("my list: the cover of %s not removed: %s", before["ident"], exc)
        return True


def listed(kind: str = "") -> list:
    """The lines of the list (of ``kind`` — manga, manhwa, video — or all), the one marked last first."""
    with _LOCK:
        rows = [dict(e) for e in _load().values() if not kind or e["kind"] == kind]
    return sorted(rows, key=lambda e: -e["at"])


def cover_file(name: str) -> "Path | None":
    """The cover's file by its name (:func:`cover_name`) — None: not one of the list's."""
    if len(name) != 20 or not name.endswith(".jpg") or any(ch not in "0123456789abcdef" for ch in name[:16]):
        return None
    path = covers_dir() / name
    return path if path.is_file() else None


def forget_for_tests() -> None:
    """As a program just started: the file read anew."""
    global _ENTRIES
    with _LOCK:
        _ENTRIES = None
