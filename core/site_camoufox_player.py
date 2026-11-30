"""Code shared with the isolated Camoufox interpreter for ordinary public Play controls."""

from core.video_region_reason import ACCESS_RULES, REGION_ADVICE, REGION_RULES


PUBLIC_PLAYER = ("ACCESS_RULES = " + repr(ACCESS_RULES) + "\nREGION_RULES = " + repr(REGION_RULES)
                 + "\nREGION_ADVICE = " + repr(REGION_ADVICE)) + r'''
def restricted_player(page):
    import re
    selectors = (
        ("видео защищено DRM", "[data-lb-encrypted-media], video[data-drm]"),
        ("для просмотра требуется оплата или подписка", "[data-paywall]:visible, .paywall:visible"),
        ("требуется проверка браузера", "iframe[src*=captcha i]:visible"),
        ("для просмотра требуется вход", "input[type=password]:visible"),
    )
    for reason, selector in selectors:
        if page.locator(selector).count():
            return {"restricted": reason}
    text = page.title() + " " + page.locator("body").inner_text(timeout=1200)[:16000]
    for reason, pattern in ACCESS_RULES:
        if re.search(pattern, text, re.I):
            return {"restricted": reason}
    normalized = re.sub(REGION_ADVICE, " ", " ".join(text.casefold().split()))
    for reason, pattern in REGION_RULES:
        if re.search(pattern, normalized):
            return {"reason": reason}
    return {}


def public_player_source(browser, frame, referer, playback_post=False):
    import base64
    import re
    from playwright.sync_api import Error as BrowserError

    target = address(frame)
    origin = address(referer)
    frame = target._replace(fragment="").geturl()
    deadline = time.monotonic() + 18
    # All resources are fulfilled from the app's anonymous, DNS-pinned HTTP transport.
    # Offline mode also covers native browser loads for which Playwright exposes no route.
    context = browser.new_context(offline=True, accept_downloads=False, service_workers="block")
    try:
        page = context.new_page()
        page.on("popup", lambda popup: popup.close())
        page.on("dialog", lambda dialog: dialog.dismiss())
        page.on("download", lambda download: download.cancel())
        context.route_web_socket("**/*", lambda socket: socket.close())
        context.add_init_script("""document.addEventListener('encrypted', () => {
            document.documentElement.setAttribute('data-lb-encrypted-media', '1');
        }, true);""")
        candidates = {}
        document_seen = False
        left_page = False
        refused_status = None
        clicked = False

        def fetch(url, kind, headers, method="GET", **extra):
            reply({"ok": True, "resource": {"url": url, "method": method, "kind": kind, "headers": headers, **extra}})
            return json.loads(sys.stdin.readline()) or {}

        def route_player(route):
            nonlocal document_seen, left_page, refused_status
            req = route.request
            try:
                kind = req.resource_type
                if (refused_status or time.monotonic() >= deadline or req.frame != page.main_frame
                        or kind not in ("document", "script", "stylesheet", "xhr", "fetch", "media")):
                    return route.abort()
                extra = {}
                if req.method == "POST" and playback_post and clicked and kind in ("xhr", "fetch"):
                    resource = urlsplit(req.url)
                    if (resource.scheme, resource.netloc) != (target.scheme, target.netloc):
                        return route.abort()
                    body = req.post_data_buffer
                    if not body or len(body) > 8192 or not body.isascii():
                        return route.abort()
                    extra["form"] = body.decode("ascii")
                elif req.method != "GET":
                    return route.abort()
                if kind == "document":
                    if document_seen or req.url != frame:
                        left_page = True
                        return route.abort()
                    document_seen = True
                if not document_seen or left_page:
                    return route.abort()
                response = fetch(req.url, kind, req.all_headers() if extra else req.headers, req.method, **extra)
                if not response:
                    return route.abort()
                if response.get("refused_status"):
                    refused_status = response["refused_status"]
                    return route.abort()
                if response.get("media_type"):
                    resource = urlsplit(req.url)
                    if kind in ("xhr", "fetch") and (target.scheme, target.netloc) != (resource.scheme, resource.netloc):
                        cors = response["headers"].get("access-control-allow-origin", "")
                        if cors not in ("*", target.scheme + "://" + target.netloc):
                            return route.abort()
                    if not playback_post or clicked:
                        candidates[req.url] = response["media_type"]
                    return route.abort()
                return route.fulfill(status=response["status"], headers=response["headers"],
                                     body=base64.b64decode(response["body"]))
            except (ValueError, BrowserError):
                return route.abort()

        check_network_rule(page, probe="https://player-context.local-booru.invalid/")
        context.route("**/*", route_player)
        ref = referer if (target.scheme, target.netloc) == (origin.scheme, origin.netloc) else (
            origin.scheme + "://" + origin.netloc + "/")
        response = page.goto(frame, referer=ref, wait_until="domcontentloaded", timeout=11000)
        if response is None or not (200 <= response.status < 300):
            return {}
        play_name = re.compile(r"^\s*(?:[▶►]\s*)?(?:(?:play|watch|start)(?: (?:the |this )?(?:video|movie|episode|stream))?"
                               r"|(?:воспроизвести|смотреть|начать просмотр)(?: видео| фильм| серию)?|[▶►])\s*$", re.I)
        labelled = page.get_by_role("button", name=play_name)
        controls = page.locator(".jwplayer .jw-icon-display:visible, .video-js .vjs-big-play-button:visible, "
                                ".plyr button[data-plyr=play]:visible, video[controls]:visible, audio[controls]:visible")
        inspected = set()
        while not left_page and time.monotonic() < deadline and page.url == frame:
            if refused_status:
                return {"refused_status": refused_status}
            refusal = restricted_player(page)
            if refusal:
                return refusal
            # A player can set src with preload=none or feed a blob from a separate HLS/DASH request.
            media = page.locator("video:visible" if playback_post else "video, audio")
            published = media.evaluate_all("""els => els.flatMap(e =>
                [e.currentSrc, e.src, ...Array.from(e.querySelectorAll('source[src]'), s => s.src)]
            ).filter(u => /^(?:https?:\/\/|blob:)/i.test(u)).slice(0, 8)""") if clicked or not playback_post else []
            for url in published:
                if url.startswith("blob:"):
                    continue
                if url not in candidates and url not in inspected:
                    inspected.add(url)
                    info = fetch(url, "media", {"Referer": frame})
                    if info.get("media_type"):
                        candidates[url] = info["media_type"]
                if url in candidates:
                    return {"url": url, "type": candidates[url]}
            if not clicked:
                button = labelled.first if labelled.count() else controls.first
                if button.count() and button.is_visible():
                    clicked = True
                    button.click(timeout=1600)
                    page.wait_for_timeout(160)
                    continue
            if playback_post:
                manifests = [url for url, kind in candidates.items() if "mpegurl" in kind]
                if len(manifests) == 1 and any(url.startswith("blob:") for url in published):
                    return {"url": manifests[0], "type": candidates[manifests[0]]}
            elif candidates and (clicked or page.locator("video:visible, audio:visible").count()):
                url = next((url for url, kind in candidates.items() if "mpegurl" in kind or "dash+xml" in kind),
                           next(iter(candidates)))
                return {"url": url, "type": candidates[url]}
            page.wait_for_timeout(160)
        return {}
    except BrowserError:
        return {}
    finally:
        context.close()
'''
