"""Explicit subscriptions to regular episodes from an exact video release."""
from __future__ import annotations

import json
import math
import re
import secrets
import threading
import time
from collections import defaultdict
from pathlib import Path

from core import file_safety

_LOCK = threading.Lock()
_FILE = "video_follow.json"
_EPISODE = re.compile(r"Серия\s+0*([1-9]\d*)(?: — .+)?", re.I)


def _file() -> Path:
    from core.paths import SETTINGS_DIR

    return Path(SETTINGS_DIR) / _FILE


def _read() -> dict:
    return file_safety.read_json_kept(_file(), dict, what="video subscriptions") or {}


def _valid(record) -> bool:
    from core.video_download import restorable_address

    if not isinstance(record, dict) or not all(isinstance(record.get(key), str) and record[key]
                                                for key in ("address", "folder", "title", "follow_token")):
        return False
    checked = record.get("checked", 0)
    voices = record.get("voices")
    return (restorable_address(record["address"]) and record.get("follow_source") in ("yummy", "aniliberty")
            and isinstance(voices, list)
            and bool(voices) and all(isinstance(voice, str) and voice for voice in voices)
            and isinstance(record.get("quality"), str) and type(record.get("merge")) is bool
            and type(checked) in (int, float) and 0 <= checked < math.inf)


def _write(entries: dict) -> None:
    file_safety.write_json_kept(_file(), json.dumps(entries, ensure_ascii=False, indent=1), dict)


def _key(address: str) -> str:
    from core.video_download_covers import address_key

    return address_key(address)


def _source(found, address: str) -> dict:
    from core import video_download, video_dubs

    if found.single or not (video_download.restorable_address(address) and
                            video_download.restorable_address(found.page.url)):
        return {}
    return next((source for source in found.sources if source.get("exact") and source.get("follow_status")
                 and (source.get("follow_source") == "aniliberty" or
                      source.get("follow_source") == "yummy" and video_dubs.is_yummy(address))), {})


def _episodes(found) -> dict:
    from core.video_sources import SPECIALS

    catalog = defaultdict(list)
    entries = getattr(found.resolve, "entries", {})
    for n, remote in enumerate(found.files):
        episode = _EPISODE.fullmatch(remote.title)
        if (episode and remote.kind == "video" and remote.group and not remote.group.endswith(SPECIALS)):
            voice = (entries.get(id(remote)) or {}).get("dub") or remote.group
            catalog[voice].append((int(episode[1]), n))
    return catalog


def state(found, address: str) -> dict:
    if not _source(found, address):
        return {}
    groups = [group for group, episodes in _episodes(found).items()
              if any(not found.files[n].blocked for _, n in episodes)]
    with _LOCK:
        existing = _read().get(_key(found.page.url))
    if not _valid(existing):
        existing = {}
    return {"groups": groups, "selected": existing.get("voices", []),
            "active": bool(existing and not existing.get("complete")),
            "complete": bool(existing.get("complete"))}


def subscribe(found, address: str, voices: list, quality: str, merge: bool) -> dict:
    source = _source(found, address)
    if not source:
        raise ValueError("У этого источника нельзя следить за новыми сериями")
    catalog = _episodes(found)
    available = {voice for voice, rows in catalog.items() if any(not found.files[n].blocked for _, n in rows)}
    address = found.page.url
    key = _key(address)
    with _LOCK:
        entries = _read()
        previous = entries.get(key)
        if _valid(previous):
            available.update(previous["voices"])
        if any(not isinstance(voice, str) or voice not in available for voice in voices):
            raise ValueError("Выберите доступные озвучки из списка")
        if voices:
            entries[key] = {"follow_token": secrets.token_hex(12), "follow_source": source["follow_source"],
                            "address": address, "title": found.title or found.folder.name, "files": [],
                            "folder": str(found.folder.resolve()), "voices": list(dict.fromkeys(voices)),
                            "quality": quality, "merge": merge}
        else:
            entries.pop(key, None)
        _write(entries)
    return state(found, address)


def due(root: Path) -> dict | None:
    from core.manhwa_download import due as daily_due

    with _LOCK:
        records = _read()
    root = root.resolve()
    valid = [row for key, row in records.items() if _valid(row) and not row.get("complete")
             and key == _key(row["address"]) and Path(row["folder"]).parent == root]
    return next((row for row in sorted(valid, key=lambda row: row.get("checked", 0))
                 if daily_due(last=row.get("checked", 0))), None)


def _change(record: dict, **fields) -> bool:
    key = _key(record["address"])
    with _LOCK:
        entries = _read()
        current = entries.get(key, {})
        if not _valid(current) or current.get("complete") or current["follow_token"] != record["follow_token"]:
            return False
        if fields:
            current.update(fields)
            _write(entries)
        return True


def begin(record: dict, root: Path) -> bool:
    return (_valid(record) and Path(record["folder"]).parent == root.resolve()
            and _change(record, checked=time.time()))


def active(record: dict) -> bool:
    return _change(record)


def finish(record: dict) -> None:
    _change(record, complete=True)


def offer(record: dict, root: Path, settings: dict, say, stop_check):
    from core import video_dubs, video_sources

    lookup = {"yummy": video_dubs.find_address, "aniliberty": video_sources.find_alias}.get(record["follow_source"])
    try:
        found = lookup(record["address"], root, settings=settings, say=say, stop_check=stop_check) if lookup else None
    except (video_dubs.DubError, video_sources.SourceError) as exc:
        raise ValueError(str(exc)) from exc
    if (found is None or _key(found.page.url) != _key(record["address"]) or
            _source(found, record["address"]).get("follow_source") != record["follow_source"]):
        raise ValueError("Сайт не подтвердил выбранный релиз и список серий")
    if found.folder.resolve() != Path(record["folder"]):
        raise ValueError("Папка сериала изменилась — сохраните выбор озвучек заново")
    found.single = False
    return found


def plan(record: dict, found) -> tuple[list[int], bool, list[str]]:
    """Select missing regular episodes and verify coverage of a finished title."""
    catalog = _episodes(found)
    source = _source(found, record["address"])
    expected = int(source.get("follow_total") or 0)
    chosen, unavailable = [], []
    complete = source.get("follow_status") == "finished" and expected > 0
    for group in record["voices"]:
        rows = catalog.get(group, ())
        numbers = {episode for episode, _ in rows}
        if not rows or len(numbers) != len(rows):
            unavailable.append(group)
            complete = False
            continue
        if len({n for n in numbers if n <= expected}) != expected:
            complete = False
        for _, n in rows:
            remote = found.files[n]
            if remote.have == "whole":
                continue
            complete = False
            if not remote.blocked and remote.have != "other":
                chosen.append(n)
    return chosen, complete, unavailable
