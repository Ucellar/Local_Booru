"""Grabber cards: one file and the posts of every site that has it.

A post found by a tag search becomes an *entry* (site, post page, MD5, tags, the URLs of its
preview, sample and original, size, kind).  Entries with the same MD5 — one file on several
sites — make one card; an entry without an MD5 (Danbooru hides it on restricted posts) is a card
of its own.  :func:`mark_owned` says which cards the library already has.
"""
from __future__ import annotations

import re
from pathlib import PurePosixPath
from urllib.parse import urljoin, urlparse

VIDEO_EXTS = {"mp4", "webm", "mkv", "mov", "m4v", "avi", "zip"}      # zip: Danbooru ugoira
OWNED_FILE, OWNED_POST, OWNED_TRASH = "file", "post", "trash"
_PREVIEW_MARKS = ("/preview", "thumbnail", "/180x180/", "/360x360/", "/thumb/")
_THUMBNAIL_SIZE = re.compile(r"([1-9][0-9]{0,4})x([1-9][0-9]{0,4})")
_SAMPLE_TYPES = ("sample", "full")
# Small copies a post may name besides the one the parser keeps (Danbooru, Gelbooru, Moebooru's larger preview).
_PREVIEW_FIELDS = ("preview_file_url", "preview_url", "actual_preview_url")


def _ext_of(url: str) -> str:
    try:
        return PurePosixPath(urlparse(url).path).suffix.lower().lstrip(".")
    except ValueError:
        return ""


def _int(value) -> int:
    try:
        return max(0, int(value or 0))
    except (TypeError, ValueError):
        return 0


def _size(raw: dict) -> tuple[int, int]:
    file_info = raw.get("file") if isinstance(raw.get("file"), dict) else {}
    width = _int(raw.get("image_width") or raw.get("width") or file_info.get("width"))
    height = _int(raw.get("image_height") or raw.get("height") or file_info.get("height"))
    return width, height


def _asset_copies(asset: dict, root: str) -> dict:
    """Named reduced copies advertised by the post API, without guessing CDN paths."""
    copies = {}
    variants = asset.get("variants")
    for variant in variants if isinstance(variants, list) else ():
        if not isinstance(variant, dict):
            continue
        kind = variant.get("type")
        if not isinstance(kind, str) or not (_THUMBNAIL_SIZE.fullmatch(kind) or kind in _SAMPLE_TYPES):
            continue
        url = _display_url(variant.get("url"), root)
        if url:
            copies.setdefault(kind, []).append(url)
    return copies


def _display_url(value, root: str) -> str:
    from core.network import is_permanently_disabled_url
    if not isinstance(value, str) or not value.strip():
        return ""
    try:
        url = urljoin(root.rstrip("/") + "/", value.strip())
        parsed = urlparse(url)
        if (parsed.scheme in ("http", "https") and parsed.hostname and not (parsed.username or parsed.password)
                and not is_permanently_disabled_url(url)):
            return url
    except ValueError:
        pass
    return ""


def entry(site, post, raw: dict) -> dict:
    """An entry from a post of a tag search (``site`` — the parser's site client)."""
    from core.downloader_utils import _media_url_groups
    host = site.host
    originals, reduced, _pages = _media_url_groups(raw, host)
    asset = raw.get("media_asset")
    asset = asset if isinstance(asset, dict) else {}
    copies = _asset_copies(asset, site.root)
    sizes = sorted((kind for kind in copies if _THUMBNAIL_SIZE.fullmatch(kind)),
                   key=lambda kind: max(map(int, kind.split("x"))))
    variants = [url for kind in sizes for url in copies[kind]]
    larger = [url for kind in _SAMPLE_TYPES for url in copies.get(kind, ())]
    original = next((url for value in originals if (url := _display_url(value, site.root))), "")
    reduced = [url for value in reduced if (url := _display_url(value, site.root))]
    # Every small copy the post names, the parser's own first: when one address of a site does not answer, the
    # card tries the next small copy before a large one (two preview addresses of one post were lost before).
    nested = raw.get("preview") if isinstance(raw.get("preview"), dict) else {}
    named = [post.preview_url, nested.get("url"), *(raw.get(field) for field in _PREVIEW_FIELDS)]
    small = list(dict.fromkeys(url for value in named if (url := _display_url(value, site.root))))
    small += [url for url in variants if url not in small]
    small += [url for url in reduced if url not in small and any(m in url.lower() for m in _PREVIEW_MARKS)]
    if small and small[0] == original:      # a site that names the file itself as its preview: a small copy first
        small.append(small.pop(0))
    preview = small[0] if small else next(reversed(reduced), "")
    thumbnails = [url for url in small if url != preview]
    # The larger copy for the post view: a sample when the site has one; when it has none (a small
    # picture: Danbooru's large_file_url is the file itself) the original — never the preview again.
    samples = [u for u in reduced if u not in small and u != preview and not any(m in u.lower() for m in _PREVIEW_MARKS)]
    sample = next(iter(samples or larger), "") or original or (variants[-1] if variants else preview)
    file_info = raw.get("file") if isinstance(raw.get("file"), dict) else {}
    ext = str(raw.get("file_ext") or file_info.get("ext") or asset.get("file_ext") or
              _ext_of(original or sample)).lower().lstrip(".")
    width, height = _size(raw)
    return {
        "site": host, "label": site.label, "post_id": str(post.post_id), "url": post.url, "md5": post.md5,
        "rating": post.rating, "tags": list(post.tags), "groups": post.groups, "sources": list(post.sources),
        "preview": preview, "sample": sample, "original": original, "width": width, "height": height,
        "thumbnails": thumbnails, "larger_copies": [*samples, *larger],
        "ext": ext, "video": ext in VIDEO_EXTS, "raw": raw,
    }


def card_key(item: dict) -> str:
    if item.get("md5"):
        return f"m:{item['md5']}"
    key = f"p:{item['site']}:{item['post_id']}"
    media_key = (item.get("raw") or {}).get("media_key")
    return f"{key}:{media_key}" if media_key else key


def new_card(item: dict) -> dict:
    return {"key": card_key(item), "md5": item.get("md5") or "", "entries": [item], "owned": "", "image_id": 0}


def _entry_source(item: dict) -> str:
    # A gallery page is shared by its attachments; the individual file URL identifies the card.
    return (item.get("original") if (item.get("raw") or {}).get("media_key") else item.get("url")) or ""


def identities(card: dict) -> list:
    """What «Скрыть» remembers (core/grabber_exclusions): the MD5, the post pages, the files."""
    out = [("key", card["key"])]
    if card.get("md5"):
        out.append(("md5", card["md5"]))
    for item in card["entries"]:
        if not (item.get("raw") or {}).get("media_key"):
            out.append(("post_url", item.get("url")))
        if item.get("original"):
            out.append(("file_url", item["original"]))
    return out


def is_hidden(card: dict, hidden: set) -> bool:
    from core.grabber_exclusions import compact_identities
    return any(f"{typ}:{value}" in hidden for typ, value in compact_identities(identities(card)))


def tags_of(card: dict) -> list:
    """Tags of every site of the card, in order of first appearance."""
    seen, out = set(), []
    for item in card["entries"]:
        for tag in item.get("tags") or []:
            low = str(tag).lower()
            if low not in seen:
                seen.add(low)
                out.append(str(tag))
    return out


def mark_owned(settings: dict, cards: list) -> None:
    """``owned`` of each card: «file» — the same file is in the library (its MD5, or a site MD5 of
    a card, or its gallery attachment URL), «post» — one of its posts is a source of a card (found by reverse search: maybe not
    the same bytes), «trash» — the file is in the trash; ``image_id`` — that card."""
    from core.database.connection import db
    from core.media_utils import host_from_url
    md5s = sorted({c["md5"] for c in cards if c.get("md5")})
    sources: dict[str, list] = {}
    for card in cards:
        for item in card["entries"]:
            if source := _entry_source(item):
                sources.setdefault(host_from_url(source), []).append(source)
    by_md5: dict[str, tuple] = {}
    by_source: dict[str, tuple] = {}

    def keep(store: dict, key: str, image_id: int, deleted: int) -> None:
        old = store.get(key)
        if old is None or (old[1] and not deleted):            # a live card beats one in the trash
            store[key] = (int(image_id), int(deleted or 0))

    with db(settings, readonly=True) as con:
        for start in range(0, len(md5s), 400):
            chunk = md5s[start:start + 400]
            marks = ",".join("?" for _ in chunk)
            for md5, image_id, deleted in con.execute(
                    f"SELECT hash_md5, id, deleted FROM images WHERE hash_md5 IN ({marks})", chunk):
                keep(by_md5, str(md5).lower(), image_id, deleted)
            for md5, image_id, deleted in con.execute(
                    f"SELECT a.site_md5, i.id, i.deleted FROM image_site_md5_aliases a JOIN images i ON i.id=a.image_id "
                    f"WHERE a.site_md5 IN ({marks})", chunk):
                keep(by_md5, str(md5).lower(), image_id, deleted)
        for host, urls in sources.items():
            urls = sorted(set(urls))
            for start in range(0, len(urls), 400):
                chunk = urls[start:start + 400]
                marks = ",".join("?" for _ in chunk)
                for url, image_id, deleted in con.execute(
                        f"SELECT s.url, i.id, i.deleted FROM sources s JOIN image_sources x ON x.source_id=s.id "
                        f"JOIN images i ON i.id=x.image_id WHERE s.host=? AND s.url IN ({marks})", [host, *chunk]):
                    keep(by_source, str(url), image_id, deleted)
    for card in cards:
        hit = by_md5.get(card.get("md5") or "")
        if hit and not hit[1]:
            card["owned"], card["image_id"] = OWNED_FILE, hit[0]
            continue
        entry_hit = next(((i, by_source[source]) for i in card["entries"]
                          if (source := _entry_source(i)) in by_source), None)
        page_hit = entry_hit[1] if entry_hit else None
        if page_hit and not page_hit[1]:
            kind = OWNED_FILE if (entry_hit[0].get("raw") or {}).get("media_key") else OWNED_POST
            card["owned"], card["image_id"] = kind, page_hit[0]
        elif hit or page_hit:
            card["owned"], card["image_id"] = OWNED_TRASH, (hit or page_hit)[0]
        else:
            card["owned"], card["image_id"] = "", 0
