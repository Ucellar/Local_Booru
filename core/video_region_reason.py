"""Recognize what the player actually said about its audience. Only fixed messages reach the history."""
from __future__ import annotations

import json
import re

ACCESS_RULES = (
    ("требуется проверка браузера", r"\b(?:verify (?:that )?you(?: are|'re) (?:a )?human|"
     r"complete (?:the |this )?captcha|подтвердите,? что вы (?:человек|не робот))\b"),
    ("для просмотра требуется вход", r"\b(?:(?:sign|log) in to (?:watch(?! later)|continue playback)|"
     r"войдите,? чтобы (?:смотреть|посмотреть)|(?:log[ -]?in|authentication|authorization|age verification)[ _-]required)\b"),
    ("для просмотра требуется оплата или подписка", r"\b(?:subscribe to (?:watch|unlock)|subscription (?:is )?required|"
     r"purchase (?:this |the )?(?:video|movie) to watch|для просмотра (?:нужна|требуется) подписка)\b"),
    ("видео защищено DRM", r"\bDRM[- ]protected (?:video|content)\b"),
)
ACCESS_REASONS = frozenset(reason for reason, _pattern in ACCESS_RULES)


UNAVAILABLE = "контент не найден или недоступен в вашем регионе"
REGION_RULES = (
    (UNAVAILABLE, r"(?:контент|видео) не найден[оа]? или не\s?доступ(?:ен|но) в ваш(?:ем регионе|ей стране)"
     r"|not found or (?:unavailable|not available) in your (?:region|country)\b"),
    ("доступно только из России и соседних стран",
     r"(?:только\s+(?:(?:для\s+(?:жителей|пользователей)\s+)?(?:в|на территории|из)\s+)?"
     r"(?:россии|рф)\s+и\s+(?:стран\s+снг|снг|соседних\s+стран(?:ах)?)"
     r"|only available in russia and (?:the )?(?:cis|neighbou?ring countries))\b"),
    ("доступно только из России",
     r"(?:доступ(?:но|ен|на|ны)|просмотр\s+(?:доступен|разреш[её]н)|работает)\s+"
     r"только\s+(?:на территории|в|из|для (?:жителей|пользователей)(?: из)?)\s+"
     r"(?:рф|россии|российской федерации)\b|only available in (?:the russian federation|russia)\b"),
    ("видео недоступно в вашем регионе",
     r"(?:не\s?доступ(?:но|ен|на)|заблокирован[ао]?|доступ ограничен)\s+(?:для просмотра\s+)?"
     r"(?:в\s+ваш(?:ем\s+регионе|ей\s+стране)|на\s+территории\s+вашей\s+страны)"
     r"|(?:unavailable|not available|blocked)\s+in\s+your\s+(?:region|country|location)\b"
     r"|\bgeo[_ -]?(?:blocked|restricted)\b"),
)
REGION_REASONS = frozenset(reason for reason, _ in REGION_RULES)
REGION_ADVICE = r"\b(?:если|if)\s+[^.?!…\n]{0,200}"


def access_reason(text: str) -> str:
    return next((reason for reason, pattern in ACCESS_RULES if re.search(pattern, text, re.I)), "")


def _error_text(data) -> str:
    """Look at error fields, never a player's whole translation dictionary or playlist."""
    if isinstance(data, str):
        return data[:16384]
    if isinstance(data, dict):
        return " ".join(_error_text(data[key]) for key in ("error", "message", "reason", "detail", "code")
                        if key in data)
    return ""


def regional_reason(text: str, status: int = 200, content_type: str = "") -> str:
    if not text or status not in (200, 206, 403, 451):
        return ""
    mime = content_type.partition(";")[0].strip().lower()
    if mime and not (mime.startswith("text/") or mime == "application/json" or mime.endswith("+json")
                     or mime == "application/xhtml+xml"):
        return ""
    text = text[:65536].strip()
    try:
        if "json" in mime or text.startswith(("{", "[")):
            text = _error_text(json.loads(text))
        elif "<" in text and (not mime or "html" in mime or text.startswith("<")):
            if not re.search(r"регион|стран|росси|\bрф\b|country|region|location|russia|geo|&#", text, re.I):
                return ""
            from core.video_meta import _soup
            from core.video_meta_import import guard_of
            if guard_of(200, text):
                return ""
            soup = _soup(text)
            for node in soup.select("script, style, template, noscript, [hidden], [aria-hidden=true]"):
                node.decompose()
            if soup.select_one('input[type=password], [data-paywall], [data-drm], iframe[src*=captcha i]'):
                return ""
            if status == 200:
                for node in soup.select("video[src], audio[src], video source[src], audio source[src]"):
                    src = node["src"].strip().lower()
                    if src and not src.startswith(("blob:", "data:", "javascript:")):
                        return ""
            text = soup.get_text(" ", strip=True)
    except (ValueError, RecursionError):
        return ""
    visible = " ".join(text.casefold().split())
    if access_reason(visible):
        return ""
    visible = re.sub(REGION_ADVICE, " ", visible)
    return next((reason for reason, pattern in REGION_RULES if re.search(pattern, visible)), "")
