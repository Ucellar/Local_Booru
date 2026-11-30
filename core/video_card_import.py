"""Destination and gallery registration of one video found by the download form."""
from __future__ import annotations

import hashlib
import sqlite3
from pathlib import Path

from core import video_download as D
from core.storage_roots import configured_output_root
from core.video_card_kind import is_single


def prepare(found: D.Found, settings: dict, *, address: str = "", series_only: bool = False) -> None:
    """Choose the destination from the full offer. Finding a video creates no folder or card."""
    if found.single is None:
        found.single = not series_only and is_single(found)
    if not found.single:
        return
    remote = found.files[0]
    requested = address.partition("#")[0]
    if requested and D.restorable_address(requested):
        found.card_source = requested
    identity = found.card_source or found.page.url or remote.url
    digest = hashlib.sha256(identity.encode("utf-8")).hexdigest()[:24]
    found.folder = Path(configured_output_root(settings)) / "downloads" / "found" / "media" / digest
    D._look_at_folder(found.folder, found.files)
    found.card_existing = None
    source = found.card_source or found.page.url or ""
    if remote.have not in {"other", "part"}:
        found.card_existing = _existing(settings, D.target_of(found.folder, remote),
                                         source if D.restorable_address(source) else "")
        remote.have = "whole" if found.card_existing else ""


def _existing(settings: dict, target: Path, source: str) -> Path | None:
    """An exact merge or a library move may have put the previously downloaded file elsewhere."""
    from core.database.connection import db
    from core.paths import DB_DIR
    if not (Path(settings.get("sqlite_db_folder") or DB_DIR) / "local_booru_index.sqlite3").is_file():
        return None
    try:
        with db(settings, readonly=True) as con:
            if target.is_file():
                row = con.execute("""SELECT 1 FROM images i JOIN video_download_cards v ON v.image_id=i.id
                                     WHERE i.path=? AND i.deleted=0""", (str(target),)).fetchone()
                return target if row else None
            if not source:
                return None
            rows = con.execute(
                """SELECT i.path FROM sources s JOIN image_sources x ON x.source_id=s.id
                   JOIN video_download_cards v ON v.image_id=x.image_id JOIN images i ON i.id=x.image_id
                   WHERE s.url=? AND i.deleted=0 LIMIT 2""", (source,)
            ).fetchall()
    except sqlite3.OperationalError:
        return None
    if len(rows) == 1:
        path = Path(rows[0]["path"])
        if path.is_file():
            return path
    return None


def register(found: D.Found, remote: D.Remote, settings: dict, path: Path) -> int:
    """Apply the usual content-hash, trash and metadata rules and mark the resulting live card."""
    from core import video_download_covers
    from core.database.storage import mark_video_download_card
    from core.import_pipeline import register_media_import
    urls = [u for u in (found.card_source, found.page.url) if u and D.restorable_address(u)]
    result = register_media_import(settings, path, sources=urls, post_url=urls[0] if urls else "",
                                   status="downloaded_found", origin="downloader")
    card_id = int(result.get("image_id") or 0)
    if card_id <= 0:
        if result.get("action") in {"skip_trashed", "skip_deleted"}:
            raise D.DownloadError("Это видео уже удалено из медиатеки")
        raise D.DownloadError("Не удалось зарегистрировать видео в медиатеке")
    poster = found.poster_key
    if found.poster and not poster:
        poster = video_download_covers.remember(urls[0] if urls else "", found.poster)
    title = found.title or remote.title or path.stem
    mark_video_download_card(settings, card_id, D.failure_text(title)[:300], poster, expected_md5=result["md5"])
    found.card_existing = Path(result["canonical_path"])
    return card_id
