"""Personal network profiles for parser and download sessions. All managed proxies listen on loopback."""
from __future__ import annotations

import atexit
from collections import Counter, OrderedDict
import ipaddress
import json
import os
from http.client import RemoteDisconnected
from pathlib import Path
import re
import socket
import subprocess
import tempfile
import threading
import time
from urllib.parse import parse_qsl, urlsplit
from uuid import UUID
from weakref import finalize

import requests

from core.domain_credentials import protect_payload, unprotect_payload


def _host(value):
    try:
        return str(ipaddress.ip_address(value))
    except ValueError:
        if not re.fullmatch(r"(?=.{1,253}$)(?:[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?\.)*[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?", value or ""):
            raise ValueError("Некорректное имя сервера") from None
        return value


def outbound(uri):
    try:
        u = urlsplit(uri)
        if u.scheme != "vless" or u.password or u.path not in ("", "/") or not u.port:
            raise ValueError()
        server = _host(u.hostname)
        ident = str(UUID(u.username or ""))
        pairs = parse_qsl(u.query, keep_blank_values=True, strict_parsing=True)
        q = dict(pairs)
        if any(any(ord(c) < 32 or ord(c) == 127 for c in value) for value in q.values()):
            raise ValueError()
        if len(q) != len(pairs) or set(q) - {"type", "security", "sni", "fp", "pbk", "sid", "spx", "flow", "encryption", "host", "path", "headerType", "alpn"}:
            raise ValueError()
        net = q.get("type", "tcp")
        security = q.get("security", "none")
        if net not in ("tcp", "raw", "ws") or security not in ("none", "tls", "reality"):
            raise ValueError()
        if net == "ws" and security == "reality":
            raise ValueError()
        if q.get("encryption", "none") != "none" or q.get("headerType", "none") != "none":
            raise ValueError()
        stream = {"network": net, "security": security}
        user = {"id": ident, "encryption": "none"}
        if q.get("flow"):
            if q["flow"] != "xtls-rprx-vision" or net == "ws" or security == "none":
                raise ValueError()
            user["flow"] = q["flow"]
        if security != "none":
            tls = {"serverName": _host(q.get("sni") or server), "fingerprint": q.get("fp") or "chrome"}
            if security == "reality":
                if not re.fullmatch(r"[A-Za-z0-9_-]{43}", q.get("pbk", "")) or not re.fullmatch(r"(?:[a-fA-F0-9]{2}){0,8}", q.get("sid", "")):
                    raise ValueError()
                tls.update(publicKey=q["pbk"], shortId=q.get("sid", ""), spiderX=q.get("spx", "/"))
            elif q.get("alpn"):
                tls["alpn"] = q["alpn"].split(",")
            stream[security + "Settings"] = tls
        if net == "ws":
            stream["wsSettings"] = {"host": _host(q.get("host") or server), "path": q.get("path") or "/"}
        return {"protocol": "vless", "settings": {"vnext": [{"address": server, "port": u.port, "users": [user]}]},
                "streamSettings": stream}
    except (ValueError, TypeError, AttributeError):
        raise ValueError("Нужна ссылка VLESS для TCP или WebSocket с поддерживаемыми параметрами TLS/REALITY") from None


def runtime():
    base = os.environ.get("ProgramFiles(x86)", "")
    path = Path(base) / "v2RayTun/data/flutter_assets/assets/data/xray/xraycore.exe"
    return path if base and path.is_file() else None


def seal(uri):
    outbound(uri)
    if os.name != "nt" or not runtime():
        raise ValueError("Установите v2RayTun для Windows или укажите HTTP-порт работающего клиента")
    return protect_payload({"uri": uri})


PROFILE_KEYS = ("booru_vless_profile", "booru_vless_profile_2", "booru_vless_profile_3")
SUBSCRIPTION_KEY = "vless_subscription"     # (v5.44.219) core.vless_pool.SETTING: the servers when no own one is given
ROUTE_KEYS = (*PROFILE_KEYS, "booru_route_mode", "booru_proxy_port", "booru_route_first", SUBSCRIPTION_KEY)
_lock = threading.RLock()
_workers = {}
_health = {}
_owners = Counter()
_cooldowns = OrderedDict()


def _stop(worker):
    proc, job, _url = worker
    proc.kill()
    proc.wait()
    if job:
        kernel, handle = job
        kernel.CloseHandle(handle)


def _release(keys):
    with _lock:
        for key in keys:
            _owners[key] -= 1
            if _owners[key] <= 0:
                del _owners[key]
                if key in _workers:
                    _stop(_workers.pop(key))
                _health.pop(key, None)


def close():
    with _lock:
        for worker in _workers.values():
            _stop(worker)
        _workers.clear()
        _health.clear()
        _cooldowns.clear()


atexit.register(close)


def _start(blob, remote):
    from core.site_camoufox import _job
    exe = runtime()
    if not exe:
        raise ValueError()
    with socket.socket() as reserve:
        reserve.bind(("127.0.0.1", 0))
        port = reserve.getsockname()[1]
    config = {"log": {"loglevel": "none"}, "inbounds": [{"listen": "127.0.0.1", "port": port,
              "protocol": "http"}], "outbounds": [remote]}
    with tempfile.TemporaryDirectory(prefix="lb-route-") as temp:
        path = Path(temp) / "config.json"
        path.write_text(json.dumps(config), encoding="utf-8")
        proc = subprocess.Popen([str(exe), "run", "--path", str(path)], cwd=exe.parent,
                                stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                stderr=subprocess.DEVNULL, creationflags=subprocess.CREATE_NO_WINDOW)
        job = None
        url = f"http://127.0.0.1:{port}"
        try:
            job = _job(proc)
            deadline = time.monotonic() + 4
            while proc.poll() is None and time.monotonic() < deadline:
                try:
                    with socket.create_connection(("127.0.0.1", port), timeout=.15):
                        break
                except OSError:
                    time.sleep(.04)
            else:
                raise ValueError()
            path.unlink()
        except BaseException:
            _stop((proc, job, url))
            raise
    _workers[blob] = (proc, job, url)
    return url


def _reachable(blob, remote):
    cached = _health.get(blob)
    if cached and time.monotonic() < cached[0]:
        return cached[1]
    server = remote["settings"]["vnext"][0]
    try:
        with socket.create_connection((server["address"], server["port"]), timeout=1.5):
            ok = True
    except (TimeoutError, ConnectionRefusedError, socket.gaierror):
        ok = False
    except OSError as exc:
        import errno
        if exc.errno not in (errno.ENETUNREACH, errno.EHOSTUNREACH, errno.ECONNREFUSED, errno.ETIMEDOUT,
                             10051, 10061, 10060, 10065):
            raise
        ok = False
    _health[blob] = (time.monotonic() + (30 if ok else 10), ok)
    return ok


def endpoint(settings, *, probe=False):
    try:
        port = int(settings.get("booru_proxy_port") or 0)
        if not 0 <= port <= 65535:
            raise ValueError()
        if port:
            return f"http://127.0.0.1:{port}"
        selected = int(settings.get("booru_route_first") or 1) - 1
        if selected not in range(len(PROFILE_KEYS)):
            raise ValueError()
        order = PROFILE_KEYS[selected:] + PROFILE_KEYS[:selected]
        blobs = list(dict.fromkeys(settings[k] for k in order if settings.get(k)))
        with _lock:
            for blob in set(_workers).difference(blobs, _owners):
                _stop(_workers.pop(blob))
            for blob in set(_health).difference(blobs, _owners):
                _health.pop(blob)
            for blob in blobs:
                if not isinstance(blob, str) or not blob.startswith("dpapi:"):
                    raise ValueError()
                if not probe and len(blobs) == 1 and blob in _workers and _workers[blob][0].poll() is None:
                    return _workers[blob][2]
                remote = outbound(unprotect_payload(blob)["uri"])
                if (probe or len(blobs) > 1) and not _reachable(blob, remote):
                    continue
                worker = _workers.get(blob)
                if worker and worker[0].poll() is None:
                    return worker[2]
                if worker:
                    _stop(_workers.pop(blob))
                return _start(blob, remote)
    except (OSError, ValueError, KeyError, TypeError):
        raise requests.ConnectionError("Проверьте настройки соединения и установку v2RayTun") from None
    raise requests.ConnectionError("Не удалось соединиться ни с одним выбранным сервером VLESS")


def connect_failure(exc):
    """Only failures before a connection was established are eligible for replay."""
    from urllib3.exceptions import NewConnectionError
    pending = [exc]
    seen = set()
    while pending:
        error = pending.pop()
        if id(error) in seen:
            continue
        seen.add(id(error))
        if isinstance(error, (requests.ConnectTimeout, NewConnectionError, socket.gaierror, ConnectionRefusedError)):
            return True
        for child in (getattr(error, "reason", None), error.__cause__, *error.args):
            if isinstance(child, BaseException):
                pending.append(child)
    return False


def public_target(url):
    host = urlsplit(url).hostname or ""
    try:
        return ipaddress.ip_address(host).is_global
    except ValueError:
        return "." in host and not host.lower().rstrip(".").endswith((".localhost", ".local", ".internal", ".test"))


_PUBLIC_HEADERS = {"accept", "accept-encoding", "accept-language", "connection", "user-agent",
                   "range", "if-range", "if-none-match", "if-modified-since", "host", "origin", "referer"}


def anonymous_request(url, headers):
    # Signed URLs and custom authentication headers must only go to the selected route once.
    headers = requests.structures.CaseInsensitiveDict(headers)
    return (not urlsplit(url).query and urlsplit(url).username is None
            and all(name.lower() in _PUBLIC_HEADERS for name in headers)
            and not urlsplit(headers.get("Referer", "")).query)


def _profiles(settings):
    if settings.get("booru_proxy_port"):
        return ()
    selected = int(settings.get("booru_route_first") or 1) - 1
    if selected not in range(len(PROFILE_KEYS)):
        return ()
    order = PROFILE_KEYS[selected:] + PROFILE_KEYS[:selected]
    return tuple(dict.fromkeys(settings[key] for key in order if settings.get(key)))


def _broken_route(exc):
    if isinstance(exc, requests.exceptions.SSLError):
        return False
    if isinstance(exc, requests.ReadTimeout) or connect_failure(exc):
        return True
    pending = [exc]
    seen = set()
    while pending:
        error = pending.pop()
        if id(error) in seen:
            continue
        seen.add(id(error))
        if isinstance(exc, requests.exceptions.ProxyError) and isinstance(error, OSError) and str(error) in (
                "Tunnel connection failed: 502 Bad Gateway", "Tunnel connection failed: 504 Gateway Timeout"):
            return True
        if isinstance(error, (RemoteDisconnected, ConnectionResetError)):
            return True
        pending.extend(child for child in (error.__cause__, getattr(error, "reason", None),
                                           getattr(error, "original_error", None), *error.args)
                       if isinstance(child, BaseException))
    return False


def _empty_gateway(reply):
    # An HTML challenge, denial, authentication request or media response belongs to the caller.
    return (reply.status_code in (502, 504) and reply.headers.get("Content-Length") == "0"
            and not any(key in reply.headers for key in ("Transfer-Encoding", "WWW-Authenticate",
                        "Proxy-Authenticate", "CF-Mitigated", "Set-Cookie", "Location")))


def _subscribed(settings):
    """(v5.44.219) No server of his own (no VLESS profile, no port of a client), a subscription given: its servers."""
    return (not settings.get("booru_proxy_port") and not any(settings.get(key) for key in PROFILE_KEYS)
            and bool(settings.get(SUBSCRIPTION_KEY)))


def _through_subscription(settings, url, safe, send):
    """(v5.44.219) The servers of the owner's VLESS subscription (``core.vless_pool``) for a connection: the one that
    carried this site lately first; a read goes to the next one when a server does not carry it (``_broken_route``,
    an empty gateway's answer), at most ``vless_pool.TRIES`` and 12 seconds; anything else is sent once.  The owner
    (25.11.2026) chose «При сбое связи» with only the subscription given — and the settings refused it."""
    from core import vless_pool
    host = urlsplit(url).hostname or ""
    if vless_pool.xray() is None:
        raise requests.ConnectionError("Подписка VLESS: нет Xray — «Настройки → Скачивание → Скачать Xray»")
    listed = vless_pool.connection_order(host, settings)
    if not listed:
        raise requests.ConnectionError("Подписка VLESS не прочитана, или в ней нет серверов, которые программа умеет открыть")
    deadline = time.monotonic() + 12
    sent, last, unstarted = 0, None, 0
    for index, server in enumerate(listed):
        if sent >= (vless_pool.TRIES if safe else 1) or (sent and time.monotonic() >= deadline) or unstarted >= 2:
            break
        try:
            proxy = vless_pool.proxy(server)
        except OSError as exc:
            last, unstarted = exc, unstarted + 1        # two in a row: Xray itself (v5.44.220)
            vless_pool.failed(host, server)
            continue
        sent, unstarted = sent + 1, 0
        more = safe and sent < vless_pool.TRIES and index + 1 < len(listed)
        try:
            reply = send(proxy)
        except (requests.ConnectionError, requests.ReadTimeout) as exc:
            if not _broken_route(exc):
                raise
            vless_pool.failed(host, server)
            if not more or time.monotonic() >= deadline:
                raise
            continue
        reply._lb_used_proxy = True
        if more and time.monotonic() < deadline and _empty_gateway(reply):
            reply.close()
            vless_pool.failed(host, server)
            continue
        vless_pool.remember(host, server)
        return reply
    raise requests.ConnectionError(f"Серверы подписки VLESS не запустились — {last}" if last
                                   else "Ни один сервер подписки VLESS не запустился") from last


def routed(settings, url, method, replayable, send):
    """Keep direct preference and rotate only opted-in profiles for anonymous reads."""
    mode = (settings or {}).get("booru_route_mode")
    if mode not in ("always", "fallback") or not public_target(url):
        return send(None)
    safe = method in ("GET", "HEAD") and replayable
    if mode == "fallback":
        try:
            return send(None)
        except requests.ConnectionError as exc:
            if not safe or not connect_failure(exc):
                raise
    if _subscribed(settings):
        return _through_subscription(settings, url, safe, send)
    try:
        profiles = _profiles(settings) if safe else ()
    except (ValueError, TypeError):
        profiles = ()  # endpoint reports a malformed configuration
    if len(profiles) < 2:
        reply = send(endpoint(settings))
        reply._lb_used_proxy = True
        return reply

    parsed = urlsplit(url)
    origin = (parsed.scheme, parsed.hostname, parsed.port)
    with _lock:
        now = time.monotonic()
        order = sorted(profiles, key=lambda blob: _cooldowns.get((origin, blob), 0) > now)
    deadline = now + 12
    for index, blob in enumerate(order):
        more = index + 1 < len(order)
        single = {PROFILE_KEYS[0]: blob}
        try:
            proxy = endpoint(single, probe=True)
        except requests.ConnectionError:
            if not more or time.monotonic() >= deadline:
                raise
        else:
            try:
                reply = send(proxy)
            except (requests.ConnectionError, requests.ReadTimeout) as exc:
                if not more or time.monotonic() >= deadline or not _broken_route(exc):
                    raise
            else:
                reply._lb_used_proxy = True
                if not more or time.monotonic() >= deadline or not _empty_gateway(reply):
                    return reply
                reply.close()
        with _lock:
            key = (origin, blob)
            _cooldowns[key] = time.monotonic() + 30
            _cooldowns.move_to_end(key)
            if len(_cooldowns) > 256:
                _cooldowns.popitem(last=False)


class RouteAdapter(requests.adapters.HTTPAdapter):
    def __init__(self, settings):
        self.settings = settings
        super().__init__()
        keys = tuple(self.settings[k] for k in PROFILE_KEYS if isinstance(self.settings.get(k), str) and self.settings[k])
        with _lock:
            _owners.update(keys)
        self._release = finalize(self, _release, keys)

    def close(self):
        try:
            super().close()
        finally:
            self._release()

    def send(self, request, **kwargs):
        base_send = super().send
        def send(proxy):
            if proxy:
                kwargs["proxies"] = {"http": proxy, "https": proxy}
            return base_send(request, **kwargs)
        return routed(self.settings, request.url, request.method, request.body is None and not kwargs.get("cert")
                      and anonymous_request(request.url, request.headers), send)


def install(session, settings):
    if (settings or {}).get("booru_route_mode") in ("fallback", "always"):
        settings = {key: settings.get(key) for key in ROUTE_KEYS}
        session.lb_personal_route = settings
        session.lb_route = "personal"
        for scheme in ("http://", "https://"):
            session.mount(scheme, RouteAdapter(settings))


_provider = None


def set_provider(provider):
    global _provider
    _provider = provider


def clear_provider(provider):
    global _provider
    if _provider == provider:
        _provider = None
        close()


def install_live(session):
    if _provider is not None:
        install(session, _provider())
