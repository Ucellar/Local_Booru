"""(v5.44.230) «Вышла новая версия» — for the built program people download (the owner, 29.11.2026: «можно почему
бы и нет»; his friend ran an old build and missed what newer ones had).

The built program (``sys.frozen``) asks GitHub once a day what the latest release of the public repository is — one
request, with nothing in it but the program's name and version — and, when that release is newer than the program
running, every page says so with a link to the releases page; «Позже» hides the line until the next release.  The
program run from its source folder (the owner's: it is updated by «Pull origin» and says «Установлено обновление»)
never asks.  Off — «Настройки → Для опытных → Сообщать о новой версии» (``release_check``).

The question is asked by a thread of its own, started by a page that is being built when a day has passed since the
last one (:func:`due`): a page never waits for the network, and a program nobody looks at asks nothing.
"""
from __future__ import annotations

import json
import logging
import os
import sys
import threading
import time
from pathlib import Path

_LOG = logging.getLogger("local_booru.release_check")

REPO = "Ucellar/Local_Booru"
LATEST = f"https://api.github.com/repos/{REPO}/releases/latest"
PAGE = f"https://github.com/{REPO}/releases/latest"
EVERY = 24 * 3600.0
TIMEOUT = 12.0
FILE = "release_check.json"

_LOCK = threading.Lock()
_STATE = {"loaded": False, "looked_at": 0.0, "latest": "", "later": "", "asking": False}


def _file() -> Path:
    from core.paths import SETTINGS_DIR
    return Path(SETTINGS_DIR) / FILE


def wanted(settings: dict | None) -> bool:
    """The program is a build people download (or a check says so), and the person has not turned the question off."""
    if not bool((settings or {}).get("release_check", True)):
        return False
    forced = os.environ.get("LOCAL_BOORU_RELEASE_CHECK", "").strip().lower()
    if forced in ("0", "false", "no", "off"):
        return False
    return bool(getattr(sys, "frozen", False)) or forced in ("1", "true", "yes", "on")


def _load() -> None:
    with _LOCK:
        if _STATE["loaded"]:
            return
        _STATE["loaded"] = True
    from core import file_safety
    try:
        kept = file_safety.read_json_kept(_file(), dict, what="the release check") or {}
    except OSError:
        kept = {}
    with _LOCK:
        try:
            _STATE["looked_at"] = float(kept.get("looked_at") or 0)
        except (TypeError, ValueError):
            _STATE["looked_at"] = 0.0
        _STATE["latest"] = str(kept.get("latest") or "")[:40]
        _STATE["later"] = str(kept.get("later") or "")[:40]


def _keep() -> None:
    from core import file_safety
    with _LOCK:
        payload = {key: _STATE[key] for key in ("looked_at", "latest", "later")}
    try:
        file_safety.write_json_kept(_file(), json.dumps(payload, ensure_ascii=False), dict)
    except OSError as exc:
        _LOG.debug("the release check not kept: %s", exc)


def _fetch() -> dict:
    import urllib.request
    from core.version import VERSION
    request = urllib.request.Request(LATEST, headers={"User-Agent": f"LocalBooru/{VERSION}",
                                                      "Accept": "application/vnd.github+json"})
    with urllib.request.urlopen(request, timeout=TIMEOUT) as answer:      # noqa: S310 - a fixed https address
        return json.loads(answer.read(200_000).decode("utf-8", "replace"))


def version_of(tag) -> str:
    """«v5.44.164» → «5.44.164»; "" for what is no version."""
    text = str(tag or "").strip().lstrip("vV")
    parts = text.split(".")
    return text if 2 <= len(parts) <= 4 and all(part.isdigit() for part in parts) else ""


def look(fetch=None) -> str:
    """Ask now what the latest release is; the answer is kept.  Its version, "" when the question failed."""
    _load()
    try:
        found = version_of(((fetch or _fetch)() or {}).get("tag_name"))
    except Exception as exc:  # noqa: BLE001 - no network, GitHub's limit, not JSON: asked again tomorrow
        _LOG.info("the latest release not learnt: %s: %s", type(exc).__name__, exc)
        found = ""
    with _LOCK:
        _STATE["looked_at"] = time.time()
        if found:
            _STATE["latest"] = found
    _keep()
    return found


def due(settings: dict | None, *, fetch=None, now: float | None = None) -> bool:
    """A page is being built: when the question is wanted and a day has passed since the last one, a thread asks.
    True — it was started."""
    if not wanted(settings):
        return False
    _load()
    with _LOCK:
        if _STATE["asking"] or (now or time.time()) - _STATE["looked_at"] < EVERY:
            return False
        _STATE["asking"] = True

    def run() -> None:
        try:
            look(fetch)
        finally:
            with _LOCK:
                _STATE["asking"] = False
    threading.Thread(target=run, name="release-check", daemon=True).start()
    return True


def waiting(settings: dict | None) -> str:
    """The version of a release newer than the program running that the person has not put off — "" for none."""
    if not wanted(settings):
        return ""
    _load()
    from core import version
    with _LOCK:
        latest, later = _STATE["latest"], _STATE["later"]
    if not latest or latest == later or version.order(latest) <= version.order(version.VERSION):
        return ""
    return latest


def later(release: str) -> None:
    """«Позже»: this release is not offered again (the next one is)."""
    _load()
    with _LOCK:
        _STATE["later"] = version_of(release)
    _keep()


def forget_for_tests() -> None:
    with _LOCK:
        _STATE.update(loaded=False, looked_at=0.0, latest="", later="", asking=False)
