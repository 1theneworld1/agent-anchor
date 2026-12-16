"""Grounding: fetch real source text so the script can only state sourced facts."""
from __future__ import annotations

import json
import urllib.parse

from .assets import http_get


def wikipedia(subject: str, lang: str = "en", get=http_get, max_chars: int = 3500) -> dict | None:
    base = f"https://{lang}.wikipedia.org/w/api.php?format=json&"
    hits = json.loads(get(base + urllib.parse.urlencode({"action": "query", "list": "search", "srsearch": subject, "srlimit": 1})))
    res = hits.get("query", {}).get("search", [])
    if not res:
        return None
    title = res[0]["title"]
    data = json.loads(get(base + urllib.parse.urlencode({
        "action": "query", "prop": "extracts", "explaintext": 1, "titles": title, "exchars": max_chars})))
    page = next(iter(data["query"]["pages"].values()))
    text = (page.get("extract") or "").strip()
    if len(text) < 400:
        return None
    return {"title": title, "text": text, "url": f"https://{lang}.wikipedia.org/wiki/{urllib.parse.quote(title.replace(' ', '_'))}",
            "credit": f"Source: Wikipedia, '{title}' (CC BY-SA 4.0)"}
