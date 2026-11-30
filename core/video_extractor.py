"""Read anonymous formats for one video on a known public video service."""
from __future__ import annotations

import json
import math
import re
import time
from contextlib import contextmanager
from urllib.parse import parse_qs, urljoin, urlsplit

import requests


def _video(address):
    if not isinstance(address, str) or len(address) > 4096 or re.search(r"[\s\\\x00-\x1f\x7f]", address):
        return None
    try:
        url = urlsplit(address)
        if (url.scheme not in ("https", "http") or url.username is not None or url.password is not None
                or url.port not in (None, 443 if url.scheme == "https" else 80)):
            return None
        host, path = url.hostname, url.path.rstrip("/")
        query = parse_qs(url.query, max_num_fields=40)
    except ValueError:
        return None
    if host in ("youtube.com", "www.youtube.com", "m.youtube.com", "youtube-nocookie.com",
                "www.youtube-nocookie.com", "youtu.be"):
        key = query.get("v", []) if path == "/watch" and host != "youtu.be" else []
        if len(key) == 1:
            key = key[0]
        else:
            match = re.fullmatch(r"/([\w-]+)" if host == "youtu.be" else r"/(?:shorts|embed)/([\w-]+)", path)
            key = match[1] if match else ""
        if re.fullmatch(r"[A-Za-z0-9_-]{11}", key):
            return "youtube", key, "https://www.youtube.com/watch?v=" + key
    if host in ("vimeo.com", "www.vimeo.com", "player.vimeo.com"):
        match = re.fullmatch(r"/video/([0-9]{1,16})" if host == "player.vimeo.com" else
                             r"/([0-9]{1,16})(?:/([a-zA-Z0-9]{6,64}))?", path)
        if match:
            values = query.get("h", [])
            if len(values) > 1 or values and not re.fullmatch(r"[a-zA-Z0-9]{6,64}", values[0]):
                return None
            token = match[2] if match.lastindex == 2 else ""
            if token and values and token != values[0]:
                return None
            token = token or (values[0] if values else "")
            return "vimeo", match[1], "https://vimeo.com/" + match[1] + ("/" + token if token else "")
    if host in ("dailymotion.com", "www.dailymotion.com", "dai.ly"):
        match = re.fullmatch(r"/([a-zA-Z0-9]{1,16})" if host == "dai.ly" else
                             r"/(?:embed/)?video/([a-zA-Z0-9]{1,16})(?:_[\w-]+)?", path)
        if match:
            return "dailymotion", match[1], "https://www.dailymotion.com/video/" + match[1]
    return None


def supports(address: str) -> bool:
    return _video(address) is not None


def canonical_url(address) -> str:
    video = _video(address)
    return video[2] if video else ""


def private_link(address: str) -> bool:
    video = _video(address)
    return bool(video and video[0] == "vimeo" and urlsplit(video[2]).path.count("/") == 2)


@contextmanager
def _anonymous(address):
    from core.video_stream_http import SafeSession
    with requests.Session() as clean, SafeSession(clean, address, pin_origin=True) as transport:
        clean.trust_env = False
        yield transport


def read_page(address, stop):
    from core import video_meta_import as I
    from core.video_hls import StreamError
    canonical = _video(address)[2]
    deadline = time.monotonic() + 30
    try:
        with _anonymous(canonical) as transport, transport.get(canonical, timeout=(8, 12)) as response:
            if response.status_code != 200 or _video(response.url) != _video(canonical):
                raise I.MetaImportError("Видеоплощадка не открыла публичную страницу этого ролика")
            data = bytearray()
            for chunk in response.iter_content(65536):
                if stop():
                    raise I.MetaImportError("Поиск видео остановлен")
                if time.monotonic() >= deadline:
                    raise I.MetaImportError("Видеоплощадка не успела передать страницу")
                data.extend(chunk)
                if len(data) > I.MAX_PAGE:
                    raise I.MetaImportError("Страница видеоплощадки слишком велика")
        return I.SavedPage(I.decode_html(bytes(data), ""), canonical, origin="видеоплощадка", public_media_only=True)
    except (requests.RequestException, StreamError):
        raise I.MetaImportError("Не удалось открыть публичную страницу видеоплощадки") from None


def offer(page, root):
    from core import video_download as D, video_meta
    provider, key, canonical = _video(page.url)
    page.url = canonical
    meta = video_meta.parse_page(page.html, canonical)
    folder = root / f"{provider} {key}"
    return D.Found(page, str(meta.get("title") or key), folder, new_folder=not folder.is_dir(),
                   facts=D.facts_of(meta))


def _player_response(text: str, key: str):
    """Read the actual watch page's playback decision for this exact video."""
    for match in re.finditer(r'\bytInitialPlayerResponse\s*=\s*(?=\{)', text):
        try:
            value, _ = json.JSONDecoder().raw_decode(text, match.end())
        except (ValueError, RecursionError):
            continue
        details = value.get("videoDetails") if isinstance(value, dict) else None
        if isinstance(details, dict) and details.get("videoId") == key:
            return value
    return {}


def public_player(address: str, html: str) -> bool:
    """A YouTube watch page may return HTTP 200 while asking for login or a playback check."""
    provider, key, _ = _video(address)
    if provider != "youtube":
        return True
    response = _player_response(html, key)
    details = response.get("videoDetails") or {}
    status = response.get("playabilityStatus")
    return (isinstance(status, dict) and status.get("status") == "OK"
            and not any(details.get(k) for k in ("isPrivate", "isLive", "isUpcoming")))


def _number(value, limit):
    return value if type(value) in (float, int) and 0 < value <= limit and math.isfinite(value) else 0


def _youtube_formats(response, key, canonical):
    """Only plain media URLs in the player response whose playback decision we just checked."""
    from core.video_embeds import EmbedRefused
    details, streams = response["videoDetails"], response.get("streamingData") or {}
    if not isinstance(streams, dict) or streams.get("licenseInfos"):
        raise EmbedRefused("Дорожки ролика защищены DRM", "Дорожки ролика защищены DRM")
    formats = []
    for field in ("formats", "adaptiveFormats"):
        choices = streams.get(field) or []
        if not isinstance(choices, list):
            continue
        for item in choices[:256]:
            if not isinstance(item, dict) or item.get("drmFamilies") or item.get("licenseInfos"):
                continue
            url = item.get("url")
            mime = re.fullmatch(r'(audio|video)/(mp4|webm);\s*codecs="([^"]+)"', str(item.get("mimeType") or ""))
            itag = str(item.get("itag") or "")
            if (not isinstance(url, str) or not url.startswith("https://") or len(url) > 8192
                    or not mime or not re.fullmatch(r"[0-9]{1,5}", itag)):
                continue
            codecs = [c.strip() for c in mime[3].split(",")]
            audio = mime[1] == "audio"
            if field == "formats" and (audio or len(codecs) != 2) or field == "adaptiveFormats" and len(codecs) != 1:
                continue
            size = str(item.get("contentLength") or "")
            formats.append(dict(url=url, protocol="https", format_id=itag, ext="m4a" if audio and mime[2] == "mp4"
                                else mime[2], vcodec="none" if audio else codecs[0],
                                acodec=codecs[-1] if audio or len(codecs) == 2 else "none",
                                filesize=int(size) if re.fullmatch(r"[0-9]{1,14}", size) else 0,
                                height=_number(item.get("height"), 32000), tbr=_number(item.get("bitrate"), 10**10) / 1000))
    duration = str(details.get("lengthSeconds") or "")
    return {"_type": "video", "id": key, "title": str(details.get("title") or key)[:240],
            "extractor": "youtube", "extractor_key": "Youtube", "webpage_url": canonical,
            "availability": "public", "formats": formats,
            "duration": int(duration) if re.fullmatch(r"[0-9]{1,8}", duration) else 0}


def _select_youtube(response, key, canonical, selector, cap, stop):
    from core import video_extractor_cli
    info = _youtube_formats(response, key, canonical)
    if info["formats"]:
        try:
            return video_extractor_cli.select_public(info, selector, stop)
        except ValueError:
            if stop():
                raise
        # An absent or older executable cannot prevent playback of the public formats on this page.
        formats = sorted(info["formats"], key=lambda f: (f["height"], f["tbr"]), reverse=True)
        for fmt in formats:
            if fmt["height"] <= cap and fmt["acodec"] != "none" and fmt["vcodec"] != "none":
                return dict(info, **fmt)
        audio = next((f for f in formats if f["vcodec"] == "none" and f["acodec"] != "none"), None)
        picture = next((f for f in formats if f["vcodec"] != "none" and f["height"] <= cap), None)
        if audio and picture:
            return dict(info, requested_formats=[picture, audio])
    streams = response.get("streamingData") or {}
    if streams.get("hlsManifestUrl"):
        return dict(info, protocol="m3u8_native", manifest_url=streams["hlsManifestUrl"])
    raise ValueError("Плеер не опубликовал доступный формат ролика со звуком")


def _track(item, wanted, loose=False):
    """``loose`` (a page of any site, :func:`any_source`): a whole file whose codecs its site does not name is taken
    as picture with sound — the file is checked for both after it has come (``video_extractor_tracks.verify_av``)."""
    from core.video_stream_http import web_address
    from core.video_hls import StreamError
    if not isinstance(item, dict) or item.get("has_drm") not in (None, False):
        raise ValueError("Защищённую или неизвестную дорожку скачать нельзя")
    url = item.get("url")
    if item.get("protocol") != "https" or not isinstance(url, str) or not url.startswith("https://"):
        raise ValueError("Плеер не дал прямую HTTPS-ссылку на дорожку")
    try:
        url = web_address(url, "")
    except StreamError:
        raise ValueError("Плеер вернул недоступный адрес дорожки") from None
    ext = item.get("ext")
    video, audio = item.get("vcodec"), item.get("acodec")
    if loose and wanted == (True, True):
        video, audio = video or "unknown", audio or "unknown"
    if ext not in ("mp4", "m4v", "m4a", "webm") or any(not isinstance(c, str) or not c for c in (video, audio)):
        raise ValueError("Плеер не подтвердил формат дорожки")
    if (video != "none", audio != "none") != wanted:
        raise ValueError("В доступном формате нет подтверждённой пары видео и звука")
    format_id = item.get("format_id")
    if not isinstance(format_id, str) or not re.fullmatch(r"[a-zA-Z0-9_.:+-]{1,120}", format_id):
        raise ValueError("Плеер не дал идентификатор дорожки")
    return url, ext, format_id, int(_number(item.get("filesize"), 1 << 44))


def source(address: str, *, html: str, stop=None, quality=""):
    """Re-query the same publicly playable page on each new transfer to refresh expiring media URLs."""
    from core import video_extractor_cli
    from core.video_embeds import EmbedError, EmbedRefused
    video = _video(address)
    if not video or not public_player(address, html):
        raise EmbedError("Страница не подтвердила свободное воспроизведение этого ролика")
    provider, key, canonical = video
    stop = stop or (lambda: False)
    cap = re.fullmatch(r"([1-9][0-9]{1,3})p?", str(quality))
    height = f"[height<={cap[1]}]" if cap else ""
    # Both tracks can be downloaded directly or together in an already-muxed format.
    secure = "[protocol=https]"
    selector = f"bv{secure}{height}+ba{secure}/b{secure}{height}/b[protocol=m3u8_native]{height}"
    try:
        if provider == "youtube":
            meta = _select_youtube(_player_response(html, key), key, canonical, selector,
                                   int(cap[1]) if cap else 32000, stop)
        else:
            meta = video_extractor_cli.read(canonical, provider, selector, stop)
        if (meta.get("id") != key or meta.get("_type") not in (None, "video")
                or str(meta.get("extractor_key") or "").lower() != provider or meta.get("playlist_id")
                or meta.get("availability") not in (None, "public", "unlisted")
                or meta.get("is_live") or meta.get("live_status") not in (None, "not_live", "was_live")
                or meta.get("has_drm") not in (None, False)):
            reason = "Этот ролик закрыт, ограничен или ещё идёт в эфире"
            raise EmbedRefused(reason, reason)
        return _made(meta, canonical, f"{provider}/{key}", stop, quality)
    except ValueError as exc:
        raise EmbedError(str(exc), str(exc)) from None


def _made(meta, canonical, name, stop, quality, loose=False):
    """The :class:`Source` of the formats chosen for one video (``meta`` — yt-dlp's words of them): two tracks to be
    joined, a playlist, a whole file.  ValueError — not a set of tracks the program takes."""
    from core.video_embeds import EmbedRefused, Source
    from core.video_extractor_tracks import TrackPair
    parts = meta.get("requested_formats") or []
    if parts:
        if not isinstance(parts, list) or len(parts) != 2:
            raise ValueError("Плеер вернул неподдерживаемый набор дорожек")
        pic, sound = parts
        if any(isinstance(track, dict) and track.get("has_drm") not in (None, False) for track in parts):
            raise EmbedRefused("Дорожки ролика защищены DRM", "Дорожки ролика защищены DRM")
        vurl, vext, vid, vsize = _track(pic, (True, False))
        aurl, aext, aid, asize = _track(sound, (False, True))
    elif meta.get("protocol") == "m3u8_native" or loose and meta.get("protocol") == "http_dash_segments":
        url = meta.get("manifest_url") or meta.get("url")
        if not isinstance(url, str) or not url.startswith("https://"):
            raise ValueError("Плеер не дал открытую ссылку на плейлист")
        stream = Source(url=url, kind="hls" if meta.get("protocol") == "m3u8_native" else "dash", page=canonical,
                        title=str(meta.get("title") or "")[:240])
        return _manifest(stream, stop, quality)
    else:
        pic = meta
        vurl, vext, vid, vsize = _track(pic, (True, True), loose)
        aurl, aext, aid, asize = "", "", "", 0
    selected = TrackPair(vurl, aurl, vext, aext, f"{name}/{vid}/{aid}", video_size=vsize, audio_size=asize)
    h = int(_number(pic.get("height"), 32000))
    return Source(url=canonical, kind="file", page=canonical, plan=selected,
                  title=str(meta.get("title") or "")[:240], label=f"{h}p" if h else "",
                  file_ext=".mkv" if parts else "." + vext,
                  file_size=0 if parts else vsize,
                  duration=float(_number(meta.get("duration"), 31_536_000)))


def any_source(address: str, *, stop=None, quality=""):
    """(v5.44.235) The one video of a page of ANY site the installed yt-dlp knows — the way of last resort, after
    the program's own reading of the page or the player found no video (``video_embeds.open_player``; the owner,
    29.11.2026: «да для всех … которые будут с ним работать»).  The rules are those of :func:`source`: asked
    without the person's cookies, one video, not a live one, nothing under DRM, nothing its site calls closed
    (:class:`EmbedRefused` — an answer, not a failure); the file or the stream it names is taken by the program's own
    engines from an open address.  :class:`EmbedError` — yt-dlp is not installed or named nothing."""
    from core import video_extractor_cli
    from core.video_embeds import EmbedError, EmbedRefused
    from core.video_hls import StreamError
    from core.video_stream_http import web_address
    stop = stop or (lambda: False)
    try:
        page = web_address(address, "")
    except StreamError:
        raise EmbedError("адрес страницы закрыт для yt-dlp") from None
    cap = re.fullmatch(r"([1-9][0-9]{1,3})p?", str(quality))
    height = f"[height<=?{cap[1]}]" if cap else ""          # («?» — a format whose height is not said is not left out)
    secure = "[protocol=https]"
    selector = (f"bv{secure}{height}+ba{secure}/b{secure}{height}/b[protocol=m3u8_native]{height}"
                f"/b[protocol=http_dash_segments]{height}")
    try:
        meta = video_extractor_cli.read_any(page, selector, stop)
        if (meta.get("_type") not in (None, "video")
                or meta.get("availability") not in (None, "public", "unlisted")
                or meta.get("is_live") or meta.get("live_status") not in (None, "not_live", "was_live")
                or meta.get("has_drm") not in (None, False)):
            reason = "Этот ролик закрыт, ограничен или ещё идёт в эфире"
            raise EmbedRefused(reason, reason)
        name = re.sub(r"[^\w.-]+", "_", f"{meta.get('extractor_key') or 'page'}_{meta.get('id') or ''}")[:100]
        return _made(meta, page, "ytdlp/" + name, stop, quality, loose=True)
    except video_extractor_cli.Closed as exc:                # the site keeps it from an open asking: its refusal
        raise EmbedRefused(str(exc), str(exc)) from None
    except ValueError as exc:
        raise EmbedError(str(exc), str(exc)) from None


class _Manifest:
    def __init__(self, kind, plan):
        self.kind, self.plan = kind, plan

    def fetch(self, session, remote, target, *, say, stop, label, referer):
        from core import video_dash, video_download as D
        with _anonymous(referer) as transport:
            if self.kind == "dash":
                return video_dash.download(transport, remote, target, referer, known=self.plan,
                                           quality="", say=say, stop=stop, label=label)
            return D._download_stream(transport, remote, target, referer, self.plan,
                                      say=say, stop=stop, label=label, require_audio=True)


def for_playback(plan, url):
    from core.video_extractor_tracks import TrackPair
    if isinstance(plan, _Manifest):
        return plan.plan, url
    if isinstance(plan, TrackPair):
        if plan.audio_url:
            raise ValueError("Площадка отдаёт изображение и звук отдельно. Скачайте ролик для просмотра")
        return None, plan.video_url
    return plan, url


def _manifest(stream, stop, quality):
    from core import video_dash, video_hls
    from core.video_embeds import EmbedError, EmbedRefused
    try:
        with _anonymous(stream.page) as transport:
            plan = stream.plan
            if plan is None:
                plan = (video_dash.plan(transport, stream.url, stream.page, quality=quality, stop=stop)
                        if stream.kind == "dash" else video_hls.plan(transport, stream.url, stream.page,
                                                                    try_others=True, stop=stop))
        if plan.blocked or not plan.media.ended:
            reason = plan.blocked or "Плеер показывает прямой эфир"
            raise EmbedRefused(reason, reason)
        if stream.kind == "dash" and plan.audio is None:
            raise EmbedError("В потоке DASH не подтверждена звуковая дорожка")
    except video_hls.StreamError as exc:
        raise EmbedError(str(exc), str(exc)) from None
    stream.file_ext, stream.label, stream.file_size, stream.duration = plan.ext, plan.quality, plan.size, plan.media.duration
    stream.plan = _Manifest(stream.kind, plan)
    return stream


def player(address, referer, *, render, stop, quality, page=None):
    """Use the named video's own public element or Play before asking the installed extractor."""
    from core import video_embeds as E, video_meta, video_meta_import
    from core.video_extractor_tracks import TrackPair
    stop = stop or (lambda: False)
    provider, key, canonical = _video(address)
    try:
        if not page or page.origin != "видеоплощадка" or page.url != canonical:
            page = read_page(canonical, stop)
    except video_meta_import.MetaImportError as exc:
        raise E.EmbedError(str(exc), str(exc)) from None
    denial = E.player_access_denial(page.html)
    if denial or not public_player(canonical, page.html):
        reason = denial or "Плеер не подтвердил свободное воспроизведение этого ролика"
        raise E.EmbedRefused(reason, reason)
    candidate = None
    # Only the video element belongs to this player. Script strings and links can describe other videos.
    el = video_meta._soup(page.html).select_one("video[src], video source[src]")
    if el and el.get("src"):
        url = urljoin(canonical, el["src"])
        if url.startswith("https://"):
            candidate = E.Source(url, E._stream_kind(url, el.get("type", "")), canonical)
    if candidate is None and render and not stop():
        try:
            with _anonymous(canonical) as transport:
                candidate = E._rendered_source(transport, canonical, referer, render, stop)
        except E.EmbedRefused:
            raise
        except E.EmbedError:
            pass
    if candidate and candidate.kind != "file":
        try:
            return _manifest(candidate, stop, quality)
        except E.EmbedRefused:
            raise
        except E.EmbedError:
            pass
    # On YouTube the first media request can contain only picture or only audio. Use the format list.
    if candidate and candidate.kind == "file":
        url = urlsplit(candidate.url)
        ext = url.path.rpartition(".")[2].lower()
        mime = (parse_qs(url.query).get("mime") or [""])[0]
        ext = {"video/mp4": "mp4", "video/webm": "webm"}.get(mime, ext)
        if candidate.url.startswith("https://") and ext in ("mp4", "m4v", "webm"):
            if provider == "youtube":
                try:
                    return source(canonical, html=page.html, stop=stop, quality=quality)
                except E.EmbedRefused:
                    raise
                except E.EmbedError:
                    pass
            candidate.file_ext = "." + ext
            candidate.plan = TrackPair(candidate.url, "", ext, "", f"{provider}/{key}/{candidate.url}")
            return candidate
    return source(canonical, html=page.html, stop=stop, quality=quality)
