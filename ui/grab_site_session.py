"""(v5.44.210) A site's own pages in a window of their own, for the grabber.

A site that asks browsers for a check before its posts (Cloudflare, DDoS-Guard, a check of its own) is opened in an
ordinary window of the program's browser — the gallery's profile, so what the site sets there is kept: the person passes
the check there, signs in when they want, can minimize the window or go on browsing the site in it.  The grabber then
asks the site's API as always — with the person's key of «Сайты и ключи» and the cookies of this window
(``core/grabber/search.GrabberSearch._through_window``): the posts are the person's, not a guest's page of JSON.
(Until 5.44.209 a panel docked at the side of the program showed the site's JSON page and the grabber read the posts of
that page — a guest's.  The owner, 24.11.2026: «пусть просто открывается браузер который можно свернуть или зайти на
сайте / и почему сайт дает не через api или куки а просто из гостевой ленты».)

One window per site (its origin), kept until the person closes it — held by :data:`_WINDOWS`, never left to the
collector (CLAUDE.md, rule 15).  The grabber asks it for the pass (:func:`open_window`): the window shows itself and
answers once the page it shows is the site's own page and not its check, or when the person presses «Искать с этим
входом»; it never closes itself.  That button with no question waiting tells the grabber's page that opened the window
to ask again (``search_again``) — the person signed in after the check.

The site's pages get nothing of the program: no bridge, and nothing of this computer (the program's own server is here,
and the profile holds its sign-in) — :class:`_Requests`.  Their links to other sites open in the person's own browser."""
from __future__ import annotations

import ipaddress
import logging
import time

from PySide6.QtCore import Qt, QTimer, QUrl
from PySide6.QtGui import QDesktopServices
from PySide6.QtWebEngineCore import (QWebEngineLoadingInfo, QWebEnginePage, QWebEngineProfile, QWebEngineScript,
                                     QWebEngineUrlRequestInterceptor)
from PySide6.QtWebEngineWidgets import QWebEngineView
from PySide6.QtWidgets import QApplication, QHBoxLayout, QLabel, QPushButton, QVBoxLayout, QWidget

_LOG = logging.getLogger("local_booru.grabber")

WAIT = 600.0               # seconds a question of the grabber waits for the person in the window
SETTLE_MS = 1500           # a loaded page is looked at after this: a check reloads by itself
PAGE_TEXT = 300_000        # characters of the page looked at to tell the check from the site
# what only a check's page carries (Cloudflare's own page — not the script it puts on every page of a site —, its
# captcha, DDoS-Guard's page); an answer 403/429/503 is a check too; a site may add its own (``still_check``)
CHECK_MARKS = ("cf_chl_", "challenge-form", "cf-turnstile", "ddos-guard", "DDoS-Guard")
CHECK_STATUS = (403, 429, 503)
_LOOPBACK = ("127.0.0.1", "localhost", "::1")
_WINDOWS: dict = {}        # origin (scheme, host, port) → its open window
_CLOSING: list = []        # closed windows until Qt has destroyed them
_profile = None


def origin_of(value: str) -> tuple:
    """(scheme, host, port) of a site's origin: HTTPS; plain HTTP only on this computer (the checks' sites)."""
    url = QUrl(str(value or "").rstrip("/"))
    scheme, host = url.scheme().lower(), url.host().lower()
    if (not host or url.userInfo() or url.path() not in ("", "/") or url.hasQuery() or url.hasFragment()
            or not (scheme == "https" or scheme == "http" and host in _LOOPBACK)):
        raise ValueError("Некорректный адрес сайта")
    return scheme, host, url.port(443 if scheme == "https" else 80)


def _local(host: str) -> bool:
    """An address of this computer or of its network."""
    host = str(host or "").lower().strip("[]")
    if host in _LOOPBACK or host.endswith(".localhost"):
        return True
    try:
        address = ipaddress.ip_address(host)
    except ValueError:
        return False
    return address.is_private or address.is_loopback or address.is_link_local or address.is_unspecified


def same_site(url: QUrl, origin: tuple) -> bool:
    """An address of the site (any of its hosts: «cdn.example.net» of «example.net»); the checks' site on this computer —
    exactly its origin."""
    from core.site_browser import site_of
    scheme, host, port = origin
    there = url.host().lower()
    if url.userInfo() or not there:
        return False
    if scheme == "http":
        return url.scheme().lower() == "http" and there == host and url.port(80) == port
    return url.scheme().lower() == "https" and not _local(there) and site_of(there) == site_of(host)


class _Requests(QWebEngineUrlRequestInterceptor):
    """The site's pages load what a browser loads for them (pictures from its servers, its check's scripts) — never
    anything of this computer."""

    def __init__(self, origin, parent):
        super().__init__(parent)
        self.origin = origin

    def interceptRequest(self, info):
        url = info.requestUrl()
        if _local(url.host()) and not same_site(url, self.origin):
            info.block(True)


class _Page(QWebEnginePage):
    def __init__(self, profile, parent, origin):
        super().__init__(profile, parent)
        self.origin = origin

    def acceptNavigationRequest(self, url, kind, main_frame):
        if same_site(url, self.origin):
            return True
        scheme = url.scheme().lower()
        if not main_frame:              # a frame of the page (a check's captcha comes from its own site)
            return scheme in ("https", "about", "data", "blob") and not _local(url.host())
        if kind == self.NavigationType.NavigationTypeLinkClicked and scheme == "https" and not _local(url.host()):
            QDesktopServices.openUrl(url)   # another site: the person's own browser
        return False

    def createWindow(self, kind):
        return None

    def chooseFiles(self, mode, old_files, accepted_mime_types):
        return []


def _site_profile():
    global _profile
    if _profile is None:
        _profile = QWebEngineProfile(QApplication.instance())  # the checks: private, kept for the run
    return _profile


class SiteWindow(QWidget):
    """The site's window (see the module's text)."""

    def __init__(self, origin_url: str, profile, label: str = ""):
        super().__init__(None, Qt.WindowType.Window)
        self.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose, True)
        self.origin = origin_of(origin_url)
        self.origin_url = str(origin_url).rstrip("/")
        self.host = self.origin[1]
        self.label = label or self.host
        self.login_path = ""
        self.tab = self.search_id = ""
        self.still_check = None
        self.search_again = None
        self.waiting: list = []         # questions waiting for the pass: [box, done, stopped, until]
        self.cookies: dict = {}         # (domain, path, name) → the site's cookie as the profile has it
        self.page_ready = False         # the page shown is the site's own, not its check
        self.status = 200
        self.loads = 0
        self.closed = False
        self.setWindowTitle(f"{self.label} — сайт для граббера")
        self.resize(1100, 820)

        self.message = QLabel()
        self.message.setWordWrap(True)
        self.address = QLabel()
        self.address.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.view = QWebEngineView(self)
        self.page = _Page(profile, self.view, self.origin)
        from ui.video_inline import silent
        if silent():
            self.page.setAudioMuted(True)
        self.requests = _Requests(self.origin, self.page)
        self.page.setUrlRequestInterceptor(self.requests)
        self.view.setPage(self.page)
        from ui.web_gallery_page import _refuse_permission
        if hasattr(self.page, "permissionRequested"):
            self.page.permissionRequested.connect(_refuse_permission)
        self.profile = profile
        profile.downloadRequested.connect(self._decline_download)
        self.store = profile.cookieStore()
        self.store.cookieAdded.connect(self._cookie_added)
        self.store.cookieRemoved.connect(self._cookie_removed)
        self.store.loadAllCookies()     # what the site set before: told again, as «added»

        bar = QHBoxLayout()
        self.back = QPushButton("←")
        self.back.setToolTip("Назад")
        self.back.clicked.connect(self.view.back)
        self.forward = QPushButton("→")
        self.forward.setToolTip("Вперёд")
        self.forward.clicked.connect(self.view.forward)
        reload_page = QPushButton("⟳")
        reload_page.setToolTip("Обновить страницу")
        reload_page.clicked.connect(self.view.reload)
        self.home = QPushButton("Главная сайта")
        self.home.clicked.connect(lambda: self.page.setUrl(QUrl(self.origin_url + "/")))
        self.login = QPushButton("Войти на сайт")
        self.login.clicked.connect(self._open_login)
        self.take = QPushButton("Искать с этим входом")
        self.take.setDefault(True)
        self.take.setToolTip("Граббер спросит сайт ещё раз — с вашим ключом API и входом этого окна")
        self.take.clicked.connect(self._take)
        for button in (self.back, self.forward, reload_page, self.home, self.login):
            bar.addWidget(button)
        bar.addWidget(self.address, 1)
        bar.addWidget(self.take)
        layout = QVBoxLayout(self)
        layout.addLayout(bar)
        layout.addWidget(self.message)
        layout.addWidget(self.view, 1)

        self.page.loadingChanged.connect(self._loading)
        self.page.urlChanged.connect(self._moved)
        self.page.titleChanged.connect(self._titled)
        self.settle = QTimer(self)
        self.settle.setSingleShot(True)
        self.settle.timeout.connect(self._read)
        self.poll = QTimer(self)
        self.poll.timeout.connect(self._watch)
        QApplication.instance().aboutToQuit.connect(self._quitting)

    # ── the grabber's question ──────────────────────────────────────────────
    def ask(self, payload: dict) -> None:
        """Answer ``payload["box"]`` with the pass — ``cookies`` (the site's, as «Сайты и ключи» keeps them), ``agent``
        (the browser's User-Agent: a check ties its pass to it), ``url`` — or ``error``; then ``payload["done"]``."""
        self.label = str(payload.get("label") or self.label)
        self.login_path = str(payload.get("login") or "")
        self.tab = str(payload.get("tab") or "")
        self.search_id = str(payload.get("search_id") or "")
        self.host = str(payload.get("host") or self.host)
        check = payload.get("still_check")
        self.still_check = check if callable(check) else None
        again = payload.get("search_again")
        self.search_again = again if callable(again) else None
        self.login.setVisible(bool(self.login_path))
        until = time.monotonic() + float(payload.get("wait") or WAIT)
        self.waiting.append([payload["box"], payload["done"], payload["stopped"], until])
        self.poll.start(250)
        start = str(payload.get("start") or "/")
        if self.page.url().isEmpty() or self.page.url().scheme() not in ("http", "https"):
            self.message.setText(f"Открываю {self.label}… Если сайт покажет проверку — пройдите её здесь.")
            target = QUrl(self.origin_url + (start if start.startswith("/") and not start.startswith("//") else "/"))
            self.page.setUrl(target)
        elif self.page_ready:
            self._give()                # the site is open already, its own page: its pass now
        else:
            self.message.setText(f"Пройдите проверку {self.label} в этом окне — граббер продолжит сам.")
        self.bring_up()

    def bring_up(self) -> None:
        if self.isMinimized():
            self.showNormal()
        else:
            self.show()
        self.raise_()
        self.activateWindow()

    def _give(self) -> None:
        cookies = [dict(cookie) for cookie in self.cookies.values()]
        agent = str(self.profile.httpUserAgent() or "")
        url = self.page.url().toString()
        for box, done, _stopped, _until in self.waiting:
            if not done.is_set():
                box.update(cookies=cookies, agent=agent, url=url)
                done.set()
        self.waiting.clear()
        self.poll.stop()
        self.message.setText(f"Граббер ищет на {self.label} с вашим ключом API и входом этого окна. Окно можно свернуть "
                             "или закрыть; войдёте на сайт позже — нажмите «Искать с этим входом».")

    def _take(self) -> None:
        if self.waiting:
            self._give()
        elif self.search_again is not None:
            self.search_again(self.tab, self.search_id, self.host)
            self.message.setText(f"Граббер спросит {self.label} ещё раз — с входом этого окна.")
        else:
            self.message.setText("Откройте граббер и нажмите в нём «Открыть сайт» ещё раз.")

    def _release(self, error: str) -> None:
        for box, done, _stopped, _until in self.waiting:
            if not done.is_set():
                box["error"] = error
                done.set()
        self.waiting.clear()
        self.poll.stop()

    def _watch(self) -> None:
        now = time.monotonic()
        for item in list(self.waiting):
            box, done, stopped, until = item
            if done.is_set():
                self.waiting.remove(item)
                continue
            try:
                over = bool(stopped())
            except (RuntimeError, AttributeError, TypeError) as exc:     # the asker is gone
                _LOG.debug("site window: the question's stop not read: %s", exc)
                over = True
            if over or now >= until:
                box["error"] = ("Поиск отменён" if over else
                                f"Окно {self.label} ждало {int(WAIT // 60)} мин — нажмите в граббере «Открыть сайт» ещё раз")
                done.set()
                self.waiting.remove(item)
        if not self.waiting:
            self.poll.stop()

    # ── the page ────────────────────────────────────────────────────────────
    def _open_login(self) -> None:
        path = self.login_path
        if path.startswith(("https://", "http://")):
            url = QUrl(path)
            if same_site(url, self.origin):
                self.page.setUrl(url)
        elif path.startswith("/") and not path.startswith("//"):
            self.page.setUrl(QUrl(self.origin_url + path))

    def _decline_download(self, item) -> None:
        if item.page() == self.page:
            item.cancel()

    def _moved(self, url) -> None:
        self.address.setText(url.toString())
        self.back.setEnabled(self.page.history().canGoBack())
        self.forward.setEnabled(self.page.history().canGoForward())

    def _titled(self, title: str) -> None:
        self.setWindowTitle(f"{title or self.label} — {self.label} · сайт для граббера")

    def _loading(self, info) -> None:
        status = info.status()
        if status == QWebEngineLoadingInfo.LoadStatus.LoadStartedStatus:
            self.loads += 1
            self.page_ready = False
            self.settle.stop()
            return
        if status == QWebEngineLoadingInfo.LoadStatus.LoadSucceededStatus and not info.isErrorPage():
            code = int(info.errorCode() or 0)
            self.status = code if 100 <= code < 600 else 200
            self.settle.start(SETTLE_MS)
        elif status == QWebEngineLoadingInfo.LoadStatus.LoadFailedStatus:
            self.status = 0
            self.message.setText(f"Страница {self.label} не открылась: {info.errorString() or 'нет связи'}. "
                                 "Нажмите ⟳ или «Главная сайта».")

    def _read(self) -> None:
        loads = self.loads
        script = ("(() => document.documentElement ? document.title + '\\n' + "
                  "document.documentElement.outerHTML.slice(0, %d) : '')()" % PAGE_TEXT)
        self.page.runJavaScript(script, QWebEngineScript.ScriptWorldId.ApplicationWorld,
                                lambda html: self._judge(loads, html))

    def _judge(self, loads: int, html) -> None:
        if self.closed or loads != self.loads:
            return
        html = str(html or "")
        if self.is_check(html):
            self.page_ready = False
            self.message.setText(f"{self.label} показывает проверку — пройдите её в этом окне, граббер продолжит сам.")
            return
        self.page_ready = True
        if self.waiting:
            self._give()

    def is_check(self, html: str) -> bool:
        """The page shown is the site's check, not its own page."""
        if not html.strip() or self.status in CHECK_STATUS or any(mark in html for mark in CHECK_MARKS):
            return True
        if self.still_check is not None:
            try:
                return bool(self.still_check(html, self.page.url().toString()))
            except (TypeError, ValueError, AttributeError, RuntimeError) as exc:   # the site's own test failed
                _LOG.warning("site window: %s's page not told from its check: %s", self.label, exc)
        return False

    # ── the site's cookies ──────────────────────────────────────────────────
    def _cookie_of(self, cookie) -> tuple:
        from core.site_browser import related
        try:
            name = bytes(cookie.name()).decode("latin-1")
            value = bytes(cookie.value()).decode("latin-1")
            domain = str(cookie.domain() or "").lower()
            path = str(cookie.path() or "/")
        except (RuntimeError, TypeError, ValueError) as exc:
            _LOG.debug("site window: a cookie not read: %s", exc)
            return None, None
        host = self.origin[1]
        if not name or not related(domain or host, host):
            return None, None
        data = {"name": name, "value": value, "domain": domain or host,
                "hostOnly": not domain.startswith("."), "path": path,
                "secure": bool(cookie.isSecure()), "httpOnly": bool(cookie.isHttpOnly())}
        expiry = cookie.expirationDate()
        if expiry.isValid():
            data["expirationDate"] = float(expiry.toSecsSinceEpoch())
        return (domain, path, name), data

    def _cookie_added(self, cookie) -> None:
        key, data = self._cookie_of(cookie)
        if key is not None:
            self.cookies[key] = data

    def _cookie_removed(self, cookie) -> None:
        """Not taken as a removal: Qt 6.11 tells «removed» (twice, with no «added» after) when a site sets a cookie
        once more with the same value — measured on Windows 24.11.2026: the site's sign-in cookie, set again by its
        next request, was «removed» and went on with the requests after; ``loadAllCookies`` told nothing again.  A
        cookie the site really changes comes «added» with its new value; one it really drops goes to the program as
        the site's stale cookie, and the site does as it does with it."""

    # ── the end ─────────────────────────────────────────────────────────────
    def closeEvent(self, event) -> None:
        self._release("Окно сайта закрыто")
        self._forget()
        super().closeEvent(event)

    def _quitting(self) -> None:
        self._release("Программа закрывается")
        self.close()

    def _forget(self) -> None:
        if self.closed:
            return
        self.closed = True
        self.settle.stop()
        if _WINDOWS.get(self.origin) is self:
            del _WINDOWS[self.origin]
        _CLOSING.append(self)           # held until Qt destroys it (WA_DeleteOnClose)
        self.destroyed.connect(lambda *_args: QTimer.singleShot(0, _drop_closed))
        try:
            self.store.cookieAdded.disconnect(self._cookie_added)
            self.store.cookieRemoved.disconnect(self._cookie_removed)
            self.profile.downloadRequested.disconnect(self._decline_download)
            QApplication.instance().aboutToQuit.disconnect(self._quitting)
        except (RuntimeError, TypeError) as exc:     # already gone
            _LOG.debug("site window: %s", exc)


def _drop_closed() -> None:
    """Closed windows destroyed by Qt: their Python side let go (the ones whose C++ object is gone)."""
    from shiboken6 import isValid
    _CLOSING[:] = [window for window in _CLOSING if isValid(window)]


def open_window(payload: dict, profile=None, search_again=None) -> SiteWindow:
    """The site's window for the grabber's question ``payload`` (``origin``, ``start``, ``login``, ``label``, ``host``,
    ``box``, ``done``, ``stopped``, ``still_check``): the open one of that site, or a new one."""
    origin = origin_of(payload["origin"])
    window = _WINDOWS.get(origin)
    if window is None or window.closed:
        window = SiteWindow(str(payload["origin"]), profile if profile is not None else _site_profile(),
                            str(payload.get("label") or ""))
        _WINDOWS[origin] = window
    if search_again is not None:
        payload = dict(payload, search_again=search_again)
    window.ask(payload)
    return window
