"""(v5.44.239) A page that is a list of a site's videos — a site's own catalogue, the members' pages of a paid site —
for «Скачать по ссылке» to take every video of the list.  The owner, 30.11.2026: «у меня оплачено там, но я хочу всё
выкачать … там есть возможность скачивания»; then: «одна сборка, например ep1, — это одна часть, то есть все части в
своей плитке, как сезоны аниме» — the parts of one set go to a folder of their own (a tile of the tab «Видео»).

Nothing here knows a site.  It reads the shape of the pages:

* a video of the list — a link of the same site with a picture inside (its card); of the cards the shape of address
  most of them share (``/video/{…}/``) is the list's (:func:`items`);
* the pages of the list — links of the same site whose addresses differ from each other by one number only, at least
  two of them saying that number (``<a href="/pages/page-3/">3</a>``): every number from the least to the greatest
  seen is a page (a list shows a few numbers round the current one) (:func:`pages`);
* a set — the page of a video that lists the videos of its set links itself among them: the smallest part of the page
  holding a link to itself and a link to another video of the list's shape is the set (:func:`set_of`); its name — the
  words its videos' titles begin with (:func:`common_title`).
"""
from __future__ import annotations

import re
from pathlib import Path
from urllib.parse import parse_qsl, urljoin, urlparse

MAX_PAGES = 400                 # pages of a list read at most
MAX_ITEMS = 5000                # videos of a list at most
MIN_ITEMS = 3                   # fewer cards than this — not a list
_NUMBER = re.compile(r"\d+")


def _soup(html: str):
    from core import video_meta
    return video_meta._soup(html or "")


def host_of(address: str) -> str:
    return (urlparse(str(address or "")).hostname or "").lower().removeprefix("www.")


def _key(address: str) -> tuple:
    """One address however written: the host without «www.», the path without its last «/», the query without
    order."""
    p = urlparse(str(address or ""))
    return host_of(address), p.path.rstrip("/") or "/", tuple(sorted(parse_qsl(p.query)))


def same(one: str, other: str) -> bool:
    return bool(one) and bool(other) and _key(one) == _key(other)


def _absolute(href: str, base: str) -> str:
    address = urljoin(base, str(href or "").strip()).partition("#")[0]
    return address if urlparse(address).scheme in ("http", "https") else ""


def shape(address: str) -> tuple:
    """The shape of a video's address: its path with the last part of it left out, and the names its query has
    (``/video/some-title/`` → (``/video/{}``, ())."""
    p = urlparse(address)
    parts = p.path.rstrip("/").split("/")
    if len(parts) > 1 and parts[-1]:
        parts[-1] = "{}"
    return "/".join(parts), tuple(sorted(k for k, _v in parse_qsl(p.query)))


def _cards(soup, url: str) -> list[str]:
    here, out = host_of(url), []
    for a in soup.find_all("a", href=True):
        if a.find(["img", "picture", "video"]) is None:
            continue
        address = _absolute(a["href"], url)
        if address and host_of(address) == here and not same(address, url):
            out.append(address)
    return out


def items(html: str, url: str, want: tuple | None = None) -> tuple[tuple | None, list[str]]:
    """(shape, the videos of the list in their order) — ``want``: the shape found on the list's first page (another
    page of the list takes its videos of that shape); (None, []) — the page is no list."""
    groups: dict = {}
    for address in _cards(_soup(html), url):
        group = groups.setdefault(shape(address), [])
        if not any(same(address, x) for x in group):
            group.append(address)
    if want is not None:
        return want, groups.get(want, [])[:MAX_ITEMS]
    if not groups:
        return None, []
    best = max(groups, key=lambda k: len(groups[k]))
    return (best, groups[best][:MAX_ITEMS]) if len(groups[best]) >= MIN_ITEMS else (None, [])


def pages(html: str, url: str) -> list[str]:
    """The pages of the list the page belongs to, in order (none — it has no numbered pages)."""
    soup = _soup(html)
    here = host_of(url)
    families: dict = {}                          # template → {number: address}
    told: dict = {}                              # template → how many links say their number
    for a in soup.find_all("a", href=True):
        if a.find(["img", "picture", "video"]) is not None:
            continue                             # a card: its numbers are a video's
        address = _absolute(a["href"], url)
        if not address or host_of(address) != here:
            continue
        p = urlparse(address)
        tail = p.path + ("?" + p.query if p.query else "")
        text = a.get_text(" ", strip=True)
        for m in _NUMBER.finditer(tail):
            number = int(m.group())
            if number > 100000:
                continue
            template = f"{p.scheme}://{p.netloc}{tail[:m.start()]}{{}}{tail[m.end():]}"
            families.setdefault(template, {})[number] = address
            if text == m.group():
                told[template] = told.get(template, 0) + 1
    best, size = None, 0
    for template, numbers in families.items():
        if told.get(template, 0) >= 2 and len(numbers) > size:
            best, size = template, len(numbers)
    if best is None:
        return []
    numbers = families[best]
    low, high = min(numbers), min(max(numbers), min(numbers) + MAX_PAGES - 1)
    return [numbers.get(n) or best.replace("{}", str(n), 1) for n in range(low, high + 1)]


def set_of(html: str, url: str, want: tuple | None) -> list[str]:
    """The videos of the set this video's page belongs to, in the page's order (itself among them) — [] when the page
    lists none: the smallest part of the page that holds a link to itself and a link to another video of the list's
    shape (``want``)."""
    if want is None:
        return []
    soup = _soup(html)
    best: list[str] = []
    for a in soup.find_all("a", href=True):
        if not same(_absolute(a["href"], url), url):
            continue
        node = a.parent
        while node is not None and getattr(node, "name", None) not in (None, "body", "html", "[document]"):
            found: list[str] = []
            for link in node.find_all("a", href=True):
                address = _absolute(link["href"], url)
                if address and host_of(address) == host_of(url) and shape(address) == want and \
                        not any(same(address, x) for x in found):
                    found.append(address)
            if any(not same(x, url) for x in found):
                if not best or len(found) < len(best):
                    best = found                 # the smallest part of the page that says the set
                break
            node = node.parent
    return best


_CUT = (":", ",", ";", "|", "·")
_DASHES = ("–", "—", "-")


def _balanced(text: str) -> str:
    """Quotes left without their pair by a cut («…, жажда глаухолей и групповой секс»» → without the «»» left)."""
    for left, right in (("«", "»"), ("“", "”"), ("„", "“")):
        if text.count(left) != text.count(right):
            text = text.replace(left, "").replace(right, "")
    if text.count('"') % 2:
        text = text.replace('"', "")
    return " ".join(text.split())


def common_title(titles: list[str]) -> str:
    """The words the titles of one set begin with, cut at the last mark between phrases they share («Czech Fantasy 5:
    Public Fuck Room: где возбуждённые …» and «… Room: где встречаются …» → «Czech Fantasy 5: Public Fuck Room»: a
    site translates each part's title anew, and the shared words go on into a phrase that is not the set's); one
    title — itself."""
    titles = [" ".join(str(t or "").split()) for t in titles if str(t or "").strip()]
    if not titles:
        return ""
    if len(titles) == 1:
        return titles[0]
    words = [t.split(" ") for t in titles]
    same_words = []
    for column in zip(*words):
        if any(w != column[0] for w in column):
            break
        same_words.append(column[0])
    whole = len(same_words) == min(len(w) for w in words)      # one title is the shared words themselves
    if not whole:
        for n in range(len(same_words) - 1, -1, -1):
            if same_words[n] in _DASHES:
                same_words = same_words[:n]
                break
            if same_words[n].endswith(_CUT):
                same_words = same_words[:n + 1]
                break
    return _balanced(" ".join(same_words).strip(" \t,;:–—-|·"))


def part_name(title: str, whole: str) -> str:
    """The name of one part of a set: its own words after the set's (after the last dash, when the rest has one)."""
    title = " ".join(str(title or "").split())
    rest = title[len(whole):] if whole and title.startswith(whole) else title
    for dash in (" – ", " — ", " - "):
        if dash in rest:
            rest = rest.rsplit(dash, 1)[1]
            break
    rest = _balanced(rest.strip(" \t,;:–—-|·"))
    return rest[:1].upper() + rest[1:]


def crawl(page, fetch, say, stop) -> tuple[tuple | None, list[str]]:
    """(the list's shape, every video of the list): the videos of the page, then of its other pages in their order
    (``fetch(address)`` → a page; a page that does not open is said and passed)."""
    want, found = items(page.html, page.url)
    if want is None:
        return None, []
    others = pages(page.html, page.url)
    out = list(found) if not any(same(x, page.url) for x in others) else []
    for k, address in enumerate(others, 1):
        if stop():
            break
        if same(address, page.url) and found:
            listed = found                       # this page: its videos as they are
        else:
            say(f"Страница списка {k} из {len(others)}")
            try:
                got = fetch(address)
            except Exception as exc:             # noqa: BLE001 - one page of a hundred: said, the list goes on
                from core.redaction import sanitize_text
                say(f"Страница списка {k}: не открылась — {sanitize_text(str(exc))[:200]}")
                continue
            _want, listed = items(got.html, got.url, want)
        for address2 in listed:
            if not any(same(address2, x) for x in out):
                out.append(address2)
        if len(out) >= MAX_ITEMS:
            break
    return want, out[:MAX_ITEMS]


# ── «Найти все видео списка» ─────────────────────────────────────────────────────────
def main_video(files: list):
    """The video of a video's page: of its files the one in the best quality (a page has its trailers too)."""
    from core.video_download import _height_of
    videos = [f for f in files if f.kind == "video" and not f.blocked]
    if not videos:
        return None
    return max(videos, key=lambda f: (_height_of(f.quality) or _height_of(f.name), len(f.alts)))


def _choose(remote, fresh) -> None:
    """The address read anew put in place of the old one: the quality taken before first, the others after."""
    options = [[fresh.quality, fresh.url]] + [list(x) for x in fresh.alts]
    if remote.quality:
        options.sort(key=lambda x: x[0] != remote.quality)
    remote.quality, remote.url = options[0][0], options[0][1]
    remote.alts = options[1:]


class PageAgain:
    """The address of a list's video asked of its page again right before the video is downloaded: a site signs the
    addresses of its files for a few hours, and a list is downloaded for longer (``Found.resolve``)."""

    def __init__(self, fetch, origin: str = ""):
        self.fetch, self.origin = fetch, origin

    def __call__(self, remote, *, session=None, quality="", say=None, stop=None, role=""):
        from core.video_download import _read, find_files
        say = say or (lambda _text: None)
        if not remote.page or (stop is not None and stop()):
            return None
        page = _read(self.fetch, remote.page, remote.title or remote.name, say)
        if page is None:
            return None                              # the address read before: perhaps it still lives
        files, _streams, _hidden, _frames = find_files(page)
        fresh = main_video(files)
        if fresh is None:
            say(f"{remote.title or remote.name}: на странице видео больше нет — пробую прежний адрес")
            return None
        _choose(remote, fresh)
        return None


def _set_name(titles: list[str]) -> str:
    whole = common_title(titles)
    if len(titles) == 1 or not whole:
        title = " ".join(str(titles[0] if titles else "").split())
        for dash in (" – ", " — ", " - "):
            if dash in title:
                return title.rsplit(dash, 1)[0].strip()
        return title
    return whole


def find(page, root, *, say, stop, fetch):
    """Every video of the list on ``page`` and of its other pages, each set of them a folder of its own under the
    videos' folder (a tile of «Видео»), its parts numbered as the set's page orders them → ``Found`` (``listing``);
    None — the page is no list."""
    from core import video_download as D, video_meta
    want, addresses = crawl(page, fetch, say, stop)
    if not addresses:
        return None
    say(f"Видео в списке: {len(addresses)} — читаю их страницы")
    read = []                                        # (address, remote, title, members, page)
    for k, address in enumerate(addresses, 1):
        if stop():
            break
        child = D._read(fetch, address, f"Видео {k} из {len(addresses)}", say)
        if child is None:
            continue
        meta = video_meta.parse_page(child.html, child.url)
        files, _streams, _hidden, _frames = D.find_files(child, meta=meta)
        remote = main_video(files)
        title = " ".join(str(meta.get("title") or "").split())
        if remote is None:
            say(f"Видео {k} из {len(addresses)}: на странице видео нет" + (f" — «{title}»" if title else ""))
            continue
        remote.page = child.url
        members = set_of(child.html, child.url, want) or set_of(child.html, address, want)
        read.append((address, remote, title, members, child))
        say(f"Видео {k} из {len(addresses)}: {title or remote.name}" + (f" ({remote.quality})" if remote.quality else ""))
    files, pages_of, sets, used = [], {}, _sets(read), set()
    for one in sets:
        whole = _set_name([part[2] for part in one["parts"]])
        folder = D.safe_name(whole, D.TITLE_MAX) or D.safe_name(host_of(page.url), D.TITLE_MAX) or "Видео с сайта"
        base, n = folder, 1
        while folder.casefold() in used:             # two sets of one name: two folders, not one with both
            n += 1
            folder = D.safe_name(f"{base} ({n})", D.TITLE_MAX)
        used.add(folder.casefold())

        def place(part, order=one["order"]):
            return next((n for n, m in enumerate(order) if same(m, part[0]) or same(m, part[1].page)), len(order))
        parts = sorted(one["parts"], key=place)
        numbered = len(parts) > 1 or len(one["order"]) > 1
        for k, part in enumerate(parts, 1):
            address, remote, title, _members, child = part
            number = place(part) + 1 if place(part) < len(one["order"]) else k
            ext = D._ext_of(remote.url) or ".mp4"
            own = part_name(title, whole) if numbered else ""
            stem = (f"{number:02d}. " if numbered else "") + (own or title or f"Часть {number}")
            remote.name = D._unique(D.safe_name(stem + ext, D.NAME_MAX, keep_ext=True) or f"{number:02d}{ext}",
                                    [f for f in files if f.group == folder])
            remote.title = title or remote.name
            remote.group = folder
            remote.site_episode = number if numbered else None
            files.append(remote)
            pages_of.setdefault(folder, (whole, child))
    title = " ".join(str(video_meta.parse_page(page.html, page.url).get("title") or "").split()) or host_of(page.url)
    found = D.Found(page=page, title=title, folder=Path(root), files=files, new_folder=False, about=page,
                    episodes=len(read), single=False, listing=len(sets), set_pages=pages_of)
    found.resolve = PageAgain(fetch, getattr(page, "media_origin", "") or "")
    return D.complete(found, say, stop)


def _sets(read: list) -> list[dict]:
    """The videos read, by set: a video whose page names other videos of the list goes with them (and with every set
    that has one of them) — {"keys", "order", "parts"} in the order the list showed them."""
    sets: list[dict] = []
    for part in read:
        address, remote, _title, members, _child = part
        keys = {_key(m) for m in members} | {_key(address), _key(remote.page)}
        homes = [s for s in sets if s["keys"] & keys]
        home = homes[0] if homes else {"keys": set(), "order": [], "parts": []}
        if not homes:
            sets.append(home)
        for other in homes[1:]:                      # this video joins two sets read apart: they are one
            home["keys"] |= other["keys"]
            home["order"] += [m for m in other["order"] if not any(same(m, x) for x in home["order"])]
            home["parts"] += other["parts"]
            sets.remove(other)
        home["keys"] |= keys
        for m in members:
            if not any(same(m, x) for x in home["order"]):
                home["order"].append(m)
        home["parts"].append(part)
    return sets


def offer(page) -> dict | None:
    """{"items", "pages"} when the page is a list of a site's videos (a button «Найти все видео списка»), else None."""
    want, found = items(page.html or "", page.url or "")
    if want is None:
        return None
    return {"items": len(found), "pages": max(1, len(pages(page.html or "", page.url or "")))}
