"""Grounded script generation + deterministic validation (no invented numbers)."""
from __future__ import annotations

import re

from . import llm, metadata, retention

WORDS_PER_SEC = {"tr": 2.65, "en": 2.7}      # ~160 words/min: the pace of the reference Shorts (style_targets.json)
NUM = re.compile(r"\d[\d.,]*")


MONTHS = {"ocak", "subat", "mart", "nisan", "mayis", "haziran", "temmuz", "agustos", "eylul", "ekim", "kasim", "aralik",
          "january", "february", "march", "april", "may", "june", "july", "august", "september", "october", "november", "december",
          "pazartesi", "sali", "carsamba", "persembe", "cuma", "cumartesi", "pazar"}
_CAPWORD = re.compile(r"^[A-ZÇĞİÖŞÜ][a-zçğıöşüâîû]+$")


SENTENCE_OPENERS = {"oysa", "ama", "fakat", "peki", "hatta", "ancak", "yine", "sonra", "dahasi", "cunku", "kisacasi", "iste", "sonucta",
                    "asil", "bu", "bir", "her", "simdi", "ve", "ayrica", "yani", "ne", "neden", "nasil", "but", "so", "and", "then", "why", "how"}


def people_in(text: str, subject: str = "") -> list[str]:
    """Safety net next to the LLM's own "people" list: runs of two or more capitalised words ("Steve Jobs", "Stacy Spikes")
    that are not the subject's name, a month or a day; a comma ends a run and a sentence-opening function word ("Oysa", "Ama")
    is skipped. Single names are left to the LLM. Deliberately over-cautious: a company written as two capitalised words is
    treated like a person, which only means no search photos for that scene."""
    subj = {metadata._fold(t) for t in re.findall(r"\w+", subject)}
    out = []
    for sentence in re.split(r"(?<=[.!?…])\s+", text):
        run: list[str] = []

        def flush():
            if len(run) >= 2 and not all(metadata._fold(r) in subj for r in run):
                out.append(" ".join(run))
            run.clear()
        for i, raw in enumerate(sentence.split()):
            w = re.sub(r"['’].*$", "", raw).strip(",.;:!?…()\"“”")
            f = metadata._fold(w)
            if _CAPWORD.match(w) and f not in MONTHS and not (i == 0 and f in SENTENCE_OPENERS):
                run.append(w)
                if raw[-1:] in ",;:":
                    flush()
            else:
                flush()
        flush()
    return list(dict.fromkeys(out))


def scene_people(scene: dict, subject: str = "") -> list[str]:
    """Names for one scene: what the LLM listed plus what the heuristic finds (max 3, de-duplicated)."""
    raw = scene.get("people")
    listed = [x.strip() for x in raw if isinstance(x, str) and x.strip()] if isinstance(raw, list) else []
    names = list(dict.fromkeys(listed + people_in(str(scene.get("narration", "")), subject)))
    keep = []
    for n in names:                       # "Katzenberg" and "Jeffrey Katzenberg" are the same person: keep the longer
        if not any(n != m and n.lower() in m.lower() for m in names):
            keep.append(n)
    return keep[:3]


def target_words(length_bucket: str, lang: str, wpm: float | None = None) -> int:
    lo, hi = (int(x) for x in length_bucket.split("-"))
    wps = wpm / 60 if wpm else WORDS_PER_SEC.get(lang, 2.4)
    return int(((lo + hi) / 2) * wps)


def scene_illustrations(scene: dict, limit: int = 3) -> list[str]:
    """The scene's illustration prompts: "illustration_prompts" (2-3) plus the legacy single "illustration_prompt"."""
    raw = scene.get("illustration_prompts")
    out = [x.strip() for x in raw if isinstance(x, str) and x.strip()] if isinstance(raw, list) else []
    if isinstance(scene.get("illustration_prompt"), str) and scene["illustration_prompt"].strip():
        out.append(scene["illustration_prompt"].strip())
    return list(dict.fromkeys(out))[:limit]


def _digits(text: str) -> set[str]:
    return {re.sub(r"\D", "", m) for m in NUM.findall(text)} - {""}


def build_prompt(ch: dict, brief: dict, subject: str, grounding: dict, words: int, problems: list[str] | None = None) -> str:
    lang = "Turkish" if ch["lang"] == "tr" else "English"
    fix = ("\nYour previous attempt was rejected for: " + "; ".join(problems) + ". Fix these.\n") if problems else ""
    return f"""You write voice-over scripts for a vertical short video on the channel "{ch['name']}" (niche: {ch['niche']}).
Language: {lang}. Subject: {subject}. Topic area: {brief['arms']['topic']}.
Hook style: {brief['arms']['hook']} (inspiration only, do not copy): "{brief['hook_text']}"
Target length: about {words} spoken words in total, in 5-8 scenes.

RETENTION BLUEPRINT (attention psychology: curiosity gap, open loop, peak-end, pattern reset)
1. Scene 1 is a cold open: start at the most surprising VERIFIED fact or at the moment of consequence. No greeting, no context
   first. The first sentence has at most 10 words and contains a number, a name, a question or a contradiction.
2. Open ONE main question (open loop) in scene 1 or 2. Do not answer it before the last two scenes.
3. One idea per scene, at most two short sentences (12 words or fewer each).
4. From scene 2 on, begin each scene with a turn that resets attention (e.g. "But", "So", "The real reason", "Peki", "Ama", "Asıl").
5. Escalate: put the strongest fact in the second-to-last scene (people remember peaks and endings).
6. Speak to the viewer ("you"/"sen") at least twice and ask one real question.
7. The last scene pays the promise honestly, then ends on a line that flows back into the first sentence so a replay feels seamless.
8. Honesty: the hook may only promise what SOURCE actually delivers. No fake cliffhangers, no fear or outrage bait.

HARD RULES
- Use ONLY facts stated in SOURCE below. Never invent numbers, dates, quotes, names or causes.
- Every number or year you write must appear in SOURCE.
- First scene must open with a hook that creates curiosity in under 12 words. Last scene gives a payoff or a loop back to the hook.
- Short spoken sentences. No filler, no "in this video". No clickbait that SOURCE cannot support.
- Each scene gets a "visual_query": 2-4 English words for stock footage/photo search (concrete, filmable).
- EVERY scene gets "illustration_prompts": 2 or 3 English sentences, each a DIFFERENT symbolic stylised illustration of that scene's
  idea (objects, shapes, scenery such as an empty shelf, a falling arrow, a cracked mirror, a locked door, a crowd of empty chairs),
  so the scene can change picture every ~2 seconds. Never name a person, company or product in them, no text, no letters or digits,
  no logos, no documents, no faces, no human figures. Scenes whose idea cannot be filmed or photographed (a decision, a mistake, a
  feeling, a trend) are ABSTRACT: set "abstract": true; every other scene gets "abstract": false and is covered by real photos plus
  these illustrations.
- Pace: the narration is read at about 160 words per minute; keep sentences short and concrete so a new picture fits every ~2 seconds.
- "people": the full names of every real person the narration names or clearly refers to (founders, executives, celebrities), else [].
  For a scene with people, "illustration_prompts" are REQUIRED (symbolic scenes without any person) because search photos of people
  are never used; the only photos allowed there are the ones from that person's own Wikipedia article.
- If SOURCE is about a real person's tragedy or crime, stay factual and respectful.
{fix}
SOURCE ({grounding['title']}):
\"\"\"{grounding['text']}\"\"\"

TITLES: give 5 distinct candidates, 35-60 chars, {lang}. Put the subject's name early (search keyword), create a curiosity gap the video
really pays off, no ALL CAPS, no "shocking/unbelievable", no number that is not in SOURCE. Every title must describe exactly what
your scenes say about {subject}: reuse its key words, and the promise in the title must be answered in the last scenes.
The hook_overlay must be about the same subject, never a generic question.
DESCRIPTION: 2 sentences, {lang}; the first sentence must contain the subject's name and say what the viewer learns.
TAGS: 8-12 search phrases people would type, mix of broad and specific, {lang} and English.
THUMBNAIL_TEXT: max 4 words, {lang}, the single most intriguing claim.

OPEN_LOOPS: list the main question you open, as {{"question": "...", "opens": <scene number>, "closes": <scene number>}}.
LOOP_LINE: the final sentence of the video, written to flow back into the first sentence.

Return ONLY JSON: {{"titles": ["..."], "open_loops": [{{"question": "...", "opens": 1, "closes": 6}}], "loop_line": "...", "hook_overlay": "<max 6 words, {lang}>", "thumbnail_text": "...",
"scenes": [{{"narration": "...", "visual_query": "...", "abstract": false, "illustration_prompts": ["...", "..."], "people": []}}], "tags": ["..."], "description": "..."}}"""


def validate(s: dict, grounding_text: str, words_target: int, subject: str = "", grounding_title: str | None = None) -> list[str]:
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
    titles = [t for t in list(s.get("titles") or []) + ([s["title"]] if s.get("title") else []) if isinstance(t, str) and t.strip()]
    if not titles or any(len(t) > 100 for t in titles):
        p.append("titles missing or >100 chars")
    for t in titles:
        for d in _digits(t):
            if len(d) >= 2 and d not in src_digits:
                p.append(f"title number {d} not in SOURCE")
    if subject and titles and grounding_title is not None:
        # Title/content consistency: at least one candidate must really describe this script (the pipeline picks only those).
        per_title = [metadata.coherence_problems(t, s, subject, grounding_title) for t in titles]
        if all(per_title):
            p.append("no title matches the script content (" + per_title[0][0] + "); write titles from what the scenes actually say")
        hook = str(s.get("hook_overlay") or "")
        if hook:
            p += [x for x in metadata.coherence_problems("", s, subject, grounding_title, hook=hook) if x.startswith("hook")]
    return p


def generate(ch: dict, brief: dict, subject: str, grounding: dict, post=llm.http_post, tries: int = 3):
    words = target_words(brief["arms"]["length"], ch["lang"], (ch.get("quality") or {}).get("target_wpm"))
    problems: list[str] | None = None
    for attempt in range(tries):
        raw = llm.complete(ch["llm"], build_prompt(ch, brief, subject, grounding, words, problems), post)
        try:
            s = llm.parse_json(raw)
        except Exception as e:
            problems = [f"invalid JSON ({e})"]
            continue
        problems = validate(s, grounding["text"], words, subject, grounding["title"])
        if not problems:
            floor = retention.MIN_TOTAL - (10 if attempt == tries - 1 else 0)   # last try: accept a slightly weaker script
            problems = retention.problems(s, ch["lang"], floor)
        if not problems:
            s["_retention"] = retention.score(s, ch["lang"])
            return s
    raise llm.LLMError("script rejected after retries: " + "; ".join(problems or []))


def subject_fits(ch: dict, area: str, subject: str, grounding: dict, post=llm.http_post) -> tuple[bool, str]:
    """LLM yes/no: is this article a real, clear example of the topic area? Only an explicit "fits": false rejects;
    an LLM outage never blocks production (the Wikipedia title check already ran)."""
    prompt = (f'Channel niche: {ch["niche"]}. Topic area: "{area}". Candidate subject: "{subject}" '
              f'(Wikipedia article "{grounding["title"]}"). Article start:\n"""{grounding["text"][:900]}"""\n'
              'Is this article a clear, documented example of the topic area, so a short video titled around it would be accurate? '
              'Return ONLY JSON: {"fits": true or false, "reason": "<one short sentence>"}')
    try:
        d = llm.parse_json(llm.complete(ch["llm"], prompt, post))
    except Exception:
        return True, "check skipped"
    return d.get("fits") is not False, str(d.get("reason", ""))


def propose_subjects(ch: dict, area: str, avoid: list[str], n: int = 8, post=llm.http_post) -> list[str]:
    prompt = (f'Channel niche: {ch["niche"]}. Topic area: {area}. Propose {n} specific, real, well-documented subjects '
              f'(each must have its own Wikipedia article) for short videos. Do NOT repeat: {avoid[-40:]}. '
              'Return ONLY JSON: {"subjects": ["English Wikipedia article title", ...]}')
    data = llm.parse_json(llm.complete(ch["llm"], prompt, post))
    return [s for s in data.get("subjects", []) if isinstance(s, str) and s not in avoid]
