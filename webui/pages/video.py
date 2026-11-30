"""A video played by the program inside the page (webui/video_relay.py): its frames and its state."""
from __future__ import annotations

from webui.server import Request, Response
from webui.video_relay import RELAY

BOUNDARY = "lbframe"
KEEP_ALIVE = 5.0           # a paused video sends its last frame again this often: the stream stays open
# (v5.44.224) The beginning of a part.  The window's browser shows a part of such an answer only when the NEXT part
# has begun (Chromium: the picture is renewed when the next part's headers are read), so the beginning of the next
# part goes out with every frame.  Sent before the frame, as it was, every picture was one frame behind: a paused
# video stood on the frame before its last, and a jump made on pause showed the place left — until the frame sent
# again ``KEEP_ALIVE`` seconds later.
PART = f"--{BOUNDARY}\r\nContent-Type: image/jpeg\r\n\r\n".encode("ascii")


def register(router) -> None:
    router.add("GET", r"/video/live/(?P<token>[A-Za-z0-9_-]{6,64})", live)
    router.add("GET", r"/api/video/state", state)


def live(req: Request) -> Response:
    """The frames of one play as an endless ``multipart/x-mixed-replace`` answer: the page's picture shows every
    new frame.  It ends when the play does (another video, another page, the program closed it)."""
    token = req.params["token"]
    if not RELAY.active(token):
        return Response.not_found("Это видео уже не играет")

    def frames():
        seq, idle = 0, 0.0
        yield PART
        while True:
            got = RELAY.next_frame(token, seq, timeout=1.0)
            if got is None:
                if not RELAY.active(token):
                    return
                idle += 1.0
                if idle < KEEP_ALIVE or seq == 0:
                    continue
                got = RELAY.next_frame(token, seq - 1, timeout=0)      # the last frame once more
                if got is None:
                    continue
            idle = 0.0
            seq, jpeg = got
            yield jpeg + b"\r\n" + PART

    return Response(200, b"", f"multipart/x-mixed-replace; boundary={BOUNDARY}", stream=frames())


def state(req: Request) -> Response:
    return Response.json(RELAY.state(req.arg("token")))
