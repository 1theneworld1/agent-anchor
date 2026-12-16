"""Grounded script generation + deterministic validation (no invented numbers)."""
from __future__ import annotations

import re

from . import llm

WORDS_PER_SEC = {"tr": 2.3, "en": 2.6}
NUM = re.compile(r"\d[\d.,]*")


def target_words(length_bucket: str, lang: str) -> int:
    lo, hi = (int(x) for x in length_bucket.split("-"))
    return int(((lo + hi) / 2) * WORDS_PER_SEC.get(lang, 2.4))


def _digits(text: str) -> set[str]:
    return {re.sub(r"\D", "", m) for m in NUM.findall(text)} - {""}


def build_prompt(ch: dict, brief: dict, subject: str, grounding: dict, words: int, problems: list[str] | None = None) -> str:
    lang = "Turkish" if ch["lang"] == "tr" else "English"
    fix = ("\nYour previous attempt was rejected for: " + "; ".join(problems) + ". Fix these.\n") if problems else ""
    return f"""You write voice-over scripts for a vertical short video on the channel "{ch['name']}" (niche: {ch['niche']}).
Language: {lang}. Subject: {subject}. Topic area: {brief['arms']['topic']}.
Hook style: {brief['arms']['hook']} (inspiration only, do not copy): "{brief['hook_text']}"
Target length: about {words} spoken words in total, in 5-8 scenes.

HARD RULES
- Use ONLY facts stated in SOURCE below. Never invent numbers, dates, quotes, names or causes.
- Every number or year you write must appear in SOURCE.
- First scene must open with a hook that creates curiosity in under 12 words. Last scene gives a payoff or a loop back to the hook.
- Short spoken sentences. No filler, no "in this video". No clickbait that SOURCE cannot support.
- Each scene gets a "visual_query": 2-4 English words for stock footage/photo search (concrete, filmable).
- If SOURCE is about a real person's tragedy or crime, stay factual and respectful.
{fix}
SOURCE ({grounding['title']}):
\"\"\"{grounding['text']}\"\"\"

Return ONLY JSON: {{"title": "<max 70 chars, {lang}>", "hook_overlay": "<max 6 words, {lang}>",
"scenes": [{{"narration": "...", "visual_query": "..."}}], "tags": ["..."], "description": "<2 sentences, {lang}>"}}"""


def validate(s: dict, grounding_text: str, words_target: int) -> list[str]:
    p = []
    scenes = s.get("scenes")
    if not isinstance(scenes, list) or not 4 <= len(scenes) <= 10:
        return ["scenes must be a list of 4-10 items"]
    total = 0
    src_digits = _digits(grounding_text)
    for i, sc in enumerate(scenes):
        n = str(sc.get("narration", "")).strip()
        if not n or not str(sc.get("visual_query", "")).strip():
            p.append(f"scene {i + 1} missing narration/visual_query")
            continue
        w = len(n.split())
        total += w
        if w > 32:
            p.append(f"scene {i + 1} too long ({w} words)")
        if "{" in n or "}" in n:
            p.append(f"scene {i + 1} has unfilled placeholder")
        for d in _digits(n):
            if len(d) >= 2 and d not in src_digits:
                p.append(f"scene {i + 1}: number {d} not in SOURCE")
    if not 0.65 * words_target <= total <= 1.4 * words_target:
        p.append(f"total {total} words, wanted about {words_target}")
    if not str(s.get("title", "")).strip() or len(s["title"]) > 100:
        p.append("title missing or >100 chars")
    return p


def generate(ch: dict, brief: dict, subject: str, grounding: dict, post=llm.http_post, tries: int = 3):
    words = target_words(brief["arms"]["length"], ch["lang"])
    problems: list[str] | None = None
    for _ in range(tries):
        raw = llm.complete(ch["llm"], build_prompt(ch, brief, subject, grounding, words, problems), post)
        try:
            s = llm.parse_json(raw)
        except Exception as e:
            problems = [f"invalid JSON ({e})"]
            continue
        problems = validate(s, grounding["text"], words)
        if not problems:
            return s
    raise llm.LLMError("script rejected after retries: " + "; ".join(problems or []))


def propose_subjects(ch: dict, area: str, avoid: list[str], n: int = 8, post=llm.http_post) -> list[str]:
    prompt = (f'Channel niche: {ch["niche"]}. Topic area: {area}. Propose {n} specific, real, well-documented subjects '
              f'(each must have its own Wikipedia article) for short videos. Do NOT repeat: {avoid[-40:]}. '
              'Return ONLY JSON: {"subjects": ["English Wikipedia article title", ...]}')
    data = llm.parse_json(llm.complete(ch["llm"], prompt, post))
    return [s for s in data.get("subjects", []) if isinstance(s, str) and s not in avoid]
