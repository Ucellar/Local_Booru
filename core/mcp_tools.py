"""(v5.44.221) The tools of the program's MCP server (``core/mcp_server.py``): what an AI may ask of the program.

Each tool is of a part of the program (``mcp_server.SECTIONS``) or of a feature (``sql``, ``pictures``, ``actions``),
and is listed and answered only when :class:`mcp_server.Policy` opens it.  The answers are text (JSON) — what the
pages show, read the way the pages read it (``webui/data.py``, the libraries of video, manga and manhwa,
``core/download_history``); the mode «SFW / Всё / NSFW» judges the titles as the pages do (``content_mode.shows`` and
``content_marks``), and the gallery is not there in «SFW».  The descriptions are in English: models choose tools by
them best; the data is as the program keeps it.

* reading — ``library_overview``, ``gallery_search``, ``gallery_card``, ``gallery_tags``, ``video_list``,
  ``video_series``, ``manga_list``, ``manga_item``, ``manhwa_list``, ``manhwa_title``, ``downloads_history``,
  ``program_journal``;
* ``sql_schema``, ``sql_query`` — a question of its own to the base: a connection opened read-only, the base's own
  check that nothing but reading is done (``PRAGMA query_only``), an authorizer that lets only SELECT read and never a
  table of keys, sessions and pairings (``_SECRET``), a limit of rows and of seconds;
* ``show_picture`` — a card, a page of a manga or a manhwa, a frame of an episode: a JPEG no larger than asked;
* actions — ``card_set_rating``, ``card_set_favorite``, ``card_to_trash``, ``card_restore``: what the card's page does
  (``webui/pages/api.py``), only in the running program.
"""
from __future__ import annotations

import base64
import io
import json
import logging
import re
import time
from pathlib import Path

from core.redaction import sanitize_text

_LOG = logging.getLogger("local_booru.mcp")

MAX_TEXT = 60_000                     # characters of one answer at most (the rest: said cut)
SQL_ROWS = 200
SQL_SECONDS = 10.0
PICTURE_SIDE = 768
PICTURE_MAX = 1280
_SECRET = re.compile(r"cookie|token|secret|password|passwd|credential|api_?key|auth|session|pair|protected|blob",
                     re.I)


def _schema(properties: dict | None = None, required: tuple = ()) -> dict:
    out = {"type": "object", "properties": properties or {}, "additionalProperties": False}
    if required:
        out["required"] = list(required)
    return out


_INT = {"type": "integer"}
_STR = {"type": "string"}
_BOOL = {"type": "boolean"}
_PAGE = {"page": {**_INT, "minimum": 1, "description": "Page number, from 1."},
         "per_page": {**_INT, "minimum": 1, "maximum": 50, "description": "Results per page (default 20)."}}

# name -> (what opens it: a section or a feature, read only, title, description, input schema)
TOOLS = {
    "library_overview": (None, True, "Overview", (
        "What is in the owner's Local Booru and what you may read: counts of the gallery, video series, manga and "
        "manhwa, the content mode (SFW/all/NSFW), the parts open to you, and how to search. Call it first."),
        _schema()),
    "gallery_search": ("gallery", True, "Search the gallery", (
        "Search the gallery (pictures and videos with booru tags). query: tags separated by spaces (all must match), "
        "-tag excludes, a/b means either, * is a wildcard (artist_*); also md5:<hash>, id:<n>, type:video|gif|image, "
        "rating:4, size:+5mb, width:1920. section: all, favorites, inbox (new), archive, no_match (Брак), trash, "
        "videos. site: a booru host (e621.net, danbooru.donmai.us…) to search only its tags. Returns cards with "
        "their main tags; use gallery_card for everything about one."),
        _schema({"query": {**_STR, "description": "Tags and filters, e.g. 'cat_ears -monochrome rating:4'."},
                 "section": {**_STR, "enum": ["all", "favorites", "inbox", "archive", "no_match", "trash", "videos"]},
                 "site": {**_STR, "description": "Only this site's tags (a host), or empty."},
                 "order": {**_STR, "enum": ["newest", "oldest", "parsed_newest", "parsed_oldest", "filename"]},
                 **_PAGE})),
    "gallery_card": ("gallery", True, "One gallery card", (
        "Everything about one gallery card: its file, size, rating, favourite, its tags by site and category, its "
        "post pages on the sites, notes, why it is in the trash."),
        _schema({"id": {**_INT, "description": "The card's number (from gallery_search)."}}, ("id",))),
    "gallery_tags": ("gallery", True, "Gallery tags", (
        "The gallery's tags with how many cards have each, most used first. filter: part of the name or a pattern "
        "with * (e.g. 'blue_*'); category: artist, character, copyright, species, general, meta…"),
        _schema({"filter": _STR, "category": _STR,
                 "limit": {**_INT, "minimum": 1, "maximum": 500, "description": "Default 100."}})),
    "video_list": ("video", True, "Video series", (
        "The series and videos of the «Видео» library: title, episodes, how many were watched, when last watched, "
        "the owner's rating, year, genres. query searches titles, alternative titles, genres, studio, voice-over."),
        _schema({"query": _STR, **_PAGE})),
    "video_series": ("video", True, "One series", (
        "One series: its description and facts, every episode with its files (voice-overs), what was watched and "
        "where it was stopped, where its opening and ending are."),
        _schema({"id": {**_STR, "description": "The series id from video_list."}}, ("id",))),
    "manga_list": ("manga", True, "Manga", (
        "The manga library: title, pages or chapters, tags, authors, what was read. query searches titles, tags, "
        "authors."),
        _schema({"query": _STR, **_PAGE})),
    "manga_item": ("manga", True, "One manga", (
        "One manga or series of chapters: titles, all its tags by group, its site, chapters with their pages, what was "
        "read."),
        _schema({"id": {**_STR, "description": "The manga id from manga_list."}}, ("id",))),
    "manhwa_list": ("manhwa", True, "Manhwa", (
        "The manhwa library: title, chapters, genres, status, what was read. query searches titles, genres, tags, "
        "authors."),
        _schema({"query": _STR, **_PAGE})),
    "manhwa_title": ("manhwa", True, "One manhwa", (
        "One manhwa: its description and facts, every chapter with its pages, what was read and where."),
        _schema({"id": {**_STR, "description": "The title id from manhwa_list."}}, ("id",))),
    "downloads_history": ("downloads", True, "Downloads", (
        "What the program downloaded in the last 7 days (video, manga, manhwa, gallery, subscriptions): what came, "
        "what did not and why. kind: video, manhwa, manga, grab, subs, favorites."),
        _schema({"kind": _STR, "limit": {**_INT, "minimum": 1, "maximum": 200, "description": "Default 30."}})),
    "program_journal": ("journal", True, "Program journal", (
        "The last lines of the program's own journal (app.log): what it did and what went wrong. contains: only "
        "lines with this text; level: INFO, WARNING or ERROR (that level and above)."),
        _schema({"lines": {**_INT, "minimum": 1, "maximum": 500, "description": "Default 100."},
                 "contains": _STR, "level": {**_STR, "enum": ["INFO", "WARNING", "ERROR"]}})),
    "sql_schema": ("sql", True, "Base: tables", (
        "The tables of the program's SQLite base and their columns (for sql_query). The main ones: images (cards), "
        "tags, image_tags (card-tag), sources (sites), image_source_tags (a site's tags of a card), raw_metadata "
        "(post pages)."),
        _schema()),
    "sql_query": ("sql", True, "Base: a question", (
        "One read-only SQL SELECT (SQLite) on the program's base, for questions the other tools do not answer "
        "(counts, statistics, joins). At most 200 rows and 10 seconds; tables of keys and sessions are closed."),
        _schema({"sql": {**_STR, "description": "SELECT … (one statement)."},
                 "limit": {**_INT, "minimum": 1, "maximum": SQL_ROWS}}, ("sql",))),
    "show_picture": ("pictures", True, "Show a picture", (
        "See a picture when text is not enough: kind card — a gallery card (id), a video card shows a frame; "
        "manga_page — a page of a manga (id, page from 1; chapter from 1 for a series); manhwa_page — a page of a "
        "manhwa chapter (id, chapter from 1, page from 1); video_frame — a frame of an episode (id of the series, "
        "episode as its label, at — seconds). size: the longer side in pixels (default 768). The picture is for you: "
        "the owner sees your text — to show it to him, give him the link that comes with it."),
        _schema({"kind": {**_STR, "enum": ["card", "manga_page", "manhwa_page", "video_frame"]},
                 "id": {"type": ["string", "integer"]}, "page": _INT, "chapter": _INT, "episode": _STR,
                 "at": {"type": "number"}, "size": {**_INT, "minimum": 64, "maximum": PICTURE_MAX}},
                ("kind", "id"))),
    "card_set_rating": ("actions", False, "Rate a card", (
        "Set the owner's rating of a gallery card: 0 (none) to 5."),
        _schema({"id": _INT, "value": {**_INT, "minimum": 0, "maximum": 5}}, ("id", "value"))),
    "card_set_favorite": ("actions", False, "Favourite", (
        "Add a gallery card to the favourites (value true) or take it out (false)."),
        _schema({"id": _INT, "value": _BOOL}, ("id", "value"))),
    "card_to_trash": ("actions", False, "To the trash", (
        "Move a gallery card to the program's trash (it can be restored with card_restore)."),
        _schema({"id": _INT}, ("id",))),
    "card_restore": ("actions", False, "Restore", (
        "Bring a gallery card back from the program's trash."),
        _schema({"id": _INT}, ("id",))),
}


def allowed(name: str, rules) -> bool:
    entry = TOOLS.get(name)
    if entry is None:
        return False
    need = entry[0]
    if need is None:
        return True
    if need == "sql":
        return rules.sql
    if need == "pictures":
        return rules.pictures
    if need == "actions":
        return rules.actions
    return rules.has(need)


def listed(rules) -> list:
    out = []
    for name, (_need, reading, title, description, schema) in TOOLS.items():
        if allowed(name, rules):
            out.append({"name": name, "title": title, "description": description, "inputSchema": schema,
                        "annotations": {"title": title, "readOnlyHint": reading, "destructiveHint": False,
                                        "openWorldHint": False}})
    return out


def call(name: str, arguments: dict, settings: dict, rules) -> dict:
    handler = globals()[f"_t_{name}"]
    try:
        answer = handler(dict(arguments or {}), settings, rules)
    except _Told as exc:
        return {"content": [{"type": "text", "text": str(exc)}], "isError": True}
    except Exception as exc:  # noqa: BLE001 - told to the AI, the server goes on
        _LOG.warning("MCP %s: %s: %s", name, type(exc).__name__, sanitize_text(exc))
        return {"content": [{"type": "text", "text": sanitize_text(f"{type(exc).__name__}: {exc}")[:800]}],
                "isError": True}
    if isinstance(answer, dict) and "content" in answer:
        return answer
    return {"content": [{"type": "text", "text": _text(answer)}], "isError": False}


class _Told(Exception):
    """A question the tool cannot answer: said to the AI as it is."""


def _text(value) -> str:
    # compact: the AI reads JSON as well without the spaces, and every character of an answer is its context
    text = sanitize_text(json.dumps(value, ensure_ascii=False, separators=(",", ":"), default=str))
    if len(text) > MAX_TEXT:
        text = text[:MAX_TEXT] + "\n… (cut: ask for less — a smaller page or limit)"
    return text


def _int(arguments: dict, key: str, default: int, lo: int, hi: int) -> int:
    try:
        value = int(arguments.get(key, default))
    except (TypeError, ValueError):
        raise _Told(f"{key}: a whole number is needed") from None
    return max(lo, min(hi, value))


def _paged(items: list, arguments: dict) -> tuple[list, dict]:
    per = _int(arguments, "per_page", 20, 1, 50)
    page = _int(arguments, "page", 1, 1, 10 ** 6)
    start = (page - 1) * per
    return items[start:start + per], {"total": len(items), "page": page, "per_page": per,
                                       "pages": max(1, -(-len(items) // per))}


def _when(stamp) -> str:
    try:
        stamp = float(stamp or 0)
    except (TypeError, ValueError):
        return ""
    return time.strftime("%Y-%m-%d %H:%M", time.localtime(stamp)) if stamp > 0 else ""


def _shown(hentai: bool, rules) -> bool:
    from webui import content_mode
    return content_mode.shows(hentai, rules.mode)


# ── overview ────────────────────────────────────────────────────────────────────────────────────────────────────────
def _t_library_overview(_arguments: dict, settings: dict, rules) -> dict:
    from core import mcp_server
    out = {"mode": {"sfw": "SFW (no hentai; the gallery is hidden)", "all": "everything",
                    "nsfw": "NSFW (adult only)"}[rules.mode],
           "open_parts": [mcp_server.SECTION_NAMES[s] for s in mcp_server.SECTIONS if rules.has(s)],
           "sql_questions": rules.sql, "pictures": rules.pictures, "actions": rules.actions,
           "without_the_program": rules.local, "counts": {}}
    counts = out["counts"]
    if rules.has("gallery"):
        from webui import data
        try:
            counts["gallery_cards"] = data.count_tiles(settings, "", section="all")
            counts["gallery_tags"] = len(data.TAG_COUNTS.get(settings))
        except Exception as exc:  # noqa: BLE001 - the rest of the overview all the same
            counts["gallery"] = f"not read: {type(exc).__name__}"
    for section, lister in (("video", _series), ("manga", _manga_items), ("manhwa", _manhwa_items)):
        if rules.has(section):
            try:
                counts[section] = len(lister(settings, rules))
            except Exception as exc:  # noqa: BLE001
                counts[section] = f"not read: {type(exc).__name__}"
    out["how"] = ("gallery_search finds cards by tags (gallery_tags lists the tags); video_list, manga_list, "
                  "manhwa_list list the libraries, *_series / *_item / *_title read one; downloads_history and "
                  "program_journal tell what the program did; show_picture shows a picture when it helps.")
    return out


# ── gallery ─────────────────────────────────────────────────────────────────────────────────────────────────────────
def _linked(row: dict, kind: str, ident, page: int | None = None) -> dict:
    """(v5.44.223) ``row`` with ``link`` — the address that opens the item in the owner's program
    (``mcp_server.link``); without it when there is nothing to open it in."""
    from core.mcp_server import link
    address = link(kind, ident, page)
    if address:
        row["link"] = address
    return row


def _kind_of(path: str, is_video) -> str:
    ext = Path(path or "").suffix.lower()
    return "video" if is_video else "gif" if ext == ".gif" else "image"


def _tags_of(item: dict, limit: int = 40) -> dict:
    groups = item.get("tag_groups") or {}
    out, left = {}, limit
    for category in sorted(groups, key=lambda c: (c == "general", c)):
        names = [str(t) for t in groups[category]][:left]
        if names:
            out[category] = names
            left -= len(names)
        if left <= 0:
            break
    return out


def _t_gallery_search(arguments: dict, settings: dict, rules) -> dict:
    from webui import data
    section = str(arguments.get("section") or "all")
    if section not in ("all", "favorites", "inbox", "archive", "no_match", "trash", "videos"):
        raise _Told("section: all, favorites, inbox, archive, no_match, trash or videos")
    per = _int(arguments, "per_page", 20, 1, 50)
    page = _int(arguments, "page", 1, 1, 10 ** 6)
    items, total, files = data.search_page(settings, str(arguments.get("query") or "")[:500], section=section,
                                           source=str(arguments.get("site") or "all") or "all",
                                           order=str(arguments.get("order") or "newest"), page=page, per_page=per)
    cards = []
    for item in items:
        card = {"id": item["id"], "file": Path(str(item.get("path") or "")).name,
                "type": _kind_of(item.get("path"), item.get("is_video")),
                "size_kb": round(int(item.get("size_bytes") or 0) / 1024),
                "pixels": f"{item.get('width') or 0}x{item.get('height') or 0}",
                "rating": item.get("rating") or 0, "favorite": bool(item.get("favorite")),
                "sites": list(item.get("source_hosts") or []), "tags": _tags_of(item)}
        if item.get("set_count"):
            card["set_of_cards"] = item["set_count"]
        cards.append(_linked(card, "card", item["id"]))
    return {"total": total, "files": files, "page": page, "per_page": per, "pages": max(1, -(-total // per)),
            "cards": cards}


def _t_gallery_card(arguments: dict, settings: dict, _rules) -> dict:
    from webui import data
    item = data.post_detail(settings, _int(arguments, "id", 0, 0, 2 ** 62))
    if item is None:
        raise _Told("No such card")
    path = Path(str(item.get("path") or ""))
    out = {"id": item["id"], "file": path.name, "folder": path.parent.name, "md5": item.get("hash_md5"),
           "type": _kind_of(str(path), item.get("is_video")), "size_kb": round(int(item.get("size_bytes") or 0) / 1024),
           "pixels": f"{item.get('width') or 0}x{item.get('height') or 0}",
           "rating": item.get("rating") or 0, "favorite": bool(item.get("favorite")),
           "in_trash": bool(item.get("deleted")), "section": item.get("bucket"),
           "added": _when((item.get("indexed_at") or 0)), "file_time": _when(int(item.get("mtime_ns") or 0) / 1e9),
           "tags_by_site": item.get("tag_groups_by_source") or {}, "tags": item.get("tag_groups") or {},
           "own_tags": item.get("loose_groups") or {},
           "posts": [s if isinstance(s, str) else {k: v for k, v in s.items() if k in ("host", "url", "post_url", "site")}
                     for s in (item.get("sources") or [])]}
    _linked(out, "card", item["id"])
    if item.get("duration"):
        out["seconds"] = round(float(item["duration"]), 1)
    if item.get("video_download_title"):
        out["video_title"] = item["video_download_title"]
    if item.get("trash_reason"):
        out["trash_reason"] = item["trash_reason"]
    notes = [n.get("body") or n.get("text") for n in (item.get("notes") or []) if isinstance(n, dict)]
    if any(notes):
        out["notes"] = [str(n) for n in notes if n][:50]
    return out


def _t_gallery_tags(arguments: dict, settings: dict, _rules) -> dict:
    from webui import data
    rows = data.tag_rows(settings, name_filter=str(arguments.get("filter") or "")[:200],
                         category=str(arguments.get("category") or ""))
    rows.sort(key=lambda r: (-int(r[3] or 0), r[0]))
    limit = _int(arguments, "limit", 100, 1, 500)
    return {"found": len(rows), "categories": data.tag_categories(settings),
            "tags": [{"tag": norm, "category": cat, "cards": count} for norm, _name, cat, count in rows[:limit]]}


# ── video ───────────────────────────────────────────────────────────────────────────────────────────────────────────
def _series(settings: dict, rules) -> list:
    from core import content_marks as CM, video_library as V
    root = V.video_root(settings)
    if not root or not Path(root).is_dir():
        return []
    items = V.LIBRARY.items(root)
    if rules.mode == "all":
        return items
    hand = CM.marks().get("series", {})
    return [s for s in items if _shown(CM.series_verdict(s, hand).hentai, rules)]


def _watched(series) -> dict:
    from core import video_library as V
    try:
        return V.PROGRESS.view(V.memory_keys(series)) or {}
    except (OSError, ValueError) as exc:
        _LOG.info("MCP: what was watched of %s not read: %s", series.path, exc)
        return {}


def _facts(info: dict, keys: tuple) -> dict:
    out = {}
    for key in keys:
        value = info.get(key)
        if value not in (None, "", [], {}):
            out[key] = value
    return out


def _t_video_list(arguments: dict, settings: dict, rules) -> dict:
    query = str(arguments.get("query") or "").lower().replace("ё", "е").strip()
    items = [s for s in _series(settings, rules) if not query or all(w in s.words() for w in query.split())]
    items.sort(key=lambda s: s.title.lower())
    shown, paging = _paged(items, arguments)
    rows = []
    for s in shown:
        seen = _watched(s)
        row = _linked({"id": s.id, "title": s.title, "episodes": len(s.units()),
                       "watched": len(seen.get("watched") or []), **_facts(s.info, ("year", "type", "genres", "status"))},
                      "video", s.id)
        if s.rating:
            row["my_rating"] = s.rating
        if seen.get("when") or seen.get("played"):
            row["last_watched"] = _when(seen.get("played") or seen.get("when"))
            row["stopped_at"] = seen.get("last") or ""
        rows.append(row)
    return {**paging, "series": rows}


def _series_of(settings: dict, rules, series_id: str):
    found = next((s for s in _series(settings, rules) if s.id == str(series_id)), None)
    if found is None:
        raise _Told("No such series (or it is hidden by the mode)")
    return found


def _t_video_series(arguments: dict, settings: dict, rules) -> dict:
    from core import video_skips
    s = _series_of(settings, rules, str(arguments.get("id") or ""))
    seen = _watched(s)
    watched, places = set(seen.get("watched") or []), seen.get("places") or {}
    episodes = []
    for unit in s.units():
        row = {"episode": unit.label, "name": unit.name,
               "files": [{"file": e.name, **({"voice": e.note} if e.note else {})} for e in unit.files],
               "watched": unit.key in watched}
        place = places.get(unit.key)
        if place and not row["watched"]:
            row["stopped_at_seconds"] = round(float(place[0]))
        if unit.files:
            try:
                skips = video_skips.skips_of(Path(s.path), Path(unit.files[0].path))
            except (OSError, ValueError):
                skips = {}
            for kind in ("opening", "ending"):
                if skips.get(kind):
                    row[kind] = [round(float(x)) for x in skips[kind]]
        episodes.append(row)
    return _linked({"id": s.id, "title": s.title, "folder": s.folder_title,
                    **_facts(s.info, ("alt_titles", "description", "year", "type", "status", "genres", "tags",
                                      "studio", "director", "voice", "episodes_total", "age")),
                    "my_rating": s.rating or None, "episodes": episodes}, "video", s.id)


# ── manga ───────────────────────────────────────────────────────────────────────────────────────────────────────────
def _manga_items(settings: dict, rules) -> list:
    from core import content_marks as CM, manga_library as M
    root = M.manga_root(settings)
    if not root or not Path(root).is_dir():
        return []
    items = [m for m in M.LIBRARY.items(root) if not m.parent_id]
    if rules.mode == "all":
        return items
    hand = CM.marks().get("manga", {})
    return [m for m in items if _shown(CM.manga_verdict(m, hand).hentai, rules)]


def _words_of_manga(m) -> str:
    return " ".join([m.title, m.title_japanese, m.title_pretty, *m.tags, *m.authors, *m.others]).lower().replace("ё", "е")


def _read_of(progress, item_id: str) -> dict:
    try:
        return progress.title(item_id)
    except (OSError, ValueError) as exc:
        _LOG.info("MCP: what was read of %s not read: %s", item_id, exc)
        return {}


def _t_manga_list(arguments: dict, settings: dict, rules) -> dict:
    from core import manga_library as M
    query = str(arguments.get("query") or "").lower().replace("ё", "е").strip()
    items = [m for m in _manga_items(settings, rules) if not query or all(w in _words_of_manga(m) for w in query.split())]
    items.sort(key=lambda m: m.title.lower())
    shown, paging = _paged(items, arguments)
    rows = []
    for m in shown:
        read = _read_of(M.PROGRESS, m.id)
        row = _linked({"id": m.id, "title": m.title, "pages": m.page_count, "tags": m.tags[:20]}, "manga", m.id)
        if m.chapters:
            row["chapters"] = len(m.chapters)
        if m.authors:
            row["authors"] = m.authors
        if read.get("at"):
            row["last_read"] = _when(read["at"])
            row["chapters_read"] = len(read.get("read") or [])
        rows.append(row)
    return {**paging, "manga": rows}


def _t_manga_item(arguments: dict, settings: dict, rules) -> dict:
    from core import manga_library as M
    m = _manga_of(settings, rules, str(arguments.get("id") or ""))
    read = _read_of(M.PROGRESS, m.id)
    out = {"id": m.id, "title": m.title, "japanese": m.title_japanese or None, "pages": m.page_count,
           "tags": m.groups, "authors": m.authors, "other_titles": m.others, "facts": m.facts,
           "site": m.source_url or None, "read": read}
    _linked(out, "manga", m.id)
    if m.chapters:
        out["chapters"] = [{"chapter": n + 1, "title": c.title, "pages": len(c.pages), "id": c.id}
                           for n, c in enumerate(m.chapters)]
    return out


def _manga_of(settings: dict, rules, manga_id: str):
    found = next((m for m in _manga_items(settings, rules) if m.id == manga_id), None)
    if found is None:
        raise _Told("No such manga (or it is hidden by the mode)")
    return found


# ── manhwa ──────────────────────────────────────────────────────────────────────────────────────────────────────────
def _manhwa_items(settings: dict, rules) -> list:
    from core import content_marks as CM, manhwa_library as MH
    root = MH.manhwa_root(settings)
    if not root or not Path(root).is_dir():
        return []
    items = MH.LIBRARY.items(root)
    if rules.mode == "all":
        return items
    hand = CM.marks().get("manhwa", {})
    return [t for t in items if _shown(CM.manhwa_verdict(t, hand).hentai, rules)]


def _t_manhwa_list(arguments: dict, settings: dict, rules) -> dict:
    from core import manhwa_library as MH
    query = str(arguments.get("query") or "").lower().replace("ё", "е").strip()
    items = [t for t in _manhwa_items(settings, rules) if not query or all(w in t.words() for w in query.split())]
    items.sort(key=lambda t: t.title.lower())
    shown, paging = _paged(items, arguments)
    rows = []
    for t in shown:
        read = _read_of(MH.PROGRESS, t.id)
        row = _linked({"id": t.id, "title": t.title, "chapters": len(t.chapters),
                       **_facts(t.info, ("type", "status", "year", "genres"))}, "manhwa", t.id)
        if read.get("at"):
            row["last_read"] = _when(read["at"])
            row["chapters_read"] = len(read.get("read") or [])
        rows.append(row)
    return {**paging, "manhwa": rows}


def _manhwa_of(settings: dict, rules, title_id: str):
    found = next((t for t in _manhwa_items(settings, rules) if t.id == title_id), None)
    if found is None:
        raise _Told("No such manhwa (or it is hidden by the mode)")
    return found


def _t_manhwa_title(arguments: dict, settings: dict, rules) -> dict:
    from core import manhwa_library as MH
    t = _manhwa_of(settings, rules, str(arguments.get("id") or ""))
    read = _read_of(MH.PROGRESS, t.id)
    done = set(read.get("read") or [])
    return {"id": t.id, "title": t.title, "folder": t.folder_title,
            **_facts(t.info, ("alt_titles", "description", "type", "status", "year", "genres", "tags", "author",
                              "authors", "artist", "source")),
            "last_read_chapter": next((c.full_label for c in t.chapters if c.id == read.get("last")), None),
            "chapters": [{"chapter": n + 1, "label": c.full_label, "pages": len(c.pages), "read": c.id in done}
                         for n, c in enumerate(t.chapters)],
            **_linked({}, "manhwa", t.id)}


# ── downloads, journal ──────────────────────────────────────────────────────────────────────────────────────────────
def _t_downloads_history(arguments: dict, settings: dict, rules) -> dict:
    from core import download_history
    kind = str(arguments.get("kind") or "")
    limit = _int(arguments, "limit", 30, 1, 200)
    rows = []
    for entry in download_history.entries():
        if kind and entry.get("kind") != kind:
            continue
        if rules.mode == "sfw":
            from webui.pages.downloads import _entry_hidden
            try:
                if _entry_hidden(entry, settings):
                    continue
            except Exception as exc:  # noqa: BLE001 - not known: hidden (a name of hentai never shown in «SFW»)
                _LOG.info("MCP: a line of the downloads not judged: %s", exc)
                continue
        fails = entry.get("fails") if isinstance(entry.get("fails"), list) else []
        row = {"when": _when(entry.get("at")), "kind": entry.get("kind"), "title": entry.get("title"),
               "result": entry.get("said"), "state": entry.get("sign")}
        if fails:
            row["not_downloaded"] = len(fails)
            row["why"] = [f"{f.get('label', '')} — {f.get('why', '')}" if isinstance(f, dict) else str(f)
                          for f in fails[:10]]
        rows.append(row)
        if len(rows) >= limit:
            break
    return {"downloads": rows}


_LEVELS = {"INFO": 1, "WARNING": 2, "ERROR": 3, "CRITICAL": 3}


def _t_program_journal(arguments: dict, _settings: dict, _rules) -> dict:
    from core.paths import LOGS_DIR
    path = Path(LOGS_DIR) / "app.log"
    want = _int(arguments, "lines", 100, 1, 500)
    contains = str(arguments.get("contains") or "").lower()
    floor = _LEVELS.get(str(arguments.get("level") or "").upper(), 0)
    try:
        with open(path, "rb") as fh:
            fh.seek(0, 2)
            size = fh.tell()
            fh.seek(max(0, size - 2 * 1024 * 1024))
            tail = fh.read().decode("utf-8", "replace").splitlines()
    except OSError as exc:
        raise _Told(f"The journal is not read: {exc}") from None
    picked = []
    for line in reversed(tail):
        if contains and contains not in line.lower():
            continue
        if floor:
            level = re.match(r"\[[^\]]*\]\s+(\w+)", line)
            if not level or _LEVELS.get(level.group(1).upper(), 0) < floor:
                continue
        picked.append(sanitize_text(line)[:1000])
        if len(picked) >= want:
            break
    return {"lines": list(reversed(picked))}


# ── the base ────────────────────────────────────────────────────────────────────────────────────────────────────────
def _open_base(settings: dict):
    import sqlite3
    from core.database.connection import db_path
    path = db_path(settings)
    if not Path(path).is_file():
        raise _Told("The base is not there")
    con = sqlite3.connect(f"file:{Path(path).as_posix()}?mode=ro", uri=True, timeout=10, check_same_thread=False)
    con.execute("PRAGMA query_only=ON")
    return con


def _closed_tables(con) -> set:
    out = set()
    for (name,) in con.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall():
        if _SECRET.search(name) or name.startswith("sqlite_"):
            out.add(name.lower())
            continue
        columns = [row[1] for row in con.execute(f'PRAGMA table_info("{name}")').fetchall()]
        if any(_SECRET.search(str(c)) for c in columns):
            out.add(name.lower())
    return out


def _t_sql_schema(_arguments: dict, settings: dict, _rules) -> dict:
    con = _open_base(settings)
    try:
        closed = _closed_tables(con)
        tables = {}
        for (name,) in con.execute("SELECT name FROM sqlite_master WHERE type='table' ORDER BY name").fetchall():
            if name.lower() in closed:
                continue
            tables[name] = [f"{row[1]} {row[2]}".strip() for row in con.execute(f'PRAGMA table_info("{name}")')]
        return {"tables": tables, "closed": sorted(closed - {"sqlite_sequence", "sqlite_stat1"})}
    finally:
        con.close()


def _t_sql_query(arguments: dict, settings: dict, _rules) -> dict:
    import sqlite3
    sql = str(arguments.get("sql") or "").strip().rstrip(";").strip()
    if not re.match(r"(?is)^\s*(select|with)\b", sql) or ";" in sql:
        raise _Told("Only one SELECT (or WITH … SELECT) statement")
    limit = _int(arguments, "limit", 100, 1, SQL_ROWS)
    con = _open_base(settings)
    try:
        closed = _closed_tables(con)

        def authorizer(action, first, second, _db, _trigger):
            if action == sqlite3.SQLITE_SELECT or action in (sqlite3.SQLITE_FUNCTION, sqlite3.SQLITE_RECURSIVE):
                return sqlite3.SQLITE_OK
            if action == sqlite3.SQLITE_READ:
                return sqlite3.SQLITE_DENY if str(first or "").lower() in closed else sqlite3.SQLITE_OK
            return sqlite3.SQLITE_DENY
        con.set_authorizer(authorizer)
        deadline = time.monotonic() + SQL_SECONDS
        con.set_progress_handler(lambda: 1 if time.monotonic() > deadline else 0, 20_000)
        try:
            cursor = con.execute(sql)
            rows = cursor.fetchmany(limit + 1)
        except sqlite3.DatabaseError as exc:
            words = str(exc)
            if "interrupted" in words:
                words = f"longer than {SQL_SECONDS:.0f} seconds — ask for less"
            elif "not authorized" in words or "prohibited" in words:
                words = "not allowed: only reading, and the tables of keys and sessions are closed"
            raise _Told(f"SQL: {words}") from None
        names = [d[0] for d in cursor.description or []]
        out_rows = [[_cell(v) for v in row] for row in rows[:limit]]
        return {"columns": names, "rows": out_rows, "more": len(rows) > limit}
    finally:
        con.close()


def _cell(value):
    if isinstance(value, bytes):
        return f"<{len(value)} bytes>"
    return value


# ── pictures ────────────────────────────────────────────────────────────────────────────────────────────────────────
def _jpeg(data, side: int) -> str:
    from PIL import Image
    image = Image.open(io.BytesIO(data) if isinstance(data, (bytes, bytearray)) else data)
    image.load()
    if image.mode not in ("RGB", "L"):
        image = image.convert("RGB")
    image.thumbnail((side, side))
    out = io.BytesIO()
    image.save(out, "JPEG", quality=82)
    return base64.b64encode(out.getvalue()).decode("ascii")


def _frame(path: Path, at: float | None, side: int) -> str:
    import av
    with av.open(str(path)) as box:
        if not box.streams.video:
            raise _Told("The file has no picture")
        stream = box.streams.video[0]
        length = float(box.duration / av.time_base) if box.duration else 0.0
        moment = max(0.0, min(float(at), max(0.0, length - 1))) if at is not None else length * 0.1
        if moment > 1 and stream.time_base:
            box.seek(int(max(0.0, moment - 2) / stream.time_base), stream=stream)
        last = None
        for frame in box.decode(stream):
            last = frame
            if frame.time is None or frame.time >= moment:
                break
        if last is None:
            raise _Told("No frame there")
        return _jpeg_image(last.to_image(), side)


def _jpeg_image(image, side: int) -> str:
    out = io.BytesIO()
    image = image.convert("RGB")
    image.thumbnail((side, side))
    image.save(out, "JPEG", quality=82)
    return base64.b64encode(out.getvalue()).decode("ascii")


def _t_show_picture(arguments: dict, settings: dict, rules) -> dict:
    kind = str(arguments.get("kind") or "")
    side = _int(arguments, "size", PICTURE_SIDE, 64, PICTURE_MAX)
    what = ""
    if kind == "card":
        if not rules.has("gallery"):
            raise _Told("The gallery is closed to you")
        from core.media_utils import CARD_VIDEO_EXTS
        from webui import data
        path, why = data.media_file_of(settings, _int(arguments, "id", 0, 0, 2 ** 62))
        if path is None:
            raise _Told(why)
        at = arguments.get("at")
        picture = _frame(path, float(at) if at is not None else None, side) \
            if path.suffix.lower() in CARD_VIDEO_EXTS else _jpeg(path.read_bytes(), side)
        what = f"card {arguments.get('id')}: {path.name}"
        shown = ("card", _int(arguments, "id", 0, 0, 2 ** 62), None)
    elif kind == "manga_page":
        if not rules.has("manga"):
            raise _Told("The manga are closed to you")
        from core import manga_library as M
        m = _manga_of(settings, rules, str(arguments.get("id") or ""))
        if m.chapters:
            n = _int(arguments, "chapter", 1, 1, len(m.chapters))
            pages, what, part = m.chapters[n - 1].pages, f"{m.title}, chapter {n}", m.chapters[n - 1]
        else:
            pages, what, part = m.pages, m.title, m
        if not pages:
            raise _Told("No pages")
        page = _int(arguments, "page", 1, 1, len(pages))
        drawn = M.render_page(pages[page - 1])
        if drawn is None:
            raise _Told("The page is not drawn (a PDF without PyMuPDF)")
        picture, what = _jpeg(drawn[0], side), f"{what}, page {page} of {len(pages)}"
        shown = ("manga", part.id, page)
    elif kind == "manhwa_page":
        if not rules.has("manhwa"):
            raise _Told("The manhwa are closed to you")
        t = _manhwa_of(settings, rules, str(arguments.get("id") or ""))
        if not t.chapters:
            raise _Told("No chapters")
        n = _int(arguments, "chapter", 1, 1, len(t.chapters))
        chapter = t.chapters[n - 1]
        if not chapter.pages:
            raise _Told("No pages")
        page = _int(arguments, "page", 1, 1, len(chapter.pages))
        picture = _jpeg(chapter.pages[page - 1].read_bytes(), side)
        what = f"{t.title}, {chapter.full_label}, page {page} of {len(chapter.pages)}"
        shown = ("chapter", chapter.id, page)
    elif kind == "video_frame":
        if not rules.has("video"):
            raise _Told("The videos are closed to you")
        s = _series_of(settings, rules, str(arguments.get("id") or ""))
        label = str(arguments.get("episode") or "")
        unit = next((u for u in s.units() if u.label == label), None) if label else (s.units() or [None])[0]
        if unit is None or not unit.files:
            raise _Told("No such episode")
        at = arguments.get("at")
        picture = _frame(Path(unit.files[0].path), float(at) if at is not None else None, side)
        what = f"{s.title}, {unit.name}" + (f", {float(at):.0f} s" if at is not None else "")
        shown = ("video", s.id, None)
    else:
        raise _Told("kind: card, manga_page, manhwa_page or video_frame")
    opens = _linked({}, *shown).get("link")
    if opens:                                    # (v5.44.223) the AI can give it to the owner: a click opens it
        what += f"\nOpens in the owner's Local Booru: {opens}"
    return {"content": [{"type": "text", "text": sanitize_text(what)},
                        {"type": "image", "data": picture, "mimeType": "image/jpeg"}], "isError": False}


# ── actions ─────────────────────────────────────────────────────────────────────────────────────────────────────────
def _card_row(settings: dict, arguments: dict):
    from core.database.connection import db
    with db(settings, readonly=True) as con:
        row = con.execute("SELECT id, path, deleted, lifecycle FROM images WHERE id=?",
                          (_int(arguments, "id", 0, 0, 2 ** 62),)).fetchone()
    if row is None:
        raise _Told("No such card")
    return dict(row)


def _t_card_set_rating(arguments: dict, settings: dict, _rules) -> dict:
    from core.database.connection import db
    row = _card_row(settings, arguments)
    value = _int(arguments, "value", 0, 0, 5)
    with db(settings, write=True) as con:
        con.execute("UPDATE images SET rating=? WHERE id=?", (value, row["id"]))
    _LOG.info("MCP: card %s rated %s", row["id"], value)
    return {"ok": True, "id": row["id"], "rating": value}


def _t_card_set_favorite(arguments: dict, settings: dict, _rules) -> dict:
    from core.database.connection import db
    row = _card_row(settings, arguments)
    value = 1 if bool(arguments.get("value")) else 0
    with db(settings, write=True) as con:
        con.execute("UPDATE images SET favorite=? WHERE id=?", (value, row["id"]))
    _LOG.info("MCP: card %s favourite %s", row["id"], value)
    return {"ok": True, "id": row["id"], "favorite": bool(value)}


def _t_card_to_trash(arguments: dict, settings: dict, _rules) -> dict:
    from core.library_lifecycle import move_to_trash
    from webui import data
    from webui.server import FILE_STREAMS
    row = _card_row(settings, arguments)
    if int(row["deleted"] or 0):
        return {"ok": True, "id": row["id"], "already": True}
    with FILE_STREAMS.holding(row["path"]):
        result = move_to_trash(settings, [row], reason="mcp_delete", make_backup=True)
    data.TAG_COUNTS.invalidate()
    if result.get("error") or not result.get("trashed_records"):
        raise _Told(sanitize_text(result.get("error") or "Not moved to the trash"))
    _LOG.info("MCP: card %s to the trash", row["id"])
    return {"ok": True, "id": row["id"]}


def _t_card_restore(arguments: dict, settings: dict, _rules) -> dict:
    from core.library_lifecycle import restore_from_trash
    from webui import data
    from webui.server import FILE_STREAMS
    row = _card_row(settings, arguments)
    with FILE_STREAMS.holding(row["path"]):
        result = restore_from_trash(settings, [row["id"]])
    data.TAG_COUNTS.invalidate()
    if not (result.get("restored") or result.get("merged_existing")):
        raise _Told("Not restored: the file is neither in the trash nor in its place")
    _LOG.info("MCP: card %s restored", row["id"])
    return {"ok": True, "id": row["id"]}
