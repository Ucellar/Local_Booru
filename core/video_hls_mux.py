"""Join a VOD's separately downloaded HLS video and audio without re-encoding."""
from __future__ import annotations

import codecs
import heapq
from fractions import Fraction
from pathlib import Path

from core import fmp4_mux


def _packed_start(box):
    # FFmpeg exposes HLS Packed Audio's ID3 PRIV timestamp with binary octets escaped as \xNN.
    value = box.metadata.get("id3v2_priv.com.apple.streaming.transportStreamTimestamp")
    if value is None:
        return None
    try:
        raw = codecs.escape_decode(value.encode("ascii"))[0]
    except (UnicodeError, ValueError):
        raw = b""
    number = int.from_bytes(raw, "big")
    if len(raw) != 8 or number >= (1 << 33):
        raise fmp4_mux.MuxError("у HLS неверная метка времени отдельной звуковой дорожки")
    return Fraction(number, 90_000)


def _packets(box, stream, output, shift):
    for packet in box.demux(stream):
        if not packet.size:              # empty packet flushing the decoder
            continue
        if packet.has_sidedata("encryption_info") or packet.has_sidedata("encryption_init_info"):
            raise fmp4_mux.MuxError("у скачанной дорожки HLS есть защита DRM")
        if packet.dts is None or packet.pts is None:
            raise fmp4_mux.MuxError("у пакета HLS нет метки времени для сборки MP4")
        offset = round(shift / packet.time_base)
        packet.dts += offset
        packet.pts += offset
        yield packet.dts * packet.time_base, packet, output


def mux(plan, video: Path, audio: Path, joined: Path, *, stop=None) -> str:
    if plan.media.mp4 and plan.audio.media.mp4:
        return fmp4_mux.mux(video, audio, joined, stop=stop)
    try:
        import av
    except ImportError as exc:
        raise fmp4_mux.MuxError("для сборки отдельного звука MPEG-TS или AAC нужна библиотека PyAV") from exc
    from core.video_merge import _MeasuredFile
    if stop and stop():
        return "stopped"
    # Local bytes only. In particular, a disguised playlist must never cause libav to open another resource.
    options = {"format_whitelist": "mpegts,mov,aac,ac3,eac3,mp3", "protocol_whitelist": ""}
    try:
        with video.open("rb") as vf, audio.open("rb") as af, \
                av.open(vf, options=options) as picture, av.open(af, options=options) as sound:
            if not picture.streams.video or not sound.streams.audio:
                raise fmp4_mux.MuxError("в отдельных файлах HLS нет заявленной видео- или звуковой дорожки")
            vs, aus = picture.streams.video[0], sound.streams.audio[0]
            vstart = (vs.start_time or 0) * vs.time_base
            astart = (aus.start_time or 0) * aus.time_base
            # TS/CMAF tracks have a shared clock. Packed audio is demuxed from zero; restore the site's
            # 90-kHz timestamp when present, otherwise align the first sample with the first video frame.
            audio_origin = astart
            if sound.format.name in {"aac", "ac3", "eac3", "mp3"}:
                packed = _packed_start(sound)
                audio_origin = packed if packed is not None else vstart
            # MPEG timestamps roll over at 2**33. One rendition can begin either side of that boundary.
            wrap = Fraction(1 << 33, 90_000)
            audio_origin -= round((audio_origin - vstart) / wrap) * wrap
            first = min(vstart, audio_origin)
            with _MeasuredFile(joined.open("wb", buffering=0)) as sink, av.open(sink, "w", format="mp4") as out:
                vo, ao = out.add_stream_from_template(vs), out.add_stream_from_template(aus)
                picture_packets = _packets(picture, vs, vo, -first)
                sound_packets = _packets(sound, aus, ao, audio_origin - astart - first)
                written = set()
                for _, packet, stream in heapq.merge(picture_packets, sound_packets, key=lambda item: item[0]):
                    if stop and stop():
                        return "stopped"
                    packet.stream = stream
                    out.mux(packet)
                    written.add(stream.index)
                if len(written) != 2:
                    raise fmp4_mux.MuxError("у одной из дорожек HLS нет данных")
    except (av.FFmpegError, ValueError) as exc:
        raise fmp4_mux.MuxError("формат скачанных дорожек не удалось собрать в MP4") from exc
    return "done"
