"""(v5.44.221) The program's MCP server: an AI app reads what the program holds, as text, and asks it questions.

The owner (25.11.2026): «добавить mcp для ии как локальной так и обычной что бы она могла читать все что есть в
программе текстом и с возможностью запросов к содержимому если надо»; then, to the questions asked: actions — a
setting; any AI app; what an AI sees — a setting; pictures — when the AI asks for one (it looks first by text).

MCP (Model Context Protocol) is JSON-RPC 2.0.  Two ways in, both answered by one :class:`Dispatcher`:

* **HTTP** («Streamable HTTP», the endpoint ``/mcp``) — served by the program itself (:func:`apply` starts, restarts
  and stops it as «Настройки → ИИ (MCP)» say), on ``127.0.0.1`` only, every request with ``Authorization: Bearer
  <the key of the settings>``; a request from a page of another site (its ``Origin``, a ``Host`` not of this computer)
  is refused — a page in a browser cannot reach it.  A POST answers with one JSON object; there is no SSE stream (a GET
  — 405, as the protocol allows), no session.
* **stdio** — ``mcp_stdio.py`` beside ``app.py`` (the AI app starts it; Claude's app knows no other way to a server on
  this computer): one JSON message a line.  It hands each line to the program's HTTP endpoint; with the program not
  running it answers itself (:func:`main_stdio`, ``local``): reading only, never an action.

What an AI may read and do is the settings' (:class:`Policy`): each part of the program (``SECTIONS``) on or off,
the mode «SFW / Всё / NSFW» (``mcp_mode``: «как в программе» — the program's switch at the moment of the question),
free questions to the base (``mcp_sql``), pictures (``mcp_pictures``), actions (``mcp_actions``).  The gallery is
the adult part of the program: in «SFW» it is hidden from the AI as from the pages, and so are the base's questions.
The tools themselves — ``core/mcp_tools.py``.  Every text that leaves — through ``core.redaction.sanitize_text``
(rule 14); the key is never written anywhere but the settings, and shown on the page only when asked for.

(v5.44.223) **Links to the program.**  The owner: can a picture be shown in the chat, not only looked at by the AI?
A model writes text only; what it can put in the chat is a link.  So every card, manga, manhwa, chapter and series an
AI is told of comes with ``link`` (:func:`link`) — ``http://127.0.0.1:<this port>/show/<kind>/<id>`` — and a click on
it opens that item in the program's window (``webui.service.call_window("open_path")``; the program in a browser —
the browser goes to that page).  ``/show/`` asks no key — the browser the owner clicks in has none: it gives no data
of the library, only «открыто в окне программы», takes only a top-level visit (``Sec-Fetch-Dest: document``) of this
computer (the ``Host`` check), and opens only the pages of :data:`SHOW` — another site's page can at most make the
window show a card.  The port is the settings' (``mcp_port``), the same every run; the program's own pages change their
port and need their key — so the links are this server's.
"""
from __future__ import annotations

import hmac
import html
import json
import logging
import re
import secrets
import sys
import threading
from dataclasses import dataclass
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Callable
from urllib.parse import parse_qs, urlsplit

_LOG = logging.getLogger("local_booru.mcp")

# (v5.44.223) /show/<kind>/<id>[?p=N] → the program's page; a page number — the reader at it
SHOW = {"card": (r"\d{1,12}", "/post/{id}", "/post/{id}"),
        "manga": (r"[0-9a-f]{12}", "/manga/g/{id}", "/manga/r/{id}?p={p}"),
        "manhwa": (r"[0-9a-f]{12}", "/manhwa/t/{id}", "/manhwa/t/{id}"),
        "chapter": (r"[0-9a-f]{12}", "/manhwa/r/{id}", "/manhwa/r/{id}?p={p}"),
        "video": (r"[0-9a-f]{12}", "/videos/s/{id}", "/videos/s/{id}")}
PROGRAM_PAGES = re.compile(r"/post/\d{1,12}|/manga/[gr]/[0-9a-f]{12}(\?p=\d{1,6})?|/manhwa/t/[0-9a-f]{12}"
                           r"|/manhwa/r/[0-9a-f]{12}(\?p=\d{1,6})?|/videos/s/[0-9a-f]{12}")

PROTOCOLS = ("2025-11-25", "2025-06-18", "2025-03-26", "2024-11-05")   # the newest first
NAME = "local-booru"
DEFAULT_PORT = 47735
PATH = "/mcp"
HOST = "127.0.0.1"
MAX_BODY = 1024 * 1024
SECTIONS = ("gallery", "video", "manga", "manhwa", "downloads", "journal")
SECTION_NAMES = {"gallery": "Галерея", "video": "Видео", "manga": "Манга", "manhwa": "Манхва",
                 "downloads": "Загрузки", "journal": "Журнал программы"}
MODES = ("program", "sfw", "all", "nsfw")
DEFAULTS = {"mcp_enabled": False, "mcp_port": DEFAULT_PORT, "mcp_token": "", "mcp_mode": "program",
            "mcp_gallery": True, "mcp_video": True, "mcp_manga": True, "mcp_manhwa": True, "mcp_downloads": True,
            "mcp_journal": True, "mcp_sql": False, "mcp_pictures": True, "mcp_actions": False}
INSTRUCTIONS = (
    "Local Booru is the owner's local media program: a booru-style gallery of pictures and videos with tags from "
    "booru sites, a video library of series with episodes and voice-overs, manga and manhwa libraries, downloads. "
    "Start with library_overview: it says which parts are open to you and how to search. Search and read by text "
    "first; ask for a picture (show_picture) only when looking at it helps. Answer the owner in his language. "
    "Cards, manga, manhwa and series come with a link: a click on it opens that item in the owner's Local Booru — "
    "give it to him as a Markdown link when he wants to see it (it works on his computer while the program runs).")


@dataclass(frozen=True)
class Policy:
    """What an AI may read and do now."""
    mode: str                        # "sfw", "all" or "nsfw"
    sections: frozenset
    sql: bool
    pictures: bool
    actions: bool
    local: bool = False              # answered without the program (stdio): reading only

    def has(self, section: str) -> bool:
        return section in self.sections


def setting(settings: dict, key: str):
    value = (settings or {}).get(key)
    return DEFAULTS[key] if value is None else value


def policy(settings: dict, *, local: bool = False) -> Policy:
    mode = str(setting(settings, "mcp_mode") or "program")
    if mode == "program":
        try:
            from webui import content_mode
            mode = content_mode.mode(phone=False)
        except (ImportError, OSError, ValueError) as exc:     # the looks not read: the safest
            _LOG.info("MCP: the program's mode not read: %s", exc)
            mode = "sfw"
    if mode not in ("sfw", "all", "nsfw"):
        mode = "sfw"
    sections = {s for s in SECTIONS if bool(setting(settings, f"mcp_{s}"))}
    if mode == "sfw":
        sections.discard("gallery")                 # the gallery's world is hidden in «SFW», as from the pages
    gallery = "gallery" in sections
    return Policy(mode=mode, sections=frozenset(sections), sql=bool(setting(settings, "mcp_sql")) and gallery,
                  pictures=bool(setting(settings, "mcp_pictures")),
                  actions=bool(setting(settings, "mcp_actions")) and gallery and not local, local=local)


def new_token() -> str:
    return secrets.token_urlsafe(24)


def port_of(settings: dict) -> int:
    try:
        port = int(setting(settings, "mcp_port") or DEFAULT_PORT)
    except (TypeError, ValueError):
        port = DEFAULT_PORT
    return port if 1024 <= port <= 65535 else DEFAULT_PORT


# ── JSON-RPC ────────────────────────────────────────────────────────────────────────────────────────────────────────
class Dispatcher:
    """Answers MCP messages: ``settings_of()`` — the settings now (read at every message: a change of «Настройки»
    holds from the next question)."""

    def __init__(self, settings_of: Callable[[], dict], *, local: bool = False):
        self.settings_of = settings_of
        self.local = local

    def handle(self, message) -> dict | list | None:
        if isinstance(message, list):                # a batch (2025-03-26): the answers of its requests
            answers = [a for a in (self._one(m) for m in message) if a is not None]
            return answers or None
        return self._one(message)

    def _one(self, message) -> dict | None:
        if not isinstance(message, dict) or message.get("jsonrpc") != "2.0":
            return _error(None, -32600, "Invalid Request")
        ident = message.get("id")
        method = message.get("method")
        if not isinstance(method, str):
            return None                               # an answer of the client (we ask nothing): nothing to say
        if "id" not in message:
            return None                               # a notification
        params = message.get("params") if isinstance(message.get("params"), dict) else {}
        try:
            return {"jsonrpc": "2.0", "id": ident, "result": self._call(method, params)}
        except _RpcError as exc:
            return _error(ident, exc.code, exc.message)
        except Exception as exc:  # noqa: BLE001 - one question that fails is told, the server goes on
            from core.redaction import sanitize_text
            _LOG.warning("MCP: %s failed: %s: %s", method, type(exc).__name__, sanitize_text(exc))
            return _error(ident, -32603, sanitize_text(f"{type(exc).__name__}: {exc}")[:500])

    def _call(self, method: str, params: dict):
        if method == "initialize":
            asked = str(params.get("protocolVersion") or "")
            from core.version import VERSION
            return {"protocolVersion": asked if asked in PROTOCOLS else PROTOCOLS[0],
                    "capabilities": {"tools": {"listChanged": False}},
                    "serverInfo": {"name": NAME, "title": "Local Booru", "version": VERSION},
                    "instructions": INSTRUCTIONS}
        if method == "ping":
            return {}
        if method in ("resources/list", "resources/templates/list", "prompts/list"):
            return {{"resources/list": "resources", "resources/templates/list": "resourceTemplates",
                     "prompts/list": "prompts"}[method]: []}
        if method == "logging/setLevel":
            return {}
        settings = self.settings_of() or {}
        if method == "tools/list":
            if not bool(setting(settings, "mcp_enabled")):
                return {"tools": []}
            from core import mcp_tools
            return {"tools": mcp_tools.listed(policy(settings, local=self.local))}
        if method == "tools/call":
            if not bool(setting(settings, "mcp_enabled")):
                raise _RpcError(-32002, "MCP выключен в настройках Local Booru (Настройки → ИИ (MCP))")
            from core import mcp_tools
            name = str(params.get("name") or "")
            arguments = params.get("arguments") if isinstance(params.get("arguments"), dict) else {}
            rules = policy(settings, local=self.local)
            if not mcp_tools.allowed(name, rules):
                raise _RpcError(-32602, f"Unknown or closed tool: {name}")
            _LOG.info("MCP: %s", name)
            return mcp_tools.call(name, arguments, settings, rules)
        raise _RpcError(-32601, f"Method not found: {method}")


class _RpcError(Exception):
    def __init__(self, code: int, message: str):
        super().__init__(message)
        self.code, self.message = code, message


def _error(ident, code: int, message: str) -> dict:
    return {"jsonrpc": "2.0", "id": ident, "error": {"code": code, "message": message}}


# ── links to the program (v5.44.223) ─────────────────────────────────────────────────────────────────────────────────
def show_target(path: str, query: str = "") -> str:
    """The program's page a ``/show/…`` address names — "" when it names none of :data:`SHOW`."""
    parts = path.strip("/").split("/")
    if len(parts) != 3 or parts[0] != "show" or parts[1] not in SHOW:
        return ""
    pattern, plain, at_page = SHOW[parts[1]]
    if not re.fullmatch(pattern, parts[2]):
        return ""
    page = (parse_qs(query).get("p") or [""])[0]
    if page.isdigit() and 1 <= int(page) <= 999999:
        target = at_page.format(id=parts[2], p=int(page))
    else:
        target = plain.format(id=parts[2])
    return target if PROGRAM_PAGES.fullmatch(target) else ""


def link(kind: str, ident, page: int | None = None) -> str:
    """The address that opens an item in the owner's program — "" when this server is not running here (the stdio
    answering without the program: nothing to open it in)."""
    port = running().get("port")
    if not port or kind not in SHOW:
        return ""
    address = f"http://{HOST}:{port}/show/{kind}/{ident}" + (f"?p={int(page)}" if page else "")
    return address if show_target(urlsplit(address).path, urlsplit(address).query) else ""


def _open_in_program(target: str) -> tuple[int, str, str]:
    """``target`` (a page of :data:`PROGRAM_PAGES`) shown to the owner: (status, words for the browser, where to go
    instead — the program's page itself when it runs in a browser)."""
    try:
        from webui import service
    except ImportError:
        return 503, "Local Booru не запущена.", ""
    answer = service.call_window("open_path", {"path": target}, wait=5.0, finish_wait=5.0)
    if answer == "done":
        return 200, "Открыто в окне Local Booru. Эту вкладку можно закрыть.", ""
    server = service.running()
    if answer == "no_window" and server is not None and getattr(server, "base_url", ""):
        return 303, "", server.base_url + target
    if answer == "no_window":
        return 503, "Окно Local Booru не открыто: запустите программу и нажмите ссылку ещё раз.", ""
    return 504, "Окно Local Booru не ответило — нажмите ссылку ещё раз.", ""


def _words_page(text: str) -> bytes:
    return ("<!doctype html><meta charset=utf-8><title>Local Booru</title><style>body{font:16px system-ui,sans-serif;"
            "background:#111;color:#ddd;display:flex;align-items:center;justify-content:center;height:90vh}</style>"
            f"<p>{html.escape(text)}</p>").encode("utf-8")


# ── HTTP ─────────────────────────────────────────────────────────────────────────────────────────────────────────────
def _local_host(host: str) -> bool:
    return host in ("127.0.0.1", "localhost", "::1", "[::1]")


class _Handler(BaseHTTPRequestHandler):
    server_version = "LocalBooruMCP/1.0"
    protocol_version = "HTTP/1.1"

    def log_message(self, fmt: str, *args) -> None:  # the program's journal has the tools asked; not each request
        _LOG.debug("MCP http: " + fmt, *args)

    def _send(self, status: int, payload=None, *, headers: dict | None = None) -> None:
        body = b"" if payload is None else json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        if payload is not None:
            self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        if status not in (200, 202):
            # a request refused may have left its body unread: the connection ends, the body is never taken for
            # the next request
            self.send_header("Connection", "close")
            self.close_connection = True
        for key, value in (headers or {}).items():
            self.send_header(key, value)
        self.end_headers()
        if body:
            self.wfile.write(body)

    def _foreign(self) -> bool:
        """A request of a page of another site (DNS rebinding, its ``Origin``) — sent 403."""
        host = urlsplit("//" + str(self.headers.get("Host") or "")).hostname or ""
        origin = str(self.headers.get("Origin") or "").strip()
        if not _local_host(host) or (origin and origin != "null" and not _local_host(urlsplit(origin).hostname or "")):
            self._send(403, {"error": "forbidden"})       # a page of another site (DNS rebinding) never reaches it
            return True
        return False

    def _show(self) -> None:
        """(v5.44.223) GET /show/<kind>/<id>: the item opened in the program; the browser is told so, nothing else."""
        dest = str(self.headers.get("Sec-Fetch-Dest") or "document").lower()
        mode = str(self.headers.get("Sec-Fetch-Mode") or "navigate").lower()
        url = urlsplit(self.path)
        target = show_target(url.path, url.query)
        if dest != "document" or mode != "navigate":    # a picture, a script, a frame of another page: not a click
            status, words, there = 403, "Эта ссылка открывается только переходом по ней.", ""
        elif not target:
            status, words, there = 404, "Такой ссылки у Local Booru нет.", ""
        else:
            status, words, there = _open_in_program(target)
        body = b"" if there else _words_page(words)
        self.send_response(status)
        if there:
            self.send_header("Location", there)
        else:
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Security-Policy", "default-src 'none'; style-src 'unsafe-inline'")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.end_headers()
        if body and self.command != "HEAD":
            self.wfile.write(body)

    def _refused(self) -> bool:
        """A request this server does not answer (sent: 403 / 401 / 404); False — go on."""
        server = self.server
        if self._foreign():
            return True
        if urlsplit(self.path).path.rstrip("/") != PATH:
            self._send(404, {"error": "not found"})
            return True
        settings = server.settings_of() or {}
        token = str(setting(settings, "mcp_token") or "")
        given = str(self.headers.get("Authorization") or "")
        given = given[7:].strip() if given.lower().startswith("bearer ") else ""
        if not token or not hmac.compare_digest(given.encode(), token.encode()):
            self._send(401, {"error": "unauthorized"}, headers={"WWW-Authenticate": 'Bearer realm="local-booru"'})
            return True
        return False

    def do_GET(self) -> None:  # noqa: N802 - no SSE stream: allowed by the protocol
        if urlsplit(self.path).path.startswith("/show/"):
            if not self._foreign():
                self._show()
            return
        if not self._refused():
            self._send(405, {"error": "method not allowed"}, headers={"Allow": "POST"})

    def do_DELETE(self) -> None:  # noqa: N802 - no sessions to end
        if not self._refused():
            self._send(405, {"error": "method not allowed"}, headers={"Allow": "POST"})

    def do_POST(self) -> None:  # noqa: N802
        if self._refused():
            return
        version = str(self.headers.get("MCP-Protocol-Version") or "")
        if version and version not in PROTOCOLS:
            self._send(400, _error(None, -32600, f"Unsupported MCP-Protocol-Version: {version}"))
            return
        try:
            size = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            size = -1
        if not 0 < size <= MAX_BODY:
            self._send(400, _error(None, -32600, "Invalid Request"))
            return
        try:
            message = json.loads(self.rfile.read(size).decode("utf-8"))
        except (UnicodeDecodeError, ValueError):
            self._send(400, _error(None, -32700, "Parse error"))
            return
        answer = self.server.dispatcher.handle(message)
        if answer is None:
            self._send(202)
        else:
            self._send(200, answer)


class _Server(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = False

    def __init__(self, port: int, settings_of: Callable[[], dict]):
        super().__init__((HOST, port), _Handler)
        self.settings_of = settings_of
        self.dispatcher = Dispatcher(settings_of)


_RUNNING: dict = {}                  # "server", "thread", "port"
_RUN_LOCK = threading.Lock()


def _program_settings() -> dict:
    """The settings the program works with now (the window's), else the file's."""
    try:
        from webui import service
        server = service.running()
        if server is not None:
            return server.settings()
    except ImportError:
        pass
    from core.settings import load_settings
    return load_settings() or {}


def running() -> dict:
    """{"port": …} of the server running, {} — none."""
    with _RUN_LOCK:
        return {"port": _RUNNING["port"]} if _RUNNING else {}


def apply(settings: dict | None = None, *, settings_of: Callable[[], dict] | None = None) -> str:
    """The HTTP server as the settings say: started, restarted on another port, stopped.  "" — as asked; else why
    not (the port taken)."""
    settings = dict(settings if settings is not None else _program_settings())
    wanted = bool(setting(settings, "mcp_enabled")) and bool(setting(settings, "mcp_token"))
    port = port_of(settings)
    with _RUN_LOCK:
        if _RUNNING and (not wanted or _RUNNING["port"] != port):
            _stop_locked()
        if not wanted or _RUNNING:
            return ""
        try:
            server = _Server(port, settings_of or _program_settings)
        except OSError as exc:
            _LOG.warning("MCP: port %s not opened: %s", port, exc)
            return f"порт {port} занят другой программой — укажите другой"
        thread = threading.Thread(target=server.serve_forever, name="mcp-server", daemon=True)
        thread.start()
        _RUNNING.update(server=server, thread=thread, port=port)
        _LOG.info("MCP: http://%s:%s%s", HOST, port, PATH)
        return ""


def stop() -> None:
    with _RUN_LOCK:
        _stop_locked()


def _stop_locked() -> None:
    server = _RUNNING.pop("server", None)
    _RUNNING.clear()
    if server is not None:
        try:
            server.shutdown()
            server.server_close()
        except OSError as exc:
            _LOG.info("MCP: the server not closed cleanly: %s", exc)


# ── stdio ────────────────────────────────────────────────────────────────────────────────────────────────────────────
_GONE = object()
SETTINGS_FRESH = 5.0                 # seconds the settings read by mcp_stdio.py are taken as they are
PROGRAM_RETRY = 20.0                 # seconds before mcp_stdio.py asks the program again once it did not answer


def _ask_program(message, settings: dict):
    """The message to the program's HTTP endpoint: its answer (None — a notification taken); ``_GONE`` — the program
    does not answer there (not running, MCP off, another key)."""
    import urllib.error
    import urllib.request
    token = str(setting(settings, "mcp_token") or "")
    if not token or not bool(setting(settings, "mcp_enabled")):
        return _GONE
    request = urllib.request.Request(
        f"http://{HOST}:{port_of(settings)}{PATH}", data=json.dumps(message).encode("utf-8"), method="POST",
        headers={"Content-Type": "application/json", "Accept": "application/json, text/event-stream",
                 "Authorization": f"Bearer {token}"})
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))      # never through a proxy of the system
    try:
        with opener.open(request, timeout=120) as reply:
            body = reply.read()
            return json.loads(body.decode("utf-8")) if reply.status == 200 and body else None
    except (urllib.error.URLError, OSError, ValueError) as exc:
        if isinstance(exc, urllib.error.HTTPError) and exc.code not in (401, 403, 404):
            try:
                return json.loads(exc.read().decode("utf-8"))
            except (OSError, ValueError):
                return _GONE
        return _GONE


def main_stdio(stdin=None, stdout=None) -> int:
    """``mcp_stdio.py``: the lines of the AI app to the program (or answered here when it is not running)."""
    out = stdout or sys.stdout.buffer
    if stdout is None:
        sys.stdout = sys.stderr                        # nothing but MCP messages on the real stdout
    source = stdin or sys.stdin.buffer
    logging.basicConfig(level=logging.WARNING, stream=sys.stderr)
    import time
    from core.settings import load_settings
    kept = {"at": -1e9, "settings": {}, "gone_until": -1e9}

    def settings_now() -> dict:                       # read again at most every few seconds
        if time.monotonic() - kept["at"] > SETTINGS_FRESH:
            kept.update(at=time.monotonic(), settings=load_settings() or {})
        return kept["settings"]
    local = Dispatcher(settings_now, local=True)
    for raw in source:
        line = raw.strip()
        if not line:
            continue
        try:
            message = json.loads(line.decode("utf-8") if isinstance(line, bytes) else line)
        except (UnicodeDecodeError, ValueError):
            answer = _error(None, -32700, "Parse error")
        else:
            # the program not answering is remembered a while: on Windows a refused connection to this computer
            # takes about two seconds — every question of an AI waited for it (the virtual machine: tools/list 4 s)
            answer = _GONE
            if time.monotonic() >= kept["gone_until"]:
                answer = _ask_program(message, settings_now())
                if answer is _GONE:
                    kept["gone_until"] = time.monotonic() + PROGRAM_RETRY
            if answer is _GONE:
                answer = local.handle(message)
        if answer is not None:
            data = json.dumps(answer, ensure_ascii=False).encode("utf-8") + b"\n"
            out.write(data)
            out.flush()
    return 0
