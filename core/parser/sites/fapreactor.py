"""Public Reactor post pages with directly advertised image attachments."""
from __future__ import annotations

import base64
import hashlib
import json
import re
from urllib.parse import unquote, urljoin, urlsplit

from bs4 import BeautifulSoup

from core.parser.http import HttpFailure
from core.parser.models import Post
from core.parser.sites.base import Site, SiteUnavailable
from core.parser.util import looks_like_cloudflare
from core.tagger.tag_groups import add_tags_to_groups, empty_tag_groups

_FAP_HOSTS = frozenset({"fapreactor.com", "pornreactor.cc"})
_JOY_HOSTS = frozenset({"joyreactor.cc", "reactor.cc"})
HOSTS = _FAP_HOSTS | _JOY_HOSTS | {"joyreactor.com", "safereactor.cc"}
_REDIRECT_STATUS = {301, 302, 303, 307, 308}
_IMAGE_PATH = re.compile(r"/(?:pics/)?post/(?:.+/)?[^/]+\.(?:jpe?g|png|gif|webp|avif|bmp)$", re.I)


def post_identity(url: str) -> tuple[str, str] | None:
    try:
        parsed = urlsplit(url)
        host = (parsed.hostname or "").removeprefix("www.").lower()
    except ValueError:
        return None
    match = re.fullmatch(r"/post/([1-9]\d*)/?", parsed.path)
    if parsed.scheme in {"http", "https"} and not parsed.username and not parsed.password and host in HOSTS and match:
        return host, match.group(1)
    return None


def _image_url(value: str, page: str) -> str:
    try:
        url = urlsplit(urljoin(page, value))
        host = (url.hostname or "").removeprefix("www.").lower()
    except ValueError:
        return ""
    if url.scheme not in {"http", "https"} or url.username or url.password:
        return ""
    subdomain, _, parent = host.partition(".")
    if host not in HOSTS and not (re.fullmatch(r"img\d*", subdomain) and parent in HOSTS):
        return ""
    return url._replace(fragment="").geturl() if _IMAGE_PATH.fullmatch(unquote(url.path)) else ""


def _join(page: str, value: object) -> str:
    if not isinstance(value, str) or not value.strip():
        return ""
    try:
        return urljoin(page, value)
    except ValueError:
        return ""


def _relay_list(value: object) -> list[str]:
    refs = value.get("__refs") if isinstance(value, dict) else None
    return [ref for ref in refs if isinstance(ref, str)] if isinstance(refs, list) else []


def _modern_post(soup, page: str, post_id: str):
    """Read the current Post's tags and picture IDs from the site's public SSR state."""
    script = soup.find("script", id="__JOY_DATA__", type="application/json")
    if script is None:
        return None
    try:
        state = json.loads(script.string or "")
    except ValueError:
        return [], []
    records = state.get("records") if isinstance(state, dict) else None
    if not isinstance(records, dict):
        return [], []
    post_key = base64.b64encode(f"Post:{post_id}".encode("ascii")).decode("ascii")
    root = records.get("client:root")
    if not isinstance(root, dict) or root.get(f'node(id:"{post_key}")') != {"__ref": post_key}:
        return [], []
    post = records.get(post_key)
    if not isinstance(post, dict) or post.get("__typename") != "Post" or post.get("banned") or post.get("unsafe"):
        return [], []

    names = []
    for key in _relay_list(post.get("tags")):
        tag = records.get(key)
        if isinstance(tag, dict) and tag.get("__typename") == "Tag" and isinstance(tag.get("name"), str):
            names.append(tag["name"])

    # Relay publishes attachment IDs and the same response's rendered anchors publish the URLs.
    # Match by attachment ID so other parts of the page cannot add their images to this post.
    images = {}
    for anchor in soup.select("a[href]"):
        direct = _image_url(anchor["href"], page)
        if not direct:
            continue
        path = unquote(urlsplit(direct).path)
        match = re.search(r"/pics/post/full/(?:[^/]*-)?([1-9]\d*)\.[a-z]+$", path, re.I)
        if not match:
            continue
        preview_urls = (_image_url(img["src"], page) for img in anchor.select("img[src]"))
        preview = next(filter(None, preview_urls), "")
        images.setdefault(match[1], (direct, preview))

    attachments = []
    for key in _relay_list(post.get("attributes")):
        attribute = records.get(key)
        if not isinstance(attribute, dict) or attribute.get("__typename") != "PostAttributePicture":
            continue
        try:
            decoded = base64.b64decode(key, validate=True).decode("ascii")
        except (ValueError, UnicodeError):
            continue
        if decoded.startswith("PostAttributePicture:"):
            image = images.get(decoded.partition(":")[2])
            if image:
                attachments.append(image)
    return names, attachments


def _metadata(node, page: str, post_id: str) -> dict:
    for script in node.select('script[type="application/ld+json"]'):
        try:
            data = json.loads(script.string or "")
        except ValueError:
            continue
        entity = data.get("mainEntityOfPage") if isinstance(data, dict) else None
        url = entity.get("@id", "") if isinstance(entity, dict) else entity
        if (identity := post_identity(_join(page, url))) and identity[1] == post_id:
            return data
    return {}


def _legacy_post(soup, page: str, post_id: str):
    posts = soup.select(".postContainer, .post-container, .post-card, article.post")
    for candidate in posts or [soup]:
        data = _metadata(candidate, page, post_id)
        if data or candidate.get("id") == f"postContainer{post_id}":
            break
    else:
        return [], []
    names = []
    for anchor in candidate.select(".taglist a[href], .post_tags a[href], .post-tags a[href]"):
        href = urlsplit(_join(page, anchor["href"]))
        if href.hostname and href.hostname.removeprefix("www.") in HOSTS and href.path.startswith("/tag/"):
            names.append(anchor.get_text(" ", strip=True))
    if not any(names):
        keywords = data.get("keywords")
        if isinstance(keywords, list):
            names = [tag for tag in keywords if isinstance(tag, str)]
        elif isinstance(keywords, str):
            names = keywords.split(",")
        else:
            headline = str(data.get("headline") or "")
            names = headline.rsplit(" / ", 1)[-1].split(" :: ")
            if len(names) == 1 and " / " not in headline:
                names = []
    attachments = []
    for image in candidate.select(".post_content .image img, .post-content .image img, .post-content .post-image img"):
        if image.find_parent(class_=["post_comment_list", "post-comments"]):
            continue
        link = image.find_parent("a", href=True)
        direct = _image_url(link["href"], page) if link else ""
        preview = _image_url(image.get("src", ""), page)
        media = direct or _image_url(image.get("data-src", ""), page) or preview
        if media:
            attachments.append((media, preview))
    return names, attachments


def parse_post(html: str, page: str, label: str) -> list[tuple[Post, dict]]:
    identity = post_identity(page)
    if identity is None:
        return []
    host, post_id = identity
    soup = BeautifulSoup(html, "html.parser")
    parsed = _modern_post(soup, page, post_id)
    names, attachments = _legacy_post(soup, page, post_id) if parsed is None else parsed
    groups = empty_tag_groups()
    add_tags_to_groups(groups, "general", names)

    rows = []
    seen = set()
    for media, preview in attachments:
        if media in seen:
            continue
        seen.add(media)
        member = hashlib.sha256(media.encode("utf-8")).hexdigest()[:24]
        post = Post(site=host, label=label, post_id=post_id, url=page, groups=groups,
                    preview_url=preview, file_url=media)
        raw = {"id": post_id, "file_url": media, "preview_url": preview, "tags": groups,
               "post_url": page, "media_key": member}
        rows.append((post, raw))
    return rows


class FapreactorSite(Site):
    engine = "fapreactor"
    post_path = "/post/{id}"

    def search_md5(self, md5: str) -> None:
        return None

    def fetch_link_posts(self, post_id: str) -> list[tuple[Post, dict]]:
        if self.host not in HOSTS or not re.fullmatch(r"[1-9]\d*", str(post_id)):
            return []
        page = self.post_url(post_id)
        allowed_hosts = (_FAP_HOSTS if self.host in _FAP_HOSTS else
                         _JOY_HOSTS if self.host in _JOY_HOSTS else {self.host})
        for _ in range(4):
            try:
                response = self.http.get(page, headers={"Accept": "text/html", "Cookie": ""},
                                         allow_redirects=False, attempts=1)
            except HttpFailure as exc:
                raise SiteUnavailable(f"сеть: {exc.detail}") from exc
            if looks_like_cloudflare(response) or response.status_code in (401, 403):
                raise SiteUnavailable("пост недоступен без проверки или входа", transient=False)
            if response.status_code not in _REDIRECT_STATUS:
                break
            target = _join(page, response.headers.get("Location", ""))
            next_post = post_identity(target)
            response.close()
            if (not next_post or next_post[0] not in allowed_hosts or next_post[1] != str(post_id)
                    or urlsplit(target).scheme != "https"):
                raise SiteUnavailable("пост перенаправляет за пределы открытой страницы", transient=False)
            page = target
        else:
            raise SiteUnavailable("слишком много перенаправлений поста", transient=False)
        if response.status_code == 404:
            return []
        if response.status_code != 200:
            raise SiteUnavailable(f"HTTP {response.status_code}", transient=response.status_code == 429 or response.status_code >= 500)
        return parse_post(response.text or "", page, self.label)

    def fetch_post(self, post_id: str) -> Post | None:
        rows = self.fetch_link_posts(post_id)
        return rows[0][0] if rows else None
