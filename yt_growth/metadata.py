"""Title, description, hashtags and tags: scored, honest, search-aware."""
from __future__ import annotations

import re
import unicodedata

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


QUESTION_WORDS = {"neden", "nasil", "nicin", "hangi", "peki", "gercek", "gercekten", "why", "how", "what", "which", "real", "truth"}
STOP_WORDS = {"icin", "ile", "ama", "fakat", "daha", "kadar", "gibi", "bile", "that", "this", "with", "from", "have", "been", "your"}


def _fold(text: str) -> str:
    """Lower-case and strip diacritics, Turkish aware (İ/I/ı -> i), so 'Başkası' matches 'baskasi'."""
    t = unicodedata.normalize("NFKD", text.replace("İ", "i").replace("I", "i").replace("ı", "i"))
    return "".join(c for c in t if not unicodedata.combining(c)).lower()


def _words(text: str) -> list[str]:
    return [w for w in re.findall(r"[^\W\d_]+", _fold(text)) if len(w) >= 4 and w not in QUESTION_WORDS | STOP_WORDS]


def _supported(word: str, body: list[str]) -> bool:
    stem = word[:5]
    return any(b.startswith(stem) or word.startswith(b[:5]) for b in body)


def coherence_problems(title: str, sc: dict, subject: str, grounding_title: str = "", hook: str | None = None) -> list[str]:
    """Does the title (and on-screen hook) describe what the video actually says? Deterministic, no LLM.
    1) the title names the subject; 2) most of its content words occur in the narration/subject/source title;
    3) at least one non-subject title word is paid off in the last three scenes (no promise without delivery)."""
    scenes = [str(s.get("narration", "")) for s in sc.get("scenes", [])]
    body = _words(" ".join(scenes) + " " + subject + " " + grounding_title)
    subj = _words(subject.split(" (")[0])
    tw = _words(title)
    p = []
    if subj and not any(_supported(s, tw) for s in subj):
        p.append(f'title "{title}" does not name the subject "{subject}"')
    if tw:
        sup = [w for w in tw if _supported(w, body)]
        if len(sup) / len(tw) < 0.5:
            p.append(f'title "{title}": only {len(sup)}/{len(tw)} of its words appear in the script')
        tail = _words(" ".join(scenes[-3:]))
        extra = [w for w in tw if not _supported(w, subj)]
        if extra and not any(_supported(w, tail) for w in extra):
            p.append(f'title "{title}" promises something the last scenes never mention')
    if hook:
        hw = _words(hook)
        if hw and not any(_supported(w, body + _words(title)) for w in hw):
            p.append(f'hook overlay "{hook}" is unrelated to the script')
    return p


def choose_title(sc: dict, subject: str, lang: str, source_text: str = "", grounding_title: str | None = None) -> str:
    """Best-scoring candidate; when grounding_title is given only candidates consistent with the script qualify."""
    cands = candidates(sc)
    if not cands:
        raise ValueError("script has no title")
    if grounding_title is not None:
        ok = [t for t in cands if not coherence_problems(t, sc, subject, grounding_title)]
        if not ok:
            raise ValueError("no title is consistent with the script: " + "; ".join(coherence_problems(cands[0], sc, subject, grounding_title)))
        cands = ok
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
