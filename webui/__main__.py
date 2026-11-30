"""Run the web gallery without the desktop window: ``python -m webui [--port N] [--no-browser]``."""
from __future__ import annotations

import argparse
import logging
import threading
import time
import webbrowser

from core import started_code                       # (v5.44.165) the code the program started with — and no other
started_code.install()


def _settings_provider():
    """Settings as the desktop program saved them; re-read when the settings file changes — or when this run wrote
    them (two writes milliseconds apart have one time of the file on Windows: :func:`core.settings.written`)."""
    from core.settings import SETTINGS_FILE, load_settings, written
    state = {"stamp": None, "settings": {}}
    lock = threading.Lock()

    def provider() -> dict:
        try:
            info = SETTINGS_FILE.stat()
            stamp = (written(), info.st_mtime_ns, info.st_size)
        except OSError:
            stamp = (written(), 0, 0)
        with lock:
            if stamp != state["stamp"]:
                state["settings"] = load_settings()
                state["stamp"] = stamp
            return state["settings"]

    return provider


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(prog="python -m webui", description="Галерея Local Booru в браузере")
    parser.add_argument("--port", type=int, default=0, help="порт (по умолчанию — любой свободный)")
    parser.add_argument("--no-browser", action="store_true", help="не открывать браузер, только напечатать адрес")
    args = parser.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")

    from core import gates                           # optional handlers; an empty registry starts normally
    gates.ready()

    from webui.server import WebUI
    ui = WebUI(_settings_provider(), port=args.port)
    ui.start()
    link = ui.login_url("/posts")
    print("Галерея открыта по адресу (ссылка действует, пока работает это окно):", flush=True)
    print(link, flush=True)
    if not args.no_browser:
        webbrowser.open(link)
    try:
        while True:
            time.sleep(3600)
    except KeyboardInterrupt:
        print("Остановлено.", flush=True)
    finally:
        ui.stop()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
