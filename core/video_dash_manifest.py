"""Read the media addresses of a static DASH presentation; no network requests or XML resources are opened here."""
from __future__ import annotations

import math
import re
from dataclasses import dataclass
from decimal import Decimal
from fractions import Fraction
from xml.etree import ElementTree as ET

from core.video_stream_http import web_address
from core.video_hls import MAX_PARTS, MAX_PLAYLIST, Media, Plan, Segment, StreamError, Variant


MAX_ADDRESS = 32 * 1024
MAX_ADDRESS_CHARS = 16 * 1024 * 1024
_AUDIO_CODECS = {"mp4a", "aac", "mp3", "opus", "flac", "alac", "vorbis", "ac-3", "ac3", "ec-3", "eac3",
                 "ac-4", "ac4", "mha1", "mha2", "mhm1", "mhm2", "mlpa", "dtsc", "dtse", "dtsh", "dtsl",
                 "dtsx", "samr", "sawb", "lpcm", "ipcm", "fpcm", "sowt", "twos"}


@dataclass
class DashPlan(Plan):
    track_kind: str = ""
    presentation_offset: Fraction = Fraction(0)
    embedded_audio: bool = False

    @property
    def ext(self) -> str:
        return ".m4a" if self.track_kind == "audio" else ".mp4"

    @property
    def size(self) -> int:
        return super().size + (self.audio.size if self.audio else 0)


class _Tree(ET.TreeBuilder):
    def __init__(self):
        super().__init__()
        self.nodes = 0
        self.depth = 0

    def start(self, tag, attrs):
        self.nodes += 1
        self.depth += 1
        if self.nodes > 4 * MAX_PARTS or self.depth > 64 or len(attrs) > 128:
            raise StreamError("DASH: описание потока слишком сложное")
        return super().start(tag, attrs)

    def end(self, tag):
        self.depth -= 1
        return super().end(tag)

    def doctype(self, name, pubid, system):
        raise StreamError("DASH: DTD в описании потока не поддерживается")


def _integer(value, minimum=0):
    text = str(value)
    if not re.fullmatch(r"-?\d{1,19}", text) or not minimum <= int(text) <= 2**63 - 1:
        raise StreamError("DASH: некорректный номер или длительность сегмента")
    return int(text)


def _seconds(value):
    if not value:
        return None
    number = r"(\d{1,12}(?:\.\d{1,12})?)"
    matched = re.fullmatch(fr"P(?:{number}D)?(?:T(?:{number}H)?(?:{number}M)?(?:{number}S)?)?", value)
    if not matched or not any(matched.groups()):
        raise StreamError("DASH: неизвестный формат длительности")
    return sum(Decimal(part or 0) * unit for part, unit in zip(matched.groups(), (86400, 3600, 60, 1)))


_TOKEN = re.compile(r"\$\$|\$(RepresentationID|Number|Time|Bandwidth)(?:%0([1-9]\d?)([diouxX]))?\$")


def _expand(template, values):
    if len(template) > MAX_ADDRESS:
        raise StreamError("DASH: слишком длинный шаблон адреса")
    parts = []
    pos = 0
    size = 0
    for match in _TOKEN.finditer(template):
        if "$" in template[pos:match.start()]:
            raise StreamError("DASH: неизвестная переменная шаблона сегментов")
        literal = template[pos:match.start()]
        parts.append(literal)
        pos = match.end()
        key, width, kind = match.groups()
        if key is None:
            replacement = "$"
        else:
            value = values.get(key)
            if value is None or (width and (key == "RepresentationID" or int(width) > 20)):
                raise StreamError("DASH: некорректная подстановка в адресе сегмента")
            replacement = format(value, f"0{width}{'d' if kind in ('i', 'u') else kind}") if width else str(value)
        size += len(literal) + len(replacement)
        if size > MAX_ADDRESS:
            raise StreamError("DASH: слишком длинный адрес сегмента")
        parts.append(replacement)
    if "$" in template[pos:]:
        raise StreamError("DASH: неизвестная переменная шаблона сегментов")
    return "".join(parts) + template[pos:]


def _timing(timeline, attrs, duration, scale, offset, length=None):
    first = _integer(attrs.get("startNumber", 1))
    end_number = _integer(attrs["endNumber"]) if "endNumber" in attrs else None
    if timeline is None:
        step = _integer(attrs["duration"], 1) if "duration" in attrs else 0
        if length is not None:
            count = length
        elif end_number is not None:
            count = end_number - first + 1
        elif step and duration is not None:
            count = math.ceil(duration * scale / step)
        else:
            raise StreamError("DASH: неизвестно число частей записи")
        if not 0 < count <= MAX_PARTS:
            raise StreamError("DASH: число частей записи вне допустимого диапазона")
        if not step:
            if length is None and end_number is None:
                raise StreamError("DASH: неизвестна длительность сегмента")
            average = float(duration or 0) / count
            return [(0, average) for _ in range(count)]
        return [(i * step, float(min(Decimal(step) / scale, max(0, duration - Decimal(i * step) / scale)))
                 if duration is not None else step / scale) for i in range(count)]

    points = []
    cursor = 0
    entries = timeline.findall("S")
    for index, entry in enumerate(entries):
        start = _integer(entry.get("t", cursor))
        step = _integer(entry.get("d"), 1)
        repeat = _integer(entry.get("r", 0), -1)
        count = repeat + 1
        if repeat == -1:
            if index + 1 < len(entries):
                boundary = _integer(entries[index + 1].get("t"))
            elif duration is not None:
                boundary = offset + duration * scale
            elif end_number is not None:
                boundary = start + (end_number - first + 1 - len(points)) * step
            else:
                raise StreamError("DASH: у повторяющегося сегмента нет конца")
            count = math.ceil(Decimal(boundary - start) / step)
        if count <= 0 or len(points) + count > MAX_PARTS:
            raise StreamError("DASH: некорректное число повторов сегмента")
        points.extend((start + i * step, step / scale) for i in range(count))
        cursor = start + count * step
    if not points or (length is not None and len(points) != length):
        raise StreamError("DASH: временная шкала расходится со списком сегментов")
    return points


def _address(path, base):
    if len(path) > MAX_ADDRESS or len(base) > MAX_ADDRESS:
        raise StreamError("DASH: слишком длинный адрес сегмента")
    url = web_address(path, base)
    if len(url) > MAX_ADDRESS:
        raise StreamError("DASH: слишком длинный адрес сегмента")
    return url


class _Limit(StreamError):
    """The budget is shared across tracks and attempts at alternative representations."""


class _Budget:
    def __init__(self):
        self.chars = MAX_ADDRESS_CHARS
        self.parts = 4 * MAX_PARTS

    def address(self, path, base):
        if self.parts <= 0:
            raise _Limit("DASH: слишком много адресов сегментов")
        self.parts -= 1
        url = _address(path, base)
        self.chars -= len(url)
        if self.chars < 0:
            raise _Limit("DASH: слишком много данных в адресах сегментов")
        return url


def _segment(budget, base, path, span=None, duration=0.0):
    start, length = -1, 0
    if span is not None:
        matched = re.fullmatch(r"(\d{1,19})-(\d{1,19})", span)
        if not matched or int(matched[2]) < int(matched[1]):
            raise StreamError("DASH: некорректный диапазон байтов")
        start, last = map(_integer, matched.groups())
        length = last - start + 1
    return Segment(budget.address(path, base), duration, start, length)


def _media(chain, address, duration, budget):
    base = address
    style, attrs, children = "", {}, {}
    for node in chain:
        base_url = node.findtext("BaseURL")
        if base_url and base_url.strip():
            base = _address(base_url.strip(), base)
        for item in node:
            if item.tag not in ("SegmentTemplate", "SegmentList", "SegmentBase"):
                continue
            if style != item.tag:
                style, attrs, children = item.tag, {}, {}
            attrs.update(item.attrib)
            for tag in ("Initialization", "SegmentTimeline", "SegmentURL"):
                items = item.findall(tag)
                if items:
                    children[tag] = items
    media = Media(url=base)
    scale = _integer(attrs.get("timescale", 1), 1)
    offset = _integer(attrs.get("presentationTimeOffset", 0))
    presentation_offset = Fraction(offset, scale)
    if style in ("", "SegmentBase"):
        if base == address or base.split("?")[0].endswith("/"):
            raise StreamError("DASH: отсутствует адрес медиафайла")
        # In an on-demand SegmentBase the complete representation (including its index and init) is one MP4.
        init = children.get("Initialization", [])
        if init and init[0].get("sourceURL") and _address(init[0].get("sourceURL"), base) != base:
            raise StreamError("DASH: внешний заголовок SegmentBase не поддерживается")
        media.segments = [_segment(budget, base, "", duration=float(duration or 0))]
        return media, presentation_offset

    timeline = next(iter(children.get("SegmentTimeline", [])), None)
    init = next(iter(children.get("Initialization", [])), None)
    if init is not None:
        if not init.get("sourceURL") and base == address:
            raise StreamError("DASH: отсутствует адрес заголовка дорожки")
        media.init = _segment(budget, base, init.get("sourceURL", ""), init.get("range"))
    if style == "SegmentList":
        items = children.get("SegmentURL", [])
        timings = _timing(timeline, attrs, duration, scale, offset, len(items))
        if base == address and any(not item.get("media") for item in items):
            raise StreamError("DASH: отсутствует адрес сегмента")
        media.segments = [_segment(budget, base, item.get("media", ""), item.get("mediaRange"), sec)
                          for item, (_, sec) in zip(items, timings)]
    else:
        if not attrs.get("media"):
            raise StreamError("DASH: не задан шаблон адреса медиафайла")
        rep = chain[-1]
        values = {"RepresentationID": rep.get("id"), "Bandwidth": _integer(rep.get("bandwidth", 0))}
        if attrs.get("initialization"):
            media.init = _segment(budget, base, _expand(attrs["initialization"], values))
        if (timeline is None and "duration" not in attrs and
                any(match[1] == "Time" for match in _TOKEN.finditer(attrs["media"]))):
            raise StreamError("DASH: в шаблоне с временем сегмента отсутствует длительность")
        for number, (timestamp, sec) in enumerate(_timing(timeline, attrs, duration, scale, offset),
                                                  _integer(attrs.get("startNumber", 1))):
            values.update(Number=number, Time=timestamp)
            media.segments.append(_segment(budget, base, _expand(attrs["media"], values), duration=sec))
    return media, presentation_offset


def _kind(props, components=()):
    kind = (props.get("contentType") or props.get("mimeType", "").partition("/")[0]).lower()
    if kind in ("audio", "video", "text", "image"):
        return kind
    if "width" in props or "height" in props:
        return "video"
    if "audioSamplingRate" in props:
        return "audio"
    for media_type in ("video", "audio"):
        if media_type in components:
            return media_type
    return kind


def _choose(kind, options, address, duration, cap, budget):
    def rank(item):
        chain, props = item
        height = _integer(props.get("height", 0))
        bitrate = _integer(props.get("bandwidth", 0))
        main = any(role.get("value") == "main" for role in chain[-2].findall("Role"))
        if kind == "audio":
            return main, bitrate
        return not cap or height <= cap, -height if cap and height > cap else height, bitrate

    reason = None
    ranked = []
    for item in options:
        try:
            ranked.append((rank(item), item))
        except StreamError as exc:
            reason = exc
    for _, (chain, props) in sorted(ranked, key=lambda item: item[0], reverse=True):
        try:
            if any(n.find("ContentProtection") is not None for n in chain):
                raise StreamError("DASH: дорожка помечена как защищённая (DRM)")
            mime = props.get("mimeType", "").lower()
            if mime and mime not in ("video/mp4", "audio/mp4", "application/mp4"):
                raise StreamError("DASH: контейнер дорожки не поддерживается")
            media, presentation_offset = _media(chain, address, duration, budget)
            variant = Variant(media.url, _integer(props.get("bandwidth", 0)), _integer(props.get("width", 0)),
                              _integer(props.get("height", 0)), props.get("codecs", ""))
            codecs = {codec.strip().partition(".")[0].lower() for codec in variant.codecs.split(",")}
            audio_component = any(item.get("contentType", "").lower() == "audio"
                                  for item in chain[-2].findall("ContentComponent"))
            embedded_audio = kind == "video" and (bool(codecs & _AUDIO_CODECS) or audio_component)
            result = DashPlan(media, variant, track_kind=kind, presentation_offset=presentation_offset,
                              embedded_audio=embedded_audio)
            return result, props.get("lang", "")
        except _Limit:
            raise
        except StreamError as exc:
            reason = exc
    raise reason or StreamError("DASH: в описании нет доступной звуковой дорожки" if kind == "audio"
                                else "DASH: в описании нет доступной видеодорожки")


def parse(text: str | bytes, address: str, quality: str = "") -> DashPlan:
    """Select one complete MP4 video representation and the default audio in a static presentation."""
    if len(text) > MAX_PLAYLIST:
        raise StreamError("DASH: описание потока слишком большое")
    try:
        mpd = ET.fromstring(text, parser=ET.XMLParser(target=_Tree()))
    except (ET.ParseError, ValueError, LookupError) as exc:
        raise StreamError("DASH: сайт прислал некорректное описание потока") from exc
    # Read only DASH elements; an extension's elements never override a segment address or a track.
    namespace = "{urn:mpeg:dash:schema:mpd:2011}"
    for node in mpd.iter():
        node.tag = node.tag.removeprefix(namespace)
    if mpd.tag != "MPD":
        raise StreamError("DASH: сайт прислал другой документ вместо MPD")
    if mpd.get("type", "static") != "static":
        raise StreamError("DASH: поддерживаются записи; это динамическая трансляция")
    periods = mpd.findall("Period")
    if len(periods) != 1:
        raise StreamError("DASH: ожидается запись с одним периодом")
    period = periods[0]
    duration = _seconds(period.get("duration"))
    if duration is None:
        duration = _seconds(mpd.get("mediaPresentationDuration"))
        if duration is not None:
            duration -= _seconds(period.get("start")) or 0
            if duration <= 0:
                raise StreamError("DASH: указан пустой период")
    tracks = {"video": [], "audio": []}
    declared = set()
    count = 0
    for adaptation in period.findall("AdaptationSet"):
        components = {item.get("contentType", "").lower() for item in adaptation.findall("ContentComponent")}
        reps = adaptation.findall("Representation")
        declared.add(_kind(adaptation.attrib, components if not reps else ()))
        for rep in reps:
            count += 1
            if count > 1024:
                raise StreamError("DASH: слишком много вариантов дорожек")
            props = {**adaptation.attrib, **rep.attrib}
            kind = _kind(props, components)
            if kind in tracks:
                declared.add(kind)
                tracks[kind].append(((mpd, period, adaptation, rep), props))
    cap = re.fullmatch(r"(\d{1,5})p?", str(quality or ""))
    budget = _Budget()
    main_kind = "audio" if "audio" in declared and "video" not in declared else "video"
    result, _ = _choose(main_kind, tracks[main_kind], address, duration, int(cap[1]) if cap else 0, budget)
    if main_kind == "video" and "audio" in declared:
        result.audio, result.audio_name = _choose("audio", tracks["audio"], address, duration, 0, budget)
    return result
