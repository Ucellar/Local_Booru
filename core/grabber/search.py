"""One grabber search: a tag query over the parser's sites that can search by tags, page after page.

Every site is a lane: «Ещё» asks each lane that still has posts for its next page (in parallel),
the posts become entries (``cards.entry``) and entries of one file (same MD5) one card.  Cards
are handed out in a mixed order (one post of each site in turn), never twice.  Not handed out:
posts with a tag from the user's blocklist (any site of the card), cards hidden with «Скрыть»,
and — when asked — what the library already has.

Searches are kept for the page by id (``open_search`` / ``get``): the previews, the post view and
the download need the cards of the search.  The oldest goes when there are more than
:data:`KEEP_SEARCHES`, or after :data:`SEARCH_TTL` of not being used.
"""
from __future__ import annotations

import secrets
import threading
import time
from collections import OrderedDict, deque
from concurrent.futures import ALL_COMPLETED, FIRST_COMPLETED, ThreadPoolExecutor, wait as wait_for_pages
from contextlib import contextmanager

from core import shutdown
from core.grabber.cards import OWNED_FILE, OWNED_POST, entry, is_hidden, mark_owned, new_card, tags_of, card_key
from core.parser.http import Cancelled, HttpClient, HttpFailure

KEEP_SEARCHES = 6
SEARCH_TTL = 2 * 3600
PER_SITE = 40                    # posts asked from each site for one page
GIVE_UP_AFTER = 2                # pages in a row a site did not answer: it is left out of this search
ATTEMPTS = 2                     # tries of one request (the parser makes 3)
PAGE_WAIT = 75.0                 # includes a minute's shared host budget before another request
PREPARE_WAIT = 12.0               # optional profile/engine checks should not delay the tag query
WINDOW_WAIT = 600.0              # (v5.44.210) the site's window waits this long for the person (its check, a sign-in)
BROWSER_PAGE_MAX = 8 * 1024 * 1024    # a page of posts asked by the window's browser
_LOCK = threading.Lock()
_SEARCHES: "OrderedDict[str, GrabberSearch]" = OrderedDict()


def searchable_sites(settings: dict) -> list:
    """[(host, label)] — sites of the parser's table, switched on, whose engine pages through a
    tag search, in the table's order (the grabber asks them; the first is the preferred download)."""
    from core import site_table
    from core.parser.sites import clean_host, engine_class
    entries, order, _deleted = site_table.load(settings)
    out, seen = [], set()
    for key in order:
        cfg = entries.get(key)
        if not cfg or not cfg.get("enabled", True):
            continue
        host = clean_host(cfg.get("domain") or cfg.get("base_url") or "")
        cls = engine_class(cfg, host) if host else None
        if cls is None or not getattr(cls, "can_search_tags", False) or host in seen:
            continue
        seen.add(host)
        out.append((host, str(cfg.get("name") or host)))
    return out


def _chosen_sites(ctx, hosts: list | None) -> list:
    """Build only selected searchable lanes; their preflight runs with their first batch."""
    from core.parser.sites import _manual_order_hosts, canonical_host, engine_class, site_rows

    wanted = {canonical_host(str(host)) for host in hosts or [] if host}
    sites = []
    for host, cfg in site_rows(ctx.settings).items():
        if wanted and host not in wanted:
            continue
        cls = engine_class(cfg, host)
        if cls is not None and cls.can_search_tags:
            sites.append(cls(host, cfg, ctx))
    rank = {host: n for n, host in enumerate(_manual_order_hosts(ctx.settings))}
    return sorted(sites, key=lambda site: rank.get(site.host, len(rank)))   # the person's order of «Сайты и ключи»


def _window_rows(site, data, limit: int) -> list | None:
    """The posts of a page of ``site``'s search asked by the program window's browser (``Site.browser_posts``), or None
    — not a list of posts of one page (an error of the site, too many, a post without its number)."""
    if not isinstance(data, (list, dict)):
        return None
    try:
        rows = site.browser_posts(data)
    except (TypeError, ValueError, AttributeError):
        return None
    if isinstance(data, dict) and not rows and not any(key in data for key in ("posts", "post", "@attributes")):
        return None                       # {"success": false, …} — the site's error, not an empty page
    if len(rows) > limit or any(type(row.get("id")) is not int or row["id"] <= 0 for row in rows):
        return None
    return rows


class GrabberSearch:
    """``link`` — (host, may the host be a server of the site) of «ссылка вместо тегов» (``core.grabber.link``):
    the one site of that address, enabled or not, asked once; its card is shown even when it carries a tag of
    the blocklist (marked — it is not downloaded), was hidden, or the library has it."""

    def __init__(self, settings: dict, query: str, hosts: list | None = None, *, hide_owned: bool = False,
                 per_site: int | None = None, link: tuple | None = None, interactive: bool = False):
        from core.grabber_exclusions import active_identity_set
        from core.parser.context import ParserContext
        from core.subscriptions import normalize_blacklist_tags
        self.id = secrets.token_urlsafe(9)
        self.query = " ".join(str(query or "").split())
        self.settings = dict(settings)
        self.hide_owned = bool(hide_owned)
        self.per_site = max(1, int(per_site or PER_SITE))
        self.used = time.time()
        self.lock = threading.Lock()
        self._closed = threading.Event()
        self.notes: deque = deque(maxlen=200)
        self.http = _GrabberHttp(self.settings, log=self._note, interactive=interactive, stopped=self._closed.is_set)
        self.ctx = ParserContext(self.settings, self.http, self._note, lambda *_a: None)
        self.single = link is not None
        if self.single:
            with self.http.page_wait(preparing=True):
                from core.parser.sites import site_for_host
                site = site_for_host(self.ctx, link[0], parent_domains=bool(link[1]))
                if site is not None:
                    site.preflight()
            self.sites = [site] if site is not None else []
            self.hide_owned = False
            self.per_site = min(self.per_site, 5)
        elif interactive:
            self.sites = _chosen_sites(self.ctx, hosts)
        else:
            from core.parser.sites import build_sites, canonical_host
            wanted = {canonical_host(str(host)) for host in hosts or [] if host}
            self.sites = [site for site in build_sites(self.ctx)
                          if site.can_search_tags and (not wanted or site.host in wanted)]
        self.lanes = {s.host: {"label": s.label, "page": 0, "posts": 0, "done": bool(s.disabled_reason),
                               "error": s.disabled_reason or "", "needs_site_page": False,
                               "failures": 0, "prepared": self.single or not interactive}
                      for s in self.sites}
        # The same threads for every «Ещё»: the client keeps a session per thread and site.
        self._pool = ThreadPoolExecutor(max_workers=max(1, len(self.sites)), thread_name_prefix="grabber-site")
        self._pending: dict = {}             # host -> (future, worker's private lane state)
        self._site_page_token = None
        self._site_page_future = None
        self._in_window = None               # the host whose window waits for the person
        # (v5.44.204) hosts whose pictures only the window's browser gets, this search (core/grabber/media.py)
        self.media_via_browser: set = set()
        # (v5.44.210) sites whose API answers the program with a check even after the person's pass: their pages are
        # asked by the window's browser, this search (GrabberSearch._browser_pairs)
        self.pages_via_browser: set = set()
        self.cards: list = []                # handed out to the page, in order
        self.by_key: dict = {}               # every card met (shown or not)
        self._shown: set = set()
        blocklist = self.settings.get("grabber_subscriptions_blocklist") or self.settings.get("downloader_blocklist") or ""
        self.blocklist = set(normalize_blacklist_tags(blocklist))
        self.hidden = active_identity_set(self.settings)
        self.skipped = {"blocked": 0, "hidden": 0, "owned": 0}

    def _note(self, message: str) -> None:
        from core.redaction import sanitize_text
        self.notes.append(sanitize_text(message))

    # ── pages ───────────────────────────────────────────────────────────────
    @property
    def has_more(self) -> bool:
        return any(not lane["done"] for lane in self.lanes.values())

    def more(self, *, wait: float | None = None, retry_host: str | None = None,
             retry_settings: dict | None = None) -> dict:
        """The next page of every site that still has posts: {"cards": new cards handed out,
        "updated": shown cards that got another site, "removed": shown cards that now carry a
        blocked tag}. A bounded wait publishes ready lanes while the other sites continue."""
        with self.lock:
            self.used = time.time()
            sites = self.sites
            if retry_host is not None:
                site = self.site(retry_host)
                if site is None or not site.can_search_tags or not self.lanes[site.host]["error"]:
                    raise ValueError("У сайта нет ошибки поиска для повтора")
                if self._pending or self._closed.is_set():
                    raise ValueError("Дождитесь окончания текущего поиска")
                if retry_settings is not None:
                    from core.parser.sites import table_config
                    row = table_config(retry_settings, site.host)
                    if not row or not row.get("enabled"):
                        raise ValueError("Сайт выключен или удалён в настройках")
                    site.cfg = {**site.cfg, "login": row.get("login"), "api_key": row.get("api_key")}
                self.http.renew_cookies(site.host)
                site.enable_again()
                self.lanes[site.host].update(error="", needs_site_page=False, failures=0, done=False, prepared=False)
                sites = [site]
            if not self._pending and not self._closed.is_set():
                for site in sites:
                    lane = dict(self.lanes[site.host])
                    if lane["done"]:
                        continue
                    future = self._pool.submit(self._page, site, lane)
                    future.add_done_callback(self._clean_if_closed)
                    self._pending[site.host] = (future, lane)
            futures = tuple(future for future, _lane in self._pending.values())
        return self._collect(futures, wait)

    def open_site_page(self, host: str, tab: str, *, wait: float = .2) -> dict:
        """(v5.44.210) «Открыть сайт»: the site in a window of the program's browser (``ui/grab_site_session.py``) — the
        person passes its check there or signs in; then the site's next page is asked of its API again, with the
        person's key and that window's cookies (:meth:`_through_window`)."""
        from webui import service
        with self.lock:
            site = self.site(host)
            lane = self.lanes.get(host)
            if site is None or lane is None or not site.browser_pass_allowed():
                raise ValueError("Этот сайт граббер не спрашивает с входом браузера (правила сайта для программ)")
            if self._closed.is_set() or self._pending:
                raise ValueError("Дождитесь окончания текущего запроса")
            if service.bridge() is None:
                raise ValueError("Окно сайта открывается только в окне Local Booru")
            self.used = time.time()
            work = dict(lane, done=False)
            token = self._site_page_token = object()
            future = self._pool.submit(self._page, site, work, tab, token)
            self._site_page_future = future
            self._in_window = host
            future.add_done_callback(self._clean_if_closed)
            self._pending[host] = (future, work)
        return self._collect((future,), wait)

    def progress(self, *, wait: float = 0.0) -> dict:
        """Publish replies from the current batch; the next batch needs a separate request."""
        with self.lock:
            self.used = time.time()
            futures = tuple(future for future, _lane in self._pending.values())
        return self._collect(futures, wait)

    def _collect(self, futures: tuple, wait: float | None) -> dict:
        if wait is None:
            pending = futures
            while pending and not self._closed.is_set():
                _done, pending = wait_for_pages(pending, timeout=0.25, return_when=ALL_COMPLETED)
        elif futures and wait > 0:
            wait_for_pages(futures, timeout=wait, return_when=FIRST_COMPLETED)
        with self.lock:
            pages = []
            for host, (future, lane) in list(self._pending.items()):
                if future not in futures or not future.done():
                    continue
                del self._pending[host]
                if future is self._site_page_future:     # the window's question is over: it waits no more
                    self._site_page_future = self._site_page_token = None
                    self._in_window = None
                try:
                    pages.append(future.result())
                except Exception as exc:
                    self._note(f"{lane['label']}: ошибка поиска ({type(exc).__name__})")
                    self._failed(lane, "не удалось обработать ответ сайта")
                self.lanes[host].update(lane)
            return self._merge(pages)

    def _merge(self, pages: list) -> dict:
        touched: list = []
        fresh: list = []
        for i in range(max((len(p) for p in pages), default=0)):
            for page in pages:              # one post of each ready site in turn
                if i >= len(page):
                    continue
                item = page[i]
                key = card_key(item)
                card = self.by_key.get(key)
                if card is None:
                    card = self.by_key[key] = new_card(item)
                    fresh.append(card)
                elif not any(e["site"] == item["site"] and e["post_id"] == item["post_id"] for e in card["entries"]):
                    card["entries"].append(item)
                    touched.append(card)
        if fresh or touched:              # a card a later page joined may be «есть» by its new post
            mark_owned(self.settings, fresh + [c for c in touched if c not in fresh])
        out = {"cards": [], "updated": [], "removed": []}
        for card in fresh:
            why = self._why_not_shown(card)
            if why:
                self.skipped[why] += 1
                continue
            self._shown.add(card["key"])
            self.cards.append(card)
            out["cards"].append(card)
        for card in touched:
            if card["key"] not in self._shown or card in out["cards"]:   # new now: sent whole anyway
                continue
            why = self._why_not_shown(card)
            if why:                       # a blocked tag or «есть» came with the other site
                self.skipped[why] += 1
                self._shown.discard(card["key"])
                self.cards = [c for c in self.cards if c["key"] != card["key"]]
                out["removed"].append(card["key"])
            elif card not in out["updated"]:
                out["updated"].append(card)
        return out

    def _page(self, site, lane: dict, window_tab: str | None = None, token=None) -> list:
        from core.parser.sites.base import BrowserVerificationRequired, SiteUnavailable
        from core.redaction import sanitize_text
        try:
            if not lane["prepared"]:
                with self.http.page_wait(preparing=True):
                    site.preflight()
                lane["prepared"] = True
                if site.disabled_reason:
                    raise SiteUnavailable(site.disabled_reason, transient=False)
            if window_tab is not None:
                pairs = self._through_window(site, lane["page"], window_tab, token)
            elif site.host in self.pages_via_browser:
                pairs = self._browser_pairs(site, lane["page"])
            else:
                with self.http.page_wait():
                    pairs = self._ask(site, lane["page"])
        except Cancelled:
            self._failed(lane, "не ответил вовремя")
            return []
        except SiteUnavailable as exc:
            if isinstance(exc, BrowserVerificationRequired) and site.browser_pass_allowed():
                lane["needs_site_page"] = True
                lane["error"] = (f"{site.label} просит пройти проверку в браузере — «Открыть сайт»: пройдите её "
                                 "в окне сайта (или войдите), граббер продолжит с вашим ключом и входом")
                lane["done"] = True
            elif site.disabled_reason or not exc.transient:    # a key, Cloudflare, a refusal: for good
                lane["error"] = sanitize_text(site.disabled_reason or str(exc))
                lane["done"] = True
            else:
                self._failed(lane, str(exc))
            return []
        except HttpFailure as exc:
            self._failed(lane, f"сеть: {exc.detail}")
            return []
        except Exception as exc:              # a site that answers nonsense must not take the search down
            lane["error"] = sanitize_text(f"{type(exc).__name__}: {exc}")
            lane["done"] = True
            return []
        lane["needs_site_page"] = False
        lane["done"] = False
        lane["error"] = ""
        lane["failures"] = 0
        lane["page"] += 1
        lane["posts"] += len(pairs)
        if not pairs or self.single:              # a link: one answer is all there is
            lane["done"] = True
        out = []
        for post, raw in pairs:
            try:
                out.append(entry(site, post, raw))
            except (TypeError, ValueError, AttributeError) as exc:    # one odd post, not the page
                self._note(f"{site.host}: пост {getattr(post, 'post_id', '?')} пропущен: {exc}")
        return out

    def _through_window(self, site, page: int, tab: str, token) -> list:
        """(v5.44.210) A site that asked for a browser's check: its window (``ui/grab_site_session.py``) — the person
        passes the check there or signs in; the site's cookies of that window go with the program's requests to it from
        now on (:meth:`_use_pass`), and the page is asked of the site's API again — with the person's key.  When the
        API still answers the program with the check (Cloudflare looks at more than cookies), the page of the API is
        asked by the window's browser itself (:meth:`_browser_page`) — with the key too."""
        from core.parser.sites.base import BrowserVerificationRequired
        passed = self._window_pass(site, tab, token)
        self._use_pass(site, passed)
        try:
            with self.http.page_wait():
                return self._ask(site, page)
        except BrowserVerificationRequired:
            rows = self._browser_page(site, page)
        self.pages_via_browser.add(site.host)
        return [(post, row) for row in rows if (post := site.parse(row)) is not None]

    def _browser_pairs(self, site, page: int) -> list:
        """The next page of a site whose API lets in only the window's browser (:meth:`_through_window`); refused
        (the pass expired) — the site asks for its check again, its window is offered again."""
        from core.parser.sites.base import BrowserVerificationRequired, SiteUnavailable
        try:
            rows = self._browser_page(site, page)
        except SiteUnavailable as exc:
            self.pages_via_browser.discard(site.host)
            raise BrowserVerificationRequired(str(exc), transient=False) from exc
        return [(post, row) for row in rows if (post := site.parse(row)) is not None]

    def _window_pass(self, site, tab: str, token) -> dict:
        """The site's window asked for its pass: {"cookies": the site's, "agent": the browser's, "url"}."""
        from core.parser.sites.base import SiteUnavailable
        from webui import service
        box: dict = {}
        status = service.call_window(
            "grab_site_window", {"box": box, "tab": tab, "search_id": self.id, "host": site.host, "origin": site.root,
                                 "start": site.browser_page_path(self.query), "login": site.login_page(),
                                 "label": site.label, "still_check": site.browser_check, "wait": WINDOW_WAIT,
                                 "stopped": lambda: self._closed.is_set() or self._site_page_token is not token},
            wait=4, finish_wait=WINDOW_WAIT + 15)
        if self._closed.is_set():
            raise Cancelled()
        if status != "done" or not isinstance(box.get("cookies"), list):
            raise SiteUnavailable(box.get("error") or f"Окно {site.label} не ответило", transient=False)
        return box

    def _use_pass(self, site, passed: dict) -> None:
        """What the window got from the site goes with the program's requests to it: its cookies — with those kept for
        the site before (a sign-in given by the person's own browser stays) — and the browser's User-Agent (a check ties
        its pass to it), kept by ``core.domain_credentials`` for the site's host as a browser's sign-in is kept."""
        import sqlite3
        from core import site_browser
        from core.domain_credentials import load_domain_cookie_record, store_domain_credentials

        def key(cookie: dict) -> tuple:
            return str(cookie.get("domain") or "").lower().lstrip("."), cookie.get("path") or "/", cookie.get("name")
        cookies = site.window_cookies([c for c in passed.get("cookies") or [] if isinstance(c, dict)])
        if cookies:
            try:
                before = load_domain_cookie_record(self.settings, site.host) or {}
                merged = {key(c): c for c in before.get("cookies") or [] if isinstance(c, dict)}
                merged.update({key(c): c for c in cookies})
                store_domain_credentials(self.settings, domain=site.host, cookies=list(merged.values()),
                                         user_agent=str(passed.get("agent") or before.get("user_agent") or ""))
            except ValueError as exc:        # none the program can use (expired, another site's)
                self._note(f"{site.label}: вход окна сайта не сохранён ({exc})")
            except (sqlite3.Error, OSError) as exc:
                self._note(f"{site.label}: вход окна сайта не сохранён ({type(exc).__name__})")
        self.http.renew_cookies(site.host)
        site.enable_again()
        site_browser.use_window_for([site.host])

    def _browser_page(self, site, page: int) -> list:
        """The page of the site's API asked by the program window's browser (its cookies, its connection — the pass the
        person got in the site's window) with the person's key (``Site.browser_auth_header`` or in the address); a
        site whose search has no such page (``Site.browser_search_path``) — said in words."""
        import json
        from core import site_browser
        from core.parser.sites.base import SiteUnavailable
        limit = min(site.tag_page_max, self.per_site)
        path = site.browser_search_path(self.query, page, limit)
        if path is None:
            raise SiteUnavailable(f"{site.label} всё ещё не пускает программу после проверки — нажмите «Открыть сайт» "
                                  "ещё раз или обновите вход через расширение Companion", transient=False)
        url, referer = site.root + path, site.root + "/"
        headers = site.browser_auth_header()
        try:
            status, data, _ctype = site_browser.fetch_bytes(url, referer, BROWSER_PAGE_MAX, headers=headers)
            if headers and status in (401, 403):     # e.g. the person's sign-in cookie with the key: without the key
                status, data, _ctype = site_browser.fetch_bytes(url, referer, BROWSER_PAGE_MAX)
        except site_browser.BrowserError as exc:
            raise SiteUnavailable(f"{site.label}: {exc}", transient=False) from exc
        if not 200 <= status < 300:
            raise SiteUnavailable(f"{site.label} не отдал страницу поиска и браузеру окна (HTTP {status or '—'})",
                                  transient=False)
        try:
            rows = _window_rows(site, json.loads(data.decode("utf-8")), limit)
        except (ValueError, UnicodeDecodeError, RecursionError):
            rows = None
        if rows is None:
            raise SiteUnavailable(f"{site.label} ответил браузеру окна не списком постов — пройдите проверку в окне "
                                  "сайта ещё раз", transient=False)
        return rows

    def _ask(self, site, page: int) -> list:
        """A page of the site's tag search; for a link on a site without one (rule34.us) — its post's page, or the
        post the site finds by the file's MD5."""
        if self.single and not getattr(site, "can_search_tags", False):
            from core.grabber.link import raw_of
            post = None
            if not page and self.query.startswith("id:"):
                return site.fetch_link_posts(self.query[3:])
            elif not page and self.query.startswith("md5:"):     # a file's address: the site's own MD5 lookup
                post = site.search_md5(self.query[4:])
            return [(post, raw_of(post))] if post is not None else []
        return site.search_tags(self.query, page, self.per_site)

    @staticmethod
    def _failed(lane: dict, message: str) -> None:
        """A page the site did not give (network, limit, a server error): the next «Ещё» asks
        again — but after :data:`GIVE_UP_AFTER` in a row the site is left out of this search, or
        every «Ещё» would wait for it."""
        from core.redaction import sanitize_text
        lane["failures"] += 1
        lane["error"] = sanitize_text(message)
        if lane["failures"] >= GIVE_UP_AFTER:
            lane["done"] = True
            lane["error"] += " — не отвечает, в этом поиске пропущен"

    def blocked_tags(self, card: dict) -> list:
        """The card's tags that are in the grabber's blocklist (such a post is never downloaded)."""
        return sorted(self.blocklist & {t.lower() for t in tags_of(card)}) if self.blocklist else []

    def _blocked(self, card: dict) -> bool:
        return bool(self.blocked_tags(card))

    def _why_not_shown(self, card: dict) -> str:
        if self.single:                       # the person gave this post: shown, its marks say the rest
            return ""
        if self._blocked(card):
            return "blocked"
        if self.hidden and is_hidden(card, self.hidden):
            return "hidden"
        if self.hide_owned and card.get("owned") in (OWNED_FILE, OWNED_POST):
            return "owned"
        return ""

    # ── what the page asks about ────────────────────────────────────────────
    def card(self, key: str) -> dict | None:
        self.used = time.time()
        card = self.by_key.get(str(key or ""))
        return card if card is not None and card["key"] in self._shown else None

    def site(self, host: str):
        return next((s for s in self.sites if s.host == host), None)

    def hide(self, keys: list) -> int:
        """«Скрыть в граббере»: remembered for good (shared with the browser extension)."""
        from core.grabber.cards import identities
        from core.grabber_exclusions import add_exclusion, compact_identities
        done = 0
        with self.lock:                       # not while «Ещё» adds cards
            for key in keys:
                card = self.card(key)
                if card is None:
                    continue
                add_exclusion(self.settings, identities(card), reason="manual", query=self.query,
                              site=card["entries"][0]["site"])
                self.hidden.update(f"{typ}:{value}" for typ, value in compact_identities(identities(card)))
                self._shown.discard(card["key"])
                self.cards = [c for c in self.cards if c["key"] != card["key"]]
                done += 1
        return done

    def refresh_owned(self) -> None:
        """After a download: the marks of the shown cards again."""
        with self.lock:
            mark_owned(self.settings, self.cards)

    def keep_only(self, keys) -> None:
        """Forget every card but ``keys`` (a search kept for a few of its cards — the parts of a сборка,
        ``core/set_remote.py``: the rest of its answers is not held in memory)."""
        keep = set(keys)
        with self.lock:
            self.cards = [c for c in self.cards if c["key"] in keep]
            self.by_key = {k: c for k, c in self.by_key.items() if k in keep}
            self._shown &= keep

    def state(self) -> dict:
        from webui import service
        with self.lock:
            return {"id": self.id, "query": self.query, "more": self.has_more and not self._pending,
                    "shown": len(self.cards), "link": self.single,
                    "skipped": dict(self.skipped), "pending": [self.lanes[host]["label"] for host in self._pending],
                    "sites": {host: {**{k: lane[k] for k in ("label", "posts", "done", "error")},
                                     "can_open_in_app": lane["needs_site_page"] and service.bridge() is not None,
                                     "in_window": host == self._in_window and host in self._pending,
                                     "pending": host in self._pending,
                                     "can_retry": bool(lane["error"] and self.site(host).can_search_tags)} for host, lane in self.lanes.items()}}

    def close(self) -> None:
        with self.lock:
            self._closed.set()
            self._pending.clear()
            self._site_page_future = None
            self._site_page_token = None
            self._in_window = None
            self._pool.shutdown(wait=False, cancel_futures=True)
        self.http.close_all()

    def _clean_if_closed(self, _future) -> None:
        if self._closed.is_set():
            self.http.close_all()


class _GrabberHttp(HttpClient):
    """The parser's client with fewer tries and a deadline for each site's turn."""
    attempts = ATTEMPTS

    def __init__(self, settings: dict, *, log, interactive: bool, stopped):
        self._interactive = interactive
        self._outside_cancel = None
        self._stopped = stopped
        super().__init__(settings, log=log, cancel_check=self._cancelled)

    def _cancelled(self) -> bool:
        deadline = getattr(self._local, "grab_page_deadline", None)
        return self._stopped() or (deadline is not None and time.monotonic() >= deadline) or bool(
            self._outside_cancel and self._outside_cancel())

    @contextmanager
    def page_wait(self, *, preparing: bool = False):
        """Limit just this worker's result-page requests. Preview and card requests keep their own timeouts."""
        if not self._interactive:
            yield
            return
        self._local.grab_page_deadline = time.monotonic() + (PREPARE_WAIT if preparing else PAGE_WAIT)
        self._local.grab_preparing = preparing
        try:
            yield
        finally:
            self._local.grab_page_deadline = None
            self._local.grab_preparing = False

    def hurry(self, timeout: tuple, attempts: int, over) -> None:
        """A question a page shown already waits for (``core/set_remote.py``, v5.44.152): shorter waits for the site,
        ``attempts`` tries of a request, and once ``over()`` — nothing more is sent, the request waiting for its turn at
        the site (the program's throttle, a pause the site asked for) gives up."""
        self.timeout = (float(timeout[0]), float(timeout[1]))
        self.attempts = max(1, int(attempts))
        self._outside_cancel = over

    def request(self, method, url, **kwargs):
        kwargs["attempts"] = min(int(kwargs.get("attempts", 3) or 3), self.attempts)
        deadline = getattr(self._local, "grab_page_deadline", None)
        if deadline is None:
            return super().request(method, url, **kwargs)
        remaining = max(0.1, deadline - time.monotonic())
        if kwargs.get("timeout") is None:
            kwargs["timeout"] = tuple(min(value, remaining) for value in self.timeout)
        try:
            return super().request(method, url, **kwargs)
        except Cancelled as exc:
            if not self._local.grab_preparing:
                raise
            # The optional profile and engine probes handle a missing HTTP answer while building the site list.
            from core.parser.util import host_of
            raise HttpFailure(host_of(url), "не ответил вовремя") from exc


# ── searches kept for the page ─────────────────────────────────────────────
def open_search(settings: dict, query: str, hosts: list | None = None, **kwargs) -> GrabberSearch:
    search = GrabberSearch(settings, query, hosts, interactive=True, **kwargs)
    with _LOCK:
        _SEARCHES[search.id] = search
        _drop_old()
    return search


def open_link(settings: dict, url: str) -> GrabberSearch:
    """A search of the one post at ``url`` (``core.grabber.link``); LinkError when the address cannot be one."""
    from core.grabber.link import LinkError, parse
    host, query, servers = parse(url)
    search = GrabberSearch(settings, query, link=(host, servers), interactive=True)
    if not search.sites:
        search.close()
        raise LinkError(f"С сайта {host} «Галерея (booru)» брать не умеет: только с booru-сайтов (Danbooru, Gelbooru, "
                        "rule34, e621, Moebooru, rule34.us…). Свой booru-сайт можно добавить: «Настройки → Парсер и "
                        "сайты».")
    reason = search.sites[0].disabled_reason
    if reason:
        search.close()
        raise LinkError(f"{reason} — впишите это: «Настройки → Парсер и сайты»")
    with _LOCK:
        _SEARCHES[search.id] = search
        _drop_old()
    return search


def get(search_id: str) -> GrabberSearch | None:
    with _LOCK:
        search = _SEARCHES.get(str(search_id or ""))
        if search is not None:
            _SEARCHES.move_to_end(search.id)
            search.used = time.time()
        return search


def _drop_old() -> None:
    now = time.time()
    for sid in [sid for sid, s in _SEARCHES.items() if now - s.used > SEARCH_TTL]:
        _SEARCHES.pop(sid).close()
    while len(_SEARCHES) > KEEP_SEARCHES:
        _sid, old = _SEARCHES.popitem(last=False)
        old.close()


def _close_searches() -> None:
    with _LOCK:
        searches = list(_SEARCHES.values())
        _SEARCHES.clear()
    for search in searches:
        search.close()


shutdown.register("grabber searches", _close_searches)
