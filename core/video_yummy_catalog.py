"""Public YummyAnime catalogue metadata, episode identity and exact AniLiberty matches."""
from __future__ import annotations

import logging
import re
from urllib.parse import quote, urlparse

from core import video_download, video_meta, video_sources

_LOG = logging.getLogger("local_booru.video")

NAME = "YummyAnime"
DEFAULT_API = "https://api.yani.tv"
SITE = "https://site.yummyani.me"
HOSTS = ("yummyani.me", "yummy-anime.ru", "yani.tv")       # its addresses (any sub-domain: site., old., ru.)
QUALITIES = ("best", "1080", "720", "480", "360")          # «Качество» on the page
ANILIBRIA = "Озвучка AniLibria"            # the voice-over AniLiberty (AniLibria's own site) gives — up to 1080p
_ALIAS = re.compile(r"/catalog/item/([A-Za-z0-9][A-Za-z0-9_-]{0,200})(?:[/?#]|$)")


class DubError(video_download.DownloadError):
    """Said to the person as it is."""


def enabled(settings: dict) -> bool:
    return bool((settings or {}).get("video_source_dubs", True))


def api_of(settings: dict) -> str:
    """``https://host`` of YummyAnime's API from the settings; the usual one when it is not an address."""
    given = str((settings or {}).get("yummy_api_url") or "").strip().rstrip("/")
    site = video_sources.site_address(given) if given else DEFAULT_API
    if site == video_sources.DEFAULT_SITE:
        return DEFAULT_API
    path = urlparse(given if "://" in given else "https://" + given).path
    return site + (path if re.fullmatch(r"(/[A-Za-z0-9._~-]+)*", path) else "")


def _host(address: str) -> str:
    try:
        parsed = urlparse(str(address or "").strip())
        return (parsed.hostname or "").lower() if parsed.username is None else ""
    except ValueError:
        return ""


def is_yummy(address: str) -> bool:
    host = _host(address)
    return any(host == h or host.endswith("." + h) for h in HOSTS)


def alias_of(address: str) -> str:
    """The title's alias of a YummyAnime address (``…/catalog/item/<alias>``), else ""."""
    try:
        path = urlparse(str(address or "").strip()).path or ""
    except ValueError:
        return ""
    found = _ALIAS.search(path)
    return found.group(1) if found else ""


def alias_in(page) -> str:
    """The alias of a YummyAnime page read or saved: its address, its canonical link, its hidden ``anime_alias``."""
    if is_yummy(page.url) and alias_of(page.url):
        return alias_of(page.url)
    soup = video_meta._soup(page.html)
    link = soup.find("link", rel="canonical")
    if link is not None and alias_of(str(link.get("href") or "")):
        return alias_of(str(link.get("href")))
    field_ = soup.find("input", attrs={"name": "anime_alias"})
    value = str(field_.get("value") or "").strip() if field_ is not None else ""
    return value if re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]{0,200}", value) else ""


def absolute(address: str) -> str:
    address = str(address or "").strip()
    return "https:" + address if address.startswith("//") else address


def closed_voices(voices: list) -> list:
    """Group the catalogue's voice-overs with no usable frame address by their reported player."""
    out: dict = {}
    for voice in voices or []:
        if not isinstance(voice, dict) or voice.get("here"):
            continue
        for player in voice.get("players") or []:
            row = out.setdefault(str(player), {"player": str(player), "why": "в каталоге нет веб-ссылки на плеер",
                                               "names": []})
            name = str(voice.get("name") or "")
            if name and name not in row["names"]:
                row["names"].append(name)
    return [row for row in out.values() if row["names"]]


def ids_of(anime: dict) -> dict:
    remote = anime.get("remote_ids") if isinstance(anime.get("remote_ids"), dict) else {}
    out = {}
    for key, theirs in (("shikimori", "shikimori_id"), ("mal", "myanimelist_id")):
        value = remote.get(theirs)
        if isinstance(value, int) and not isinstance(value, bool) and value > 0:
            out[key] = value
    return out


def ratings_of(anime: dict, address: str = "") -> list:
    """The title's ratings as YummyAnime shows them ([(name, address, value)]): its own people's first (owner,
    02.11.2026: «оценку тоже бы забирало с ЯмиАниме по самому аниме от пользователей» — «8.11 (2989 голосов)»), then
    Shikimori, World Art, Кинопоиск, MyAnimeList — a database's only when the title is there."""
    rating = anime.get("rating") if isinstance(anime.get("rating"), dict) else {}
    remote = anime.get("remote_ids") if isinstance(anime.get("remote_ids"), dict) else {}
    ids = ids_of(anime)

    def score(value) -> str:
        try:
            return f"{float(value):.2f}".rstrip("0").rstrip(".") if float(value) > 0 else ""
        except (TypeError, ValueError):
            return ""

    def number(key) -> int:
        value = remote.get(key)
        return value if isinstance(value, int) and not isinstance(value, bool) and value > 0 else 0
    out = []
    votes = rating.get("counters")
    own = score(rating.get("average"))
    if own and isinstance(votes, int) and votes > 0:
        out.append((NAME, address, f"{own} ({votes} {_plural(votes, ('голос', 'голоса', 'голосов'))})"))
    elif own:
        out.append((NAME, address, own))
    if ids.get("shikimori"):
        out.append(("Shikimori", f"https://shikimori.one/animes/{ids['shikimori']}", score(rating.get("shikimori_rating"))))
    if number("worldart_id") and score(rating.get("worldart_rating")):
        kind = str(remote.get("worldart_type") or "animation")
        kind = kind if re.fullmatch(r"[a-z]{3,20}", kind) else "animation"
        out.append(("World Art", f"http://www.world-art.ru/{kind}/{kind}.php?id={number('worldart_id')}",
                    score(rating.get("worldart_rating"))))
    if number("kp_id") and score(rating.get("kp_rating")):
        out.append(("Кинопоиск", f"https://www.kinopoisk.ru/film/{number('kp_id')}/", score(rating.get("kp_rating"))))
    if ids.get("mal"):
        out.append(("MyAnimeList", f"https://myanimelist.net/anime/{ids['mal']}", score(rating.get("myanimelist_rating"))))
    return out


def title_page(anime: dict, address: str):
    """The title's page made of the API's answer, in the markup of YummyAnime's own pages (``video_meta`` reads it)."""
    def names(items, key="title"):
        return [str(x.get(key)) for x in items or [] if isinstance(x, dict) and x.get(key)]
    kind = anime.get("type") if isinstance(anime.get("type"), dict) else {}
    age = anime.get("min_age") if isinstance(anime.get("min_age"), dict) else {}
    episodes = anime.get("episodes") if isinstance(anime.get("episodes"), dict) else {}
    status = anime.get("anime_status") if isinstance(anime.get("anime_status"), dict) else {}
    poster = anime.get("poster") if isinstance(anime.get("poster"), dict) else {}
    refs = ratings_of(anime, address)
    count = episodes.get("count")
    rows = [("Статус:", str(status.get("title") or ""), None), ("Тип:", str(kind.get("name") or ""), None),
            ("Год выпуска:", str(anime.get("year") or ""), None), ("Жанры:", "", names(anime.get("genres"))),
            ("Студия:", "", names(anime.get("studios"))), ("Режиссёр:", "", names(anime.get("creators"))),
            ("Эпизоды:", str(count) if isinstance(count, int) and count > 0 else "", None),
            ("Возрастной рейтинг:", str(age.get("title_long") or age.get("title") or ""), None)]
    others = [str(o) for o in anime.get("other_titles") or [] if o and str(o) != str(anime.get("title") or "")]
    picture = absolute(poster.get("fullsize") or poster.get("big") or poster.get("medium") or "")
    return video_sources.title_page(main=str(anime.get("title") or anime.get("anime_url") or ""), others=others,
                                    refs=refs, rows=rows, picture=picture, text=str(anime.get("description") or ""),
                                    url=address, origin=f"{NAME} (API)")


def number_of(value):
    """An episode's number: 1, 12.5 — None when it is not one («1-2», «трейлер»)."""
    text = str(value if value is not None else "").strip().replace(",", ".")
    if not re.fullmatch(r"\d{1,4}(?:\.\d{1,2})?", text):
        return None
    number = float(text)
    return int(number) if number.is_integer() else number


def _groups(dubs: list) -> dict:
    """{voice-over's name: its sub-folder}: two names that make the same folder («Озвучка: X» and «Озвучка X»; «x» and
    «X» on Windows) get folders of their own — « (2)»."""
    out, taken = {}, set()
    for dub in dubs:
        if dub.name in out:                  # the same voice-over: the same folder
            continue
        base = video_download.safe_name(dub.name, video_download.GROUP_MAX - 4) or "Озвучка"
        group, n = base, 1
        while group.casefold() in taken:
            n += 1
            group = f"{base} ({n})"
        taken.add(group.casefold())
        out[dub.name] = group
    return out


def _skips_of(value) -> dict:
    """YummyAnime's «skips» of a video ({"opening": {"time", "length"}, …}) as {"opening": [start, end], …}."""
    from core.video_skips import source_ranges
    out = {}
    for kind in ("opening", "ending"):
        part = value.get(kind) if isinstance(value, dict) else None
        try:
            start, length = float(part["time"]), float(part["length"])
        except (TypeError, KeyError, ValueError, OverflowError):
            continue
        if length >= 10:
            out[kind] = [start, start + length]
    return source_ranges(out)


def _label(number) -> str:
    return f"{number:02d}" if isinstance(number, int) else f"{number:g}"


def cap_of(quality: str) -> int:
    """The highest picture «Качество» allows (0 — the best there is)."""
    return int(quality) if str(quality or "") in QUALITIES[1:] else 0


def within(links: list, cap: int) -> list:
    """The qualities not above ``cap``, the best first (the lowest one when all are above)."""
    if not cap:
        return list(links)
    from core.video_hls import height_of
    fit = [q for q in links if height_of(q[0]) <= cap]
    return fit or sorted(links, key=lambda q: height_of(q[0]))[:1]


def _episode_count(title: dict) -> int:
    episodes = title.get("episodes")
    count = episodes.get("count") if isinstance(episodes, dict) else None
    return count if type(count) is int and count > 0 else 0


def _shared_runs(videos: list, related: list, count: int) -> dict:
    """Map a shared row to the size of its overlong studio/player sequence."""
    theirs = {(v["iframe_url"], number_of(v.get("number"))) for v in related if isinstance(v.get("iframe_url"), str)}
    sequences = {}
    for index, video in enumerate(videos):
        number = number_of(video.get("number"))
        url = video.get("iframe_url")
        if number is None or not isinstance(url, str) or not url or (url, number) not in theirs:
            continue
        data = video["data"] if isinstance(video.get("data"), dict) else {}
        key = (str(data.get("dubbing") or "").strip(), str(data.get("player") or ""))
        sequences.setdefault(key, []).append((index, number))
    runs = {}
    for rows in sequences.values():
        # Number 0 and fractional specials need not be in the announced regular count.
        size = len({n for _, n in rows if isinstance(n, int) and n > 0})
        if size > count:
            runs.update((index, size) for index, _ in rows)
    return runs


def borrowed_of(api, anime: dict, videos: list, *, stop) -> tuple[list, list]:
    """The videos of this title and the related titles whose videos YummyAnime hung on its page.  The site does that:
    the recap of «Shangri-La Frontier» (one episode) carries all 25 episodes of the first season in ten voice-overs —
    downloaded, they would be the season's episodes under the recap's name. Only a matching sequence longer than the
    title's regular run, within one studio/player, identifies a borrowed release. Comparing the published numbers too
    preserves a special listed under its own number on this page."""
    count = _episode_count(anime)
    numbers = {n for v in videos if isinstance(n := number_of(v.get("number")), int) and n > 0}
    if count <= 0 or len(numbers) <= count:
        return videos, []
    own = anime.get("anime_id")
    left, borrowed = list(videos), []
    for other in anime.get("viewing_order") or []:
        if stop() or not left:
            break
        other_id = other.get("anime_id") if isinstance(other, dict) else None
        if not isinstance(other_id, int) or isinstance(other_id, bool) or other_id == own:
            continue
        status = other.get("anime_status") if isinstance(other.get("anime_status"), dict) else {}
        if str(status.get("alias") or "") == "announcement":     # not out: it has no videos to lend
            continue
        try:
            runs = _shared_runs(left, api.videos(other_id), count)
            if not runs or stop():
                continue
            lender = other if _episode_count(other) else api.anime(str(other.get("anime_url") or other_id))
            if not lender or lender.get("anime_id") != other_id:
                continue
            lender_count = _episode_count(lender)
            same = {index for index, size in runs.items() if size <= lender_count}
        except DubError as exc:                  # the related title not read: its videos stay (nothing is known)
            _LOG.info("%s: the videos of the related title %s not read: %s", NAME, other_id, exc)
            continue
        if same:
            borrowed.append({"title": str(other.get("title") or "").strip() or f"№ {other_id}",
                             "alias": str(other.get("anime_url") or ""), "videos": len(same)})
            left = [v for index, v in enumerate(left) if index not in same]
    return left, borrowed


def _other_page(address: str, alias: str) -> str:
    """The page of a related title on the host of the page given (``old.yummyani.me`` stays itself)."""
    parts = urlparse(address or "")
    own = parts.scheme in ("http", "https") and parts.netloc and (is_yummy(address) or parts.path.startswith("/catalog/item/"))
    host = f"{parts.scheme}://{parts.netloc}" if own else SITE
    return f"{host}/catalog/item/{quote(alias, safe='-_')}" if alias else ""


def _anilibria(name: str) -> bool:
    from core.video_merge import dub_key
    return dub_key(name) == dub_key(ANILIBRIA)


def aniliberty_release(anime: dict, dubs: list, rest: list, settings: dict, *, say, stop) -> tuple[dict | None, str]:
    """AniLibria's release of the title on AniLiberty — the third player (owner: «считай как новый плеер для
    скачивания более качественного видео»): AniLibria's own site gives its voice-over up to 1080p (Kodik — 720p) with
    a fuller sound (~195 kbit/s against ~93).  By the alias YummyAnime knows (``remote_ids.anilibria_alias``); else,
    when the title has AniLibria's voice-over in a player at all, found by its numbers (Shikimori / MyAnimeList — the
    same only).  A release whose numbers are another title's is not it.  (release with its episodes, its site) —
    (None, …) when there is none or AniLiberty is switched off («Настройки → Вкладка «Видео»»)."""
    if not video_sources.enabled(settings or {}):
        return None, ""
    site = video_sources.site_of(settings or {})
    remote = anime.get("remote_ids") if isinstance(anime.get("remote_ids"), dict) else {}
    alias = str(remote.get("anilibria_alias") or "").strip()
    ids = ids_of(anime)
    voiced = any(_anilibria(d.name) for d in dubs) or any(_anilibria(r["name"]) for r in rest)
    if not alias and not (voiced and ids):
        return None, site
    api = video_sources.AniLiberty(site)
    try:
        if alias:
            release = api.release(alias)
        else:
            names = [str(anime.get("title") or "")] + [str(n) for n in anime.get("other_titles") or [] if n]
            year = anime.get("year") if isinstance(anime.get("year"), int) else 0
            found, how, _others = video_sources.find_release(
                api, video_sources.Title(names=[n for n in names if n.strip()], year=year, kind="", ids=ids),
                say=say, stop=stop)
            release = api.release(found.get("alias") or found.get("id")) if found and how == "same" else None
    except video_sources.SourceError as exc:
        _LOG.info("AniLiberty for %s: %s", anime.get("anime_id"), exc)
        say(f"AniLiberty не ответил ({exc}) — AniLibria только из других плееров")
        return None, site
    if not isinstance(release, dict):
        return None, site
    theirs = video_sources.ids_of(release)
    shared = [k for k in ("shikimori", "mal") if k in theirs and k in ids]
    if any(theirs[k] != ids[k] for k in shared):
        _LOG.info("AniLiberty's %s is another title (%s against %s)", alias, theirs, ids)
        return None, site
    return release, site


def order_of(anime: dict, address: str) -> list:
    """YummyAnime's «Порядок просмотра» of the title — the seasons, films, recaps and extras of its franchise, in the
    order to watch them (``viewing_order`` of the API: no request of its own) — for the page: each one opens with a
    click.  Empty when the title stands alone."""
    own = anime.get("anime_id")
    out = []
    for item in anime.get("viewing_order") or []:
        if not isinstance(item, dict) or not isinstance(item.get("anime_id"), int):
            continue
        kind = item.get("data") if isinstance(item.get("data"), dict) else {}
        shape = item.get("type") if isinstance(item.get("type"), dict) else {}
        status = item.get("anime_status") if isinstance(item.get("anime_status"), dict) else {}
        year = item.get("year") if isinstance(item.get("year"), int) and not isinstance(item.get("year"), bool) else None
        out.append({"title": str(item.get("title") or "").strip() or f"№ {item['anime_id']}",
                    "kind": str(kind.get("text") or "").strip(), "type": str(shape.get("shortname") or "").strip(),
                    "year": year, "soon": str(status.get("alias") or "") == "announcement",
                    "status": str(status.get("alias") or ""), "alias": str(item.get("anime_url") or ""),
                    "here": item["anime_id"] == own,
                    "address": _other_page(address, str(item.get("anime_url") or ""))})
    return out if len(out) > 1 and any(o["here"] for o in out) else []


def _what(dubs: list) -> str:
    """«10 озвучек, 2 дубляжа и 1 вариант субтитров» — what the title has, by kind (as the page's «Дубляж / Озвучка /
    Субтитры»)."""
    subs = sum(1 for d in dubs if d.name.lower().startswith("субтитры"))
    dubbed = sum(1 for d in dubs if d.name.lower().startswith("дубляж"))
    voiced = len(dubs) - subs - dubbed
    parts = [f"{n} {_plural(n, forms)}" for n, forms in (
        (voiced, ("озвучка", "озвучки", "озвучек")), (dubbed, ("дубляж", "дубляжа", "дубляжей")),
        (subs, ("вариант субтитров", "варианта субтитров", "вариантов субтитров"))) if n]
    return " и ".join(parts) if len(parts) < 3 else f"{parts[0]}, {parts[1]} и {parts[2]}"


def _plural(n: int, forms: tuple) -> str:
    if n % 10 == 1 and n % 100 != 11:
        return forms[0]
    return forms[1] if 2 <= n % 10 <= 4 and not 12 <= n % 100 <= 14 else forms[2]
