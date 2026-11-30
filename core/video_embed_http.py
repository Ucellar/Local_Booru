"""A scoped HTTP session for URLs supplied by public video players."""
from __future__ import annotations

import os

import requests

from core.network import is_permanently_disabled_url
from core.video_hls import StreamError, TIMEOUT
from core.video_stream_http import SafeSession, _origin, selected_proxy, web_address


def uses_proxy(session, address: str, response=None) -> bool:
    """Would this session send this public URL through an application or system proxy?"""
    if isinstance(session, SafeSession):
        session = session.session
    if not isinstance(session, requests.Session):
        return False
    try:
        address = web_address(address, "")
        observed = getattr(response, "_lb_used_proxy", None)
        if isinstance(observed, bool):
            return observed
        settings = session.merge_environment_settings(address, {}, True, None, None)
        return bool(selected_proxy(session, address, settings["proxies"]))
    except (StreamError, requests.RequestException, ValueError, OSError):
        return False


class _DirectPublicSession(SafeSession):
    lb_route = "regional-direct"
    trust_env = False

    def __init__(self, source, origin):
        clean = requests.Session()
        clean.trust_env = False
        clean.verify = getattr(source, "verify", True)
        if getattr(source, "trust_env", False):
            clean.verify = os.getenv("REQUESTS_CA_BUNDLE") or os.getenv("CURL_CA_BUNDLE") or clean.verify
        for header in ("User-Agent", "Accept-Language", "Accept"):
            if header in getattr(source, "headers", {}):
                clean.headers[header] = source.headers[header]
        self.headers = clean.headers
        super().__init__(clean, origin, pin_origin=True)

    def close(self):
        super().close()
        self.session.close()

    def _external(self, method, address, headers, **options):
        if is_permanently_disabled_url(address):
            raise StreamError("Источник видео отключён в программе")
        return super()._external(method, address, headers, **options)

    def get(self, url, *, params=None, **options):
        if params:
            url = requests.Request("GET", web_address(url, self.origin), params=params).prepare().url
        return super().get(url, **options)

    def request(self, method, url, *, headers=None, data=None, timeout=TIMEOUT, stream=True):
        if method == "GET":
            return self.get(url, headers=headers, timeout=timeout, stream=stream)
        if method == "HEAD":
            return self.head(url, headers=headers, timeout=timeout, stream=stream)
        # Kodik publishes a signed form on the frame. Its body belongs at that exact origin.
        address = web_address(url, self.origin)
        if method != "POST" or _origin(address) != _origin(self.origin):
            raise StreamError("Форма плеера указывает на посторонний сервер")
        return self._request("POST", address, headers, timeout, stream, False, data=data)


class _RoutedPublicSession(_DirectPublicSession):
    """(v5.44.218) The same own connections — through a server of the owner's VLESS subscription (``vless_pool``):
    its Xray's address on 127.0.0.1 the only proxy, the system's left out."""

    def __init__(self, source, origin, *, proxy: str, via: str, country: str = ""):
        super().__init__(source, origin)
        self.session.proxies = {"http": proxy, "https": proxy}
        self.lb_proxy, self.lb_via, self.lb_country = proxy, via, country


def direct_public_session(session, *, origin: str) -> SafeSession:
    """Own anonymous, pinned connections for one player and its media on the default OS route — or, for a session that
    goes through a VLESS server (``_RoutedPublicSession``), through the same server."""
    if getattr(session, "lb_proxy", ""):
        return _RoutedPublicSession(session.session, origin, proxy=session.lb_proxy, via=session.lb_via,
                                    country=getattr(session, "lb_country", ""))
    source = session.session if isinstance(session, SafeSession) else session
    return _DirectPublicSession(source, origin)


def routed_public_session(session, *, origin: str, proxy: str, via: str, country: str = "") -> SafeSession:
    source = session.session if isinstance(session, SafeSession) else session
    return _RoutedPublicSession(source, origin, proxy=proxy, via=via, country=country)


def safe_public_session(session, *, origin: str, public_only: bool = False):
    """Retain the title page's original trust boundary for manifests, segments and mirrors."""
    if isinstance(session, SafeSession):
        if session.pin_origin or not public_only:
            return session
        origin, session = session.origin, session.session
    cached = getattr(session, "_lb_embed_transport", None)
    if isinstance(cached, SafeSession) and cached.origin == origin and cached.pin_origin == public_only:
        return cached
    close_public_session(session)
    guarded = SafeSession(session, origin, pin_origin=public_only)
    session._lb_embed_transport = guarded
    return guarded


def close_public_session(session):
    """Close any player connections opened on behalf of this session before its owner releases it."""
    guarded = getattr(session, "_lb_embed_transport", None)
    if isinstance(guarded, SafeSession):
        guarded.close()
        del session._lb_embed_transport


def region_of(error):
    while error is not None:
        refusal = getattr(error, "failure_region", None)
        if refusal:
            return refusal
        error = error.__cause__
    return None


def _no_answer(error) -> bool:
    """The connection itself failed (refused, reset, timed out) somewhere along ``error``'s causes — not a site's
    answer."""
    import requests
    seen = set()
    while error is not None and id(error) not in seen:
        seen.add(id(error))
        if isinstance(error, (requests.ConnectionError, requests.Timeout, TimeoutError, ConnectionError)):
            return True
        error = error.__cause__ or error.__context__
    return False


class RegionAttempt:
    """Own the optional direct connection for one source, including its manifests and media.

    (v5.44.218) A refusal of a region that the straight way gave (or the straight way after the proxy): the next
    server of the owner's VLESS subscription (``core.vless_pool``) — its exit measured, a country refused for this
    source never again, at most ``vless_pool.TRIES``; the server that opened the site is remembered for the source's
    other steps (``restore``) and for the site's next sources.  Without a subscription — as before."""

    def __init__(self):
        self.direct = None
        self.original = ""
        self.via = ""                        # the VLESS server the source goes through ("" — none)
        self._tried: set = set()             # servers tried for this source
        self._refused: set = set()           # the countries refused for it
        self._said: list = []                # what each way answered, for ``detail``
        self._problem = ""                   # why no server of the subscription started (``vless_pool.problem``)

    def restore(self, reason, session, origin):
        if not reason:
            return
        # (v5.44.219) «Соединение парсера и загрузок» on (his own route): never straight past it — but the server of
        # his subscription that opened the site is his way too
        personal = getattr(getattr(session, 'session', session), 'lb_personal_route', None)
        from core import vless_pool
        from urllib.parse import urlsplit
        known = vless_pool.remembered(urlsplit(str(origin or "")).hostname or "")
        if known is None and personal:
            return
        self.original = reason
        if known is not None:
            server, proxy = known
            self.via = server.name
            self.direct = routed_public_session(session, origin=origin, proxy=proxy, via=server.name)
            self.direct.lb_server = server
        else:
            self.direct = direct_public_session(session, origin=origin)
        self.direct.lb_frame_referer = bool(getattr(session, "pin_origin", False))

    def retry(self, refusal, session, origin, say, stop):
        if not refusal or (stop and stop()):
            return False
        # (v5.44.219) his own route on: not straight past it — but the servers of his subscription are tried (the owner
        # chose «При сбое связи», and a refusal of a region was told without a single server tried)
        personal = getattr(getattr(session, "session", session), "lb_personal_route", None)
        if not personal and self.direct is None and refusal[2] is True:
            self.restore(refusal[0], session, origin)
            if self.via:
                if say:
                    say(f"Через прокси — {self.original}. Пробую тот же источник через VLESS «{self.via}»")
                return True
            if say:
                say(f"Через прокси — {self.original}. Пробую тот же источник напрямую")
            return True
        return self._next_server(refusal, session, origin, say)

    def _next_server(self, refusal, session, origin, say, *, broken: bool = False):
        """The next server for this source — after a refusal of a region, or (``broken``) after the server it went
        through did not answer: its country is not refused then, only that server is left."""
        from core import vless_pool
        from urllib.parse import urlsplit
        if not vless_pool.configured():
            return False                     # no subscription (or no Xray): the refusal is told as before
        host = urlsplit(str(origin or "")).hostname or ""
        if not self._refused:
            self._refused.add(vless_pool.here() or "?")
        country = getattr(self.direct, "lb_country", "")
        if country and not broken:
            self._refused.add(country)
        picked = vless_pool.next_server(host, self._refused, self._tried)
        if picked is None:
            # (v5.44.220) no server started (Xray itself): said with the refusal, not as if there were no subscription
            self._problem = vless_pool.problem() if not self.via else ""
            return False
        self._said.append(f"{self._way()} — {refusal[0]}")
        server, proxy, code = picked
        if self.direct is not None:
            self.direct.close()
        self.original = self.original or refusal[0]
        self.via = server.name
        self.direct = routed_public_session(session, origin=origin, proxy=proxy, via=server.name, country=code)
        self.direct.lb_frame_referer = bool(getattr(session, "pin_origin", False))
        self.direct.lb_server = server
        if say:
            say(f"{refusal[0]} — пробую тот же источник через VLESS «{server.name}» (выход: {code})")
        return True

    def _way(self) -> str:
        if self.via:
            return f"через VLESS «{self.via}»"
        return "напрямую" if self.direct is not None else "через прокси" if self.original else "напрямую"

    def run(self, operation, session, origin, say, stop):
        while True:
            try:
                result = operation(self.direct or session)
            except Exception as exc:
                if self.via and _no_answer(exc) and not (stop and stop()):
                    # (v5.44.218) the VLESS server did not answer (the virtual machine, 25.11.2026: «🇷🇺 Россия»
                    # timed out once in three) — the next one, the country not counted as refused
                    if self._next_server(("сервер VLESS не ответил", origin, True), session, origin, say, broken=True):
                        continue
                if not self.retry(region_of(exc), session, origin, say, stop):
                    raise
                continue
            self.opened(origin)
            return result

    def opened(self, origin):
        """The source opened: its server (when one) is the site's for the next ones."""
        server = getattr(self.direct, "lb_server", None)
        if server is not None:
            from core import vless_pool
            from urllib.parse import urlsplit
            vless_pool.remember(urlsplit(str(origin or "")).hostname or "", server)

    def detail(self, error, refusal=None):
        told = self._told(error, refusal)
        if self._problem:
            told += f". Подписка VLESS: {self._problem}"
        return told

    def _told(self, error, refusal):
        if self._said:
            return ". ".join([*(s[:1].upper() + s[1:] for s in self._said), f"{self._way()[:1].upper()}"
                              f"{self._way()[1:]} — {error}"])
        if self.original:
            return f"Через прокси — {self.original}. Напрямую — {error}"
        if refusal and refusal[2] is False:
            return f"Напрямую — {error}"
        return str(error)

    def close(self):
        if self.direct is not None:
            self.direct.close()
            self.direct = None
