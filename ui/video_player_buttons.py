"""(v5.44.210) The players a page chooses with its own buttons — «Server 2», «EP 5», «Плеер 3»: the page is opened apart
(an off-the-record profile), each such button is clicked and the player it puts on the page is read — for any site
(until 5.44.209 only JAVCL's markup and its own two scripts were known here; the owner, 19.11.2026: the loader takes
any page, any player of it).

The players themselves never load: only the page, the scripts of its own site (and of the common libraries' servers)
and the page's own requests to its site run — frames, pictures, media, styles, other sites are refused.  A button is
a short control whose words are a server's or an episode's with its number; its row may name the server
(«SERVER 2: EP 1 EP 2»).  The player is the one frame the click changed or added; a button that changed nothing at
first (its player was already shown) is clicked again after the others."""
from __future__ import annotations

import json

from PySide6.QtCore import QObject, QTimer, QUrl
from PySide6.QtWebEngineCore import (
    QWebEnginePage, QWebEngineProfile, QWebEngineScript, QWebEngineSettings,
    QWebEngineUrlRequestInfo, QWebEngineUrlRequestInterceptor,
)

_LIBRARIES = ("code.jquery.com", "ajax.googleapis.com", "cdnjs.cloudflare.com", "cdn.jsdelivr.net", "unpkg.com")
_RES = QWebEngineUrlRequestInfo.ResourceType
TIMEOUT_MS = 20_000
POLL_MS = 200
LOCAL_PORTS = False          # the checks: a page on this computer at any port


def _public_http(url: QUrl) -> bool:
    if not url.isValid() or url.scheme() not in ("https", "http") or url.userInfo():
        return False
    if LOCAL_PORTS and url.host() == "127.0.0.1":
        return True
    return url.port() in (-1, 443 if url.scheme() == "https" else 80)


def _same_site(url: QUrl, address: QUrl) -> bool:
    from core.site_browser import site_of
    return bool(url.host()) and site_of(url.host()) == site_of(address.host())


class _TitleRequests(QWebEngineUrlRequestInterceptor):
    def __init__(self, address: QUrl, parent):
        super().__init__(parent)
        self.address = address

    def interceptRequest(self, info):
        url = info.requestUrl()
        kind = info.resourceType()
        allowed = False
        if _public_http(url):
            if kind == _RES.ResourceTypeMainFrame:
                allowed = info.requestMethod() == b"GET" and url == self.address
            elif kind == _RES.ResourceTypeScript:
                allowed = info.requestMethod() == b"GET" and (_same_site(url, self.address) or url.host() in _LIBRARIES)
            elif kind == _RES.ResourceTypeXhr:         # the page asks its own site for the chosen player
                allowed = info.requestMethod() in (b"GET", b"POST") and _same_site(url, self.address)
        info.block(not allowed)


class _TitlePage(QWebEnginePage):
    def __init__(self, profile, address, parent):
        super().__init__(profile, parent)
        self._address = address

    def acceptNavigationRequest(self, url, nav_type, is_main_frame):
        return is_main_frame and url == self._address

    def createWindow(self, window_type):
        return None

    def javaScriptAlert(self, origin, message):
        pass

    def javaScriptConfirm(self, origin, message):
        return False

    def javaScriptPrompt(self, origin, message, default_value):
        return False, ""

    def chooseFiles(self, mode, old_files, accepted_types):
        return []


# Each button in turn, then those that changed nothing (the one shown first) once more; the answer is left in the
# isolated world for the poll (runJavaScript does not wait for a promise).
_COLLECT = r"""(() => {
    window.__lbSwitches = null;
    const SERVER = /(?:server|сервер|плеер|player|mirror|зеркало|источник|source|хост|host)\s*[#№:]?\s*(\d{1,3})(?!\d)/i;
    const EPISODE = /^(?:ep|episode|эпизод|серия)\.?\s*[#№:]?\s*(\d{1,5}(?:\.\d{1,3})?)\s*:?$/i;
    const LABEL = /^(?:server|сервер|плеер|player|mirror|зеркало|источник|source|хост|host|ep|episode|эпизод|серия)\.?\s*[#№:]?\s*\d{1,5}(?:\.\d{1,3})?\s*:?$/i;
    const text = el => (el.textContent || el.value || '').replace(/\s+/g, ' ').trim();
    const deadline = Date.now() + 15000;
    const controls = [];
    for (const el of document.querySelectorAll('button, [role=button], a, li, span, label, div')) {
        if (controls.length >= 64) break;
        if (el.closest('form') || el.disabled || el.querySelector('button, a, li, iframe')) continue;
        const label = text(el);
        if (!label || label.length > 40 || !LABEL.test(label)) continue;
        if (controls.some(c => c.el.contains(el) || el.contains(c.el))) continue;
        let server = SERVER.exec(label);
        for (let up = el.parentElement, n = 0; !server && up && n < 3; up = up.parentElement, n++) {
            const words = [...up.childNodes].filter(node => node.nodeType === Node.TEXT_NODE
                || !node.contains(el) && !LABEL.test(text(node))).map(text).join(' ');
            server = SERVER.exec(words);
        }
        const episode = EPISODE.exec(label);
        controls.push({el, server: 'Server ' + (server ? Number(server[1]) : 1),
                       episode: episode ? String(Number(episode[1])) : '1', pos: controls.length});
    }
    const frames = () => new Map([...document.querySelectorAll('iframe')].map(f => [f, f.getAttribute('src') ? f.src : '']));
    const wait = ms => new Promise(done => setTimeout(done, ms));
    const address = value => {
        let url;
        try { url = new URL(value); } catch (_) { return ''; }
        return ['https:', 'http:'].includes(url.protocol) && !url.username && !url.password && !url.port
            && /^[a-z0-9.-]+\.[a-z]{2,63}$/i.test(url.hostname) && url.href.length <= 8192 ? url.href : '';
    };
    const visit = async control => {
        const before = frames();
        control.el.click();
        for (let n = 0; n < 10 && Date.now() < deadline; n++) {
            const changed = [...frames()].filter(([frame, src]) => src && before.get(frame) !== src);
            if (changed.length > 1) return '';                 // several frames changed: none is surely the player
            if (changed.length === 1) return address(changed[0][1]);
            await wait(100);
        }
        return '';
    };
    (async () => {
        const found = [], again = [];
        for (const control of controls) {
            if (Date.now() >= deadline) break;
            const frame = await visit(control);
            if (frame) found.push({...control, frame}); else again.push(control);
        }
        for (const control of again) {
            if (Date.now() >= deadline || !found.length) break;
            const frame = await visit(control);
            if (frame) found.push({...control, frame});
        }
        window.__lbSwitches = JSON.stringify(found.sort((a, b) => a.pos - b.pos)
            .map(({server, episode, frame}) => ({server, episode, frame})));
    })().catch(() => { window.__lbSwitches = '[]'; });
    return true;
})()"""
_TAKE = "window.__lbSwitches || ''"


class PlayerButtons(QObject):
    def __init__(self, address: str, box: dict, done, stopped, parent=None):
        super().__init__(parent)
        self._address = QUrl(address)
        self._address.setFragment(None)
        self._box = box
        self._done = done
        self._stopped = stopped
        self._profile = QWebEngineProfile(self)  # off the record, no gallery/session state
        self._requests = _TitleRequests(self._address, self._profile)
        self._profile.setUrlRequestInterceptor(self._requests)
        self._profile.downloadRequested.connect(lambda item: item.cancel())
        self._page = _TitlePage(self._profile, self._address, self)
        self._page.setAudioMuted(True)
        settings = self._page.settings()
        for flag in ("JavascriptCanOpenWindows", "JavascriptCanAccessClipboard", "LocalStorageEnabled",
                     "LocalContentCanAccessFileUrls", "LocalContentCanAccessRemoteUrls", "AutoLoadImages"):
            settings.setAttribute(getattr(QWebEngineSettings.WebAttribute, flag), False)
        self._page.loadFinished.connect(self._loaded)
        self._cancel = QTimer(self)
        self._cancel.timeout.connect(self._check_stop)
        self._poll = QTimer(self)
        self._poll.timeout.connect(self._ask)
        self._timeout = QTimer(self)
        self._timeout.setSingleShot(True)
        self._timeout.timeout.connect(self._finish)

    def start(self):
        if not _public_http(self._address) or self._stopped():
            self._finish()
            return
        self._timeout.start(TIMEOUT_MS)
        self._cancel.start(200)
        self._page.load(self._address)

    def _check_stop(self):
        if self._stopped():
            self._finish()

    def _loaded(self, ok):
        if self._done.is_set() or self._poll.isActive():
            return
        if not ok or self._page.url() != self._address or self._stopped():
            self._finish()
            return
        self._page.runJavaScript(_COLLECT, QWebEngineScript.ScriptWorldId.ApplicationWorld.value,
                                 lambda _started: self._poll.start(POLL_MS))

    def _ask(self):
        if not self._done.is_set():
            self._page.runJavaScript(_TAKE, QWebEngineScript.ScriptWorldId.ApplicationWorld.value, self._got)

    def _got(self, raw):
        if raw:
            self._finish(raw)

    def _finish(self, raw=None):
        if self._done.is_set():
            return
        self._timeout.stop()
        self._cancel.stop()
        self._poll.stop()
        if raw and self._page.url() == self._address and not self._stopped():
            try:
                rows = json.loads(raw)
            except (TypeError, ValueError):
                rows = None
            if isinstance(rows, list):
                self._box["buttons"] = rows
        self._done.set()
        self._page.triggerAction(QWebEnginePage.WebAction.Stop)
        self._page.deleteLater()
        self.deleteLater()
