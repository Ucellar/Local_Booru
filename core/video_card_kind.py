"""Decide where a discovery belongs from the complete offer, before any episodes are selected."""
from __future__ import annotations

import json
import re
from urllib.parse import parse_qs, urlsplit

from core import video_episodes, video_meta


_EPISODE_TITLE = re.compile(
    r"(?:^|[\W_])(?:s\d{1,3}[ ._-]*e\d{1,4}|(?:episode|ep\.?|season|серия|эпизод|сезон)"
    r"[\s.#_№-]*\d{1,4}|\d{1,4}[\s._-]+(?:серия|эпизод|сезон))(?=$|[\W_])", re.I)
_SERIES_TYPE = re.compile(r"\b(?:tv|тв|сериал|series|сезон|serial)\b", re.I)
_FILM_TYPE = re.compile(r"фильм|полнометраж|\b(?:movie|film)\b", re.I)
_SERIES_SCHEMA = {"TVSeries", "TVSeason", "TVEpisode", "Episode", "CreativeWorkSeries"}


def _series_page(html: str, url: str) -> bool:
    if not html:
        return False
    soup = video_meta._soup(html)
    if video_episodes.links(soup, url):
        return True
    for node in soup.select("meta[property='og:type'], [itemtype]"):
        types = str(node.get("itemtype") or node.get("content") or "").split()
        if any(t.rsplit("/", 1)[-1] in _SERIES_SCHEMA or t in {"video.episode", "video.tv_show"} for t in types):
            return True
    for node in soup.find_all("script", type="application/ld+json"):
        try:
            data = json.loads(node.string or node.get_text() or "")
        except ValueError:
            continue
        for item in video_meta._ld_items(data):
            kind = item.get("@type")
            types = kind if isinstance(kind, list) else [kind]
            if any(str(t).rsplit("/", 1)[-1] in _SERIES_SCHEMA for t in types):
                return True
            if any(item.get(key) for key in ("partOfSeries", "partOfSeason", "episodeNumber")):
                return True
    return False


def is_single(found) -> bool:
    """A single-file or single-player video goes on a card. An episode of a series stays with its series."""
    if len(found.files) != 1 or found.files[0].kind != "video":
        return False
    page = found.page
    if getattr(page, "origin", "") == "прямая ссылка":
        return True
    if found.choose == "dubs" or found.episodes or found.sources or found.series_url:
        return False
    if getattr(page, "origin", "") == "видеоплощадка":  # verified individual YouTube, Vimeo or Dailymotion ID
        return True

    path = urlsplit(page.url or "")
    host = (path.hostname or "").lower()
    youtube = host in {"youtube.com", "youtube-nocookie.com"} or host.endswith((".youtube.com", ".youtube-nocookie.com"))
    if host == "youtu.be" or (youtube and (path.path.startswith(("/embed/", "/shorts/", "/live/"))
                                           or path.path == "/watch" and parse_qs(path.query).get("v"))):
        return True
    facts = found.facts or {}
    kind = str(facts.get("type") or "")
    film = _FILM_TYPE.search(kind)
    if not film and _SERIES_TYPE.search(kind):
        return False
    episodes = str(facts.get("episodes") or "")
    if episodes and (not film or any(int(n) > 1 for n in re.findall(r"\d{1,5}", episodes))):
        return False
    remote = found.files[0]
    if any(_EPISODE_TITLE.search(text or "") for text in (found.title, remote.title, remote.name)):
        return False
    return not _series_page(page.html, page.url)
