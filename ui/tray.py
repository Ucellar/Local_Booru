"""(v5.44.231) «Значок возле часов»: the program's icon in the system tray (the owner chose it from the list of
ideas, 29.11.2026: the window closed — the program works on, for the phone and for what it does at night).

The icon is there while the program runs: a click opens the window, the menu has «Открыть», «Свернуть к часам» and
«Выход».  With «Закрытие окна сворачивает программу к часам» on (``close_to_tray``, off by default) the window's ×
hides the window instead of ending the program — the first time a word by the icon says so; «Выход» of the menu,
«Перезапустить» of a page and the end of the Windows session end it as before.  A copy hidden so leaves its mark
(``core/tray_mark.py``): a second copy started meanwhile asks this one to show its window and ends.
"""
from __future__ import annotations

import logging
import os

from PySide6.QtCore import QObject, QTimer
from PySide6.QtGui import QAction, QIcon
from PySide6.QtWidgets import QApplication, QMenu, QSystemTrayIcon

_LOG = logging.getLogger("local_booru.tray")
LOOK_EVERY_MS = 1000              # how often a hidden copy looks for «show yourself» of a second copy
SAID_KEY = "close_to_tray_said"


def available() -> bool:
    """A tray to put the icon into (a check may say so where there is none: LOCAL_BOORU_TRAY=1)."""
    forced = os.environ.get("LOCAL_BOORU_TRAY", "").strip().lower()
    if forced in ("0", "false", "no", "off"):
        return False
    if forced in ("1", "true", "yes", "on"):
        return True
    try:
        return bool(QSystemTrayIcon.isSystemTrayAvailable())
    except RuntimeError:
        return False


class Tray(QObject):
    """The icon of ``window`` (a ``WebShell``): made once, kept by the window."""

    def __init__(self, window):
        super().__init__(window)
        self.window = window
        self.hidden = False
        icon = window.windowIcon()
        if icon.isNull():
            icon = QApplication.instance().windowIcon()
        self.icon = QSystemTrayIcon(icon if not icon.isNull() else QIcon(), window)
        self.icon.setToolTip("Local Booru")
        self.menu = QMenu()                     # (no parent widget: a menu of the tray; kept here, destroyed with us)
        self.open_action = QAction("Открыть Local Booru", self.menu)
        self.hide_action = QAction("Свернуть к часам", self.menu)
        self.quit_action = QAction("Выход", self.menu)
        self.open_action.triggered.connect(self.show_window)
        self.hide_action.triggered.connect(self.hide_window)
        self.quit_action.triggered.connect(self.quit)
        self.menu.addAction(self.open_action)
        self.menu.addAction(self.hide_action)
        self.menu.addSeparator()
        self.menu.addAction(self.quit_action)
        self.icon.setContextMenu(self.menu)
        self.icon.activated.connect(self._activated)
        self._look = QTimer(self)
        self._look.setInterval(LOOK_EVERY_MS)
        self._look.timeout.connect(self._asked)
        self.icon.show()

    # ── what the window asks ──────────────────────────────────────────────────────
    def wants_close_to_tray(self) -> bool:
        return bool(self.window.settings.get("close_to_tray", False))

    def hide_window(self) -> None:
        """The window goes, the program works on; the mark for a second copy is left."""
        from core import tray_mark
        from ui import web_tabs
        tabs = web_tabs.opened()
        if tabs is not None:
            tabs.hide()
        self.window.hide()
        self.hidden = True
        tray_mark.hidden()
        self._look.start()
        if not self.window.settings.get(SAID_KEY):           # once: where the program went
            self.window.settings[SAID_KEY] = True
            try:
                self.window.save_settings()
            except OSError as exc:
                _LOG.debug("the word about the tray not remembered: %s", exc)
            self.icon.showMessage("Local Booru работает дальше",
                                  "Окно закрыто, программа — нет: загрузки, телефон и ночные проверки идут. "
                                  "Открыть или выйти — этот значок возле часов.",
                                  QSystemTrayIcon.MessageIcon.Information, 8000)

    def show_window(self) -> None:
        from core import tray_mark
        from ui import web_tabs
        self._look.stop()
        tray_mark.shown()
        self.hidden = False
        window = self.window
        if window.isMinimized():
            window.showNormal()
        (getattr(window, "show_as_saved", None) or window.show)()
        window.raise_()
        window.activateWindow()
        tabs = web_tabs.opened()
        if tabs is not None:
            tabs.show()

    def quit(self) -> None:
        """«Выход»: the program ends, whatever × is set to do."""
        self.window.quit_for_real()

    def gone(self) -> None:
        """The program ends: no icon, no mark."""
        from core import tray_mark
        self._look.stop()
        tray_mark.shown()
        self.icon.hide()

    # ── internals ───────────────────────────────────────────────────────────────
    def _activated(self, reason) -> None:
        if reason in (QSystemTrayIcon.ActivationReason.Trigger, QSystemTrayIcon.ActivationReason.DoubleClick):
            self.show_window()

    def _asked(self) -> None:
        from core import tray_mark
        if self.hidden and tray_mark.show_asked():           # a second copy was started: this one shows itself
            self.show_window()
