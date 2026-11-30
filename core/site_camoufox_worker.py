"""Standalone worker source: also available when Local Booru is frozen into an executable."""

from core.site_camoufox_player import PUBLIC_PLAYER

BLOCKER_SCRIPT = r'''
function blocked(url) {
    const host = new URL(url).hostname.toLowerCase().replace(/\.+$/, '');
    return host === 'ya.ru' || host.endsWith('.ya.ru') ||
        host.split('.').some(part => part.startsWith('yandex') || part === 'yastatic');
}
const isolatedPlayers = new Set();
browser.webRequest.onBeforeRequest.addListener(details => {
    if (details.type === 'main_frame' && details.url === 'https://player-context.local-booru.invalid/') {
        isolatedPlayers.add(details.tabId);
        return {cancel: true};
    }
    return {cancel: blocked(details.url)};
}, {urls: ['<all_urls>']}, ['blocking']);
browser.webRequest.onHeadersReceived.addListener(details => ({
    cancel: isolatedPlayers.has(details.tabId) && [300, 301, 302, 303, 305, 307, 308].includes(details.statusCode)
}), {urls: ['<all_urls>']}, ['blocking']);
browser.tabs.onRemoved.addListener(id => isolatedPlayers.delete(id));
'''

WORKER = r'''
import contextlib
import json
import sys
import time
from urllib.parse import urlsplit

wire = sys.stdout
MAX_HTML = 8 * 1024 * 1024
MAX_BYTES = 32 * 1024 * 1024

def reply(value):
    wire.write(json.dumps(value, ensure_ascii=True, separators=(",", ":")) + "\n")
    wire.flush()

def address(value):
    parsed = urlsplit(value)
    if parsed.scheme not in ("http", "https") or not parsed.hostname or parsed.username or parsed.password:
        raise ValueError("invalid address")
    if disabled_url(value):
        raise ValueError("disabled host")
    return parsed

def disabled_url(url):
    # Standalone copy of core.network's rule; tested for parity, applies to subresources too.
    host = (urlsplit(url).hostname or "").strip(".").lower()
    return host == "ya.ru" or host.endswith(".ya.ru") or any(
        part.startswith("yandex") or part == "yastatic" for part in host.split("."))

def installed_binary():
    from camoufox.pkgman import INSTALL_DIR, launch_path
    try:
        from camoufox.multiversion import get_active_path
    except ImportError:  # older packages use a single install directory
        location = INSTALL_DIR
    else:
        location = get_active_path() or INSTALL_DIR
    # Never call launch_path() without a path: it otherwise fetches a missing browser.
    return launch_path(location)

def navigation_pending(exc):
    words = str(exc).lower()
    return any(marker in words for marker in (
        "execution context was destroyed", "cannot find context with specified id",
        "unable to retrieve content because the page is navigating"))

def check_network_rule(page, probe="https://yandex.local-booru.invalid/"):
    if sys.argv[1:2] == ["--ordinary-public-player"]:
        try:
            page.goto(probe, timeout=2000)
        except Exception as exc:
            if "net::ERR_INTERNET_DISCONNECTED" in str(exc):
                return
        raise RuntimeError("offline player unavailable")
    # This reserved URL is always intercepted locally, even if the addon failed to load.
    # The native blocker must cancel it before Playwright can serve the synthetic page.
    served = False
    def synthetic(route):
        nonlocal served
        served = True
        route.fulfill(status=200, content_type="text/html", body="<h1>local test</h1>")
    page.route(probe, synthetic)
    try:
        for _ in range(3):
            served = False
            try:
                page.goto(probe, wait_until="domcontentloaded", timeout=2000)
            except Exception as exc:
                words = str(exc).lower()
                if not served and not page.is_closed() and any(
                        marker in words for marker in ("ns_error_abort", "ns_error_failure", "blocked_by")):
                    return
            page.wait_for_timeout(100)
        raise RuntimeError("browser network rule unavailable")
    finally:
        page.unroute(probe)

def site_of(host):
    # Standalone copy of core.site_browser.site_of: a host's site is its last two labels.
    parts = (host or "").strip(".").lower().split(".")
    return ".".join(parts[-2:]) if len(parts) > 2 else ".".join(parts)

def player_source(browser, frame, referer):
    # Any player whose page asks its own site for the media (once Streamcl from JAVCL only).
    from playwright.sync_api import Error as BrowserError
    target = address(frame)
    origin = address(referer)
    if target.scheme != "https" or origin.scheme != "https" or target.port not in (None, 443):
        return ""
    player_site = site_of(target.hostname)
    frame = target._replace(fragment="").geturl()
    deadline = time.monotonic() + 18.0
    # Unlike a catalog tab, this page must never inherit the app's sign-ins or site state.
    context = browser.new_context(accept_downloads=False, service_workers="block")
    try:
        page = context.new_page()
        page.on("dialog", lambda dialog: dialog.dismiss())
        page.on("popup", lambda popup: popup.close())
        context.route_web_socket("**/*", lambda socket: socket.close())
        source = ""
        configs = 0

        def route_player(route):
            nonlocal source, configs
            req = route.request
            parsed = urlsplit(req.url)
            same_host = site_of(parsed.hostname) == player_site and parsed.port in (None, 443)
            kind = req.resource_type
            path = parsed.path.lower()
            allowed = False
            try:
                if parsed.scheme == "https" and req.frame == page.main_frame and time.monotonic() < deadline:
                    if kind == "document":
                        allowed = req.method == "GET" and req.url == frame
                    elif page.url == frame:
                        if kind in ("xhr", "fetch", "media") and req.method == "GET" and same_host:
                            if path.endswith((".m3u8", ".mp4")) and not source:
                                source = req.url
                        if kind in ("xhr", "fetch") and same_host and configs < 6:
                            allowed = (req.method == "GET" and path.endswith(".json") or
                                       req.method == "POST" and "." not in path.rsplit("/", 1)[-1])
                            configs += int(allowed)
                        elif kind == "script" and req.method == "GET" and path.endswith(".js"):
                            allowed = same_host or (parsed.netloc.lower() == "ajax.googleapis.com"
                                                    and path.startswith("/ajax/libs/jquery/"))
                        elif kind == "stylesheet" and req.method == "GET":
                            allowed = same_host and path.endswith(".css")
                if allowed:
                    route.continue_()
                    return
            except Exception:
                pass  # A popup, navigation change or failed asset must not open another destination.
            route.abort()

        # The addon's marker both registers this tab for native redirect blocking and proves
        # the rule is active before its first real request. No other app tab is affected.
        check_network_rule(page, probe="https://player-context.local-booru.invalid/")
        context.route("**/*", route_player)
        response = page.goto(frame, referer=origin.scheme + "://" + origin.netloc + "/",
                             wait_until="domcontentloaded", timeout=12000)
        if response is None or not (200 <= response.status < 300) or page.url != frame:
            return ""
        video = page.locator(".jwplayer:visible video:visible, .video-js:visible video:visible, "
                             ".plyr:visible video:visible")
        play = page.locator(".jwplayer .jw-icon-display:visible, .video-js .vjs-big-play-button:visible, "
                            ".plyr button[data-plyr=play]:visible")
        clicked = False
        while time.monotonic() < deadline and page.url == frame:
            refusal = restricted_player(page)
            if refusal:
                return refusal
            if video.count():
                if source:
                    return source
                if not clicked and play.count():
                    clicked = True
                    play.first.click(timeout=1200)
            page.wait_for_timeout(150)
        return ""
    except BrowserError:
        return ""  # A closed player or unavailable script should not end the app's other browser context.
    finally:
        context.close()

''' + PUBLIC_PLAYER + r'''
def camoufox_browser():
    from camoufox.sync_api import Camoufox
    prefs = {"media.volume_scale": "0.0", "extensions.allowPrivateBrowsingByDefault": True}
    if "--public-player" in sys.argv:
        prefs.update({"media.peerconnection.enabled": False, "media.eme.enabled": False,
                      "network.dns.disablePrefetch": True, "network.prefetch-next": False,
                      "network.predictor.enabled": False, "network.http.speculative-parallel-limit": 0})
    return Camoufox(executable_path=installed_binary(), headless=True, main_world_eval=True, addons=[sys.argv[1]],
                  firefox_user_prefs=prefs)

def main():
    # Do not create any child until the parent has attached us to its process-lifetime job.
    if sys.stdin.readline().strip() != "start":
        return
    ordinary = sys.argv[1:2] == ["--ordinary-public-player"]
    with contextlib.ExitStack() as stack:
        if ordinary:
            from playwright.sync_api import sync_playwright
            driver = stack.enter_context(sync_playwright())
            browser = driver.chromium.launch(executable_path=sys.argv[2], headless=True,
                args=["--disable-background-networking", "--disable-component-update",
                      "--host-resolver-rules=MAP * ~NOTFOUND", "--force-webrtc-ip-handling-policy=disable_non_proxied_udp"],
                proxy={"server": "http://127.0.0.1:1", "bypass": "<-loopback>"})
            stack.callback(browser.close)
        else:
            browser = stack.enter_context(camoufox_browser())
        context = browser.new_context(accept_downloads=False, offline=ordinary)
        page = context.new_page()
        check_network_rule(page)
        bytes_page = context.new_page()
        bytes_origin = ""
        page.set_default_timeout(15000)
        status = 0
        def on_response(response):
            nonlocal status
            if response.request.is_navigation_request() and response.frame == page.main_frame:
                status = response.status
        page.on("response", on_response)
        page.on("dialog", lambda dialog: dialog.dismiss())
        reply({"ok": True, "ready": True})
        for line in sys.stdin:
            try:
                request = json.loads(line)
                action = request["action"]
                if action == "close":
                    return
                if ordinary and action != "public_player":
                    raise ValueError("public player only")
                if action == "open":
                    address(request["url"])
                    status = 0
                    page.goto(request["url"], wait_until="domcontentloaded", timeout=30000)
                    page.wait_for_timeout(350)
                if action in ("open", "snapshot"):
                    before = page.url
                    if page.evaluate("document.readyState") == "loading":
                        reply({"ok": True, "pending": True})
                        continue
                    content = page.content()
                    if len(content.encode("utf-8")) > MAX_HTML:
                        raise ValueError("page too large")
                    agent = page.evaluate("navigator.userAgent")
                    if before != page.url:
                        reply({"ok": True, "pending": True})
                        continue
                    reply({"ok": True, "html": content, "url": page.url, "status": status,
                           "agent": agent, "cookies": context.cookies([page.url])})
                elif action == "player_source":
                    reply({"ok": True, "source": player_source(browser, request["frame"], request["referer"])})
                elif action == "public_player":
                    reply({"ok": True, "source": public_player_source(
                        browser, request["frame"], request["referer"], request.get("playback_post", False))})
                elif action == "bytes":
                    target = address(request["url"])
                    referer = request.get("referer") or target.scheme + "://" + target.netloc + "/"
                    origin = address(referer)
                    target_origin = target.scheme + "://" + target.netloc
                    ref = referer if (origin.scheme, origin.netloc) == (target.scheme, target.netloc) else target_origin + "/"
                    if bytes_origin != target_origin:
                        # Equivalent to Qt's setHtml(baseUrl): a local empty document with the target origin.
                        # The actual fetch still goes through Firefox, its TLS and the shared site cookies.
                        blank = target_origin + "/.local-booru-fetch-context"
                        bytes_page.route(blank, lambda route: route.fulfill(status=200, content_type="text/html", body="<html></html>"))
                        try:
                            bytes_page.goto(blank, wait_until="domcontentloaded", timeout=15000)
                        finally:
                            bytes_page.unroute(blank)
                        bytes_origin = target_origin
                    limit = min(MAX_BYTES, max(1, int(request.get("limit") or MAX_BYTES)))
                    result = bytes_page.evaluate(r"""mw:async ({url,limit,ref}) => {
                        const controller = new AbortController();
                        const timer = setTimeout(() => controller.abort(), 45000);
                        try {
                            const response = await fetch(url, {credentials:'include', referrer:ref, cache:'no-store', signal:controller.signal});
                            const reader = response.body.getReader();
                            const chunks=[]; let total=0;
                            while (true) {
                                const {done,value}=await reader.read(); if(done) break;
                                total+=value.length;
                                if(total>limit) { await reader.cancel(); throw new Error('response too large'); }
                                chunks.push(value);
                            }
                            let binary='';
                            for (const chunk of chunks) for(let i=0;i<chunk.length;i+=16384)
                                binary+=String.fromCharCode(...chunk.subarray(i,i+16384));
                            return {status:response.status, type:response.headers.get('content-type')||'',
                                    data:btoa(binary)};
                        } finally { clearTimeout(timer); }
                    }""", {"url": request["url"], "limit": limit, "ref": ref})
                    reply({"ok": True, **result})
                elif action == "cookies":
                    host = address(request["origin"]).hostname.lower()
                    accepted = []
                    removed = 0
                    for cookie in request.get("cookies", []):
                        domain = str(cookie.get("domain") or host).lower().lstrip(".")
                        if not domain or not (host == domain or host.endswith("." + domain)):
                            continue
                        if not cookie.get("name"):
                            continue
                        clean = {"name": str(cookie["name"]), "value": str(cookie.get("value") or ""), "httpOnly": True,
                                 "domain": str(cookie.get("domain") or host), "path": str(cookie.get("path") or "/")}
                        expires = cookie.get("expires", cookie.get("expirationDate"))
                        expired = isinstance(expires, (int, float)) and 0 < expires <= time.time()
                        if request.get("forget") or expired:
                            context.clear_cookies(name=clean["name"], domain=clean["domain"], path=clean["path"])
                            removed += 1
                        else:
                            for key in ("secure", "httpOnly"):
                                if key in cookie:
                                    clean[key] = bool(cookie[key])
                            if cookie.get("sameSite") in ("Strict", "Lax", "None"):
                                clean["sameSite"] = cookie["sameSite"]
                            if isinstance(expires, (int, float)) and expires > 0:
                                clean["expires"] = expires
                            accepted.append(clean)
                    if accepted:
                        context.add_cookies(accepted)
                    reply({"ok": True, "count": len(accepted) + removed})
                elif action not in ("open", "snapshot", "bytes", "cookies"):
                    raise ValueError("unknown request")
            except Exception as exc:
                # Never echo URLs, cookies or exception contents across the diagnostic boundary.
                if request.get("action") in ("open", "snapshot") and not page.is_closed() and navigation_pending(exc):
                    reply({"ok": True, "pending": True})
                else:
                    reply({"ok": False, "error": type(exc).__name__})

try:
    with contextlib.redirect_stdout(sys.stderr):
        main()
except Exception as exc:
    reply({"ok": False, "startup_error": type(exc).__name__})
'''
