"""Grounding: fetch real source text so the script can only state sourced facts.

Subject verification: the article we ground on must actually be about the requested subject. A plain
search ("Rebranding of Twitter to X" -> "X Corp. v. Operation Bluebird") silently returns the wrong page,
so the title is checked against the subject, redirects are followed and disambiguation pages are refused.
"""
from __future__ import annotations

import json
import re
import urllib.parse
from pathlib import Path

from .assets import OK_LICENSES, _download, http_get

STOP = {"the", "of", "a", "an", "and", "in", "on", "to", "for", "vs", "v", "at", "by", "from", "with", "is"}
SKIP_FILE = re.compile(r"icon|flag_of|commons-logo|wikiquote|wikimedia|edit-clear|question_book|ambox|crystal|"
                       r"disambig|symbol_|portal|stub|padlock|\bsvg\b", re.I)


def _tokens(s: str) -> list[str]:
    return [t for t in re.findall(r"\w+", s.lower(), flags=re.U) if t not in STOP and (len(t) > 1 or t.isdigit())]


def title_matches(subject: str, title: str, min_subject: float = 0.6, min_title: float = 0.5) -> bool:
    """True when the article title and the requested subject describe the same thing (token overlap both ways)."""
    st, tt = set(_tokens(subject.split(" (")[0])), set(_tokens(title.split(" (")[0]))
    if not st or not tt:
        return False
    both = len(st & tt)
    return both / len(st) >= min_subject and both / len(tt) >= min_title


def _api(lang: str) -> str:
    return f"https://{lang}.wikipedia.org/w/api.php?format=json&"


def _extract(base: str, params: dict, get) -> dict | None:
    data = json.loads(get(base + urllib.parse.urlencode(params)))
    page = next(iter(data.get("query", {}).get("pages", {}).values()), None)
    if not page or "missing" in page or "disambiguation" in (page.get("pageprops") or {}):
        return None
    return page


def wikipedia(subject: str, lang: str = "en", get=http_get, max_chars: int = 3500) -> dict | None:
    """Verified grounding article for subject, or None. Order: exact title (redirects followed) -> best matching search hit."""
    base = _api(lang)
    common = {"action": "query", "prop": "extracts|pageprops", "ppprop": "disambiguation", "explaintext": 1,
              "exchars": max_chars, "redirects": 1}
    page, how = _extract(base, {**common, "titles": subject}, get), "exact"
    if not page:
        hits = json.loads(get(base + urllib.parse.urlencode(
            {"action": "query", "list": "search", "srsearch": subject, "srlimit": 5}))).get("query", {}).get("search", [])
        how = "search"
        for h in hits:
            if title_matches(subject, h["title"]):
                page = _extract(base, {**common, "titles": h["title"]}, get)
                if page:
                    page.setdefault("title", h["title"])
                    break
    if not page:
        return None
    title = page.get("title") or subject
    text = (page.get("extract") or "").strip()
    if len(text) < 400:
        return None
    return {"title": title, "text": text, "url": f"https://{lang}.wikipedia.org/wiki/{urllib.parse.quote(title.replace(' ', '_'))}",
            "credit": f"Source: Wikipedia, '{title}' (CC BY-SA 4.0)", "verified": how}


def article_images(title: str, lang: str, cache: Path, get=http_get, n: int = 8, min_width: int = 700) -> list[dict]:
    """Photos used in the grounding article itself (relevant by construction), free licences only."""
    params = urllib.parse.urlencode({
        "action": "query", "generator": "images", "titles": title, "gimlimit": 40, "prop": "imageinfo",
        "iiprop": "url|size|mime|extmetadata", "iiurlwidth": 1600})
    data = json.loads(get(_api(lang) + params))
    out = []
    for page in sorted((data.get("query", {}).get("pages", {}) or {}).values(), key=lambda p: p.get("index", 0)):
        name = page.get("title", "")
        info = (page.get("imageinfo") or [{}])[0]
        meta = info.get("extmetadata", {})
        lic = meta.get("LicenseShortName", {}).get("value", "")
        if (info.get("mime") not in ("image/jpeg", "image/png") or info.get("width", 0) < min_width
                or SKIP_FILE.search(name) or not OK_LICENSES.match(lic)):
            continue
        artist = re.sub(r"<[^>]+>", "", meta.get("Artist", {}).get("value", "Unknown")).strip() or "Unknown"
        url = info.get("thumburl") or info.get("url")
        if not url:
            continue
        out.append({"path": _download(url, cache, ".jpg", get), "kind": "image", "source": "Wikipedia",
                    "credit": f'{name.replace("File:", "")} by {artist[:80]} ({lic}), via Wikipedia',
                    "url": info.get("descriptionurl", ""), "landscape": info.get("width", 0) >= info.get("height", 1)})
        if len(out) >= n:
            break
    return out
