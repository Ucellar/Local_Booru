"""Bounded anonymous HTTP resources for a single headless video player."""
from __future__ import annotations

import base64
import time
from ipaddress import ip_address
from urllib.parse import urlsplit

import requests
from urllib3.exceptions import HTTPError

from core import network, site_agent, video_direct
from core.video_hls import StreamError
from core.video_stream_http import SafeSession, _origin, web_address

_RESOURCE_KINDS = {"document", "script", "stylesheet", "xhr", "fetch", "media"}
_REQUEST_HEADERS = {"accept", "accept-language", "origin", "referer", "user-agent", "range"}
_OMIT_RESPONSE_HEADERS = {
    "connection", "content-encoding", "content-length", "keep-alive", "proxy-authenticate",
    "set-cookie", "te", "trailer", "transfer-encoding", "upgrade", "www-authenticate",
}
_MAX_RESOURCE = 4 * 1024 * 1024
_MAX_SESSION = 12 * 1024 * 1024
_MAX_FORM = 8192
_FORM_TYPE = "application/x-www-form-urlencoded"


def _selected_local(address: str) -> bool:
    host = urlsplit(address).hostname or ""
    try:
        ip = ip_address(host)
    except ValueError:
        return False
    ip = getattr(ip, "ipv4_mapped", None) or ip
    return ip.is_loopback or (ip.is_private and not (ip.is_multicast or ip.is_reserved or ip.is_unspecified))


def _media_type(reply) -> str:
    # Segments can identify as video/mp4 just like an entire film. A player must publish its manifest.
    if urlsplit(reply.url).path.lower().endswith((".m4s", ".cmfv", ".cmfa", ".ts")):
        return ""
    media = video_direct.from_response(reply, reply.url)
    if media is None:
        return ""
    if media.ext == ".m3u8":
        return "application/vnd.apple.mpegurl"
    if media.ext == ".mpd":
        return "application/dash+xml"
    return reply.headers.get("Content-Type", "").partition(";")[0].lower().strip() or "application/octet-stream"


class PlayerHTTP:
    """Own the resource budget, DNS boundary and disposable session of one Play observation."""
    def __init__(self, referer: str, *, direct: bool = False, playback_frame: str = ""):
        origin = web_address(referer, referer)
        pin = direct or not _selected_local(origin)
        if pin:
            web_address(origin, "")  # An implicitly resolved internal name is never a selected local IP.
        self.session = requests.Session()
        self.session.trust_env = False
        self.client = SafeSession(self.session, origin, pin_origin=pin)
        self.direct = direct
        self.proxied = False
        self.playback_frame = playback_frame
        self.posts_left = 2
        self.remaining = _MAX_SESSION
        self.requests_left = 64
        self.deadline = time.monotonic() + 22.0

    def close(self):
        self.client.close()
        self.session.close()

    def fetch(self, request: dict) -> dict:
        method = request.get("method")
        kind = request.get("kind")
        if (method not in ("GET", "POST") or kind not in _RESOURCE_KINDS
                or self.requests_left <= 0 or self.remaining <= 0):
            return {}
        self.requests_left -= 1
        timeout = min(5.0, self.deadline - time.monotonic())
        if timeout <= 0:
            return {}
        try:
            url = request.get("url")
            if not isinstance(url, str) or len(url) > 16384 or urlsplit(url).scheme not in ("http", "https"):
                return {}
            url = web_address(url, self.client.origin)
            if network.is_permanently_disabled_url(url) or site_agent.is_own(url):
                return {}
            headers = request.get("headers", {})
            fields = {k.title(): v for k, v in headers.items()
                      if k.lower() in _REQUEST_HEADERS and isinstance(v, str) and len(v) < 8192}
            fields["Accept-Encoding"] = "identity"
            if method == "POST":
                form = request.get("form")
                if (not self.playback_frame or not self.posts_left or kind not in ("xhr", "fetch")
                        or _origin(url) != _origin(self.playback_frame)
                        or fields.get("Referer") != self.playback_frame
                        or _origin(fields.get("Origin", "")) != _origin(self.playback_frame)
                        or headers.get("content-type", "").partition(";")[0].strip().lower() != _FORM_TYPE
                        or not isinstance(form, str) or not form or len(form) > _MAX_FORM or not form.isascii()
                        or any(name in headers for name in ("authorization", "proxy-authorization", "cookie"))):
                    return {}
                fields["Content-Type"] = _FORM_TYPE
                if headers.get("x-requested-with") == "XMLHttpRequest":
                    fields["X-Requested-With"] = "XMLHttpRequest"
                self.posts_left -= 1
            # Honor the normal route for this public URL, including its proxy bypass settings.
            # trust_env stays off on both sessions so Requests cannot import account credentials.
            if not self.direct:
                self.session.proxies = {} if _selected_local(url) else requests.utils.get_environ_proxies(url)
            wait = timeout, timeout
            reply = (self.client.play_form(url, headers=fields, data=form.encode("ascii"), timeout=wait)
                     if method == "POST" else self.client.get(url, headers=fields, timeout=wait, allow_redirects=False))
            with reply:
                # The worker shows the combined DOM. Attribute a refusal to the proxy only when the
                # document used it and no later resource that could affect playback used a direct route.
                used_proxy = getattr(reply, "_lb_used_proxy", False)
                if request["kind"] == "document":
                    self.proxied = bool(used_proxy)
                elif not used_proxy:
                    self.proxied = False
                if method == "POST" and not 200 <= reply.status_code < 300:
                    self.posts_left = 0
                    return {"refused_status": reply.status_code}
                if (not 200 <= reply.status_code < 300 or
                        reply.headers.get("Content-Disposition", "").lstrip().lower().startswith("attachment")):
                    return {}
                headers = {k.lower(): v for k, v in reply.headers.items() if k.lower() not in _OMIT_RESPONSE_HEADERS}
                answer = {"status": reply.status_code, "headers": headers, "body": ""}
                if method == "GET" and kind in {"xhr", "fetch", "media"}:
                    media_type = _media_type(reply)
                    if media_type:
                        return {**answer, "media_type": media_type}
                if request["kind"] == "media":
                    return {}
                size = min(_MAX_RESOURCE, self.remaining)
                length = reply.headers.get("Content-Length")
                if length is not None and (not length.isdigit() or int(length) > size):
                    return {}
                body = bytearray()
                # read1 yields on the next socket read. Filling a whole 32 KiB block first would
                # let a slowly trickling body hold the worker well past the Play deadline.
                reply.raw.decode_content = True
                read_one = getattr(reply.raw, "read1", None)
                chunks = iter(lambda: read_one(32768), b"") if read_one else reply.iter_content(1024)
                for chunk in chunks:
                    self.remaining -= len(chunk)
                    if len(body) + len(chunk) > size or time.monotonic() >= self.deadline:
                        return {}
                    body.extend(chunk)
                answer["body"] = base64.b64encode(body).decode("ascii")
                return answer
        except (requests.RequestException, HTTPError, StreamError, ValueError, OSError):
            self.proxied = False
            return {}
