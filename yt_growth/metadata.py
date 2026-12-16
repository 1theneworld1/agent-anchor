"""Title, description, hashtags and tags: scored, honest, search-aware."""
from __future__ import annotations

import re

CLICKBAIT = {
    "tr": ["şok", "inanılmaz", "mutlaka izle", "kimse bilmiyor", "gizli gerçek", "bunu görünce", "yok artık"],
    "en": ["shocking", "you won't believe", "insane", "must watch", "they don't want", "secret they"],
}
CURIOUS = {"tr": ["neden", "nasıl", "ne oldu", "gerçek", "hatası", "sonu"], "en": ["why", "how", "what happened", "the real", "mistake", "end of"]}
DISCLOSURE = {"tr": "Anlatım sentetik ses ile hazırlanmıştır. Bilgiler aşağıdaki kaynaklara dayanır.",
              "en": "Narration uses a synthetic voice. Facts are based on the sources below."}
LABELS = {"tr": ("Kaynak", "Görseller"), "en": ("Source", "Visuals")}


def _nums(text: str) -> set[str]:
    return {re.sub(r"\D", "", m) for m in re.findall(r"\d[\d.,]*", text)} - {""}


def candidates(sc: dict) -> list[str]:
    c = [t.strip() for t in sc.get("titles", []) if isinstance(t, str) and t.strip()]
    if sc.get("title"):
        c.append(str(sc["title"]).strip())
    return list(dict.fromkeys(c))


def score_title(title: str, subject: str, lang: str, source_text: str = "") -> float:
    s, low = 0.0, title.lower()
    n = len(title)
    s += 2 if 28 <= n <= 62 else (0 if n <= 72 else -2)
    if n > 100:
        return -99.0
    if subject and subject.lower().split(" (")[0] in low:
        s += 2                                  # search keyword up front matters most
    if re.search(r"\d", title):
        s += 1
    if title.endswith("?") or any(k in low for k in CURIOUS.get(lang, [])):
        s += 1
    letters = [c for c in title if c.isalpha()]
    if letters and sum(c.isupper() for c in letters) / len(letters) > 0.5:
        s -= 3
    if re.search(r"[!?]{2,}", title):
        s -= 2
    if any(b in low for b in CLICKBAIT.get(lang, [])):
        s -= 3                                  # a title the video cannot honour hurts retention and trust
    for d in _nums(title):
        if len(d) >= 2 and source_text and d not in _nums(source_text):
            s -= 10                             # never promise a number the sources do not contain
    return s


def choose_title(sc: dict, subject: str, lang: str, source_text: str = "") -> str:
    cands = candidates(sc)
    if not cands:
        raise ValueError("script has no title")
    return max(cands, key=lambda t: score_title(t, subject, lang, source_text))[:100]


def hashtags(tags: list[str], extra: str = "Shorts", k: int = 2) -> list[str]:
    out = []
    for t in tags:
        h = "#" + re.sub(r"[^\w]", "", t.title().replace(" ", ""), flags=re.U)
        if len(h) > 2 and h not in out and len(h) <= 24:
            out.append(h)
        if len(out) >= k:
            break
    return out + [f"#{extra}"]


def clean_tags(tags: list[str], limit_chars: int = 450) -> list[str]:
    out, total = [], 0
    for t in tags:
        t = re.sub(r"[<>]", "", t).strip()
        if t and t.lower() not in [x.lower() for x in out] and total + len(t) + 1 <= limit_chars:
            out.append(t)
            total += len(t) + 1
    return out


def build_description(sc: dict, lang: str, subject: str, grounding: dict, credits: list[str], tags: list[str]) -> str:
    """First ~150 chars are what search and the feed show: lead with the subject keyword."""
    lead = (sc.get("description") or "").strip()
    if subject and subject.lower() not in lead.lower()[:150]:
        lead = f"{subject}: {lead}".strip()
    src_l, vis_l = LABELS.get(lang, LABELS["en"])
    parts = [lead, "", f"{src_l}: {grounding['title']} - {grounding['url']}", grounding["credit"]]
    if credits:
        parts += ["", f"{vis_l}: " + " | ".join(credits)]
    parts += ["", DISCLOSURE.get(lang, DISCLOSURE["en"]), "", " ".join(hashtags(tags))]
    return "\n".join(parts)[:4900]
