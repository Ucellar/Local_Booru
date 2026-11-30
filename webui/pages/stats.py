"""(v5.44.231) «Статистика» — what was watched and read, as the program's journal of it says (``core/activity.py``):
the hours of series and the chapters of manga and manhwa, in all and in the last two weeks, by days of the last
month and by titles.  A section of «Настройки» with a page of its own (``/stats``).

The journal begins with this version: what was watched and read before it is not there, and the page says since
when it counts.  In «SFW» the page shows the numbers and the days, not the titles (what is hidden there stays so).
"""
from __future__ import annotations

from webui.html import esc, page_frame
from webui.server import Request, Response

RECENT = 14
CHART = 30


def register(router) -> None:
    router.add("GET", r"/stats", index)


def hours(seconds: float) -> str:
    """«12 ч 30 мин», «45 мин», «меньше минуты», «—» for nothing."""
    total = int(round(float(seconds or 0)))
    if total <= 0:
        return "—"
    if total < 60:
        return "меньше минуты"
    hrs, rest = divmod(total, 3600)
    minutes = rest // 60
    if hrs and minutes:
        return f"{hrs} ч {minutes} мин"
    return f"{hrs} ч" if hrs else f"{minutes} мин"


def chapters(count: int) -> str:
    count = int(count or 0)
    d, h = count % 10, count % 100
    word = "глава" if d == 1 and h != 11 else "главы" if 2 <= d <= 4 and not 12 <= h <= 14 else "глав"
    return f"{count} {word}"


def _day_words(day: str) -> str:
    try:
        year, month, number = (int(part) for part in day.split("-"))
    except ValueError:
        return day
    return f"{number:02d}.{month:02d}.{year}"


def _names(settings: dict, titles: list) -> None:
    """The names and the pages of the manga and manhwa of the list, from their folders (a title that is not there
    any more keeps the name the journal has, or «нет в папке»)."""
    from core import manga_library as M
    from core import manhwa_library as H
    for item in titles:
        found, href = None, ""
        try:
            if item["kind"] == "manga":
                found = M.LIBRARY.get(M.manga_root(settings), item["id"])
                href = f"/manga/g/{item['id']}"
            elif item["kind"] == "manhwa":
                found = H.LIBRARY.get(H.manhwa_root(settings), item["id"])
                href = f"/manhwa/t/{item['id']}"
        except OSError:
            found = None
        if found is not None:
            item["name"], item["href"] = str(found.title), href
        else:
            item["name"], item["href"] = item.get("name") or "нет в папке", ""


def _chart(days: list) -> str:
    top_watch = max([day["watch"] for day in days] + [1.0])
    top_read = max([day["read"] for day in days] + [1])
    bars = []
    for day in days:
        said = f"{_day_words(day['day'])}: {hours(day['watch'])}, {chapters(day['read'])}"
        bars.append(f'<span class="st-day" title="{esc(said)}">'
                    f'<i class="st-watch" style="--h:{100 * day["watch"] / top_watch:.0f}%"></i>'
                    f'<i class="st-read" style="--h:{100 * day["read"] / top_read:.0f}%"></i></span>')
    first, last = _day_words(days[0]["day"]), _day_words(days[-1]["day"])
    return (f'<div class="st-chart" role="img" aria-label="По дням: просмотр и чтение за {len(days)} дней">'
            f'{"".join(bars)}</div><p class="st-axis"><span>{esc(first)}</span>'
            f'<span class="st-legend"><i class="st-watch"></i> просмотр <i class="st-read"></i> главы</span>'
            f'<span>{esc(last)}</span></p>')


def _table(head: tuple, rows: list) -> str:
    if not rows:
        return '<p class="hint">Пока пусто.</p>'
    body = "".join(f'<tr><td>{name}</td><td>{total}</td><td>{recent}</td></tr>' for name, total, recent in rows)
    return (f'<table class="st-table"><thead><tr><th>{head[0]}</th><th>{head[1]}</th><th>{head[2]}</th></tr></thead>'
            f'<tbody>{body}</tbody></table>')


def index(req: Request) -> Response:
    from core import activity
    from webui import content_mode, prefs
    from webui.pages import settings as settings_page
    data = activity.summary(recent=RECENT, chart=CHART)
    mode = content_mode.mode()
    since = (f'<p class="hint">Считается с {_day_words(data["since"])}: программа ведёт этот счёт с версии 5.44.231, '
             f'просмотренное и прочитанное раньше в него не попало.</p>' if data["since"] else
             '<p class="hint">Счёт начнётся с первой серии и первой дочитанной главы: программа ведёт его с версии '
             '5.44.231, просмотренное и прочитанное раньше в него не попало.</p>')
    numbers = (f'<div class="st-numbers"><div class="st-number"><b>{hours(data["watch_all"])}</b>'
               f'<span>просмотрено всего</span><small>за две недели — {hours(data["watch_recent"])}</small></div>'
               f'<div class="st-number"><b>{chapters(data["read_all"])}</b><span>прочитано всего</span>'
               f'<small>за две недели — {chapters(data["read_recent"])}</small></div></div>')
    if mode == "sfw":
        lists = '<p class="hint">В режиме «SFW» списки тайтлов здесь не показываются — только числа и дни.</p>'
    else:
        series_rows = []
        for item in data["series"]:
            name = esc(item["name"] or "без названия")
            if item["key"].startswith("folder:"):
                name = f'<a href="/videos/s/{esc(item["key"][7:])}">{name}</a>'
            series_rows.append((name, hours(item["all"]), hours(item["recent"])))
        _names(req.settings, data["titles"])
        title_rows = []
        for item in data["titles"]:
            name = esc(item["name"])
            if item.get("href"):
                name = f'<a href="{esc(item["href"])}">{name}</a>'
            kind = "манга" if item["kind"] == "manga" else "манхва"
            title_rows.append((f'{name} <small class="st-kind">{kind}</small>', chapters(item["all"]),
                               chapters(item["recent"]) if item["recent"] else "—"))
        lists = (f'<h3>Сериалы</h3>{_table(("Сериал", "Всего", "За две недели"), series_rows)}'
                 f'<h3>Манга и манхва</h3>{_table(("Тайтл", "Прочитано", "За две недели"), title_rows)}')
    body = (f'<section class="st" id="stats"><h2>Статистика</h2>{since}{numbers}'
            f'<h3>По дням — последние {CHART} дней</h3>{_chart(data["days"])}{lists}</section>')
    stored = prefs.load()
    return Response.html(page_frame("Статистика", settings_page.in_frame("stats", body), active="settings",
                                    subnav=False, kind="tool", thumbs=stored.get("thumbs", "m")))
