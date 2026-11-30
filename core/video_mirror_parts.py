"""Identify an episode's partial download before a different published player writes to the same filename."""
from __future__ import annotations

import hashlib
import json
import logging
from pathlib import Path

_LOG = logging.getLogger("local_booru.video")
_PARTS = (".part", ".part.hls", ".part.tmp", ".part.audio", ".part.audio.hls", ".part.audio.tmp", ".part.joined",
          ".part.cvhs", ".dash.part", ".dash.part.note", ".dash.part.note.tmp", ".dash.audio.part",
          ".dash.audio.part.note", ".dash.audio.part.note.tmp", ".dash.joined")


def _beside(target: Path, suffix: str) -> Path:
    return target.with_name(target.name + suffix)


def _digest(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def _marker(target: Path) -> dict:
    try:
        data = json.loads(_beside(target, ".part.mirror").read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (FileNotFoundError, ValueError):
        return {}


def partial(target: Path) -> bool:
    return _beside(target, ".part").is_file() or _beside(target, ".dash.part").is_file()


def name_in(folder: Path, stem: str, default: str, extensions) -> str:
    """A completed backup can have a different container than the player's current first choice."""
    if not folder.is_dir():
        return stem + default
    extensions = tuple(dict.fromkeys((default, *extensions)))
    for check in (Path.is_file, partial):
        for ext in extensions:
            if check(folder / (stem + ext)):
                return stem + ext
    return stem + default


def begun_player(target: Path) -> str:
    player = _marker(target).get("player") if partial(target) else None
    return player if isinstance(player, str) else ""


def resume_first(target: Path, frames: list) -> list:
    """Try the frame that owns the bytes on disk first, even after the episode list was rediscovered."""
    known = _marker(target).get("frame") if partial(target) else None
    return sorted(frames, key=lambda pair: _digest(pair[1]) != known) if known else frames


def discard(target: Path, *, keep_cvh_quality: bool = False) -> None:
    """Discard unfinished bytes and source markers. The published file is kept."""
    for suffix in _PARTS:
        _beside(target, suffix).unlink(missing_ok=True)
    if not keep_cvh_quality:
        _beside(target, ".part.cvh").unlink(missing_ok=True)
    _beside(target, ".part.mirror").unlink(missing_ok=True)


def prepare(target: Path, player: str, frame: str, media_identity: str, stream: str, *,
            allow_legacy: bool = False, keep_cvh_quality: bool = False) -> None:
    """Discard incompatible staging, then record the source before any new bytes arrive. URLs stay in memory."""
    note = _beside(target, ".part.mirror")
    source = {"player": player, "frame": _digest(frame), "source": _digest(frame + "\n" + stream + "\n" + media_identity)}
    if note.exists():
        if _marker(target) == source:
            return
        reset = True
    else:
        # Single native players already validated legacy files using their own HLS, CVH or AAC resume records.
        reset = not allow_legacy
    if reset:
        discard(target, keep_cvh_quality=keep_cvh_quality)
    target.parent.mkdir(parents=True, exist_ok=True)
    pending = _beside(target, ".part.mirror.tmp")
    pending.write_text(json.dumps(source), encoding="utf-8")
    pending.replace(note)


def complete(target: Path, extensions, *, legacy_extensions=()) -> None:
    """Remove staging for this completed episode, including other containers with a recorded mirror."""
    for ext in extensions:
        candidate = target.with_suffix(ext)
        note = _beside(candidate, ".part.mirror")
        if note.is_file() or (ext in legacy_extensions and ext != target.suffix):
            suffixes = (*_PARTS, ".part.cvh", ".part.mirror.tmp", ".part.mirror")
        elif ext in legacy_extensions:
            suffixes = (".part.cvh",)
        else:
            continue
        for suffix in suffixes:
            try:
                _beside(candidate, suffix).unlink(missing_ok=True)
            except OSError as exc:
                _LOG.info("Couldn't remove %s after completing a mirror: %s", suffix, exc.strerror)
