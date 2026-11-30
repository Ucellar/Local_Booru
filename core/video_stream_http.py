"""HTTP access for video pages, players, files and playlists, scoped to the user-selected origin."""
from __future__ import annotations

import socket
import time
from collections import OrderedDict
from functools import lru_cache
from ipaddress import ip_address
from threading import RLock
from urllib.parse import urljoin, urlsplit, urlunsplit

import idna
import requests
from requests.adapters import HTTPAdapter
from requests.structures import CaseInsensitiveDict
from urllib3.exceptions import NewConnectionError

from core.video_hls import StreamError, TIMEOUT


def _origin(address: str) -> tuple[str, str, int]:
    try:
        parsed = urlsplit(address)
        host = (parsed.hostname or "").rstrip(".")
        if host and ":" not in host:
            host = idna.encode(host, uts46=True).decode("ascii").lower()
        port = parsed.port if parsed.port is not None else (443 if parsed.scheme == "https" else 80)
        if (parsed.scheme not in ("http", "https") or not host or "%" in host or not port
                or parsed.username is not None or parsed.password is not None):
            raise ValueError
        return parsed.scheme, host, port
    except (UnicodeError, ValueError) as exc:
        raise StreamError("Указан некорректный сетевой адрес видео") from exc


def _unicast(address: str) -> bool:
    ip = ip_address(address)
    ip = getattr(ip, "ipv4_mapped", None) or ip
    if getattr(ip, "sixtofour", None):
        return _unicast(str(ip.sixtofour))
    return ip.is_global and not ip.is_multicast and not ip.is_reserved and not getattr(ip, "is_site_local", False)


def web_address(address: str, base: str) -> str:
    """Resolve an HTTP URL. A local origin can only be used when selected explicitly."""
    if not isinstance(address, str) or "\\" in address or any(ord(c) < 32 or ord(c) == 127 for c in address):
        raise StreamError("Некорректная ссылка на видео")
    try:
        target = urljoin(base, address).partition("#")[0]
    except ValueError as exc:
        raise StreamError("Некорректная ссылка на видео") from exc
    origin = _origin(target)
    if not base or origin != _origin(base):
        host = origin[1]
        try:
            public = _unicast(host)
        except ValueError:
            public = "." in host and not host.endswith((".localhost", ".local", ".internal"))
        if not public:
            raise StreamError("Источник видео перенаправляет запрос в локальную сеть")
    scheme, host, port = origin
    parsed = urlsplit(target)
    return urlunsplit((scheme, _authority(host, port, scheme), parsed.path, parsed.query, ""))


@lru_cache(maxsize=128)
def _public_addresses(host: str, port: int, minute: int) -> tuple[str, ...]:
    """Verified socket addresses in the system resolver's order, refreshed during long downloads."""
    try:
        addresses = [str(ip_address(host))]
    except ValueError:
        try:
            addresses = [info[4][0] for info in socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)]
        except OSError as exc:
            raise StreamError("Не удалось найти сервер видео") from exc
    if not addresses or not all(_unicast(ip) for ip in addresses):
        raise StreamError("Источник видео перенаправляет запрос в локальную сеть")
    return tuple(dict.fromkeys(addresses))


class _NamedTLS(HTTPAdapter):
    """The IP is pinned, but HTTPS must still use the original server name for SNI and verification."""
    def __init__(self, host):
        self._host = host
        super().__init__()

    def init_poolmanager(self, connections, maxsize, block=False, **kwargs):
        super().init_poolmanager(connections, maxsize, block, assert_hostname=self._host,
                                 server_hostname=self._host, **kwargs)

    def proxy_manager_for(self, proxy, **kwargs):
        return super().proxy_manager_for(proxy, assert_hostname=self._host, server_hostname=self._host, **kwargs)


def _authority(host: str, port: int, scheme: str) -> str:
    host = f"[{host}]" if ":" in host else host
    return host if port == (443 if scheme == "https" else 80) else f"{host}:{port}"


_MEDIA_HEADERS = {"accept", "accept-language", "accept-encoding", "range", "if-range", "user-agent"}


def _discard_redirect_body(response, **_):
    # Requests builds Response.next even with redirects disabled and reads the entire redirect body to do so.
    if response.is_redirect:
        response._lb_media_location = response.headers.pop("Location")
        response.close()
        response._content = b""


def _send(client, method, url, **options):
    hooks = [*client.hooks.get("response", []), _discard_redirect_body]
    reply = client.request(method, url, hooks={"response": hooks}, allow_redirects=False, **options)
    if hasattr(reply, "_lb_media_location"):
        reply.headers["Location"] = reply._lb_media_location
    return reply


def selected_proxy(session, address, proxies):
    """Select the same proxy as Requests, including the player's per-domain adapter overrides."""
    host = _origin(address)[1]
    for domain, routes in getattr(session.get_adapter(address), "proxied", {}).items():
        if host == domain or host.endswith("." + domain):
            proxies = routes
            break
    return requests.utils.select_proxy(address, proxies)


class SafeSession:
    """Keep the selected site's session for its own origin; CDNs get isolated connections and media headers."""
    lb_public_media = True

    def __init__(self, session, origin: str, *, pin_origin: bool = False):
        self.session = session
        self.origin = origin
        self.pin_origin = pin_origin
        self._foreign = OrderedDict()
        self._lock = RLock()

    def close(self):
        with self._lock:
            for client in self._foreign.values():
                client.close()
            self._foreign.clear()

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.close()

    def _client(self, origin):
        scheme, host, _port = origin
        with self._lock:
            client = self._foreign.pop(origin, None)
            if client is None:
                if len(self._foreign) >= 8:
                    _, oldest = self._foreign.popitem(last=False)
                    oldest.close()
                client = requests.Session()
                client.trust_env = False
                if scheme == "https":
                    client.mount("https://", _NamedTLS(host))
            self._foreign[origin] = client
            return client

    def _external(self, method, address, headers, **kwargs):
        scheme, host, port = origin = _origin(address)
        addresses = _public_addresses(host, port, int(time.monotonic() // 60))[:4]
        url = urlsplit(address)
        allowed = {k: v for k, v in self.session.headers.items() if k.lower() in _MEDIA_HEADERS}
        allowed.update({k: v for k, v in headers.items() if k.lower() in _MEDIA_HEADERS})
        allowed["Host"] = _authority(host, port, scheme)
        if method == "POST":
            if headers.get("X-Requested-With") == "XMLHttpRequest":
                allowed["X-Requested-With"] = "XMLHttpRequest"
            if headers.get("Content-Type") == "application/x-www-form-urlencoded":
                allowed["Content-Type"] = headers["Content-Type"]
        if headers.get("Referer"):
            allowed["Referer"] = headers["Referer"]
        cors = headers.get("Origin")
        if cors == "null":
            allowed["Origin"] = cors
        elif cors:
            scheme_from, host_from, port_from = _origin(cors)
            allowed["Origin"] = f"{scheme_from}://{_authority(host_from, port_from, scheme_from)}"
        # Use the user's routing and CA configuration for this destination, without their login or client certificate.
        settings = self.session.merge_environment_settings(address, {}, kwargs["stream"], None, None)
        proxy = selected_proxy(self.session, address, settings["proxies"])
        timeout = kwargs.pop("timeout")
        connect, read = timeout if isinstance(timeout, tuple) else (timeout, timeout)
        deadline = time.monotonic() + (connect or TIMEOUT[0])
        client = self._client(origin)
        for index, ip in enumerate(addresses):
            pinned = urlunsplit((scheme, _authority(ip, port, scheme), url.path, url.query, ""))
            left = len(addresses) - index
            wait = max(0.001, (deadline - time.monotonic()) / left)
            try:
                from core.booru_route import anonymous_request, routed
                def send(personal_proxy):
                    chosen = personal_proxy or proxy
                    return _send(client, method, pinned, headers=allowed, proxies={scheme: chosen} if chosen else {},
                                 verify=settings["verify"], timeout=(wait, read or TIMEOUT[1]), **kwargs)
                reply = routed(getattr(self.session, "lb_personal_route", None), address, method,
                               kwargs.get("data") is None and not client.cookies
                               and anonymous_request(address, allowed), send)
            except requests.ConnectionError as exc:
                reason = getattr(exc.args[0], "reason", None) if exc.args else None
                if method not in ("GET", "HEAD") or left == 1 or not (isinstance(exc, requests.ConnectTimeout) or isinstance(reason, NewConnectionError)):
                    raise
                continue
            reply.url = address
            reply._lb_used_proxy = bool(proxy) or getattr(reply, "_lb_used_proxy", False)
            return reply

    def get(self, url, *, headers=None, timeout=TIMEOUT, stream=True, allow_redirects=True):
        return self._request("GET", url, headers, timeout, stream, allow_redirects)

    def head(self, url, *, headers=None, timeout=TIMEOUT, stream=True, allow_redirects=False):
        return self._request("HEAD", url, headers, timeout, stream, allow_redirects)

    def play_form(self, url, *, headers, data, timeout):
        """Send one browser-produced form anonymously, without following any redirects."""
        self.session.cookies.clear()
        for client in self._foreign.values():
            client.cookies.clear()
        return self._request("POST", url, headers, timeout, True, False, data=data)

    def _request(self, method, url, headers, timeout, stream, allow_redirects, **options):
        address = web_address(url, self.origin)
        if self.pin_origin:
            address = web_address(address, "")
        original = _origin(self.origin)
        for _ in range(11):
            target = _origin(address)
            fields = CaseInsensitiveDict(headers or {})
            referer = fields.get("Referer")
            if referer and _origin(referer) != target:
                scheme, host, port = _origin(referer)
                fields["Referer"] = ("" if (scheme, target[0]) == ("https", "http")
                                     else f"{scheme}://{_authority(host, port, scheme)}/")
            if original == target and not self.pin_origin:
                reply = _send(self.session, method, address, headers=fields, timeout=timeout or TIMEOUT,
                              stream=stream, **options)
            else:
                reply = self._external(method, address, fields, timeout=timeout or TIMEOUT, stream=stream, **options)
            if not allow_redirects or not reply.is_redirect:
                return reply
            location = reply.headers["Location"]
            reply.close()
            address = web_address(location, address)
        raise StreamError("Слишком много перенаправлений при получении видео")
