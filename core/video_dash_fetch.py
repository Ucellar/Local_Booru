"""Fetch DASH representations into independent, resumable files before publishing the complete recording."""
from __future__ import annotations

import errno
import hashlib
import json
import logging
import os
import re
from pathlib import Path

import requests

from core import download_telemetry, video_download, video_dash_mux
from core.file_safety import exclusive_work_file, publish_new_file, replace_retrying
from core.video_hls import CHUNK, MAX_PIECE, PART_TRIES, TIMEOUT, StreamError, response_chunks


MAX_TRACK_BYTES = 128 * 1024**3
_DISK_INTERVAL = 32 * 1024**2
_LOG = logging.getLogger("local_booru.video")


def _fingerprint(track, pieces):
    # A changed URL (including its query), byte range or representation starts fresh. Keep no URLs on disk.
    signature = hashlib.sha256()
    variant = track.variant
    identity = (track.track_kind, track.media.url, track.media.resume_key, bool(track.media.init),
                variant and (variant.width, variant.height, variant.bandwidth, variant.codecs))
    signature.update(json.dumps(identity).encode())
    for piece in pieces:
        signature.update(json.dumps((piece.url, piece.start, piece.length, piece.duration)).encode())
    return signature.hexdigest()


def _resume(part, note, identity, count):
    try:
        with note.open("rb") as state:
            data = state.read(128)
        match = re.fullmatch(rb"([0-9a-f]{64}) ([0-9]{1,6}) ([0-9]{1,19})\n", data)
        if match and match[1].decode() == identity and not part.is_symlink():
            done, size = int(match[2]), int(match[3])
            if 0 < done <= count and 0 < size <= MAX_TRACK_BYTES and size <= part.stat().st_size:
                return done, size
    except FileNotFoundError:
        pass
    # A crash can leave an uncommitted tail. Never resume it or a file without a matching checkpoint.
    note.unlink(missing_ok=True)
    part.unlink(missing_ok=True)
    return 0, 0


def _checkpoint(note, identity, done, size):
    tmp = note.with_name(note.name + ".tmp")
    tmp.unlink(missing_ok=True)
    try:
        with tmp.open("x", encoding="ascii", newline="\n") as state:
            state.write(f"{identity} {done} {size}\n")
        replace_retrying(tmp, note)
    finally:
        tmp.unlink(missing_ok=True)


def _size_of(answer, piece):
    if answer.headers.get("Content-Encoding", "").lower() not in ("", "identity"):
        raise StreamError("DASH: сервер изменил кодировку запрошенных байтов")
    mime = answer.headers.get("Content-Type", "").partition(";")[0].strip().lower()
    if mime.startswith("text/") or mime.endswith(("json", "xml")):
        raise StreamError("DASH: вместо медиафайла сайт прислал другой документ")
    length = answer.headers.get("Content-Length")
    if length is not None and not re.fullmatch(r"[0-9]{1,19}", length):
        raise StreamError("DASH: сервер указал некорректный размер ответа")
    size = int(length) if length is not None else None
    if answer.status_code == 206:
        span = re.fullmatch(r"bytes ([0-9]{1,19})-([0-9]{1,19})/([0-9]{1,19}|\*)",
                            answer.headers.get("Content-Range", "").strip(), re.I)
        if not span:
            raise StreamError("DASH: сервер не подтвердил диапазон байтов")
        start, end = int(span[1]), int(span[2])
        total = None if span[3] == "*" else int(span[3])
        if (end < start or (total is not None and end >= total)
                or (piece.start >= 0 and (start != piece.start or end - start + 1 != piece.length))
                or (piece.start < 0 and (start != 0 or total != end + 1))
                or (size is not None and size != end - start + 1)):
            raise StreamError("DASH: сервер вернул другой диапазон байтов")
        return end - start + 1
    if piece.start >= 0 or "Content-Range" in answer.headers:
        raise StreamError("DASH: сервер не подтвердил запрошенный диапазон байтов")
    return size


def _free_space(folder, needed):
    free = video_download._free(folder)
    if free >= 0 and needed + video_download.SPARE > free:
        raise OSError(errno.ENOSPC, "Недостаточно свободного места для дорожки DASH")


def _transfer(session, piece, out, limit, folder, referer, stop, tick):
    """Stream one piece into the track. Retry from its original offset and roll back any incomplete write."""
    offset = out.tell()
    headers = {"Accept": "*/*", "Accept-Encoding": "identity", "Referer": referer}
    if piece.start >= 0:
        if piece.length > limit:
            raise StreamError("DASH: запрошенная часть слишком большая")
        headers["Range"] = f"bytes={piece.start}-{piece.start + piece.length - 1}"
    complete = False
    reason = "не удалось получить часть с сайта"
    try:
        for _ in range(PART_TRIES):
            if stop():
                return False
            out.seek(offset)
            out.truncate()
            try:
                with session.get(piece.url, headers=headers, stream=True, timeout=TIMEOUT) as answer:
                    status = answer.status_code
                    chunks = response_chunks(session, answer, CHUNK, stop)
                    if status not in (200, 206):
                        reason = f"сайт ответил {status} на запрос части"
                        if status in (408, 429) or 500 <= status < 600:
                            continue
                        raise StreamError(f"DASH: {reason}")
                    expected = _size_of(answer, piece)
                    if expected is not None and expected > limit:
                        raise StreamError("DASH: размер медиафайла превышает допустимый")
                    _free_space(folder, expected if expected is not None else CHUNK)
                    size = 0
                    check_at = _DISK_INTERVAL
                    for chunk in chunks:
                        download_telemetry.record(net=len(chunk))
                        if stop():
                            return False
                        size += len(chunk)
                        if size > limit or (expected is not None and size > expected):
                            raise StreamError("DASH: сервер прислал слишком много байтов")
                        if size >= check_at:
                            _free_space(folder, len(chunk))
                            check_at = size + _DISK_INTERVAL
                        download_telemetry.record(disk=out.write(chunk))
                        tick(offset + size)
                    if size and (expected is None or expected == size):
                        complete = True
                        return True
                    reason = "часть пришла пустой или не целиком"
            except requests.RequestException:
                reason = "связь прервалась во время загрузки части"
        raise StreamError(f"DASH: {reason}")
    finally:
        if not complete:
            out.seek(offset)
            out.truncate()


def _track(session, track, part, referer, stop, progress, before, previous_bytes, total):
    media = track.media
    pieces = ([media.init] if media.init else []) + media.segments
    if not media.segments or track.blocked or media.key:
        raise StreamError(track.blocked or "DASH: дорожка недоступна")
    identity = _fingerprint(track, pieces)
    note = part.with_name(part.name + ".note")
    done, size = _resume(part, note, identity, len(pieces))
    whole_file = len(pieces) == 1 and pieces[0].start < 0
    progress(before + done, total, previous_bytes + size)
    with part.open("r+b" if done else "xb") as out:
        out.seek(size)
        out.truncate()
        for index in range(done, len(pieces)):
            limit = MAX_TRACK_BYTES - out.tell()
            if not whole_file:
                limit = min(MAX_PIECE, limit)

            def tick(size):
                progress(before + index, total, previous_bytes + size)

            if not _transfer(session, pieces[index], out, limit, part.parent, referer, stop, tick):
                return False
            out.flush()
            _checkpoint(note, identity, index + 1, out.tell())
            progress(before + index + 1, total, previous_bytes + out.tell())
    return True


def fetch(session, plan, target: Path, referer: str, *, stop, progress) -> str:
    """Publish intact MP4 bytes or the joined picture and sound. Only confirmed segments survive a restart."""
    if stop():
        return "stopped"
    lock_dir = target.parent / ".lb"
    lock_dir.mkdir(parents=True, exist_ok=True)
    lock_id = hashlib.sha256(os.path.normcase(target.name).encode()).hexdigest()[:24]
    with exclusive_work_file(lock_dir / f"dash-{lock_id}.lock"):
        if target.is_file():
            return "whole"
        layers = [(plan, target.with_name(target.name + ".dash.part"))]
        if plan.audio is not None:
            layers.append((plan.audio, target.with_name(target.name + ".dash.audio.part")))
        before = previous_bytes = 0
        total = sum(len(track.media.segments) + bool(track.media.init) for track, _ in layers)
        for track, part in layers:
            if not _track(session, track, part, referer, stop, progress, before, previous_bytes, total):
                return "stopped"
            before += len(track.media.segments) + bool(track.media.init)
            previous_bytes += part.stat().st_size
        if stop():
            return "stopped"
        picture = layers[0][1]
        output = picture
        try:
            if plan.audio:
                _free_space(target.parent, previous_bytes)
                output = target.with_name(target.name + ".dash.joined")
                output.unlink(missing_ok=True)
                valid = video_dash_mux.mux(picture, layers[1][1], output, stop=stop,
                                           video_offset=plan.presentation_offset,
                                           audio_offset=plan.audio.presentation_offset)
            else:
                valid = video_dash_mux.verify(picture, plan.track_kind, stop=stop)
                if valid and plan.embedded_audio:
                    valid = video_dash_mux.verify(picture, "audio", stop=stop)
            if not valid or stop():
                return "stopped"
            try:
                publish_new_file(output, target)
            except FileExistsError:
                return "other"
        except StreamError:
            # Completed responses can still contain invalid media. Refetch them on a later attempt.
            for _, part in layers:
                part.with_name(part.name + ".note").unlink(missing_ok=True)
            raise
        finally:
            if output != picture:
                output.unlink(missing_ok=True)
        for _, part in layers:
            for staging in (part, part.with_name(part.name + ".note")):
                try:
                    staging.unlink(missing_ok=True)
                except OSError:
                    _LOG.info("Не удалось удалить временный файл после завершённой загрузки DASH")
        return "done"
