"""(v5.44.120) «Загрузки → Готово» — what each download brought and what it did not, and why, for 7 days.
(v5.44.151) A title is one row there: its last download, the earlier ones folded under it (:func:`grouped`).

The owner approved the plan's mockup C («Норм»): one «Загрузки» for everything that downloads, and under it «Готово» —
«Пришли 2 главы: 40 и 41», «Скачано 10 глав из 12. Не скачались 2: Глава 51 — сайт убрал главу (ответ 404)…»,
«Остановлено: 40 из 120», with «Повторить не скачавшееся (N)» and «Открыть».

Every download is noted at its end (:func:`install` — once a run of the program):

* manga and manhwa of the sites — each title as its download ends (``manhwa_download.ENDED``: the nightly round of new
  chapters too, one line a title, «ночная проверка»); the chapters that did not come, and the ones a stop left, with
  their ids (``manhwa_run``) — «Повторить не скачавшееся» puts exactly them in the queue; a download that failed
  before its chapters (its site did not answer) — by its page task's end;
* nhentai — by its page task's end (``manga_get.GET``): the galleries that did not come;
* the videos — by the end of the page task (``page_jobs.on_end``), with the unfilled part of the chosen episodes
  and voice-overs when available;
* «Галерея (booru)» and the subscriptions — by the end of their check (``subscription_jobs.ENDED``).

Kept in ``download_history.json`` in the settings folder — written whole (``.tmp`` → ``os.replace``, the last good copy
``.bak``) under a lock; what is older than :data:`KEEP_DAYS` goes at every read and write.  Nothing of a key, a cookie
or a path of the owner's goes there but the folders of the library (the pages never get them: «Открыть» asks the
program by the line's number).  Whether a line is hidden by «SFW» is decided when it is shown (a title marked «Это
хентай» later is hidden too) — ``webui/pages/downloads.py``.
"""
from __future__ import annotations

import itertools
import json
import logging
import re
import threading
import time
from pathlib import Path

_LOG = logging.getLogger("local_booru.downloads")

KEEP_DAYS = 7
KEEP_SECONDS = KEEP_DAYS * 24 * 3600
NAME = "download_history.json"
MAX_ENTRIES = 600                 # lines kept at most (the newest)
MAX_FAILS = 300                   # what did not come, kept per line
VIDEO_TASK = "video_download"     # ``webui/pages/video_get.GET``
MANGA_TASK = "manga_download"     # ``webui/pages/manga_get.GET`` — nhentai
CHAPTERS = ("глава", "главы", "глав")
GALLERIES = ("галерея", "галереи", "галерей")
FILES = ("файл", "файла", "файлов")
PICTURES = ("картинка", "картинки", "картинок")
SUBS = ("подписка", "подписки", "подписок")
TITLES = ("тайтл", "тайтла", "тайтлов")
LEFT = "не дошла очередь — скачивание остановили"

_LOCK = threading.Lock()
_IDS = itertools.count(1)
_INSTALLED = threading.Event()
_ROUND: dict = {}                 # the nightly round's last end (in memory): «Сама программа» says it


def agree(n: int, forms: tuple) -> str:
    """The word that goes with the number ``n`` — («Скачана», «Скачаны», «Скачано»): «Скачана 1 глава», «Скачаны 2
    главы», «Скачано 10 глав»."""
    d, h = int(n) % 10, int(n) % 100
    return forms[0] if d == 1 and h != 11 else forms[1] if 2 <= d <= 4 and not 12 <= h <= 14 else forms[2]


def plural(n: int, forms: tuple) -> str:
    return f"{n} {agree(n, forms)}"


GOT = ("Скачана", "Скачаны", "Скачано")            # a chapter, a gallery, a picture
GOT_FILES = ("Скачан", "Скачаны", "Скачано")       # a file
NOT_GOT = ("Не скачалась", "Не скачались", "Не скачались")
NOT_GOT_FILES = ("не скачался", "не скачались", "не скачались")
CAME = ("Пришла", "Пришли", "Пришли")
CHECKED = ("Проверена", "Проверены", "Проверено")   # a subscription
CHECKED_TITLES = ("Проверен", "Проверены", "Проверено")


def _listed(numbers: list) -> str:
    """«40 и 41», «40, 41 и 42»."""
    return numbers[0] if len(numbers) == 1 else ", ".join(numbers[:-1]) + " и " + numbers[-1]


def _clean(text) -> str:
    from core.redaction import sanitize_text
    return sanitize_text(str(text or "")).strip()[:300]


# ── the file ────────────────────────────────────────────────────────────────────────────────────────────────────────
def _file() -> Path:
    from core.paths import SETTINGS_DIR
    return Path(SETTINGS_DIR) / NAME


def _fresh(items: list, now: float) -> list:
    return [x for x in items if isinstance(x, dict) and now - float(x.get("at") or 0) <= KEEP_SECONDS]


def _read() -> list:
    from core.file_safety import read_json_kept
    try:
        data = read_json_kept(_file(), dict, what="download history") or {}
    except OSError as exc:
        _LOG.warning("the history of downloads cannot be read now: %s", exc)
        return []
    items = data.get("entries") if isinstance(data.get("entries"), list) else []
    return [x for x in items if isinstance(x, dict) and x.get("id")]


def entries(now: float | None = None) -> list:
    """The lines of the last :data:`KEEP_DAYS` days, the newest first."""
    now = time.time() if now is None else now
    with _LOCK:
        items = _fresh(_read(), now)
    return sorted((_legacy_video_details(item) for item in items), key=_order, reverse=True)


def _legacy_video_details(entry: dict) -> dict:
    """Show what this attempt kept. A link to its expired task log cannot supply the old error."""
    if entry.get("kind") != "video":
        return entry
    said = str(entry.get("said") or "")
    old_fails = entry.get("fails") or []
    generic = not old_fails and said in ("Не скачалось: Ни один файл не скачался — причины в журнале выше",
                                         "Не скачалось: причина в журнале")
    placeholder = (isinstance(old_fails, list) and len(old_fails) == 1 and isinstance(old_fails[0], dict)
                   and old_fails[0].get("why") == "причины — в журнале скачивания")
    if not (generic or placeholder):
        return entry
    from core.video_download import failure_item
    reason = "причина не сохранилась"
    retry = entry.get("retry")
    pairs = retry.get("files") if isinstance(retry, dict) else None
    pairs = pairs if isinstance(pairs, list) else []
    if generic:
        said = "Ни один файл не скачался."
    # A stop or an extra picture donor can leave different sets in the count and the retry list.
    count = re.fullmatch(r"Не скачались файлы: (\d+)", str(old_fails[0].get("label") or "")) if placeholder else None
    same_files = generic or (count and int(count[1]) == len(pairs))
    if pairs and same_files and entry.get("sign") != "stop":
        fails = [failure_item(pair[1], pair[0], reason) for pair in pairs[:MAX_FAILS]
                 if isinstance(pair, list) and len(pair) == 2 and all(isinstance(part, str) for part in pair)]
    else:
        fails = []
    if not fails:
        said = said.rstrip(". ") + ". Причина не сохранилась."
    return {**entry, "said": said, "fails": fails}


def _order(entry: dict) -> tuple:
    """When a line was noted, and — for two of one moment (the clock of Windows steps by 16 ms) — which was first."""
    serial = str(entry.get("id") or "").rpartition("-")[2]
    return float(entry.get("at") or 0), int(serial) if serial.isdigit() else 0


def title_key(entry: dict) -> str:
    """Group standalone clips by their library card, other downloads by their kind and title."""
    if entry.get("kind") == "video" and entry.get("card_id"):
        return f"video-card|{entry['card_id']}"
    return f"{entry.get('kind') or ''}|{str(entry.get('title') or '').strip().casefold()}"


def grouped(now: float | None = None) -> list:
    """(v5.44.151) The lines of «Готово» a title: [[its newest line, the ones before it…], …] — the titles in the
    order of their newest lines.  A title downloaded again, stopped and gone on with, its new chapters every night,
    the subscriptions checked every hour were a line each — one name five times, «не понятно скачало или нет» (the
    owner, 10.11.2026): the page shows a title once, with what its last download did, the earlier ones under it."""
    groups: dict = {}
    for entry in entries(now):                           # the newest first
        groups.setdefault(title_key(entry), []).append(entry)
    return list(groups.values())


def get(entry_id: str) -> dict | None:
    return next((x for x in entries() if str(x.get("id")) == str(entry_id)), None)


def revision() -> int:
    """Changes when a line is added (the page asks for «Готово» again then): the file's time."""
    try:
        return int(_file().stat().st_mtime_ns)
    except OSError:
        return 0


def add(entry: dict) -> dict:
    """A line noted (``at`` — now, unless the entry says when) and the lines older than :data:`KEEP_DAYS` let go — the
    whole file written anew under the lock."""
    from core.file_safety import write_json_kept
    now = time.time()
    line = dict(entry)
    line.setdefault("at", now)
    line["id"] = f"{int(float(line['at']) * 1000)}-{next(_IDS)}"
    line["fails"] = list(line.get("fails") or [])[:MAX_FAILS]
    with _LOCK:
        items = _fresh(_read() + [line], now)       # the lines of more than 7 days ago go (this one too, if it is)
        items = sorted(items, key=lambda x: float(x.get("at") or 0))[-MAX_ENTRIES:]
        write_json_kept(_file(), json.dumps({"entries": items}, ensure_ascii=False), dict)
    return line


def last_round() -> dict:
    """The nightly round's last end in this run of the program: {"at", "titles", "got", "problems", "stopped"}."""
    with _LOCK:
        return dict(_ROUND)


def _departed_video(current: dict, previous: dict) -> dict | None:
    """The scheduler's commit that removed its active item, with both waiting lanes intact."""
    from core.download_scheduler import Scheduler
    if not isinstance(current, dict) or not isinstance(previous, dict) or \
            set(current) != {"active", "next", "later"} or set(previous) != set(current):
        return None
    active = Scheduler._read_entry(previous["active"])
    if current["active"] is not None or not active or active.kind != "video" or active.paused:
        return None
    title = active.record.get("title")
    if not isinstance(title, str) or not title or active.label != f"Скачать с сайта: «{title}»":
        return None
    seen = {active.id}
    for lane in ("next", "later"):
        waiting = current[lane]
        if not isinstance(waiting, list) or waiting != previous[lane]:
            return None
        for item in waiting:
            entry = Scheduler._read_entry(item)
            if not entry or entry.id in seen:
                return None
            if entry.kind == "video" and (entry.record.get("title") == title or
                                           entry.record.get("address") == active.record.get("address")):
                return None
            seen.add(entry.id)
    shown = active.presentation
    if (shown.get("title") and shown["title"] != title) or \
            (shown.get("url") and shown["url"] != active.record.get("address")):
        return None
    return {"title": title, "retry": active.record, "hentai": shown.get("hentai") is True}


def _legacy_retry(line: dict, candidate: dict) -> dict | None:
    """Copy only the original public page and explicit file identities from an early, whole-task failure."""
    from core import redaction, video_download, video_dubs
    if line.get("kind") != "video" or line.get("sign") != "fail" or line.get("fails") or \
            line.get("title") != candidate.get("title"):
        return None
    saved = candidate.get("retry")
    if not isinstance(saved, dict) or (saved.get("title") and saved["title"] != line.get("title")):
        return None
    address, files, quality, merge = (saved.get(k) for k in ("address", "files", "quality", "merge"))
    if not isinstance(address, str) or "#" in address or not video_download.restorable_address(address) or \
            redaction.sanitize_text(address) != address:
        return None
    previous = line.get("retry") or {}
    if not isinstance(previous, dict) or set(previous) - {"url"} or \
            any(url and url != address for url in (line.get("url"), previous.get("url"))):
        return None
    if not isinstance(files, list) or not files or quality not in ("", *getattr(video_dubs, "QUALITIES", ())) or \
            type(merge) is not bool:
        return None
    for pair in files:
        if not isinstance(pair, list) or len(pair) != 2 or not all(isinstance(s, str) for s in pair) or \
                not pair[1].strip() or any("://" in s or redaction.sanitize_text(s) != s for s in pair):
            return None
    title = line["title"]
    if not isinstance(title, str) or not title.strip() or redaction.sanitize_text(title) != title or \
            len({tuple(pair) for pair in files}) != len(files):
        return None
    return {"address": address, "title": title, "files": files, "quality": quality, "merge": merge,
            "history_retry": True, "match_aliases": True}


def _recover_legacy_video(path: Path) -> None:
    """Before scheduler startup, repair one v191 failure whose original selection is still identifiable."""
    from core.file_safety import write_json_kept
    schedule = path.with_name("download_schedule.json")
    backup = schedule.with_suffix(".json.bak")
    preserved = path.with_name("video_retry_recovered.json")
    try:
        # Read verbatim. The normal recovery reader may repair a damaged input file during a read.
        if preserved.is_file():
            candidate = json.loads(preserved.read_text(encoding="utf-8-sig"))
            if not isinstance(candidate, dict) or not isinstance(candidate.get("id"), str) or not candidate["id"]:
                return
            times = ()
        else:
            times = (schedule.stat().st_mtime, backup.stat().st_mtime)
            if max(times) - min(times) > 1 or time.time() - min(times) > KEEP_SECONDS:
                return
            candidate = _departed_video(json.loads(schedule.read_text(encoding="utf-8")),
                                        json.loads(backup.read_text(encoding="utf-8")))
            if candidate is None:
                return
        history_stamp = path.stat().st_mtime_ns
        history = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(history, dict) or not isinstance(history.get("entries"), list):
            return
        title = candidate.get("title")
        if not isinstance(title, str) or not title:
            return
        lines = [row for row in history["entries"] if isinstance(row, dict) and row.get("kind") == "video"
                 and str(row.get("title") or "").casefold().strip() == title.casefold().strip()]
        if not lines:
            return
        latest = max(lines, key=_order)
        at = latest.get("at")
        row_id = latest.get("id")
        if not isinstance(row_id, str) or not row_id or not isinstance(at, (int, float)) or \
                not 0 <= time.time() - at <= KEEP_SECONDS:
            return
        if sum(isinstance(row, dict) and row.get("id") == row_id for row in history["entries"]) != 1:
            return
        if times:
            # The .bak and primary are freshly written in the same terminal commit. Allow one second for I/O.
            matches = [row for row in lines if all(abs(float(row.get("at") or 0) - t) <= 1 for t in times)]
            if len(matches) != 1 or matches[0] is not latest:
                return
        elif row_id != candidate["id"] or at != candidate.get("at"):
            return
        retry = _legacy_retry(latest, candidate)
        if retry is None:
            return
        if times and times != (schedule.stat().st_mtime, backup.stat().st_mtime):
            return
        if path.stat().st_mtime_ns != history_stamp:
            return
        latest.update(url=retry["address"], retry=retry)
        if candidate.get("hentai") is True:
            latest["hentai"] = True
        write_json_kept(path, json.dumps(history, ensure_ascii=False), dict)
        if not times:
            preserved.unlink(missing_ok=True)
    except (OSError, TypeError, ValueError, OverflowError, RecursionError):
        return


# ── what ended ─────────────────────────────────────────────────────────────────────────────────────────────────────
def install() -> None:
    """The ends of downloads noted from now on (once a run of the program)."""
    if _INSTALLED.is_set():
        return
    _INSTALLED.set()
    with _LOCK:
        _recover_legacy_video(_file())
    from core import manhwa_download, page_jobs, subscription_jobs
    if _manhwa_ended not in manhwa_download.ENDED:
        manhwa_download.ENDED.append(_manhwa_ended)
    if _subs_ended not in subscription_jobs.ENDED:
        subscription_jobs.ENDED.append(_subs_ended)
    for kind in (manhwa_download.TASK, MANGA_TASK, VIDEO_TASK):
        page_jobs.on_end(kind, _task_ended)


def _night() -> bool:
    """The download going is one of the nightly round's titles."""
    from core import background_duties, manhwa_download, page_jobs
    task = page_jobs.current(manhwa_download.TASK)
    return task is not None and task.running and task.label == background_duties.ROUND_LABEL


def _short(name: str) -> str:
    """«Том 1 Глава 40 - Возвращение» → «40» for a line of «Готово» («Пришли 2 главы: 40 и 41»)."""
    found = re.search(r"Глава\s+([\d.]+)", str(name or ""))
    return found.group(1) if found else str(name or "")[:40]


def _manhwa_ended(found, result: dict) -> None:
    """A title of the sites downloaded (or a stop): what came, what did not (every chapter not «done» of the run —
    the ones that failed with why, the ones a stop left), the chapters to ask again."""
    from core import manhwa_download as D, manhwa_run as R, manhwa_sources as S, page_jobs
    task = page_jobs.current(D.TASK)
    if result.get("stopped") and getattr(task, "download_handover", False):
        return
    _meter, items = R.meter(since=0, run=-1)
    came = int(result.get("got") or 0)
    why = {str(x.get("id")): x for x in result.get("failed_chapters") or [] if isinstance(x, dict)}
    deferred = set(result.get("deferred_chapters") or [])
    fails, ids = [], []
    for item in items:
        if item.get("state") == "done":
            continue
        cid = str(item.get("id") or "")
        told = why.get(cid) or {}
        reason = told.get("why") or item.get("why")
        if cid in deferred:
            detail = f". Последняя попытка: {reason}" if reason else ""
            reason = "отложена: несколько глав подряд не пришли — попробую в следующий раз" + detail
        fails.append({"label": str(item.get("label") or ""), "why": _clean(reason or LEFT)})
        if cid:
            ids.append(cid)
    for cid, told in why.items():                     # (locked ones — never begun: not among the run's items)
        if cid not in ids:
            fails.append({"label": str(told.get("label") or ""), "why": _clean(told.get("why"))})
            ids.append(cid)
    stopped = bool(result.get("stopped"))
    wanted = came + len(fails)
    names = [_short(n) for n in result.get("chapters") or []]
    if stopped and result.get("gave_way"):            # (v5.44.163) the round gave way to the person's download
        said, sign = (f"Отложено — проверка новых глав уступила вашему скачиванию: {agree(came, GOT).lower()} "
                      f"{plural(came, CHAPTERS)} из {wanted}."), "stop"
    elif stopped:
        said, sign = f"Остановлено: {agree(came, GOT).lower()} {plural(came, CHAPTERS)} из {wanted}.", "stop"
    elif fails and came:
        said, sign = (f"{agree(came, GOT)} {plural(came, CHAPTERS)} из {wanted}. "
                      f"{agree(len(fails), NOT_GOT)} {len(fails)}:"), "part"
    elif fails:
        said, sign = f"Не скачалось ни одной главы из {wanted}:", "fail"
    elif came:
        shown = _listed(names[:4]) + (" …" if len(names) > 4 else "") if names else ""
        said, sign = f"{agree(came, CAME)} {plural(came, CHAPTERS)}" + (f": {shown}." if shown else "."), "ok"
    else:
        said, sign = "Новых глав нет — всё уже в папке.", "ok"
    if result.get("gave_up"):                         # (v5.44.163) …with its full stop: «С других сайтов» follows
        said += " " + _clean(result["gave_up"]).rstrip(". ") + "."
    if result.get("helped"):
        said += f" С других сайтов: {plural(int(result['helped']), CHAPTERS)}."
    site = found.title.site
    adult = bool(getattr(S.by_name(site), "adult_only", False))
    from types import SimpleNamespace
    from core import content_marks
    hentai = adult or bool(content_marks.manhwa_reason(SimpleNamespace(info=found.title.info())))
    folder = str(result.get("folder") or found.folder)
    retry = None
    if ids:
        source = D.read_source(Path(folder)) if folder else {}
        retry = {"url": found.title.url, "branch": found.branch.id if found.branch else "",
                 "where": str(result.get("kind") or found.kind), "follow": bool(source.get("follow", True)),
                 "helpers": bool(found.helpers_on), "chapters": ids, "title": found.title.title}
    add({"kind": "manhwa", "what": "Хентай" if adult else ("Манга" if result.get("kind") == "manga" else "Манхва"),
         "title": found.title.title, "night": _night(), "sign": sign, "said": said, "fails": fails, "retry": retry,
         # (v5.44.146) where its chapters were looked for besides its site (``manhwa_download._looked``)
         "note": _clean(result.get("looked") or "") if fails and not stopped else "",
         "hentai": hentai, "site": site, "folder": folder, "folder_kind": str(result.get("kind") or found.kind)})


def _task_ended(task) -> None:
    from core import background_duties, manhwa_download
    result = task.result if isinstance(task.result, dict) else {}
    if getattr(task, "download_handover", False) and (task.status == "stopped" or result.get("stopped")):
        return
    if task.kind == manhwa_download.TASK:
        if task.label == background_duties.ROUND_LABEL:
            _round_ended(task, result)
        elif task.status == "failed":              # its chapters never began: the site, the title (said in words)
            title = re.sub(r"^Скачать:\s*", "", str(task.label or ""))
            add({"kind": "manhwa", "what": "Манхва", "title": title, "sign": "fail",
                 "said": "Не скачалось: " + _clean(task.error or result.get("failed") or "причина в журнале"),
                 "fails": [], "retry": None, "hentai": False, "site": "", "folder": ""})
    elif task.kind == MANGA_TASK:
        _galleries_ended(task, result)
    elif task.kind == VIDEO_TASK:
        _video_ended(task, result)


def _round_ended(task, result: dict) -> None:
    """The nightly round: its sum for «Сама программа»; a line of «Готово» when sites did not answer (the titles it
    downloaded have their own lines)."""
    problems = [_clean(p) for p in result.get("problems") or []]
    if not result.get("gave_way"):                    # (v5.44.163) a round that gave way to the person's download has
        with _LOCK:                                   # not been through its titles: «было … — проверены N» is not said
            _ROUND.update(at=time.time(), titles=int(result.get("titles") or 0), got=int(result.get("got") or 0),
                          problems=len(problems), stopped=bool(result.get("stopped")) or task.status == "stopped",
                          failed=_clean(task.error) if task.status == "failed" else "")
    if problems and not result.get("gave_way"):
        titles = int(result.get("titles") or 0)
        add({"kind": "manhwa", "what": "Манга и манхва", "title": "Новые главы", "night": True, "sign": "part",
             "said": f"{agree(titles, CHECKED_TITLES)} {plural(titles, TITLES)}, новых глав: "
                     f"{int(result.get('got') or 0)}. Не ответили сайты:",
             "fails": [{"label": p.split(":", 1)[0], "why": p.split(":", 1)[-1].strip()} for p in problems],
             "retry": None, "hentai": False, "summary": True})


def _galleries_ended(task, result: dict) -> None:
    items = [x for x in result.get("items") or [] if isinstance(x, dict)]
    if not items:
        if task.status == "failed":
            add({"kind": "manga", "what": "Хентай", "title": "Галереи nhentai", "sign": "fail",
                 "said": "Не скачалось: " + _clean(task.error), "fails": [], "retry": None, "hentai": True})
        return
    came = [x for x in items if x.get("state") in ("done", "had")]
    left = [x for x in items if x.get("state") not in ("done", "had")]
    name = (lambda x: str(x.get("title") or f"Галерея {x.get('number')}"))
    fails = [{"label": name(x), "why": _clean(x.get("why")) if x.get("state") == "failed" else LEFT,
              "number": int(x.get("number") or 0)} for x in left]
    stopped = bool(result.get("stopped"))
    total = len(items)
    n = len(came)
    if stopped:
        said, sign = f"Остановлено: {agree(n, GOT).lower()} {plural(n, GALLERIES)} из {total}.", "stop"
    elif fails and came:
        said, sign = f"{agree(n, GOT)} {plural(n, GALLERIES)} из {total}. {agree(len(fails), NOT_GOT)} {len(fails)}:", \
            "part"
    elif fails:
        said, sign = f"Не скачалось ни одной галереи из {total}:", "fail"
    else:
        said, sign = f"{agree(n, GOT)} {plural(n, GALLERIES)}.", "ok"
    folders = [str(x.get("folder")) for x in came if x.get("folder")]
    add({"kind": "manga", "what": "Хентай", "title": name(items[0]) if total == 1 else f"Галереи nhentai — {total}",
         "sign": sign, "said": said, "fails": fails, "hentai": True, "folders": folders[:50],
         "retry": {"numbers": [f["number"] for f in fails if f["number"]]} if fails else None})


def _video_ended(task, result: dict) -> None:
    from core.video_download import failure_text, restorable_address

    title = re.sub(r"^Скачать с сайта:\s*", "", str(task.label or "")).strip()
    title = title[1:-1] if title.startswith("«") and title.endswith("»") else title
    card_id = result.get("card_id")
    folder = "" if card_id is not None else str(result.get("folder") or "")
    destination = {"folder": folder, "series": str(result.get("series") or "")}
    if type(card_id) is int and card_id >= 0:
        destination["card_id"] = card_id
    url = ""
    if folder:
        try:
            info = json.loads((Path(folder) / "info.json").read_text(encoding="utf-8"))
            url = str(info.get("source_url") or "") if isinstance(info, dict) else ""
        except (OSError, ValueError):
            url = ""
    selection = result.get("retry")
    if isinstance(selection, dict) and selection.get("files") and restorable_address(str(selection.get("address") or "")):
        retry = selection
        if not restorable_address(url):
            url = str(selection["address"])
    else:
        manual = result.get("manual_video_choice") is True
        chosen_url = selection.get("url") if manual and isinstance(selection, dict) else None
        if isinstance(chosen_url, str) and restorable_address(chosen_url):
            url = chosen_url
        url = url if restorable_address(url) else ""
        retry = {"url": url} if url else None
        if manual and retry:
            retry["choose"] = True
    fails = [{"label": failure_text(f["label"])[:283], "why": failure_text(f["why"])[:550]}
             for f in (result.get("fails") or [])[:MAX_FAILS]
             if isinstance(f, dict) and f.get("label") and f.get("why")]
    if task.status == "failed" and not result.get("done") and not fails:
        detail = result.get("history_error") or task.error or result.get("failed") or "причина не сохранилась"
        frames = [{"label": "Стек", "why": line} for line in reversed(result.get("exception_frames", ()))]
        add({"kind": "video", "what": "Видео", "title": title, "sign": "fail",
             "said": "Не скачалось: " + failure_text(detail)[:300],
             "fails": frames, "retry": retry,
             **destination, "url": url})
        return
    done, whole = int(result.get("done") or 0), int(result.get("whole") or 0)
    failed = int(result.get("failed_files") or 0)
    stopped = bool(result.get("stopped")) or task.status == "stopped"
    bits = [f"{agree(done, GOT_FILES)} {plural(done, FILES)}" if done else "Ничего не скачано"]
    if whole:
        bits.append(f"ещё {plural(whole, FILES)} — уже в папке")
    if failed:
        bits.append(f"{agree(failed, NOT_GOT_FILES)} {failed}")
    if result.get("merged"):
        bits.append("озвучки собраны в общие файлы серий")
    said = ("Остановлено: " + bits[0][:1].lower() + bits[0][1:] if stopped else bits[0]) + \
        "".join(", " + b for b in bits[1:]) + "."
    if failed and not (done or whole or stopped):
        said = f"{agree(failed, NOT_GOT_FILES).capitalize()} {plural(failed, FILES)}."
    sign = "stop" if stopped else "part" if failed and (done or whole) else "fail" if failed else "ok"
    if not (failed or stopped):
        retry = None
    add({"kind": "video", "what": "Видео", "title": title, "sign": sign, "said": said, "fails": fails, "retry": retry,
         **destination, "url": url})


def _subs_ended(job) -> None:
    """«Галерея (booru)» and the subscriptions (their world is hidden in «SFW»)."""
    stopped = bool(getattr(job, "_stop_requested", False))
    if job.kind in ("grab", "favorites"):              # (v5.44.141) an account's favorites — as the grabber's
        sub = job.subs[0] if job.subs else {}
        cards = int(sub.get("cards") or 0)
        got = int(job.downloaded or 0)
        error = next((r.get("error") for r in job.results if r.get("error")), "")
        error = re.sub(r"^[A-Za-z_]+(?:Error|Exception): ", "", str(error or ""))   # the reason, not the class
        if stopped:
            said, sign = f"Остановлено: {agree(got, GOT).lower()} {plural(got, PICTURES)}" + (
                f" из {cards}." if cards else "."), "stop"
        elif error or job.status == "failed":
            said, sign = "Не скачалось: " + _clean(error or job.error), "fail"
        else:
            chosen = " выбранных" if job.kind == "grab" else ""
            said = f"{agree(got, GOT)} {plural(got, PICTURES)}" + (
                f" из {cards}{chosen} — остальные уже были в библиотеке или пропущены." if cards and got < cards
                else ".")
            if got:
                said += " Потом — парсер по всем сайтам."
            sign = "ok"
        retry = None
        if stopped and sub.get("id"):
            try:
                from core.subscription_engine.seed_cache import stats_for_subscription
                stats = stats_for_subscription(str(sub["id"])) or {}
            except Exception as exc:  # noqa: BLE001 - no count: no «Докачать»
                _LOG.info("the grabber's seeds not counted: %s", exc)
                stats = {}
            pending = sum(int(v or 0) for k, v in stats.items()
                          if k in ("pending", "downloading", "failed", "failed_temp", "auth_required"))
            if pending:
                retry = {"sub": {k: sub.get(k) for k in ("id", "name", "query", "sites", "run_direction", "cards",
                                                         "favorites") if k in sub},
                         "count": pending}
        if job.kind == "favorites":
            title = str(sub.get("name") or job.label).replace("Избранное: ", "", 1)
            add({"kind": "favorites", "what": "Избранное", "title": title, "sign": sign, "said": said, "fails": [],
                 "retry": retry, "gallery": True})
            return
        add({"kind": "grab", "what": "Галерея (booru)", "title": str(sub.get("query") or job.label), "sign": sign,
             "said": said, "fails": [], "retry": retry, "gallery": True})
        return
    checked = [r for r in job.results if not r.get("skipped")]
    errors = [r for r in job.results if r.get("error")]
    skipped = [r for r in job.results if r.get("skipped")]
    fails = [{"label": str(r.get("name") or ""), "why": _clean(r.get("error"))} for r in errors]
    fails += [{"label": str(r.get("name") or ""), "why": "пропущена — проверится в следующий раз"} for r in skipped]
    said = (f"{agree(len(checked), CHECKED)} {plural(len(checked), SUBS)}, новых картинок: {int(job.downloaded or 0)}."
            + (" Остановлено." if stopped else ""))
    sign = "stop" if stopped else "part" if fails else "fail" if job.status == "failed" else "ok"
    add({"kind": "subs", "what": "Подписки", "title": str(job.label or "Подписки"), "sign": sign, "said": said,
         "fails": fails, "retry": None, "gallery": True})
