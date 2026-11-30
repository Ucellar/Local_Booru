"""A bounded cache of the posters found by the video downloader.

Cards outlive the current title search. Keep only image bytes and opaque keys,
so a waiting or restored download can show its poster without refetching it.
"""
from __future__ import annotations

import hashlib
import io
import json
import logging
import re
import threading
import time
from collections import OrderedDict
from pathlib import Path
from urllib.parse import quote, urljoin, urlsplit

from core import title_covers
from core.file_safety import atomic_write_bytes

MAX_POSTERS = 256
MAX_BYTES = 256 * 1024
MAX_SIDE = 960
_KEY = re.compile(r"[0-9a-f]{64}")
_YUMMY_HOSTS = ("yummyani.me", "yummy-anime.ru", "yani.tv")
_YUMMY_ALIAS = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,200}")
_YUMMY_ITEM = re.compile(r"/catalog/item/(" + _YUMMY_ALIAS.pattern + r")(?:/|$)")
_LOCK = threading.Lock()
_LOOKUP_LOCK = threading.Lock()
_LOOKUPS: set[str] = set()
_RETRY: OrderedDict[str, float] = OrderedDict()
_PENDING: OrderedDict[str, tuple] = OrderedDict()
_MISSED: OrderedDict[str, float] = OrderedDict()   # (v5.44.208) lookups that ended with no picture: key → when
_WORKERS = 0
_MAX_PENDING = 64
_LOG = logging.getLogger("local_booru.video_covers")


def _directory() -> Path:
    from core.paths import CACHE_DIR

    return CACHE_DIR / "video_download_covers"


def address_key(address: str) -> str:
    """Stable image key without retaining a source address as text."""
    if re.fullmatch(r"local-anime:[0-9a-f]{64}", address):
        return address.partition(":")[2]
    try:
        parts = urlsplit(address.strip())
        if parts.scheme not in ("http", "https") or not parts.hostname:
            return ""
        netloc = parts.hostname.removeprefix("www.")
        if ":" in netloc:
            netloc = f"[{netloc}]"
        if parts.port not in (None, 80 if parts.scheme == "http" else 443):
            netloc += f":{parts.port}"
        if "@" in parts.netloc:
            netloc = parts.netloc.rsplit("@", 1)[0] + "@" + netloc
        name = parts._replace(netloc=netloc, path=parts.path.rstrip("/"), fragment="").geturl()
    except ValueError:
        return ""
    return hashlib.sha256(name.encode("utf-8")).hexdigest()


def yummy_alias(address: str) -> str:
    """A known YummyAnime address, independent of the available player integration."""
    if not address:
        return ""
    try:
        parts = urlsplit(address)
        host = parts.hostname or ""
    except ValueError:
        return ""
    if parts.scheme not in ("http", "https") or not any(host == h or host.endswith("." + h) for h in _YUMMY_HOSTS):
        return ""
    match = _YUMMY_ITEM.search(parts.path)
    return match[1] if match else ""


def catalog_key(address: str) -> str:
    """Recognize the same video title through its feed, alternate host or pasted address."""
    from core.video_watch import key_of

    alias = yummy_alias(address)
    identity = f"yummy:{alias}" if alias else key_of(address) if address else ""
    return hashlib.sha256(f"catalog:{identity}".encode("utf-8")).hexdigest() if identity else ""


def _fit(data: bytes) -> bytes:
    """Keep small originals and scale larger images for the banner."""
    from PIL import Image

    if not title_covers.picture_ext(data):
        return b""
    with Image.open(io.BytesIO(data)) as poster:
        if poster.width * poster.height > 24_000_000:
            return b""
        if len(data) <= MAX_BYTES and max(poster.size) <= MAX_SIDE:
            poster.verify()
            return data
        poster.thumbnail((MAX_SIDE, MAX_SIDE), Image.Resampling.LANCZOS)
        resized = io.BytesIO()
        poster.convert("RGB").save(resized, "JPEG", quality=82)
    data = resized.getvalue()
    return data if len(data) <= MAX_BYTES else b""


def _prune(folder: Path, suffix: str = ".img") -> None:
    entries = []
    for path in folder.glob(f"*{suffix}"):
        if _KEY.fullmatch(path.stem):
            try:
                entries.append((path.stat().st_mtime_ns, path))
            except OSError:
                continue
    entries.sort(reverse=True)
    for _mtime, old in entries[MAX_POSTERS:]:
        try:
            old.unlink(missing_ok=True)
        except OSError:
            continue


def remember(address: str, poster: tuple) -> str:
    """Keep a poster already obtained during Find and return its opaque key."""
    return _remember(poster, address_key(address))


def remember_catalog(address: str, poster: tuple) -> None:
    """Keep a fetched catalog poster separately from page screenshots and download previews."""
    key = catalog_key(address)
    if key:
        _remember(poster, key)


def _remember(poster: tuple, key: str) -> str:
    try:
        original = bytes(poster[0])
        current = picture(key=key)
        if current and current[0] == original:
            return key
        data = _fit(original)
        if not data:
            return ""
        key = key or hashlib.sha256(data).hexdigest()
        folder = _directory()
        with _LOCK:
            current = picture(key=key)
            if current is None or current[0] != data:
                atomic_write_bytes(folder / f"{key}.img", data)
                _prune(folder)
        return key
    except Exception:  # noqa: BLE001 - caching a poster must never fail the search for downloadable files
        return ""


def picture(address: str = "", *, key: str = "") -> tuple[bytes, str] | None:
    """Read a cached image locally. Old queue entries can resolve by address."""
    path = _path(key or address_key(address))
    if path is None:
        return None
    try:
        if path.is_symlink():
            return None
        with path.open("rb") as file:
            data = file.read(MAX_BYTES + 1)
    except OSError:
        return None
    ext = title_covers.picture_ext(data)
    return (data, title_covers.content_type(ext)) if ext and len(data) <= MAX_BYTES else None


def _path(key: str) -> Path | None:
    return _directory() / f"{key}.img" if _KEY.fullmatch(key) else None


def local_picture(path: Path) -> tuple[bytes, str] | None:
    """Read an existing library poster, bounded by the cover importer limit."""
    try:
        with path.open("rb") as file:
            data = file.read(title_covers.MAX_PICTURE + 1)
    except OSError:
        return None
    ext = title_covers.picture_ext(data)
    return (data, title_covers.content_type(ext)) if ext and len(data) <= title_covers.MAX_PICTURE else None


def catalog_picture(address: str) -> tuple[bytes, str] | None:
    return picture(key=catalog_key(address))


def site_picture(address: str) -> tuple[bytes, str] | None:
    """Catalog art takes priority over other images gathered during download discovery."""
    return catalog_picture(address) or picture(address)


def site_stamp(address: str, *, catalog_only: bool = False) -> str:
    """Only stat cached files when building a shelf; read poster bytes at the picture route."""
    keys = (catalog_key(address),) if catalog_only else (catalog_key(address), address_key(address))
    for key in keys:
        path = _path(key)
        if path is not None:
            try:
                stat = path.stat()
            except OSError:
                continue
            return f"{key[:12]}-{stat.st_mtime_ns:x}-{stat.st_size:x}"
    return ""


def anime_source(address: str, settings: dict) -> tuple[str, str]:
    if not address:
        return "", ""
    alias = yummy_alias(address)
    if alias:
        return "yummy", alias
    if re.fullmatch(r"local-anime:[0-9a-f]{64}", address):
        return "local", ""
    from core import video_sources

    alias = video_sources.release_alias(address, video_sources.site_address(settings.get("aniliberty_url") or ""))
    if alias:
        return "aniliberty", alias
    linked = linked_alias(address)
    return ("linked", linked) if linked else ("", "")


def series_address(series) -> str:
    from core import video_library

    source = str(series.info.get("source_url") or "")
    if not yummy_alias(source):
        linked = video_library.PROGRESS.linked().get(series.id, "")
        if linked.startswith("yummy:") and _YUMMY_ALIAS.fullmatch(linked[6:]):
            return canonical_address(linked[6:])
    return metadata_address(source, series_meta(series))


def series_meta(series) -> dict:
    return {**series.info, "title": series.info.get("title") or series.title}


def metadata_address(source: str, meta: dict) -> str:
    """A local cover identity includes release facts so edits invalidate earlier matches."""
    from core import video_sources

    if yummy_alias(source) or video_sources.release_alias(source, ""):
        return source
    ids = meta.get("ids") or {}
    genres = meta.get("genres") or []
    markers = [meta.get("type"), meta.get("poster_from"), *(genres if isinstance(genres, list) else [genres])]
    if not (_yummy_poster_url(str(meta.get("poster_from") or ""))
            or isinstance(ids, dict) and any(ids.get(k) for k in ("mal", "shikimori"))
            or any(re.search(r"\b(anime|аниме|yummyanime|ova|ona)\b", str(value), re.I) for value in markers)):
        return source
    facts = [source, meta.get("title"), meta.get("alt_titles"), meta.get("year"), meta.get("type"), ids]
    digest = hashlib.sha256(json.dumps(facts, sort_keys=True, ensure_ascii=False).encode()).hexdigest()
    return "local-anime:" + digest


def canonical_address(alias: str) -> str:
    from core.catalog import YUMMY_SITE

    return f"{YUMMY_SITE}/catalog/item/{quote(alias, safe='')}"


def _ref_file(address: str) -> Path | None:
    key = address_key(address)
    return _directory() / f"{key}.ref" if key else None


def linked_alias(address: str) -> str:
    path = _ref_file(address)
    if path is None:
        return ""
    try:
        if path.is_symlink():
            return ""
        with path.open("rb") as file:
            alias = file.read(202).decode("ascii")
    except (OSError, UnicodeError):
        return ""
    return alias if _YUMMY_ALIAS.fullmatch(alias) else ""


def cached_anime_picture(address: str) -> tuple | None:
    alias = yummy_alias(address) or linked_alias(address)
    return catalog_picture(canonical_address(alias)) if alias else None


def anime_stamp(address: str) -> str:
    alias = yummy_alias(address) or linked_alias(address)
    return site_stamp(canonical_address(alias), catalog_only=True) if alias else ""


def remember_alias(address: str, alias: str) -> None:
    path = _ref_file(address)
    if path is not None and _YUMMY_ALIAS.fullmatch(alias):
        try:
            with _LOCK:
                atomic_write_bytes(path, alias.encode("ascii"))
                _prune(path.parent, ".ref")
        except OSError as exc:
            _LOG.debug("YummyAnime poster identity cache: %s", type(exc).__name__)


def _yummy_json(path: str, settings: dict):
    from core import catalog

    data = catalog._net().json(catalog._yummy_api(settings) + path, what="YummyAnime", headers=catalog._headers("yummy"))
    if isinstance(data, dict) and data.get("error"):
        return None
    return data.get("response", data) if isinstance(data, dict) else data


def _yummy_item(alias: str, settings: dict) -> dict:
    row = _yummy_json("/anime/" + quote(alias, safe=""), settings)
    return row if isinstance(row, dict) and row.get("anime_url") == alias else {}


def _ids(row: dict) -> dict:
    info = row.get("remote_ids")
    if not isinstance(info, dict):
        return {}
    return {key: int(str(info[field])) for key, field in (("mal", "myanimelist_id"), ("shikimori", "shikimori_id"))
            if field in info and str(info[field]).isascii() and str(info[field]).isdigit() and int(str(info[field])) > 0}


def _same_release(ours, theirs: dict) -> bool:
    shared = set(ours.ids) & set(theirs)
    return bool(shared) and all(ours.ids[key] == theirs[key] for key in shared)


def _release_meta(release: dict) -> dict:
    from core.video_sources import ids_of

    names = release.get("name") if isinstance(release.get("name"), dict) else {}
    return {"title": names.get("main"), "alt_titles": [names.get("english"), names.get("alternative")],
            "year": release.get("year"), "ids": ids_of(release)}


def _match_alias(release_alias: str, settings: dict, meta: dict) -> str:
    from core import video_sources as source

    raw_ids = meta.get("ids")
    normalized = {key: int(str(raw_ids[key])) for key in ("mal", "shikimori")
                  if isinstance(raw_ids, dict) and re.fullmatch(r"[1-9][0-9]{0,8}", str(raw_ids.get(key)))}
    local = source.title_of({**meta, "ids": normalized})
    if release_alias and (not local.names or not local.ids):
        release = source.AniLiberty(source.site_address(settings.get("aniliberty_url") or "")).release(release_alias)
        if not release:
            return ""
        local = source.title_of(_release_meta(release))
    if not local.names or not local.ids and not (local.year and local.kind):
        return ""
    matches = set()
    checked = set()
    local_names = {source.norm(name) for name in local.names}
    for name in local.names[:2]:
        rowset = _yummy_json("/anime?limit=20&q=" + quote(name[:160], safe=""), settings)
        if isinstance(rowset, dict):
            rowset = rowset.get("data")
        if not isinstance(rowset, list):
            continue
        if not local.ids and len(rowset) >= 20:
            return ""
        for row in rowset[:20]:
            if not isinstance(row, dict):
                continue
            alias = row.get("anime_url")
            if not isinstance(alias, str) or not _YUMMY_ALIAS.fullmatch(alias) or alias in checked:
                continue
            year = str(row.get("year") or "")
            if local.year and year.isdigit() and int(year) != local.year:
                continue
            theirs = _ids(row)
            shared = set(theirs) & set(local.ids)
            other = row.get("other_titles")
            names = [row.get("title"), row.get("title_en")] + (other if isinstance(other, list) else [])
            if shared and not _same_release(local, theirs):
                continue
            if not shared and not {source.norm(n) for n in names if isinstance(n, str)} & local_names:
                continue
            if len(checked) >= 8:
                return ""
            checked.add(alias)
            details = _yummy_item(alias, settings)
            if not details and not local.ids:
                return ""
            year = str(details.get("year") or "")
            kind = details.get("type")
            kind = source.kind_of(kind.get("name", "")) if isinstance(kind, dict) else ""
            if local.kind and kind and local.kind != kind:
                continue
            exact = (not local.ids and local.year == (int(year) if year.isdigit() else 0)
                     and local.kind == kind and source.norm(local.names[0]) in
                     {source.norm(details.get(field)) for field in ("title", "title_en")})
            if (exact or _same_release(local, _ids(details))) and not (local.year and year.isdigit() and int(year) != local.year):
                matches.add(alias)
    return next(iter(matches)) if len(matches) == 1 else ""


def _warm(address: str, site: str, alias: str, key: str, settings: dict, meta: dict) -> None:
    from core import manhwa_search

    canonical = ""
    why = "YummyAnime не дал постера"
    try:
        if site in ("aniliberty", "local"):
            alias = linked_alias(address) or _match_alias(alias, settings, meta)
            if not alias:
                why = "тайтл не связан с релизом YummyAnime"
                return
            remember_alias(address, alias)
        canonical = canonical_address(alias)
        if catalog_picture(canonical):
            return
        row = _yummy_item(alias, settings)
        if not row:
            why = "YummyAnime не ответил о тайтле"
        variants = row.get("poster")
        if isinstance(variants, dict):
            why = "картинка постера не скачалась"
            for candidate in dict.fromkeys(variants.get(size) for size in ("fullsize", "big", "medium", "small")
                                           if isinstance(variants.get(size), str) and variants[size]):
                got = manhwa_search.fetch_cover(urljoin(canonical, candidate), canonical)
                if got:
                    remember_catalog(canonical, got)
                    if catalog_picture(canonical):
                        return
    except Exception as exc:  # noqa: BLE001 - retry on a later card request
        # (v5.44.212) said in the journal: at «debug» it never was, and why a poster of «Загрузки» did not come stayed
        # unknown
        from core.redaction import sanitize_text
        _LOG.info("YummyAnime poster lookup of %s failed: %s: %s", alias or address_key(address)[:12],
                  type(exc).__name__, sanitize_text(str(exc))[:200])
    finally:
        got = bool(canonical and catalog_picture(canonical))
        if not got:
            _LOG.info("YummyAnime poster of %s not had: %s", alias or address_key(address)[:12], why)
        with _LOOKUP_LOCK:
            _LOOKUPS.discard(key)
            if got:
                _MISSED.pop(key, None)
            else:
                _MISSED[key] = time.monotonic()
                _MISSED.move_to_end(key)
                while len(_MISSED) > MAX_POSTERS:
                    _MISSED.popitem(last=False)


def missed(address: str, settings: dict) -> bool:
    """(v5.44.208) The last YummyAnime lookup of this title ended without a picture and no other is running: an old
    anime folder with no tie to a release (no ids, no year), the site down.  The page then shows the title's own
    poster or a frame of its first episode — not «Обложка» until the next lookup finds one (it is tried again every
    90 s; a picture found later takes its place)."""
    site, alias = anime_source(address, settings)
    if not site:
        return False
    linked = alias if site == "yummy" else linked_alias(address)
    key = f"yummy:{linked}" if linked else address_key(address)
    with _LOOKUP_LOCK:
        return key in _MISSED and key not in _LOOKUPS and key not in _PENDING


def _lookup_worker() -> None:
    global _WORKERS
    while True:
        with _LOOKUP_LOCK:
            if not _PENDING:
                _WORKERS -= 1
                return
            _key, args = _PENDING.popitem(last=False)
        _warm(*args)


def anime_picture(address: str, settings: dict, meta: dict | None = None, *,
                  local: tuple | None = None) -> tuple[bool, tuple | None]:
    """Whether this is an anime source and its locally available YummyAnime artwork."""
    site, alias = anime_source(address, settings)
    if not site:
        return False, None
    linked = alias if site == "yummy" else linked_alias(address)
    if linked:
        stored = catalog_picture(canonical_address(linked))
        if stored:
            return True, stored
    if local:
        return True, local
    key = f"yummy:{linked}" if linked else address_key(address)
    now = time.monotonic()
    global _WORKERS
    with _LOOKUP_LOCK:
        if key not in _LOOKUPS and len(_LOOKUPS) < _MAX_PENDING and now >= _RETRY.get(key, 0):
            _LOOKUPS.add(key)
            _RETRY[key] = now + 90
            _RETRY.move_to_end(key)
            while len(_RETRY) > MAX_POSTERS:
                _RETRY.popitem(last=False)
            _PENDING[key] = (address, site, alias, key, dict(settings), dict(meta or {}))
            if _WORKERS < 2:
                _WORKERS += 1
                threading.Thread(target=_lookup_worker, name="yummy-cover", daemon=True).start()
    return True, None


def manual_poster(path: Path, info: dict, keys=()) -> bool:
    """A recorded explicit choice, an edited import, or a separate hand-placed file."""
    record = title_covers.chosen(keys) if keys else None
    if record and record.get("how") in ("site", "own") and record.get("md5") == title_covers._md5_file(path):
        return True
    if path.name != info.get("poster_file"):
        return True
    from core.video_meta_import import _ours

    return bool(info.get("poster_md5")) and not _ours(path, info)


def local_poster(candidates: list[Path], info: dict, keys=(), *, anime: bool = False) -> str:
    from core import video_library, video_meta_import

    if not anime:
        return video_meta_import.preferred_poster(candidates, info)
    first = video_library._find_poster(candidates)
    if first and not manual_poster(Path(first), info, keys):
        rest = [candidate for candidate in candidates if str(candidate) != first]
        return video_library._find_poster(rest) or first
    return first


def saved_yummy_poster(path: Path, info: dict, address: str) -> tuple | None:
    """Recover artwork already written by the importer even without network or global cache."""
    if path.name != info.get("poster_file"):
        return None
    from core.video_meta_import import _ours

    recorded = str(info.get("poster_from") or "")
    known_bytes = bool(info.get("poster_md5")) and _ours(path, info)
    if recorded == "YummyAnime":
        return local_picture(path) if known_bytes else None
    # Old metadata named the Yummy image URL rather than its catalog source.
    # Require the same title source and the official poster directory on a Yummy host.
    if not _yummy_poster_url(recorded):
        return None
    return local_picture(path) if known_bytes or not info.get("poster_md5") else None


def _yummy_poster_url(recorded: str) -> bool:
    try:
        parts = urlsplit(recorded)
        host = parts.hostname or ""
    except ValueError:
        return False
    return (parts.scheme in ("http", "https") and "/posters/" in parts.path
            and any(host == domain or host.endswith("." + domain) for domain in _YUMMY_HOSTS))
