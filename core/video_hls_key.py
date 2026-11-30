"""Read a 16-byte identity key explicitly published in an HLS playlist."""
from __future__ import annotations

from contextlib import nullcontext
from urllib.parse import urlsplit

import requests
from urllib3.exceptions import HTTPError

from core.video_hls import StreamError, TIMEOUT
from core.video_stream_http import SafeSession, web_address


def read_key(session, url: str, playlist_url: str, referer: str, stop) -> bytes | None:
    """The playlist's AES-128 key, held in memory. Honor cancellation and keep credentials on their origin."""
    if stop():
        return None
    origin = referer or (session.origin if isinstance(session, SafeSession) else web_address(playlist_url, ""))
    address = web_address(url, playlist_url)
    secure = "https" in (urlsplit(playlist_url).scheme, urlsplit(origin).scheme)
    headers = {"Accept": "*/*", "Accept-Encoding": "identity", "Referer": origin}
    with (nullcontext(session) if isinstance(session, SafeSession)
          else SafeSession(session, origin, pin_origin=not bool(referer))) as client:
        for _ in range(6):
            if stop():
                return None
            scheme = urlsplit(address).scheme
            if secure and scheme != "https":
                raise StreamError("ключ AES-128 перенаправлен на незашифрованный HTTP")
            secure = secure or scheme == "https"
            try:
                with client.get(address, headers=headers, stream=True, timeout=TIMEOUT, allow_redirects=False) as response:
                    if response.is_redirect:
                        address = web_address(response.headers["Location"], address)
                        continue
                    if response.status_code != 200:
                        raise StreamError(f"сервер ключа AES-128 ответил {response.status_code}")
                    if ("text/html" in response.headers.get("Content-Type", "").lower()
                            or response.headers.get("Content-Encoding", "identity").lower() != "identity"):
                        raise StreamError("сервер прислал ключ AES-128 в неожиданной кодировке")
                    length = response.headers.get("Content-Length")
                    if length is not None and length.strip().lstrip("0") != "16":
                        raise StreamError("сервер должен прислать ровно 16 байт ключа AES-128")
                    if stop():
                        return None
                    key = response.raw.read(17)
                    if len(key) != 16:
                        raise StreamError("сервер должен прислать ровно 16 байт ключа AES-128")
                    return None if stop() else key
            except (requests.RequestException, HTTPError, OSError) as exc:
                raise StreamError("не удалось получить ключ AES-128") from exc
    raise StreamError("слишком много перенаправлений при получении ключа AES-128")
