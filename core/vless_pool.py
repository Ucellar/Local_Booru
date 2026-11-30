"""(v5.44.218) The owner's VLESS subscription: the program's own way out through his servers, country by country, when
a site of video answers «недоступно в вашем регионе».

The owner (25.11.2026), his VPN in Finland and Alloha refusing it: «vless должна брать и пробовать страны и разные
туннели сама не затрагивая основной пк исключительно трогая прогу».  So:

* the subscription is one link in «Настройки → Скачивание» (``SETTING``, sealed like the VLESS profiles of
  ``core.booru_route``: DPAPI of the Windows user — the link is a key, never in a page, a log or a profile);
* its servers (``servers``) are read from it (base64 or plain lines of ``vless://``) — at most every ``REFRESH``; an
  answer that does not come keeps the list read before; a server Xray is not given here (``booru_route.outbound``:
  TCP or WebSocket, TLS or REALITY) is left out;
* a server is used through Xray of this computer (``xray``: v2RayTun's, or the one «Скачать Xray» put beside the
  program's data, ``XRAY_HOME``) — a process of its own on 127.0.0.1, killed with the program (``_start``); nothing
  else on the computer goes through it, the system's VPN and its routes stay as they are;
* its exit is measured, not believed (the subscription's names lie: «🇷🇺 LTE обход» goes out in Germany —
  the virtual machine, 25.11.2026): ``exit_country`` asks an address service through it, once in ``EXIT_TTL``;
* for a refusal of a region (``core.video_embed_http.RegionAttempt``) the servers are tried in ``order``: the one that
  opened this site before, then exits in Russia, then the countries near it (``PREFER``), then the others — never an
  exit whose country was already refused for that source; at most ``TRIES`` servers for one source.

(v5.44.219) The same servers carry «Соединение парсера и загрузок» («При сбое связи», «Через свой сервер») when no
VLESS of his own server and no port of a client is given (``core.booru_route._through_subscription``): the server that
carried the site lately first, then the ones that answered, then the subscription's order (``connection_order``); one
that did not carry this site — last for it a while (``failed``).  No country here: a connection is not a refusal of a
region.

Nothing here runs without the link: ``configured`` is False and the refusal is told as before.
"""
from __future__ import annotations

import atexit
import base64
import hashlib
import json
import logging
import os
import socket
import subprocess
import tempfile
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import unquote, urlsplit

_LOG = logging.getLogger("local_booru.vless")

SETTING = "vless_subscription"
REFRESH = 6 * 3600                  # the subscription read again after so long
EXIT_TTL = 12 * 3600                # a server's measured exit believed so long
REMEMBER = 6 * 3600                 # a site's server that opened it — first for it so long
TRIES = 4                           # servers tried for one source
IDLE = 10 * 60                      # a server's Xray not asked so long — stopped
PREFER = ("RU", "BY", "KZ", "AM", "UZ", "KG", "MD", "GE", "AZ", "TJ")     # after the remembered one, in this order
XRAY_ZIP = "https://github.com/XTLS/Xray-core/releases/latest/download/Xray-windows-64.zip"
_GEO = ("http://ip-api.com/json/?fields=countryCode", "https://ipinfo.io/json")


@dataclass(frozen=True)
class Server:
    key: str                        # sha-256 of its link: the link itself (its id, its keys) is never kept apart
    name: str                       # the subscription's own name (a flag, a country, a number)
    remote: dict                    # Xray's outbound


_lock = threading.RLock()
_list: dict = {}                    # the link's key -> (when read, [Server])
_exits: dict = {}                   # server key -> (when measured, country code or "")
_here: list = []                    # (when measured, this computer's own country)
_hosts: dict = {}                   # a site's host -> (when, server key) that opened it
_workers: dict = {}                 # server key -> [process, job, proxy url, last used]
_cool: dict = {}                    # (a site's host, server key) -> until when it is last for the site (monotonic)
COOL = 60                           # a server that did not carry a site — last for it so long


# ── the link ──────────────────────────────────────────────────────────────────────────
def seal(link: str) -> str:
    """The setting's value for ``link`` (an https address of a subscription); ValueError for anything else."""
    from core.domain_credentials import protect_payload
    link = str(link or "").strip()
    parts = urlsplit(link)
    if parts.scheme not in ("https", "http") or not parts.hostname or any(c.isspace() for c in link):
        raise ValueError("нужна ссылка подписки — https://…")
    return protect_payload({"url": link})


def link_of(settings: dict | None) -> str:
    from core.domain_credentials import unprotect_payload
    blob = str((settings or {}).get(SETTING) or "")
    if not blob:
        return ""
    try:
        return str(unprotect_payload(blob).get("url") or "")
    except (ValueError, OSError, TypeError, json.JSONDecodeError):
        _LOG.warning("the VLESS subscription of the settings is not read (sealed for another Windows user?)")
        return ""


def current_settings() -> dict:
    from core import booru_route
    provider = getattr(booru_route, "_provider", None)
    if provider is None:
        return {}
    try:
        return dict(provider() or {})
    except (OSError, ValueError, TypeError) as exc:
        _LOG.info("settings not read for the VLESS subscription: %s", type(exc).__name__)
        return {}


def configured(settings: dict | None = None) -> bool:
    return bool(link_of(settings if settings is not None else current_settings())) and xray() is not None


# ── its servers ───────────────────────────────────────────────────────────────────────
def parse(text: str) -> list[Server]:
    """The servers of a subscription's answer: its lines of ``vless://`` (plain, or the whole answer in base64)."""
    from core.booru_route import outbound
    body = str(text or "").strip()
    if "://" not in body[:64]:
        try:
            body = base64.b64decode(body + "=" * (-len(body) % 4), validate=False).decode("utf-8", "replace")
        except (ValueError, TypeError):
            return []
    found, seen = [], set()
    for line in body.splitlines():
        line = line.strip()
        if not line.startswith("vless://"):
            continue
        try:
            remote = outbound(line)
        except ValueError:
            continue
        key = hashlib.sha256(line.encode("utf-8")).hexdigest()[:24]
        if key in seen:
            continue
        seen.add(key)
        name = unquote(urlsplit(line).fragment or "").strip() or f"сервер {len(found) + 1}"
        found.append(Server(key, name[:80], remote))
    return found


def servers(settings: dict | None = None, *, fresh: bool = False) -> list[Server]:
    """The subscription's servers, read again after ``REFRESH`` (or ``fresh``); the list read before when it does not
    answer now."""
    import requests
    from core.redaction import sanitize_text
    link = link_of(settings if settings is not None else current_settings())
    if not link:
        return []
    mark = hashlib.sha256(link.encode("utf-8")).hexdigest()
    with _lock:
        held = _list.get(mark)
        if held and not fresh and time.time() - held[0] < REFRESH:
            return list(held[1])
    try:
        answer = requests.get(link, headers={"User-Agent": "v2rayN/7.0"}, timeout=(10, 20))
        answer.raise_for_status()
        got = parse(answer.text)
    except requests.RequestException as exc:
        _LOG.info("the VLESS subscription not read: %s", sanitize_text(type(exc).__name__))
        got = []
    with _lock:
        if got:
            _list[mark] = (time.time(), got)
            return list(got)
        return list(held[1]) if held else []


# ── Xray ──────────────────────────────────────────────────────────────────────────────
def xray_home() -> Path:
    from core.paths import DATA_DIR
    return Path(DATA_DIR) / "tools" / "xray"


def xray() -> Path | None:
    """Xray of this computer: the one «Скачать Xray» put beside the program's data, else v2RayTun's."""
    from core.booru_route import runtime
    if os.name != "nt":
        return None
    own = xray_home() / "xray.exe"
    if own.is_file():
        return own
    return runtime()


def get_xray(say=None) -> Path:
    """«Скачать Xray»: the official build of Xray-core for Windows from its GitHub releases, its SHA-256 compared with
    the release's own ``.dgst``; only ``xray.exe`` is kept (``xray_home``)."""
    import io
    import re
    import zipfile
    import requests
    if os.name != "nt":
        raise OSError("Xray скачивается только для Windows")
    data = requests.get(XRAY_ZIP, timeout=(15, 120)).content
    digest = requests.get(XRAY_ZIP + ".dgst", timeout=(15, 30)).text
    wanted = re.search(r"SHA2?-?256\s*=\s*([0-9a-fA-F]{64})", digest)
    if not wanted or hashlib.sha256(data).hexdigest().lower() != wanted.group(1).lower():
        raise OSError("скачанный Xray не совпал с контрольной суммой релиза — не сохранён")
    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        binary = archive.read("xray.exe")
    home = xray_home()
    home.mkdir(parents=True, exist_ok=True)
    part = home / "xray.exe.part"
    part.write_bytes(binary)
    part.replace(home / "xray.exe")
    if say:
        say(f"Xray сохранён: {home / 'xray.exe'} ({len(binary) // (1024 * 1024)} МБ)")
    return home / "xray.exe"


class XrayFailed(OSError):
    """Xray did not start with a way of giving it the config."""


# (v5.44.220) how an Xray takes its config: the official build — ``run -c <file>``; v2RayTun's ``xraycore.exe`` —
# ``run --path <file>`` (as ``core.booru_route`` starts it).  5.44.218–219 gave every Xray ``-c``: on the owner's
# computer (v2RayTun) not one of 25 servers started — «a VLESS server not started: OSError» ×25, and the refusal of a
# region was told as if there were no subscription.  Both ways are tried; the one that worked is kept for that Xray.
_WAYS = ("-c", "--path")
_way: dict = {}                     # an Xray's path -> the way it took the config
_problem: list = []                 # [(when, why)] — no Xray started lately (``problem``)
PROBLEM_TTL = 10 * 60


def _ways(exe: Path) -> tuple:
    known = _way.get(str(exe))
    ways = tuple(reversed(_WAYS)) if exe.name.lower() == "xraycore.exe" else _WAYS
    return (known, *(w for w in ways if w != known)) if known else ways


def _said(output: bytes) -> str:
    """Xray's own last words (what it printed before it ended), without anything of a key."""
    import re
    from core.redaction import sanitize_text
    lines = [line.strip() for line in output.decode("utf-8", "replace").splitlines() if line.strip()]
    # the line that says what went wrong (a flag it does not know: its usage follows — v2RayTun's xraycore.exe given
    # «-c» on the virtual machine), else its last one
    told = [line for line in lines if re.search(r"flag provided|failed|error|invalid|not defined", line, re.I)]
    text = (told or lines or [""])[0 if told else -1]
    text = re.sub(r"[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}", "<id>", text)
    text = re.sub(r"[A-Za-z0-9_-]{40,}", "<key>", text)
    return sanitize_text(text)[:200]


def _drain(stream) -> None:
    try:
        while stream.read(4096):
            pass
    except (OSError, ValueError):
        return
    finally:
        try:
            stream.close()
        except OSError:
            return


def _launch(exe: Path, way: str, server: Server) -> list:
    """Xray for ``server`` given its config by ``way``: [process, job, proxy url, last used] once its port answers;
    :class:`XrayFailed` with what it said when it ends (or does not open the port) first."""
    from core.site_camoufox import _job
    with socket.socket() as reserve:
        reserve.bind(("127.0.0.1", 0))
        port = reserve.getsockname()[1]
    config = {"log": {"loglevel": "none"}, "inbounds": [{"listen": "127.0.0.1", "port": port, "protocol": "http"}],
              "outbounds": [server.remote]}
    with tempfile.TemporaryDirectory(prefix="lb-vless-") as temp:
        path = Path(temp) / "config.json"
        path.write_text(json.dumps(config), encoding="utf-8")
        flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        process = subprocess.Popen([str(exe), "run", way, str(path)], cwd=str(exe.parent), stdin=subprocess.DEVNULL,
                                   stdout=subprocess.PIPE, stderr=subprocess.STDOUT, creationflags=flags)
        job = None
        try:
            job = _job(process)
            deadline = time.monotonic() + 6
            while process.poll() is None and time.monotonic() < deadline:
                try:
                    with socket.create_connection(("127.0.0.1", port), timeout=.2):
                        break
                except OSError:
                    time.sleep(.05)
            else:
                if process.poll() is None:
                    raise XrayFailed("не открыл свой порт за 6 с")
                try:
                    output = process.communicate(timeout=2)[0] or b""
                except subprocess.TimeoutExpired:
                    output = b""
                said = _said(output)
                raise XrayFailed(f"вышел с кодом {process.returncode}" + (f": {said}" if said else ""))
        except BaseException:
            _kill([process, job, "", 0])
            raise
    threading.Thread(target=_drain, args=(process.stdout,), name="xray-out", daemon=True).start()
    return [process, job, f"http://127.0.0.1:{port}", time.monotonic()]


def _start(server: Server) -> str:
    exe = xray()
    if exe is None:
        raise OSError("нет Xray")
    failures = []
    for way in _ways(exe):
        try:
            worker = _launch(exe, way, server)
        except XrayFailed as exc:
            failures.append(f"«{way}» — {exc}")
            continue
        _way[str(exe)] = way
        with _lock:
            _problem.clear()
        _workers[server.key] = worker
        return worker[2]
    raise XrayFailed(f"Xray ({exe.name}) не запустился: " + "; ".join(failures))


def problem() -> str:
    """Why no Xray started lately ("" — none failed, or one started since)."""
    with _lock:
        if _problem and time.time() - _problem[0][0] < PROBLEM_TTL:
            return _problem[0][1]
    return ""


def _note(why: str) -> None:
    with _lock:
        told = bool(_problem) and _problem[0][1] == why
        _problem[:] = [(time.time(), why)]
    if not told:
        _LOG.warning("VLESS: %s", why)


def _kill(worker) -> None:
    process, job = worker[0], worker[1]
    try:
        process.kill()
        process.wait(5)
    except (OSError, subprocess.TimeoutExpired) as exc:
        _LOG.info("Xray of a server not stopped: %s", type(exc).__name__)
    if job:
        kernel, handle = job
        kernel.CloseHandle(handle)


def proxy(server: Server) -> str:
    """The local HTTP address of ``server``'s Xray — started when it is not going; idle ones stopped."""
    with _lock:
        now = time.monotonic()
        for key in [k for k, w in _workers.items() if k != server.key and now - w[3] > IDLE]:
            _kill(_workers.pop(key))
        worker = _workers.get(server.key)
        if worker is not None and worker[0].poll() is None:
            worker[3] = now
            return worker[2]
        if worker is not None:
            _kill(_workers.pop(server.key))
        return _start(server)


def close() -> None:
    with _lock:
        for worker in _workers.values():
            _kill(worker)
        _workers.clear()


atexit.register(close)


# ── exits ─────────────────────────────────────────────────────────────────────────────
def _country(session) -> str:
    import requests
    for address in _GEO:
        try:
            answer = session.get(address, timeout=(8, 10))
            data = answer.json()
        except (requests.RequestException, ValueError):
            continue
        code = str(data.get("countryCode") or data.get("country") or "").upper()
        if len(code) == 2:
            return code
    return ""


def exit_country(server: Server) -> str:
    """The country ``server`` goes out in, measured through it (cached ``EXIT_TTL``); "" when it does not answer."""
    import requests
    with _lock:
        held = _exits.get(server.key)
        if held and time.time() - held[0] < EXIT_TTL:
            return held[1]
    try:
        session = requests.Session()
        session.trust_env = False
        session.proxies = {"http": proxy(server), "https": proxy(server)}
        code = _country(session)
        session.close()
    except OSError as exc:
        _LOG.info("the exit of a VLESS server not measured: %s", type(exc).__name__)
        code = ""
    with _lock:
        _exits[server.key] = (time.time(), code)
    return code


def here() -> str:
    """This computer's own country (its VPN's, when one is on) — the region the site refused."""
    import requests
    with _lock:
        if _here and time.time() - _here[0][0] < EXIT_TTL:
            return _here[0][1]
    session = requests.Session()
    code = _country(session)
    session.close()
    with _lock:
        _here[:] = [(time.time(), code)]
    return code


# ── which server ──────────────────────────────────────────────────────────────────────
def _hint(name: str) -> str:
    """The country a server's name claims (its flag): only an order to measure in, never believed."""
    letters = [chr(ord(c) - 0x1F1E6 + 65) for c in name if 0x1F1E6 <= ord(c) <= 0x1F1FF]
    return "".join(letters[:2]) if len(letters) >= 2 else ""


def _rank(code: str) -> int:
    return PREFER.index(code) if code in PREFER else len(PREFER)


def order(host: str, refused: set, tried: set, settings: dict | None = None) -> list[Server]:
    """The servers to try for a source on ``host`` after ``tried`` ones: its remembered one, then by the country they
    claim (measured as they come — ``next_server``)."""
    pool = [s for s in servers(settings) if s.key not in tried]
    with _lock:
        remembered = _hosts.get(host)
        first = remembered[1] if remembered and time.time() - remembered[0] < REMEMBER else ""
        known = {key: code for key, (when, code) in _exits.items() if time.time() - when < EXIT_TTL}
    def place(server: Server):
        code = known.get(server.key) or _hint(server.name)
        return (server.key != first, code in refused, _rank(code), pool.index(server))
    return sorted(pool, key=place)


def next_server(host: str, refused: set, tried: set, settings: dict | None = None):
    """(server, its proxy, its exit) to try next for a source on ``host`` — its exit measured, not in ``refused``;
    None when there is none (no subscription, no Xray, every one tried or ``TRIES`` reached)."""
    if len(tried) >= TRIES or not configured(settings):
        return None
    failures = 0
    for server in order(host, refused, tried, settings):
        tried.add(server.key)
        try:
            route = proxy(server)
        except OSError as exc:
            # (v5.44.220) why, once — not «not started: OSError» for every server; two in a row: Xray itself, not
            # the servers — the rest are not started for nothing
            _note(str(exc))
            failures += 1
            if failures >= 2:
                return None
            continue
        failures = 0
        code = exit_country(server)
        if not code or code in refused:
            continue
        return server, route, code
    return None


def connection_order(host: str, settings: dict | None = None) -> list[Server]:
    """(v5.44.219) The servers for a connection to ``host`` (``core.booru_route``): the one that carried it lately, then
    the ones that answered when measured, those not measured, those that did not answer; one that did not carry this
    site lately (``failed``) — after all of them."""
    pool = servers(settings)
    with _lock:
        now, clock = time.time(), time.monotonic()
        held = _hosts.get(host)
        first = held[1] if held and now - held[0] < REMEMBER else ""
        known = {key: code for key, (when, code) in _exits.items() if now - when < EXIT_TTL}
        cooled = {key for (site, key), until in _cool.items() if site == host and until > clock}

    def place(server: Server):
        code = known.get(server.key)
        return (server.key != first, server.key in cooled, 0 if code else 1 if code is None else 2, pool.index(server))
    return sorted(pool, key=place)


def failed(host: str, server: Server) -> None:
    """``server`` did not carry ``host`` — last for it for ``COOL`` seconds (and not the site's remembered one)."""
    with _lock:
        _cool[(host, server.key)] = time.monotonic() + COOL
        held = _hosts.get(host)
        if held and held[1] == server.key:
            del _hosts[host]
        if len(_cool) > 512:
            clock = time.monotonic()
            for key in [k for k, until in _cool.items() if until <= clock]:
                del _cool[key]


def remember(host: str, server: Server) -> None:
    with _lock:
        _hosts[host] = (time.time(), server.key)


def remembered(host: str, settings: dict | None = None):
    """(server, proxy) that opened ``host`` lately — for the rest of a file's steps; None otherwise."""
    with _lock:
        held = _hosts.get(host)
    if not held or time.time() - held[0] >= REMEMBER:
        return None
    server = next((s for s in servers(settings) if s.key == held[1]), None)
    if server is None or not configured(settings):
        return None
    try:
        return server, proxy(server)
    except OSError:
        return None


def check(settings: dict, say) -> list[dict]:
    """«Проверить подписку»: every server, its measured exit and how long the measure took."""
    from concurrent.futures import ThreadPoolExecutor
    listed = servers(settings, fresh=True)
    if not listed:
        say("Подписка не прочитана или в ней нет серверов, которые программа умеет открыть")
        return []
    if xray() is None:
        say(f"В подписке серверов: {len(listed)}. Нет Xray — нажмите «Скачать Xray»")
        return [{"name": s.name, "exit": "", "seconds": None} for s in listed]
    with _lock:
        for server in listed:
            _exits.pop(server.key, None)

    def one(server):
        started = time.monotonic()
        code = exit_country(server)
        return {"name": server.name, "exit": code, "seconds": round(time.monotonic() - started, 1)}
    with ThreadPoolExecutor(6, thread_name_prefix="vless-check") as pool:
        rows = list(pool.map(one, listed))
    say(f"Серверов: {len(rows)}, открылись: {sum(1 for r in rows if r['exit'])}")
    if not any(r["exit"] for r in rows) and problem():
        say(problem())                  # (v5.44.220) Xray itself did not start — why
    return rows
