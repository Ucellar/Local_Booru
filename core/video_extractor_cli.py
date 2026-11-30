"""Read selected media metadata from an optional, locally installed yt-dlp executable.

(v5.44.235) The owner, 29.11.2026, asked whether to install yt-dlp and for which sites: «да для всех … которые будут
с ним работать».  :func:`read_any` asks it about a page of any site it knows — the way of last resort of «Скачать по
ссылке», after the program's own reading found no video (``core/video_embeds.open_player``).  The rules of the asking
stay those of this module: no settings, plugins or cookies of the person, nothing downloaded by it (``--simulate``:
the program's own engines take the file or the stream it names), no address of the region made up (``--xff never``).
:func:`install` puts yt-dlp beside the program's Python («Настройки → Скачивание → Установить yt-dlp»).
"""
from __future__ import annotations

import json
import os
from pathlib import Path
import shutil
import signal
import subprocess
import threading
import time


TIMEOUT = 35.0
ANY = "default"                  # (v5.44.235) every site yt-dlp knows, and its reading of a page it does not
ANY_TIMEOUT = 75.0               # … whose page may be large and lead to another
PACKAGE = "yt-dlp"
MAX_OUTPUT = 128 * 1024
MAX_INPUT = 1024 * 1024
EXTRACTORS = {"vimeo", "dailymotion"}
MEDIA_FIELDS = "url,manifest_url,ext,protocol,acodec,vcodec,height,filesize,filesize_approx,format_id,has_drm"
INFO_FIELDS = "_type,extractor_key,id,title,duration,availability,live_status,is_live,age_limit,playlist_id"
# Return only selected media and identifying fields. Omit headers, cookies, fragments and unrelated formats.
TEMPLATE = ('{"info":%(.{' + INFO_FIELDS + ',' + MEDIA_FIELDS + '})j,'
            '"requested_formats":%(requested_formats.:.{' + MEDIA_FIELDS + '})j}')


class Closed(ValueError):
    """(v5.44.235) yt-dlp said the site keeps the video from an open asking (a login, a purchase, a country, DRM, a
    live one): a refusal of the site — said to the person, never gone around."""


# yt-dlp's own words of a failure (its «ERROR:» lines, lower case) → is it the site's refusal, the program's words.
# Its text itself is never shown: it may carry an address with a key in it.
_SAID = (
    (("drm",), True, "Видео защищено DRM — такое программа не берёт"),
    (("private video", "sign in", "log in", "login required", "logged in", "logged-in", "registered users",
      "members-only", "members only", "subscribers", "premium", "purchase", "rental", "authentication",
      "--cookies", "account"), True,
     "Сайт отдаёт это видео только вошедшим или купившим — программа берёт только открытое"),
    (("in your country", "geo restrict", "geo-restrict", "georestrict", "from your location", "your region"), True,
     "Сайт не показывает это видео в вашей стране"),
    (("live event", "is live", "premieres in", "will begin in", "not yet available"), True,
     "Это эфир или ролик, который ещё не вышел"),
    (("unsupported url",), False, "yt-dlp не знает этот сайт и не нашёл видео на его странице"),
    (("requested format is not available", "no video formats found"), False,
     "yt-dlp нашёл видео, но не открытым файлом или потоком, который программа берёт"),
    (("unable to download", "http error", "timed out", "getaddrinfo", "connection", "certificate"), False,
     "yt-dlp не смог открыть страницу сайта: сайт не ответил или не пускает программы"),
)


def _why(text: str) -> "tuple | None":
    """(closed, words) of what yt-dlp printed when it named nothing — None: nothing known in it."""
    said = " ".join(line[6:] for line in str(text).lower().splitlines() if line.startswith("error:"))
    for pieces, closed, words in _SAID:
        if any(piece in said for piece in pieces):
            return closed, words
    return None


def _executable() -> str:
    name = "yt-dlp.exe" if os.name == "nt" else "yt-dlp"
    # (v5.44.235) beside the program's own Python first — «Установить yt-dlp» puts it there (``.venv\Scripts``), and
    # that folder is not on the PATH of a program started by ``run.bat``
    import sys
    beside = Path(sys.executable).parent / name
    if beside.is_absolute() and beside.is_file():
        return str(beside)
    # shutil.which(name) probes the current directory first on Windows/Python 3.11.
    for entry in os.get_exec_path():
        folder = Path(entry.strip('"'))
        if folder.is_absolute():
            found = shutil.which(str(folder / name))
            if found:
                return found
    raise ValueError("Для этой видеоплощадки нужен установленный yt-dlp")


def available() -> bool:
    """yt-dlp is installed where this module finds it."""
    try:
        _executable()
    except ValueError:
        return False
    return True


def _command(extractor: str, format_selector: str, *, flat: bool = True) -> list[str]:
    # ``flat`` — the first thing of a list is named, not read (a known service's page of one video); a page of any
    # site may wrap its one video in a list: it is read
    return [_executable(), "--ignore-config", "--no-plugin-dirs", "--no-remote-components", "--no-js-runtimes",
            "--no-cookies", "--no-cookies-from-browser", "--no-cache-dir", "--xff", "never",
            "--no-update", "--simulate", "--no-check-formats", "--no-playlist", *(["--flat-playlist"] if flat else []),
            "--playlist-items", "1",
            "--no-mark-watched", "--no-warnings", "--socket-timeout", "8", "--retries", "0", "--extractor-retries", "0",
            "--encoding", "utf-8", "--use-extractors", extractor, "--format", format_selector, "--print", TEMPLATE]


def _output(args: list[str], stop, input_data: bytes | None = None, timeout: float | None = None,
            why: list | None = None) -> bytes:
    """Drain a bounded stdout while also enforcing cancellation and a wall-clock deadline.  ``why`` — a list given
    what the process printed of its failure (its last :data:`MAX_OUTPUT` bytes; for the caller to read, not to show)."""
    if stop():
        raise ValueError("Поиск видео остановлен")
    from core.site_camoufox import _job
    # Keep the user's network route and trust store. Tokens and arbitrary Python startup options from
    # the parent environment have no part in a public metadata lookup.
    allowed_env = {"PATH", "PATHEXT", "SYSTEMROOT", "WINDIR", "HOME", "USERPROFILE", "LOCALAPPDATA", "APPDATA",
                   "TEMP", "TMP", "TMPDIR", "LANG", "LC_ALL", "HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "NO_PROXY",
                   "SSL_CERT_FILE", "SSL_CERT_DIR", "REQUESTS_CA_BUNDLE", "CURL_CA_BUNDLE"}
    env = {key: value for key, value in os.environ.items() if key.upper() in allowed_env}
    env.update(PYTHONDONTWRITEBYTECODE="1", PYTHONSAFEPATH="1", YTDLP_NO_PLUGINS="1")
    options = {"creationflags": subprocess.CREATE_NO_WINDOW} if os.name == "nt" else {"start_new_session": True}
    stdin = subprocess.DEVNULL if input_data is None else subprocess.PIPE
    process = subprocess.Popen(args, stdin=stdin, stdout=subprocess.PIPE,
                               stderr=subprocess.DEVNULL if why is None else subprocess.PIPE, env=env, **options)
    data = []
    done = threading.Event()
    said = bytearray()

    def listen():
        try:
            while True:
                piece = process.stderr.read(4096)
                if not piece:
                    return
                said.extend(piece)
                del said[:-MAX_OUTPUT]
        except (OSError, ValueError):
            return                       # (the pipe closed under the reading: what was heard stays)

    def drain():
        try:
            data.append(process.stdout.read(MAX_OUTPUT + 1))
        except OSError:
            pass
        finally:
            done.set()

    def feed():
        try:
            with process.stdin as pipe:
                pipe.write(input_data)
        except OSError:
            pass  # A cancelled or failed process may already have closed its read end.

    job = None
    try:
        job = _job(process)
        threading.Thread(target=drain, name="video-extractor-output", daemon=True).start()
        heard = None
        if why is not None:
            heard = threading.Thread(target=listen, name="video-extractor-errors", daemon=True)
            heard.start()
        if input_data is not None:
            threading.Thread(target=feed, name="video-extractor-input", daemon=True).start()
        deadline = time.monotonic() + (TIMEOUT if timeout is None else timeout)
        while True:
            if stop():
                raise ValueError("Поиск видео остановлен")
            if time.monotonic() >= deadline:
                raise ValueError("yt-dlp не дождался ответа видеоплощадки")
            if done.wait(0.1):
                if not data or len(data[0]) > MAX_OUTPUT:
                    raise ValueError("Некорректный объём ответа yt-dlp")
                try:
                    status = process.wait(timeout=0.1)
                except subprocess.TimeoutExpired:
                    continue
                if status:
                    if heard is not None:
                        heard.join(1.0)
                        why.append(bytes(said).decode("utf-8", "replace"))
                    raise ValueError("yt-dlp не получил доступный формат видео со звуком")
                return data[0]
    finally:
        if job:
            kernel, handle = job
            kernel.CloseHandle(handle)
        elif os.name == "nt":
            if process.poll() is None:
                process.kill()
        else:
            # A launcher can have exited while its child still holds our stdout open.
            try:
                os.killpg(process.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
        process.wait(timeout=3)
        process.stdout.close()
        if process.stderr is not None:
            process.stderr.close()
        if process.stdin is not None:
            process.stdin.close()


def _selected(args, stop, input_data=None, timeout: float | None = None, why: list | None = None) -> dict:
    try:
        raw = _output(args, stop, input_data, timeout, why) if why is not None else _output(args, stop, input_data, timeout)
    except (OSError, subprocess.SubprocessError):
        raise ValueError("Не удалось запустить установленный yt-dlp") from None
    try:
        result = json.loads(raw.decode("utf-8"))
        info, formats = result["info"], result["requested_formats"]
        if not isinstance(info, dict) or not isinstance(formats, list) or len(formats) > 2 \
                or any(not isinstance(item, dict) for item in formats):
            raise ValueError
    except (KeyError, ValueError, TypeError, RecursionError):
        raise ValueError("yt-dlp не получил сведения об отдельном видео") from None
    return dict(info, requested_formats=formats)


def read(address: str, extractor: str, format_selector: str, stop) -> dict:
    """Metadata for one canonical public Vimeo or Dailymotion video page already checked by its caller."""
    extractor = extractor.lower()
    if extractor not in EXTRACTORS:
        raise ValueError("Сетевой поиск yt-dlp для этой видеоплощадки не поддерживается")
    return _selected([*_command(extractor, format_selector), "--", address], stop)


def read_any(address: str, format_selector: str, stop) -> dict:
    """(v5.44.235) Metadata of the one video of a page of any site yt-dlp knows — asked after the program's own
    reading of the page found none.  ValueError — nothing it could name, in words: what it said itself is read for
    the reason (the site is not known to it, the video is not an open file or stream, the page did not open);
    :class:`Closed` — the site keeps the video from an open asking."""
    heard: list = []
    try:
        return _selected([*_command(ANY, format_selector, flat=False), "--", address], stop, timeout=ANY_TIMEOUT,
                         why=heard)
    except ValueError as exc:
        found = _why(" ".join(heard))
        if found is None:
            raise
        raise (Closed if found[0] else ValueError)(found[1]) from exc


def version() -> str:
    """The installed yt-dlp's version — "": none, or it does not start."""
    try:
        raw = _output([_executable(), "--ignore-config", "--no-plugin-dirs", "--version"], lambda: False, timeout=20)
    except (ValueError, OSError, subprocess.SubprocessError):
        return ""
    text = raw.decode("utf-8", "replace").strip()
    return text if 0 < len(text) <= 40 and "\n" not in text else ""


def install(progress=None, stop_check=None) -> dict:
    """(v5.44.235) ``pip install --upgrade yt-dlp`` into the Python the program runs in (as ``onnxruntime`` is —
    ``core.visual_work.install_runtime``): {"ok", "version"} | {"failed": why} | {"stopped"}."""
    import sys
    say = progress or (lambda _text: None)
    stop = stop_check or (lambda: False)
    if getattr(sys, "frozen", False):
        return {"failed": "Это собранная программа (EXE): положите yt-dlp.exe рядом с ней или в папку из PATH"}
    command = [sys.executable, "-m", "pip", "install", "--disable-pip-version-check", "--upgrade", PACKAGE]
    say("Запускаю: " + " ".join(command))
    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0
    try:
        proc = subprocess.Popen(command, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
                                encoding="utf-8", errors="replace", creationflags=flags)
    except OSError as exc:
        return {"failed": f"pip не запустился: {exc}"}
    assert proc.stdout is not None
    for line in proc.stdout:
        text = line.rstrip()
        if text:
            say(text)
        if stop():
            proc.terminate()
            proc.wait(30)
            return {"stopped": True}
    code = proc.wait()
    if code != 0:
        return {"failed": f"pip закончил с ошибкой (код {code}) — см. строки выше"}
    found = version()
    if not found:
        return {"failed": "yt-dlp установлен, но не запускается"}
    say(f"yt-dlp {found} готов")
    return {"ok": True, "version": found}


def _fields(item, keys) -> dict:
    values = {}
    for key in keys:
        value = item.get(key)
        if value is None:
            continue
        if type(value) not in (str, bool, int, float) or isinstance(value, str) and len(value) > 8192:
            raise ValueError("Неверное поле сведений о видео")
        values[key] = value
    return values


def select_public(info: dict, selector: str, stop) -> dict:
    """Choose between public tracks already supplied by a player, without running a site extractor."""
    if (not isinstance(info, dict) or info.get("_type", "video") != "video"
            or info.get("availability") not in (None, "public", "unlisted")):
        raise ValueError("Ожидались сведения об отдельном открытом видео")
    formats = info.get("formats")
    if not isinstance(formats, list) or not 1 <= len(formats) <= 512:
        raise ValueError("Плеер не дал список форматов отдельного видео")
    # Omit webpage_url, which yt-dlp otherwise re-extracts when format selection fails. Directives such
    # as additional_urls, headers and fragments must never become executable instructions to the selector.
    record = _fields(info, INFO_FIELDS.split(","))
    record.update(_type="video", extractor_key="Youtube", extractor="youtube")
    tracks = []
    for item in formats:
        if (not isinstance(item, dict) or item.get("protocol") not in ("https", "m3u8_native")
                or not isinstance(item.get("url"), str) or not item["url"].startswith("https://")):
            raise ValueError("Плеер вернул неизвестный формат видео")
        tracks.append(_fields(item, (MEDIA_FIELDS + ",tbr,abr,vbr,width,fps").split(",")))
    record["formats"] = tracks
    wire = json.dumps(record, ensure_ascii=True, allow_nan=False, separators=(",", ":")).encode("ascii")
    if len(wire) > MAX_INPUT:
        raise ValueError("Сведения плеера о форматах слишком велики")
    # The built-in 'end' extractor only reports unsupported input. No URL argument is supplied.
    args = [*_command("end", selector), "--load-info-json", "-"]
    return _selected(args, stop, wire)
