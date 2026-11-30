"""Download a public progressive format or its separate tracks and check both before publication."""
from __future__ import annotations

import hashlib
import logging
import re
import time
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path

import requests

from core import video_download as D
from core import video_dash_mux
from core.file_safety import atomic_write_bytes, exclusive_work_file
from core.file_safety import publish_new_file as publish_file
from core.video_hls import StreamError
from core.video_stream_http import SafeSession

MAX_TRACK = 32 * 1024**3
MAX_SECONDS = 12 * 60 * 60
_LOG = logging.getLogger("local_booru.video")


def _format(ext: str) -> str:
    value = ext.removeprefix(".").lower()
    if value in ("mp4", "m4a", "m4v", "mov"):
        return "mp4"
    if value in ("webm", "matroska", "mkv"):
        return "webm" if value == "webm" else "matroska"
    raise D.DownloadError("этот формат дорожки не поддерживается")


def verify_av(path: Path, *, stop=lambda: False, format="mp4") -> bool:
    """Each advertised stream must have real media packets in the downloaded container."""
    try:
        demuxer = "mpegts" if format in ("ts", ".ts", "mpegts") else _format(format)
        return all(video_dash_mux.verify(path, kind, stop=stop, format=demuxer) for kind in ("video", "audio"))
    except (StreamError, OSError, ValueError) as exc:
        raise D.DownloadError("в скачанном файле не удалось прочитать изображение и звук") from exc


class _TrackSession(SafeSession):
    @contextmanager
    def get(self, url, *, headers, **kwargs):
        with super().get(url, headers=headers, **kwargs) as response:
            if response.headers.get("Content-Encoding", "").lower() not in ("", "identity"):
                raise D.DownloadError("сервер изменил кодировку байтов дорожки")
            length = response.headers.get("Content-Length", "")
            if length and (not re.fullmatch(r"[0-9]{1,18}", length) or int(length) > MAX_TRACK):
                raise D.DownloadError("сервер указал неподдерживаемый размер дорожки")
            if response.status_code == 206:
                start = headers.get("Range", "bytes=0-")[6:-1]
                match = re.fullmatch(r"bytes ([0-9]{1,18})-([0-9]{1,18})/([0-9]{1,18})",
                                     response.headers.get("Content-Range", ""), re.I)
                if (not match or not (int(start) == int(match[1]) <= int(match[2]) < int(match[3]))
                        or length and int(length) != int(match[2]) - int(start) + 1):
                    raise D.DownloadError("сервер вернул другой диапазон байтов дорожки")
                if int(match[3]) > MAX_TRACK:
                    raise D.DownloadError("дорожка превышает допустимый размер")
            yield response


def _track(client, url, ready, expected, referer, stop, label):
    if ready.is_file():
        size = ready.stat().st_size
        if 0 < size <= MAX_TRACK and (not expected or size == expected):
            return True
        ready.unlink()
    part = ready.with_suffix(".part")
    if part.exists() and part.stat().st_size > (expected or MAX_TRACK):
        part.unlink()
    track = D.Remote(url, ready.name)
    last = 0.0
    free_check = 0

    def progress(have, total):
        nonlocal last, free_check
        if have > MAX_TRACK or expected and have > expected:
            raise D.DownloadError("дорожка превышает ожидаемый размер")
        if have >= free_check:
            free_check = have + 8 * 1024**2
            if 0 <= D._free(part.parent) < D.SPARE:
                raise D._DiskError("на диске мало места для дорожки")
        now = time.monotonic()
        if now - last >= D.METER_EVERY:
            D._set_meter(name=label, done=have, total=expected or total)
            last = now

    failures = 0
    for _ in range(D.ATTEMPTS):
        if stop():
            return False
        before = part.stat().st_size if part.exists() else 0
        state, have, total = D._fetch(client, track, part, referer, stop, progress)
        if state == "stopped":
            return False
        if state == "done":
            if not have or have > MAX_TRACK or (expected and expected != have) or (total and total != have):
                part.unlink(missing_ok=True)
                raise D.DownloadError("размер скачанной дорожки не совпал с размером на сайте")
            part.replace(ready)
            return True
        failures = 0 if have > before else failures + 1
        if failures >= D.TRIES:
            break
    raise D.DownloadError("дорожка скачалась не целиком — повторите скачивание для продолжения")


@dataclass
class TrackPair:
    video_url: str
    audio_url: str
    video_ext: str
    audio_ext: str
    identity: str
    video_size: int = 0
    audio_size: int = 0

    def fetch(self, session, remote, target: Path, *, say, stop, label, referer) -> str:
        deadline = time.monotonic() + MAX_SECONDS

        def halted():
            if time.monotonic() > deadline:
                raise D.DownloadError("истекло время скачивания ролика")
            return stop()

        if stop():
            return "stopped"
        if target.exists():
            return "other"
        try:
            video_format = _format(self.video_ext)
            audio_format = _format(self.audio_ext) if self.audio_url else ""
            if max(self.video_size, self.audio_size) > MAX_TRACK:
                raise D.DownloadError("дорожка превышает допустимый размер")
            key = hashlib.sha256(target.name.encode()).hexdigest()[:16]
            work = target.parent / ".lb" / ("extract-" + key)
            work.mkdir(parents=True, exist_ok=True)
            picture, sound, joined = (work / name for name in ("video.ready", "audio.ready", "joined"))
            stamp = work / "format"
            identity = hashlib.sha256(self.identity.encode()).digest()
            with exclusive_work_file(work / "lock"):
                joined.unlink(missing_ok=True)
                if not stamp.exists() or stamp.stat().st_size != len(identity) or stamp.read_bytes() != identity:
                    for path in (picture, sound, picture.with_suffix(".part"), sound.with_suffix(".part")):
                        path.unlink(missing_ok=True)
                    atomic_write_bytes(stamp, identity)
                # Saved login, cookie, proxy credentials and .netrc never enter the media transport.
                with requests.Session() as clean, _TrackSession(clean, referer, pin_origin=True) as client:
                    clean.trust_env = False
                    if not _track(client, self.video_url, picture, self.video_size, referer, halted, label):
                        return "stopped"
                    if self.audio_url and not _track(client, self.audio_url, sound, self.audio_size,
                                                     referer, halted, label):
                        return "stopped"
                source, fmt = picture, video_format
                if self.audio_url:
                    free = D._free(work)
                    if 0 <= free < picture.stat().st_size + sound.stat().st_size + D.SPARE:
                        raise D._DiskError("на диске мало места для сборки ролика со звуком")
                    say(f"{label}: соединяю изображение и звук")
                    source, fmt = joined, "matroska"
                try:
                    if self.audio_url and not video_dash_mux.mux_tracks(
                        picture, sound, joined, video_format=video_format, audio_format=audio_format,
                        output_format=fmt, stop=halted,
                    ):
                        return "stopped"
                    if not verify_av(source, format=fmt, stop=halted):
                        return "stopped"
                except (StreamError, D.DownloadError, ValueError):
                    # Invalid bytes must be requested anew on retry instead of repeatedly accepting a bad cache.
                    picture.unlink(missing_ok=True)
                    sound.unlink(missing_ok=True)
                    raise
                publish_file(source, target)
                for path in (picture, sound, stamp):
                    try:
                        path.unlink(missing_ok=True)
                    except OSError:
                        _LOG.info("Не удалось удалить временную дорожку после публикации видео")
            say(f"{label}: готово — {D._mb(target.stat().st_size)}")
            return "done"
        except FileExistsError:
            return "other"
        except BlockingIOError:
            return D._file_error(remote, "этот ролик уже скачивается в другой копии программы", say, label, local=True)
        except (D._DiskError, OSError) as exc:
            return D._file_error(remote, exc, say, label, local=True)
        except (StreamError, D.DownloadError, ValueError) as exc:
            return D._file_error(remote, exc, say, label)
