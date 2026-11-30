"""Check and join downloaded DASH and extractor tracks using only their local file handles."""
from __future__ import annotations

import errno
from contextlib import contextmanager
from fractions import Fraction
from heapq import merge
from math import lcm
from pathlib import Path

from core import fmp4_mux
from core.video_hls import StreamError


class _Stopped(Exception):
    pass


def _check_stop(stop):
    if stop():
        raise _Stopped


def _deny_open(_url, _flags, _options):
    raise StreamError("Внешние ссылки внутри медиафайла не поддерживаются")


@contextmanager
def _open_track(path, format, stop):
    try:
        import av
    except ImportError as exc:
        raise StreamError("Для работы с медиадорожками нужен PyAV") from exc
    try:
        with path.open("rb") as source:
            options = {"protocol_whitelist": "none"}
            if format == "mp4":
                _check_boxes(source, stop)
                demuxer = "mov"
                options.update(enable_drefs="0", use_absolute_path="0")
            elif format in ("webm", "matroska"):
                demuxer = "matroska"
            elif format == "mpegts":
                demuxer = "mpegts"
            else:
                raise StreamError("Неизвестный формат медиадорожки")
            with av.open(source, format=demuxer, io_open=_deny_open, container_options=options) as box:
                yield box
    except (av.FFmpegError, fmp4_mux.MuxError, ValueError, OverflowError) as exc:
        # Python file handle errors pass through. Some FFmpeg errors also inherit OSError.
        if isinstance(exc, OSError) and exc.errno in (errno.ENOSPC, errno.EIO, errno.EROFS, errno.EACCES):
            raise
        raise StreamError("Не удалось прочитать или собрать медиадорожки") from exc


def _protected_header(metadata):
    for marker in fmp4_mux._LOCKED:
        index = metadata.find(marker, 4)
        while index >= 0:
            size = int.from_bytes(metadata[index - 4:index], "big")
            remaining = len(metadata) - index + 4
            if size == 0 or 8 <= size <= remaining:
                return True
            if size == 1 and 16 <= int.from_bytes(metadata[index + 4:index + 12], "big") <= remaining:
                return True
            index = metadata.find(marker, index + 4)
    return False


def _check_boxes(source, stop):
    """Skip media payload by seeking. Check metadata and complete top-level box boundaries."""
    size = source.seek(0, 2)
    end = 0
    pending_fragment = False
    for kind, start, _header, length in fmp4_mux._top(source, size):
        _check_stop(stop)
        end = start + length
        if kind in fmp4_mux._LOCKED:
            raise StreamError("Медиадорожка защищена (DRM)")
        if kind in (b"moov", b"moof"):
            if length > fmp4_mux.MAX_HEADER:
                raise StreamError("Слишком большой заголовок медиадорожки")
            source.seek(start)
            metadata = source.read(length)
            if _protected_header(metadata):
                raise StreamError("Медиадорожка защищена (DRM)")
        if kind == b"moof":
            if pending_fragment:
                raise StreamError("В медиадорожке оборван фрагмент MP4")
            pending_fragment = True
        elif kind == b"mdat":
            pending_fragment = False
    if pending_fragment or end != size:
        raise StreamError("Медиадорожка оборвана")
    source.seek(0)


def _stream(box, kind):
    import av
    streams = box.streams.audio if kind == "audio" else box.streams.video
    for stream in streams:
        if not (stream.disposition & av.stream.Disposition.attached_pic):
            if "enc_key_id" in stream.metadata:
                raise StreamError("Медиадорожка защищена (DRM)")
            return stream
    name = "звука" if kind == "audio" else "видео"
    raise StreamError(f"В файле нет {name}")


def _packets(box, stream, stop, offset=0):
    seen = False
    for packet in box.demux(stream):
        _check_stop(stop)
        if not packet.size:
            continue
        if packet.is_corrupt or (packet.dts is None and packet.pts is None) or packet.time_base is None:
            raise StreamError("В медиадорожке повреждены данные или время кадра")
        if packet.has_sidedata("encryption_info") or packet.has_sidedata("encryption_init_info"):
            raise StreamError("Медиадорожка защищена (DRM)")
        if offset:
            ticks = round(offset / packet.time_base)
            if packet.dts is not None:
                packet.dts -= ticks
            if packet.pts is not None:
                packet.pts -= ticks
        seen = True
        yield packet
    if not seen:
        raise StreamError("Медиадорожка пуста")


def verify(path: Path, kind: str, *, stop, format: str = "mp4") -> bool:
    """Check that a single-file representation has payload for its advertised track."""
    try:
        _check_stop(stop)
        with _open_track(path, format, stop) as box:
            next(_packets(box, _stream(box, kind), stop))
        return not stop()
    except _Stopped:
        return False


def mux(video: Path, audio: Path, output: Path, *, stop, video_offset: Fraction = Fraction(0),
        audio_offset: Fraction = Fraction(0)) -> bool:
    """Subtract the MPD's relative presentation-time offsets before interleaving packets."""
    return mux_tracks(video, audio, output, video_format="mp4", audio_format="mp4", output_format="mp4", stop=stop,
                      video_offset=video_offset, audio_offset=audio_offset)


def mux_tracks(video: Path, audio: Path, output: Path, *, video_format: str, audio_format: str,
               output_format: str, stop, video_offset: Fraction = Fraction(0),
               audio_offset: Fraction = Fraction(0)) -> bool:
    """Copy both tracks into a new staging file, aligning their clocks to the chosen presentation."""
    created = complete = False
    try:
        _check_stop(stop)
        if output_format not in ("mp4", "matroska"):
            raise StreamError("Неизвестный формат общего файла")
        with _open_track(video, video_format, stop) as picture, _open_track(audio, audio_format, stop) as sound:
            import av
            vin = _stream(picture, "video")
            ain = _stream(sound, "audio")
            with output.open("xb") as destination:
                created = True
                options = {}
                if output_format == "mp4":
                    # The default 1 ms movie clock rounds track offsets in MP4 edit lists.
                    scale = lcm(vin.time_base.denominator, ain.time_base.denominator)
                    options["movie_timescale"] = str(scale if scale < 2**31 else 1_000_000)
                with av.open(destination, "w", format=output_format, io_open=_deny_open,
                             container_options=options) as out:
                    vout = out.add_stream_from_template(vin)
                    aout = out.add_stream_from_template(ain)
                    packets = merge(_packets(picture, vin, stop, video_offset), _packets(sound, ain, stop, audio_offset),
                                    key=lambda p: (p.dts if p.dts is not None else p.pts) * p.time_base)
                    for packet in packets:
                        packet.stream = vout if packet.stream is vin else aout
                        out.mux(packet)
        complete = not stop()
        return complete
    except _Stopped:
        return False
    finally:
        if created and not complete:
            output.unlink(missing_ok=True)
