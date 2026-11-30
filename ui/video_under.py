"""(v5.44.224) The picture of the page's player on the whole screen, drawn by the window itself under the page.

Why.  The page's player gets its picture as JPEG frames in a picture of the page (``webui/video_relay.py``), so the
window's browser redraws the whole screen for every frame.  On Windows Qt WebEngine hands each frame of a page to the
window as a texture shared between two Direct3D devices and does not wait for the graphics card to finish it
(``native_skia_output_device.cpp``, Qt 6.11: «we do not need to wait on it»; the Direct3D file has no wait at all).
A busy card gives the window a half-drawn frame: strips of the page or of an older frame and a dither of little
squares — the owner's «шахматка», there from the first version and on every page, the most on a video over the whole
screen (recorded 28.11.2026: the broken zone is the browser's tiles, 2048 × 382 points).  Drawing the pages without
the graphics card («Рисовать страницы — без видеокарты») has no such frames but cannot keep up with a video: 12
frames a second, the picture half a second behind the sound.

So on the whole screen the frames go from the decoder straight to a Qt Quick ``VideoOutput`` of this window: no JPEG
is made or read, and nothing of the picture goes through the window's browser.  (A frame decoded by the graphics card
is a shared texture too, but Qt Multimedia hands it over under a lock, flushed first — ``qffmpeghwaccel_d3d11.cpp``:
«Flush to ensure that texture is fully updated before we share it», ``AcquireSync``/``ReleaseSync``.)  The surface
lies under the web view; the page stays over it with a transparent ground, drawing only its bar, its buttons and its
words: ``QWebEnginePage.setBackgroundColor`` of a colour with alpha below 255 makes Qt blend the web view over what
is under it (``WebEngineQuickWidget::SetClearColor`` — «always stack on top»; an opaque colour puts it back).  The
page hides everything but its player meanwhile (booru.css ``lb-video-under``).

What the page's browser still draws there — the bar when it shows — goes the old way: a half-drawn frame of it can
spoil the bar, not the picture; while the bar is hidden the page does not change and the browser draws nothing.

Taking the whole screen and leaving it, the surface is put OVER the page for a moment (:meth:`UnderVideo.show`,
:meth:`UnderVideo.hide`): under it the window changes its size, the page its ground and its look, and the page says
when it has drawn itself so (booru.js ``drawn`` → ``/api/app/video-under``) — nothing of that change is seen, the
video goes on meanwhile.

The subtitles are Qt's own over the picture (``QVideoSink.subtitleText`` of the surface: white on a dark plate, as
the page's): a track of the file — the words Qt hands with the frame, a file next to the video — its cue.
"""
from __future__ import annotations

import logging
import os
import time

from PySide6.QtCore import QEvent, QObject, Qt, QTimer, QUrl

_LOG = logging.getLogger("local_booru.video")

# black where the video's proportions are not the screen's; the frames of the page's player are put on ``sink``
_QML = b"""import QtQuick
import QtMultimedia
Rectangle {
    color: "black"
    property alias sink: picture.videoSink
    VideoOutput { id: picture; anchors.fill: parent; fillMode: VideoOutput.PreserveAspectFit }
}
"""
JPEG_EVERY = 1.0            # seconds between two frames that still go to the page meanwhile (its own picture is hidden;
                            # the answer with its frames stays open)
# The picture changes hands: the surface covers the page while the page draws itself for it, and the cover is over
SETTLED_MS = 200            # … this long after the page said it has drawn itself so (that frame is on the window by now)
SETTLE_MS = 1200            # … or this long after the change, if the page says nothing
GROUND_MS = 600             # the whole screen left: the page's own ground comes back this long after (black meanwhile)


def wanted(settings: dict | None) -> bool:
    """«Видео во весь экран рисует само окно программы» (``video_under``, on unless turned off);
    LOCAL_BOORU_VIDEO_UNDER=0 turns it off for a run."""
    forced = os.environ.get("LOCAL_BOORU_VIDEO_UNDER", "").strip().lower()
    if forced in ("0", "off", "no", "false"):
        return False
    if forced in ("1", "on", "yes", "true"):
        return True
    return (settings or {}).get("video_under", True) is not False


class UnderVideo(QObject):
    """The surface under the web view ``view`` in its ``holder``; made when first shown, kept for the run."""

    def __init__(self, holder, view):
        super().__init__(holder)
        self._holder = holder
        self._view = view
        self._surface = None                 # the QQuickWidget (None — not made yet, or it cannot be made here)
        self._component = None               # (kept: what Qt Quick made is not left to the garbage collector)
        self._item = None
        self._sink = None
        self._failed = False
        self._ground = None                  # the page's ground colour before it was made transparent
        self._holder_was = None              # the holder's (palette, fill) before it was made black (``_dark``)
        self._words = ""                     # the subtitles on the surface now
        self.on = False                      # the frames go here (the surface may stay a moment longer: ``settle``)
        self.told = None                     # called when the surface has gone under the page (the page is told)
        self.frames = 0                      # frames drawn here since it was shown (a check looks at it)
        self._jpeg_at = 0.0
        self._settle = QTimer(self)          # the surface covers the page: until the page has drawn itself anew
        self._settle.setSingleShot(True)
        self._settle.timeout.connect(self.settle)
        self._own_ground = QTimer(self)      # … and the page's own ground comes back a moment after that
        self._own_ground.setSingleShot(True)
        self._own_ground.timeout.connect(self._ground_back)

    # ── the surface ─────────────────────────────────────────────────────────
    def _make(self) -> bool:
        if self._surface is not None:
            return True
        if self._failed:
            return False
        try:
            from PySide6.QtGui import QColor
            from PySide6.QtQml import QQmlComponent
            from PySide6.QtQuickWidgets import QQuickWidget
            surface = QQuickWidget(self._holder)
            surface.setObjectName("lb_video_under")
            surface.setClearColor(QColor(0, 0, 0))
            surface.setResizeMode(QQuickWidget.ResizeMode.SizeRootObjectToView)
            # (over the page for a moment when the whole screen is left: the mouse and the keys stay the page's)
            surface.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
            surface.setFocusPolicy(Qt.FocusPolicy.NoFocus)
            component = QQmlComponent(surface.engine(), surface)
            component.setData(_QML, QUrl())
            item = component.create()
            if item is None:
                raise RuntimeError("; ".join(e.toString() for e in component.errors()) or "QML не создался")
            surface.setContent(QUrl(), component, item)
            sink = item.property("sink")
            if sink is None:
                raise RuntimeError("у поверхности нет приёмника кадров")
            surface.hide()
            surface.setGeometry(self._holder.rect())
            self._holder.installEventFilter(self)
            self._surface, self._component, self._item, self._sink = surface, component, item, sink
            return True
        except Exception as exc:  # noqa: BLE001 - no Qt Quick here, a broken graphics path: the page's own picture
            self._failed = True
            _LOG.warning("the window cannot draw the video under the page (%s: %s): the page draws it as before",
                         type(exc).__name__, exc)
            return False

    def eventFilter(self, watched, event):
        if watched is self._holder and event.type() == QEvent.Type.Resize and self._surface is not None:
            self._surface.setGeometry(self._holder.rect())
        return False

    # ── on and off ──────────────────────────────────────────────────────────
    # The surface COVERS the page whenever the picture changes hands (``show``, ``hide``), and takes its place — under
    # the page, or away — when the page has drawn itself for the new state (``settle_soon``: the page says so; else in
    # ``SETTLE_MS``).  Why a cover: the window going full screen shows the page as it was, in a corner of a white
    # screen, then laid out anew; the page's browser has no frame at all for a moment when its ground changes
    # between opaque and transparent (the ground showed for a frame or two — a blink of black or white); and the
    # page's own picture is up to a second old when it gets the picture back.  Under the cover none of it is seen:
    # the video goes on, over the whole window.  While it covers, the page gets every frame too: what the page shows
    # the moment the cover is gone is the frame the surface shows.
    def show(self) -> bool:
        """The whole screen is the player's: the frames go to the surface — over the page for now; under it once the
        page has drawn itself over the whole screen (``settle``; ``told`` — the page is told then that the picture
        is the window's, and draws only its bar).  False — it cannot be done here."""
        if self.on:
            return True
        if not self._make():
            return False
        from PySide6.QtGui import QColor
        page = self._view.page()
        leaving = self._settle.isActive() or self._own_ground.isActive()     # (taken again before it was put away)
        self._own_ground.stop()
        if not leaving or self._ground is None:
            self._ground = QColor(page.backgroundColor())
        self._dark(True)
        self._surface.setGeometry(self._holder.rect())
        self._surface.show()
        self._surface.raise_()
        self.on, self.frames, self._jpeg_at = True, 0, 0.0
        self._settle.start(SETTLE_MS)
        return True

    def hide(self, cover: bool = True) -> None:
        """The whole screen is left: the frames go to the page again (and to the surface, while it is seen).
        ``cover`` — the play goes on in this page: the surface stays over the page until the page has drawn itself
        with its own picture.  Not ``cover`` (another page came, the play is over): taken away at once."""
        if not self.on:
            return
        self.on = False
        try:
            from PySide6.QtGui import QColor
            if cover:
                self._surface.raise_()
            self._view.page().setBackgroundColor(QColor(0, 0, 0))    # (its own colour — after: ``_ground_back``)
        except RuntimeError as exc:              # the window going away
            _LOG.debug("the video not put over the page: %s", exc)
        if cover:
            self._settle.start(SETTLE_MS)
        else:
            self.settle()

    def settle_soon(self) -> None:
        """(the page has drawn itself as it was told: for the window's picture, or with its own again) The cover goes
        in a moment — when that frame of the page is on the window."""
        if self._settle.isActive():
            self._settle.start(SETTLED_MS)

    def settle(self) -> None:
        """The cover is over.  The whole screen: the page's ground transparent (the web view is drawn over everything
        then, blended — what it showed last, its player over the whole screen with its own picture, is what the
        surface under it shows), the surface under the page, and the page is told the picture is the window's
        (``told``).  Left: the surface is taken away."""
        self._settle.stop()
        if self._surface is None:
            return
        try:
            if self.on:
                from PySide6.QtGui import QColor
                self._view.page().setBackgroundColor(QColor(0, 0, 0, 0))
                self._surface.lower()
                if self.told is not None:
                    self.told()
                return
            self._surface.hide()
            self._surface.lower()
            self.clear()
            self._dark(False)
            self._own_ground.start(GROUND_MS)
        except RuntimeError as exc:              # the window going away
            _LOG.debug("the video's cover not put away: %s", exc)

    def _ground_back(self) -> None:
        """The page's ground as it was before (it shows only where a page has not drawn itself)."""
        if self.on:
            return
        try:
            from PySide6.QtGui import QColor
            ground = self._ground if self._ground is not None and self._ground.alpha() == 255 else QColor(255, 255, 255)
            self._view.page().setBackgroundColor(ground)
        except RuntimeError as exc:              # the window going away
            _LOG.debug("the page's ground not put back: %s", exc)

    def _dark(self, on: bool) -> None:
        """The holder's own ground black meanwhile: where the window has grown to the whole screen and nothing is
        drawn yet, it is that — not the system's white."""
        holder = self._holder
        if on and self._holder_was is None:
            from PySide6.QtGui import QColor, QPalette
            self._holder_was = (holder.palette(), holder.autoFillBackground())
            palette = QPalette(holder.palette())
            palette.setColor(QPalette.ColorRole.Window, QColor(0, 0, 0))
            holder.setPalette(palette)
            holder.setAutoFillBackground(True)
        elif not on and self._holder_was is not None:
            palette, fill = self._holder_was
            self._holder_was = None
            holder.setPalette(palette)
            holder.setAutoFillBackground(fill)

    def shown(self) -> bool:
        """The surface is seen: the frames go to it — also while it covers the page after the whole screen was left
        (the page gets every frame then too)."""
        return self.on or self._settle.isActive()

    def covering(self) -> bool:
        """The surface is over the page now (a check looks at it)."""
        return self._settle.isActive()

    def settled(self) -> bool:
        """Nothing of it is left on the window: the surface away, the page's own ground back (a check waits for it)."""
        return not self.on and not self._settle.isActive() and not self._own_ground.isActive()

    def clear(self) -> None:
        """No picture and no words (a play that is over must not show through the next page)."""
        if self._sink is None:
            return
        try:
            from PySide6.QtMultimedia import QVideoFrame
            self._words = ""
            self._sink.setSubtitleText("")
            self._sink.setVideoFrame(QVideoFrame())
        except RuntimeError as exc:              # the window going away: the surface is gone already
            _LOG.debug("the video's surface not cleared: %s", exc)

    # ── the frames ──────────────────────────────────────────────────────────
    def take(self, frame, cues=None) -> bool:
        """(the window's thread) A frame of the play: drawn here.  True — it goes to the page as well (one a second:
        ``JPEG_EVERY``; every one while the surface covers the page).  The subtitles of its moment are the surface's
        words: a track of the file (Qt hands them with the frame), else ``cues`` — a file chosen.  (The surface puts
        its own words on every frame it is given — ``QPlatformVideoSink::setVideoFrame`` —, so the words are told to
        it, not written on the frame.)"""
        try:
            words = str(frame.subtitleText() or "")
            if not words and cues is not None and frame.startTime() >= 0:
                words = cues.at(frame.startTime() / 1_000_000.0) or ""
            if words != self._words:
                self._words = words
                self._sink.setSubtitleText(words)
            self._sink.setVideoFrame(frame)
        except RuntimeError:                         # the window going away: the surface is gone already
            return True
        self.frames += 1
        if not self.on or self._settle.isActive():   # it covers the page (taking the screen, leaving it): the page
            return True                              # gets every frame too
        now = time.monotonic()
        if now - self._jpeg_at >= JPEG_EVERY:
            self._jpeg_at = now
            return True
        return False
