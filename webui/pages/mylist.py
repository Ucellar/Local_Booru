"""(v5.44.232) «Мой список» — the titles of the sites the person marked without downloading them (the owner chose
it from the list of ideas, 29.11.2026).

On the page of a title of «Лента» — a manga, a manhwa, a gallery, a series watched from its site — the box «Мой
список» (:func:`box`; ``static/mylist.js``): «Не в списке», «В планах», «Читаю» / «Смотрю», «Прочитано» /
«Просмотрено», «Брошено».  The marked titles — the page «Мой список» of each tab (``/manga/list``, ``/manhwa/list``,
``/videos/list``; the phone's — ``/m/…``) beside «Лента»: the tiles by their state, each leads to the title's page;
the state is changed under the tile too.

* ``GET /api/mylist/state?url=&kind=`` — {"state": "" | "plan" | …} of the title at ``url``;
* ``POST /api/mylist`` {url, kind, state, name, alt, hentai, cover} — mark it (``state`` "" — out of the list);
  ``cover`` — the picture the page shows, as a small JPEG (``data:`` address): the covers of «Лента» are remembered
  until the program closes only, the list keeps its own copy (``core/my_list.py``);
* ``GET /mylist/cover/<name>`` — that copy.

The mode and the program's gate, asked when the list is shown (not when a title was marked): «SFW» — no title of
hentai, «NSFW» — only such (:func:`content_mode.shows`); a title of manga the gate closes by its names
(``gates.title``, as it closes a tile of «Лента») is not a tile here either.
"""
from __future__ import annotations

import base64
import binascii
import io
from functools import partial

from webui.html import esc, page_frame
from webui.server import Request, Response

PATHS = {"manga": "/manga/list", "manhwa": "/manhwa/list", "video": "/videos/list"}
HEADS = {"manga": "Манга", "manhwa": "Манхва", "video": "Видео"}
TAB = "Мой список"
COVER_BYTES = 600_000              # of the ``data:`` address a page sends
COVER_SIZE = (320, 480)
EMPTY = {"manga": "Откройте мангу в «Ленте» и выберите под её названием «В планах», «Читаю»…",
         "manhwa": "Откройте манхву в «Ленте» и выберите под её названием «В планах», «Читаю»…",
         "video": "Откройте сериал в «Ленте» и выберите под его названием «В планах», «Смотрю»…"}


def register(router) -> None:
    for kind, path in PATHS.items():
        router.add("GET", path, partial(page, kind=kind))
        router.add("GET", "/m" + path, partial(page, kind=kind, phone=True))
    router.add("GET", "/api/mylist/state", state_json)
    router.add("POST", "/api/mylist", put_json)
    router.add("GET", r"/mylist/cover/(?P<name>[0-9a-f]{16}\.jpg)", cover)


def identity(url: str, kind: str) -> "dict | None":
    """What the program knows a title at ``url`` by: {"ident" — its site's own name of it, "site" — the site's name
    for the person, "source" — the site's name in the program, "adult" — a site of hentai alone} — None: not a title
    of a site the program shows a page of."""
    url = str(url or "").strip()
    if not url.startswith(("http://", "https://")):
        return None
    if kind == "video":
        from core import video_watch as W
        key = W.key_of(url)
        if not key:
            return None
        return {"ident": key, "site": W.site_of(url), "source": key.split(":", 1)[0], "adult": W.is_page(key)}
    if kind not in ("manga", "manhwa"):
        return None
    from webui.pages import title as T
    gallery = T.gallery_of(url)
    if gallery:
        return {"ident": f"nhentai:{gallery}", "site": "nhentai", "source": "nhentai", "adult": True}
    from core import manhwa_sources as S
    source, key = S.source_for(url)
    if source is None or not key:
        return None
    return {"ident": f"{source.name}:{key}", "site": source.label, "source": source.name,
            "adult": bool(getattr(source, "adult_only", False))}


def options(kind: str, state: str) -> str:
    from core import my_list
    rows = [("", "Не в списке")] + [(s, my_list.words(s, kind)) for s in my_list.STATES]
    return "".join(f'<option value="{value}"{" selected" if value == state else ""}>{esc(label)}</option>'
                   for value, label in rows)


def box(url: str, kind: str, *, shown: bool = True, name_from: str = "", alt_from: str = "",
        cover_from: str = "", hentai: "bool | None" = None) -> str:
    """The box «Мой список» of a title's page ("" — not a title the list takes).  ``shown`` False — hidden until the
    page's script has the title from its site (``data-ml-ready`` of ``static/mylist.js``: a title the mode hides or
    the site refuses is never offered); ``name_from``, ``alt_from``, ``cover_from`` — selectors of the page's name,
    its other names («a · b») and the picture of its cover; ``hentai`` — known already (else the script says it)."""
    from core import my_list
    who = identity(url, kind)
    if who is None:
        return ""
    entry = my_list.get(who["ident"])
    state = entry["state"] if entry else ""
    flag = "" if hentai is None else f' data-ml-hentai="{1 if hentai else 0}"'
    return (f'<div class="ml-box" data-ml data-ml-url="{esc(url)}" data-ml-kind="{esc(kind)}" '
            f'data-ml-name-from="{esc(name_from)}" data-ml-alt-from="{esc(alt_from)}" '
            f'data-ml-cover-from="{esc(cover_from)}"{flag}{"" if shown else " hidden"}>'
            f'<label class="ml-label">Мой список <select class="ml-select" data-ml-state>{options(kind, state)}'
            f'</select></label><span class="ml-said" data-ml-said role="status"></span></div>')


def _picture(data) -> "bytes | None":
    """The small JPEG of a cover a page sent as a ``data:`` address — None: none, or not a picture."""
    text = str(data or "")
    if not text.startswith("data:image/") or len(text) > COVER_BYTES * 4 // 3 + 200:
        return None
    try:
        raw = base64.b64decode(text.split(",", 1)[1], validate=True)
    except (IndexError, ValueError, binascii.Error):
        return None
    if not raw or len(raw) > COVER_BYTES:
        return None
    try:
        from PIL import Image
        with Image.open(io.BytesIO(raw)) as image:
            image.load()
            picture = image.convert("RGB")
        picture.thumbnail(COVER_SIZE)
        out = io.BytesIO()
        picture.save(out, "JPEG", quality=84)
        return out.getvalue()
    except Exception as exc:   # noqa: BLE001 - whatever a broken picture raises in the decoder: no cover, said
        import logging
        logging.getLogger("local_booru.my_list").info("my list: a cover sent by a page is not a picture: %s: %s",
                                                      type(exc).__name__, exc)
        return None


def state_json(req: Request) -> Response:
    from core import my_list
    who = identity(req.arg("url"), req.arg("kind"))
    if who is None:
        return Response.json({"ok": False, "error": "Эту ссылку список не знает"}, 400)
    entry = my_list.get(who["ident"])
    return Response.json({"ok": True, "state": entry["state"] if entry else ""})


def put_json(req: Request) -> Response:
    from core import my_list
    from webui import content_mode
    body = req.json()
    url, kind, state = str(body.get("url") or "").strip(), str(body.get("kind") or ""), str(body.get("state") or "")
    who = identity(url, kind)
    if who is None:
        return Response.json({"ok": False, "error": "Эту ссылку список не знает"}, 400)
    try:
        if not state:
            return Response.json({"ok": True, "state": "", "removed": my_list.remove(who["ident"])})
        if state not in my_list.STATES:
            return Response.json({"ok": False, "error": "Такой отметки нет"}, 400)
        before = my_list.get(who["ident"])
        name = " ".join(str(body.get("name") or "").split()) or (before["name"] if before else "")
        if not name:
            return Response.json({"ok": False, "error": "Название тайтла ещё не пришло с сайта — подождите"}, 409)
        alt = [x for x in body.get("alt") or [] if isinstance(x, str)] or (before["names"][1:] if before else [])
        # hentai: what the site is, what the page says of the title, and what the mode tells of a page it showed
        # at all («SFW» shows no title of hentai, «NSFW» — only such)
        now = content_mode.mode()
        if "hentai" in body:
            hentai = bool(body.get("hentai"))
        else:
            hentai = bool(before and before["hentai"])
        hentai = who["adult"] or (hentai and now != "sfw") or now == "nsfw"
        entry = my_list.put(who["ident"], state, url=url, kind=kind, name=name, names=alt, site=who["site"],
                            source=who["source"], hentai=hentai, picture=_picture(body.get("cover")))
    except OSError as exc:
        from core.redaction import sanitize_text
        return Response.json({"ok": False, "error": "Не записалось: " + sanitize_text(str(exc))}, 500)
    except ValueError:
        return Response.json({"ok": False, "error": "Этот тайтл в список не записать"}, 400)
    return Response.json({"ok": True, "state": entry["state"], "words": my_list.words(entry["state"], kind)})


def cover(req: Request) -> Response:
    from core import my_list
    path = my_list.cover_file(req.params["name"])
    if path is None:
        return Response.not_found("Обложки нет")
    try:
        return Response(200, path.read_bytes(), "image/jpeg", {"Cache-Control": "private, max-age=300"})
    except OSError:
        return Response.not_found("Обложки нет")


def shown(kind: str) -> list:
    """The lines of the list of ``kind`` the mode and the program's gate let be seen now, the one marked last first."""
    from core import gates, my_list
    from webui import content_mode
    out = []
    for entry in my_list.listed(kind):
        if not content_mode.shows(entry["hentai"]):
            continue
        if kind != "video" and gates.title(entry["source"], names=entry["names"], adult=entry["hentai"]):
            continue
        out.append(entry)
    return out


def _target(entry: dict, phone: bool) -> str:
    if entry["kind"] == "video":
        from webui.pages import video_watch as VW
        return VW.href(entry["url"], name=entry["name"], phone=phone)
    from webui.pages import title as T
    return T.href(entry["kind"], entry["url"], name=entry["name"], phone=phone)


def _tile(entry: dict, phone: bool) -> str:
    from core import my_list
    picture = (f'<img src="/mylist/cover/{my_list.cover_name(entry["ident"])}?v={int(entry["at"])}" alt="" '
               f'loading="lazy" decoding="async">' if entry["cover"]
               else '<span class="cat-nocover" aria-hidden="true"></span>')
    meta = entry["site"]
    return (f'<div class="ml-tile" data-ml data-ml-url="{esc(entry["url"])}" data-ml-kind="{esc(entry["kind"])}" '
            f'data-ml-listed>'
            f'<a class="cat-tile" href="{esc(_target(entry, phone))}" title="{esc(entry["name"])}">'
            f'<span class="cat-cover">{picture}</span><span class="cat-name">{esc(entry["name"])}</span>'
            f'<span class="cat-meta">{esc(meta)}</span></a>'
            f'<select class="ml-select" data-ml-state aria-label="Отметка в списке">'
            f'{options(entry["kind"], entry["state"])}</select>'
            f'<span class="ml-said" data-ml-said role="status"></span></div>')


def body_of(kind: str, state: str, phone: bool = False) -> str:
    from core import my_list
    rows = shown(kind)
    base = ("/m" if phone else "") + PATHS[kind]
    counts = {s: sum(1 for e in rows if e["state"] == s) for s in my_list.STATES}
    current = ' aria-current="page"'
    chips = [f'<a class="ml-chip{"" if state else " on"}" href="{base}"{"" if state else current}>'
             f'Все <span class="ml-count">{len(rows)}</span></a>']
    for s in my_list.STATES:
        on = s == state
        chips.append(f'<a class="ml-chip{" on" if on else ""}" href="{base}?s={s}"{current if on else ""}>'
                     f'{esc(my_list.words(s, kind))} <span class="ml-count">{counts[s]}</span></a>')
    picked = [e for e in rows if not state or e["state"] == state]
    if picked:
        grid = '<div class="cat-grid ml-grid">' + "".join(_tile(e, phone) for e in picked) + "</div>"
    elif rows:
        grid = f'<p class="cat-note quiet">С отметкой «{esc(my_list.words(state, kind))}» пока ничего нет.</p>'
    else:
        grid = f'<p class="cat-note quiet">Список пуст. {esc(EMPTY[kind])}</p>'
    return (f'<div class="cat ml-page" data-ml-page><h1 class="ml-head">{TAB}</h1>'
            f'<nav class="ml-chips" aria-label="Отметки">{"".join(chips)}</nav>{grid}</div>')


def page(req: Request, kind: str, phone: bool = False) -> Response:
    from core import my_list
    state = req.arg("s") if req.arg("s") in my_list.STATES else ""
    body = body_of(kind, state, phone)
    title = f"{TAB} — {HEADS[kind]}"
    if phone:
        from webui.pages import catalog, phone as P
        section = {"manga": "manga", "manhwa": "manhwa", "video": "videos"}[kind]
        return P.page(title, catalog.phone_chips(kind, "list") + body, active=section, heading=TAB,
                      back=f"/m/{section}", top=P.mode_switch(), scripts=("mylist",), kind="m-feed",
                      head='<link rel="stylesheet" href="/static/catalog.css">'
                           '<link rel="stylesheet" href="/static/mylist.css">')
    if kind == "manga":
        from webui.pages import manga
        tabs = tuple((label, href, key == "list") for key, label, href in manga.TABS)
        return Response.html(page_frame(title, body, active="manga", subnav=False, kind="catalog", tabs=tabs,
                                        top_search=manga._search_form("", "newest"), assets=("catalog", "mylist")))
    if kind == "manhwa":
        from webui.pages import manhwa
        tabs = tuple((label, href, key == "list") for key, label, href in manhwa.TABS)
        return Response.html(page_frame(title, body, active="manhwa", subnav=False, kind="catalog", tabs=tabs,
                                        top_search=manhwa._search_form(""), assets=("catalog", "mylist")))
    from webui.pages import videos
    return Response.html(page_frame(title, body, active="videos", subnav=False, kind="catalog",
                                    tabs=videos.tabs_of(req, "list"), top_search=videos._search_form("", "all"),
                                    assets=("catalog", "mylist"), **videos._look()))
