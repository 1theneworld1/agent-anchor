"""Grounded script generation + deterministic validation (no invented numbers)."""
from __future__ import annotations

import re

from . import graphics, llm, metadata, retention

WORDS_PER_SEC = {"tr": 2.65, "en": 2.7}      # ~160 words/min: the pace of the reference Shorts (style_targets.json)
NUM = re.compile(r"\d[\d.,]*")


MONTHS = {"ocak", "subat", "mart", "nisan", "mayis", "haziran", "temmuz", "agustos", "eylul", "ekim", "kasim", "aralik",
          "january", "february", "march", "april", "may", "june", "july", "august", "september", "october", "november", "december",
          "pazartesi", "sali", "carsamba", "persembe", "cuma", "cumartesi", "pazar"}
_CAPWORD = re.compile(r"^[A-ZÇĞİÖŞÜ][a-zçğıöşüâîû]+$")


SENTENCE_OPENERS = {"oysa", "ama", "fakat", "peki", "hatta", "ancak", "yine", "sonra", "dahasi", "cunku", "kisacasi", "iste", "sonucta",
                    "asil", "bu", "bir", "her", "simdi", "ve", "ayrica", "yani", "ne", "neden", "nasil", "but", "so", "and", "then", "why", "how"}
# Role/title words that stand in front of a name ("Liderler Jeffrey Katzenberg", "Kurucu Stacy Spikes"): never part of the name.
ROLE_WORDS = {"lider", "liderler", "lideri", "kurucu", "kurucular", "kurucusu", "ortak", "ortaklar", "baskan", "baskani", "yonetici",
              "yoneticisi", "yoneticiler", "ceo", "genel", "mudur", "muduru", "yatirimci", "yatirimcilar", "eski", "yeni", "unlu",
              "yapimci", "yapimcisi", "sirket", "sirketin", "patron", "patronu", "sahibi", "isim", "isimler", "ikili", "dev", "founder",
              "founders", "former", "leader", "leaders", "chief", "executive", "investor", "investors", "producer", "owner"}


def people_in(text: str, subject: str = "") -> list[str]:
    """Safety net next to the LLM's own "people" list: runs of two or more capitalised words ("Steve Jobs", "Stacy Spikes")
    that are not the subject's name, a month or a day. A comma ends a run; role/title words in front of a name ("Liderler
    Jeffrey Katzenberg") and sentence-opening function words ("Oysa", "Ama") are skipped, and when a sentence-initial word
    leads a run of three or more it is only capitalised for being first, so it is dropped. Single names are left to the LLM.
    Deliberately over-cautious: a company written as two capitalised words is treated like a person, which only means no
    search photos for that scene."""
    subj = {metadata._fold(t) for t in re.findall(r"\w+", subject)}
    out = []
    for sentence in re.split(r"(?<=[.!?…])\s+", text):
        run: list[tuple[str, bool]] = []          # (word, is_sentence_initial)

        def flush():
            words = [w for w, _ in run]
            if len(run) >= 3 and run[0][1]:        # sentence-initial common word ("Liderler", "Sonunda") leading a longer run
                words = words[1:]
            if len(words) >= 2 and not all(metadata._fold(w) in subj for w in words):
                out.append(" ".join(words))
            run.clear()
        for i, raw in enumerate(sentence.split()):
            w = re.sub(r"['’].*$", "", raw).strip(",.;:!?…()\"“”")
            f = metadata._fold(w)
            if _CAPWORD.match(w) and f not in MONTHS and not (i == 0 and f in SENTENCE_OPENERS) and not (not run and f in ROLE_WORDS):
                run.append((w, i == 0))
                if raw[-1:] in ",;:":
                    flush()
            else:
                flush()
        flush()
    return list(dict.fromkeys(out))


def scene_people(scene: dict, subject: str = "") -> list[str]:
    """Names for one scene. The LLM's own "people" list has priority; the heuristic only adds names the LLM did not list
    (max 3, de-duplicated). A heuristic name that merely ends with a listed name ("Liderler Jeffrey Katzenberg") is replaced by it."""
    raw = scene.get("people")
    listed = [x.strip() for x in raw if isinstance(x, str) and x.strip()] if isinstance(raw, list) else []
    def covered(h: str) -> bool:           # already listed by the LLM, possibly with a role word in front of it
        for l in listed:
            if h.lower() == l.lower():
                return True
            if h.lower().endswith(" " + l.lower()):
                lead = h[: len(h) - len(l)].split()
                if all(metadata._fold(w) in ROLE_WORDS | SENTENCE_OPENERS for w in lead):
                    return True
        return False
    found = [h for h in people_in(str(scene.get("narration", "")), subject) if not covered(h)]
    names = list(dict.fromkeys(listed + found))
    keep = []
    for n in names:                       # "Katzenberg" and "Jeffrey Katzenberg" are the same person: keep the longer
        if not any(n != m and n.lower() in m.lower() for m in names):
            keep.append(n)
    return keep[:3]


def target_words(length_bucket: str, lang: str, wpm: float | None = None) -> int:
    lo, hi = (int(x) for x in length_bucket.split("-"))
    wps = wpm / 60 if wpm else WORDS_PER_SEC.get(lang, 2.4)
    return int(((lo + hi) / 2) * wps)


_CUR = {"$": "dolar", "€": "euro", "£": "sterlin", "₺": "lira"}
_MAG = {"k": "bin", "m": "milyon", "mn": "milyon", "b": "milyar", "bn": "milyar"}
_AMOUNT = r"\d[\d.,]*"


def _tr_num(t: str) -> str:
    """English number text -> Turkish: 1,200,000 -> 1.200.000, 250,000.50 -> 250.000,50, 1.75 -> 1,75. Already-Turkish forms stay."""
    t = t.rstrip(".,")
    if re.fullmatch(r"\d{1,3}(?:,\d{3})+(?:\.\d+)?", t):
        ip, _, fp = t.replace(",", "").partition(".")
        return f"{int(ip):,}".replace(",", ".") + ("," + fp if fp else "")
    if re.fullmatch(r"\d+\.\d{1,2}", t):
        return t.replace(".", ",")
    return t


def tr_text(t: str) -> str:
    """Make money and numbers read right in Turkish, for the captions and for the TTS:
    "$250,000" -> "250.000 dolar", "$1.5 billion"-> "1,5 milyar dolar", "$100M" -> "100 milyon dolar", "€2M" -> "2 milyon euro",
    "₺500K" -> "500 bin lira", "1.75B" -> "1,75 milyar", "10K" -> "10 bin", "1.75 milyar" -> "1,75 milyar". Thousand groups stay."""
    if not isinstance(t, str):
        return t
    words = {"thousand": "bin", "million": "milyon", "billion": "milyar", "trillion": "trilyon"}

    def mag_word(m: re.Match) -> str:                        # [$]1.5 billion / [$]100M / [$]500K
        cur, num, mag = m.group(1), _tr_num(m.group(2)), m.group(3).lower()
        w = words.get(mag) or _MAG.get(mag)
        if not w:
            return m.group(0)
        tail = (" " + _CUR[cur]) if cur and not re.match(r"\s*(dolar|euro|lira|sterlin)", m.string[m.end():], re.I) else ""
        return f"{num} {w}{tail}"
    t = re.sub(r"(?<![\w])([$€£₺])?\s?(\d+(?:[.,]\d+)?)\s?(thousand|million|billion|trillion|mn|bn|[KMBkmb])(?![\w])", mag_word, t)

    def cur_amount(m: re.Match) -> str:                     # $250,000 / €1,200.50
        dup = re.match(r"\s*(dolar|euro|lira|sterlin)", m.string[m.end():], re.I)
        return _tr_num(m.group(2)) + ("" if dup else " " + _CUR[m.group(1)])
    t = re.sub(r"([$€£₺])\s?(" + _AMOUNT + ")", cur_amount, t)
    t = re.sub(r"(?<![\d.,])(\d{1,3}(?:,\d{3})+(?:\.\d+)?)(?![\d,])", lambda m: _tr_num(m.group(1)), t)      # bare 1,200,000
    t = re.sub(r"(?<![\d.,])(\d+\.\d{1,2})(?![\d.,])", lambda m: _tr_num(m.group(1)), t)                       # bare 1.75
    return t


def localize_numbers(s: dict, lang: str) -> dict:
    """Apply tr_text to everything viewers see or hear (narration, hook, titles, description, thumbnail text). English is untouched."""
    if lang != "tr":
        return s
    for k in ("hook_overlay", "thumbnail_text", "description", "loop_line", "title"):
        if k in s:
            s[k] = tr_text(s[k])
    if isinstance(s.get("titles"), list):
        s["titles"] = [tr_text(t) for t in s["titles"]]
    for sc in s.get("scenes") or []:
        if isinstance(sc, dict):
            sc["narration"] = tr_text(sc.get("narration"))
            if isinstance(sc.get("graphic"), dict):
                sc["graphic"] = graphics.localize(sc["graphic"], tr_text)
    return s


def word_limits(ch: dict) -> tuple[int, int]:
    """Hard word range for the narration from the channel's duration gate and target pace (25-45 s at 160 wpm -> 66-120 words)."""
    q = ch.get("quality") or {}
    wpm = float(q.get("target_wpm", 160))
    return int(float(q.get("min_sec", 25)) * wpm / 60), int(float(q.get("max_sec", 45)) * wpm / 60)


CONNECTORS = {"ve", "ama", "ile", "cunku", "fakat", "ki", "de", "da", "bu", "bir", "yani", "hatta", "ya", "veya", "icin", "gibi", "ne",
              "the", "and", "but", "of", "to", "a", "an", "that", "or", "because"}


def ending_problems(s: dict) -> list[str]:
    """Deterministic: the last spoken sentence must be finished (terminal punctuation, no trailing-off dots, no dangling connector)."""
    scenes = s.get("scenes") or []
    last = str(scenes[-1].get("narration", "")).strip() if scenes and isinstance(scenes[-1], dict) else ""
    if not last:
        return []
    if last.endswith(("...", "…")):
        return ["last sentence trails off with dots; end the video with a complete sentence"]
    if last[-1] not in ".!?":
        return ["last sentence has no ending punctuation; it must be a complete sentence"]
    words = re.findall(r"\w+", last)
    if len(words) < 3 or metadata._fold(words[-1]) in CONNECTORS:
        return ["last sentence is cut off; finish it and close with the lesson"]
    return []


def ending_ok(ch: dict, s: dict, post=llm.http_post) -> tuple[bool, str]:
    """LLM yes/no on the last two scenes: finished sentence and a closing lesson. Only an explicit false rejects;
    an LLM outage never blocks (the deterministic check and the Critic still run)."""
    tail = " ".join(str(x.get("narration", "")) for x in (s.get("scenes") or [])[-2:])
    prompt = ('Final lines of a short factual video script:\n"""' + tail + '"""\n'
              'Is the LAST sentence grammatically complete (not cut off), and do these final lines give the viewer a closing point or lesson '
              'rather than just trailing off? Return ONLY JSON: {"complete": true or false, "gives_lesson": true or false, "reason": "<one short sentence>"}')
    try:
        d = llm.parse_json(llm.complete(ch["llm"], prompt, post))
    except Exception:
        return True, "check skipped"
    ok = d.get("complete") is not False and d.get("gives_lesson") is not False
    return ok, str(d.get("reason", ""))


def scene_illustrations(scene: dict, limit: int = 3) -> list[str]:
    """The scene's illustration prompts: "illustration_prompts" (2-3) plus the legacy single "illustration_prompt"."""
    raw = scene.get("illustration_prompts")
    out = [x.strip() for x in raw if isinstance(x, str) and x.strip()] if isinstance(raw, list) else []
    if isinstance(scene.get("illustration_prompt"), str) and scene["illustration_prompt"].strip():
        out.append(scene["illustration_prompt"].strip())
    return list(dict.fromkeys(out))[:limit]


def _digits(text: str) -> set[str]:
    return {re.sub(r"\D", "", m) for m in NUM.findall(text)} - {""}


def build_prompt(ch: dict, brief: dict, subject: str, grounding: dict, words: int, problems: list[str] | None = None,
                 limits: tuple[int, int] | None = None) -> str:
    lang = "Turkish" if ch["lang"] == "tr" else "English"
    limits = limits or (int(words * 0.7), int(words * 1.3))
    wpm = int((ch.get("quality") or {}).get("target_wpm", 160))
    max_illus = int((ch.get("quality") or {}).get("max_illustration_scenes", 3))
    fix = ("\nYour previous attempt was rejected for: " + "; ".join(problems) + ". Fix these.\n") if problems else ""
    return f"""You write voice-over scripts for a vertical short video on the channel "{ch['name']}" (niche: {ch['niche']}).
Language: {lang}. Subject: {subject}. Topic area: {brief['arms']['topic']}.
Hook style: {brief['arms']['hook']} (inspiration only, do not copy): "{brief['hook_text']}"
Target length: about {words} spoken words in total ({limits[0]}-{limits[1]} words is a HARD limit: the video must last 25-45 seconds), in 5-8 scenes.

RETENTION BLUEPRINT (attention psychology: curiosity gap, open loop, peak-end, pattern reset)
1. Scene 1 is a cold open: start at the most surprising VERIFIED fact or at the moment of consequence. No greeting, no context
   first. The first sentence has at most 10 words and contains a number, a name, a question or a contradiction.
2. Open ONE main question (open loop) in scene 1 or 2. Do not answer it before the last two scenes.
3. One idea per scene, at most two short sentences (12 words or fewer each).
4. From scene 2 on, begin each scene with a turn that resets attention (e.g. "But", "So", "The real reason", "Peki", "Ama", "Asıl").
5. Escalate: put the strongest fact in the second-to-last scene (people remember peaks and endings).
6. Speak to the viewer ("you"/"sen") at least twice and ask one real question.
7. The last scene pays the promise honestly and gives the viewer one clear lesson. The LAST sentence must be a complete sentence that
   ends with a full stop (never trailing dots, never cut off, never a dangling "and/but/before"); it may echo the first sentence's
   wording so a replay feels seamless, but it must stand on its own as a finished thought.
8. Honesty: the hook may only promise what SOURCE actually delivers. No fake cliffhangers, no fear or outrage bait.

HARD RULES
- Use ONLY facts stated in SOURCE below. Never invent numbers, dates, quotes, names or causes.
- Every number or year you write must appear in SOURCE.
- First scene must open with a hook that creates curiosity in under 12 words. Last scene gives a payoff or a loop back to the hook.
- Short spoken sentences. No filler, no "in this video". No clickbait that SOURCE cannot support.
- Every scene has a "scene_type", chosen for what the scene says. Most scenes are MOTION GRAPHICS (free, drawn by the renderer from
  your "graphic" data); real photos and AI drawings are the exception:
  * "counter": one key number counting up from 0. "graphic": {{"type":"counter","value":1.75,"decimals":2,"prefix":"","suffix":"milyar dolar","label":"short caption"}}
  * "bars": 2-5 values compared. {{"type":"bars","title":"...","unit":"","items":[{{"label":"...","value":123}}]}}
  * "timeline": 2-4 dated events appearing in order. {{"type":"timeline","events":[{{"when":"Nisan 2020","text":"short event"}}]}}
  * "kinetic": 2-4 punchy key phrases (1-4 words) flying in one by one. {{"type":"kinetic","words":["1,75 milyar dolar","8 ay","bitti"]}}
  * "versus": two sides compared (expectation vs reality, before vs after). {{"type":"versus","title":"...","left":{{"title":"...","points":["..","."]}},"right":{{"title":"...","points":["..",".."]}}}}
  * "chart": something rising or falling. {{"type":"chart","direction":"up" or "down","title":"...","start_label":"...","end_label":"...","value_text":"-88%"}}
  * "photo": real photos for something concrete and filmable (a place, a product, a person with a Wikipedia article); give a "visual_query".
  * "illustration": a symbolic AI drawing, ONLY for at most {max_illus} emphasis scenes in the whole video (the peak, the final lesson);
    give 1 or 2 "illustration_prompts" (English, symbolic objects/scenery: an empty shelf, a falling arrow, a locked door; never a person,
    company, product name, text, digits, logo, document, face or human figure).
  Rules: use at least 3 different graphic types per video and never the same type in two scenes in a row; scene 1 is usually a
  "counter" or "kinetic" with the hook number. All text and every number inside "graphic" must come from SOURCE (same rule as the
  narration) and must be short (fits a phone screen: labels under 28 characters). A graphic scene needs no visual_query; a
  photo scene needs "visual_query" (2-4 English words); an illustration scene needs "illustration_prompts".
- Pace: the narration is read at about {wpm} words per minute; keep sentences short and concrete.
- "people": the full names of every real person the narration names or clearly refers to (founders, executives, celebrities), else [].
  Photos of people are used only from that person's own Wikipedia article; never write a person into an illustration prompt.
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
LOOP_LINE: the final sentence of the video: complete, with its lesson, echoing the first sentence's wording.

Return ONLY JSON: {{"titles": ["..."], "open_loops": [{{"question": "...", "opens": 1, "closes": 6}}], "loop_line": "...", "hook_overlay": "<max 6 words, {lang}>", "thumbnail_text": "...",
"scenes": [{{"narration": "...", "scene_type": "counter", "graphic": {{...}}, "people": []}}, {{"narration": "...", "scene_type": "photo", "visual_query": "...", "people": []}}, {{"narration": "...", "scene_type": "illustration", "illustration_prompts": ["..."], "people": []}}], "tags": ["..."], "description": "..."}}"""


def _grounded_value(v: float, source: str) -> bool:
    """A displayed number is grounded when its significant digits occur in some number of SOURCE (1750000000 <- "1.75 billion")."""
    d = re.sub(r"\D", "", f"{abs(v):.6g}".split("e")[0]).strip("0")
    if len(d) < 2:
        return True
    return any(d in re.sub(r"\D", "", m).strip("0") for m in NUM.findall(source))


def scene_type_problems(scenes: list, source: str, rules: dict) -> list[str]:
    p: list[str] = []
    src_digits = _digits(source)
    kinds = [str(sc.get("scene_type") or "") for sc in scenes]
    valid = set(graphics.TYPES) | {"photo", "illustration"}
    for i, (sc, k) in enumerate(zip(scenes, kinds)):
        if k not in valid:
            p.append(f"scene {i + 1}: scene_type must be one of {', '.join(sorted(valid))}")
            continue
        if k == "illustration" and not scene_illustrations(sc):
            p.append(f"scene {i + 1}: an illustration scene needs illustration_prompts")
        if k in graphics.TYPES:
            spec = sc.get("graphic")
            bad = graphics.spec_problems(spec)
            if bad:
                p.append(f"scene {i + 1}: {bad[0]}")
                continue
            if spec["type"] != k:
                p.append(f'scene {i + 1}: graphic.type "{spec["type"]}" does not match scene_type "{k}"')
            for t in graphics.spec_texts(spec):
                if len(t) > 40:
                    p.append(f"scene {i + 1}: graphic text too long ({len(t)} chars): {t[:30]}...")
            for d in graphics.spec_numbers(spec):
                if len(d) >= 2 and d not in src_digits:
                    p.append(f"scene {i + 1}: graphic number {d} not in SOURCE")
            for v in graphics.spec_values(spec):
                if not _grounded_value(v, source):
                    p.append(f"scene {i + 1}: graphic value {v:g} not in SOURCE")
    if kinds.count("illustration") > int(rules.get("max_illustration", 3)):
        p.append(f'at most {rules.get("max_illustration", 3)} illustration scenes (found {kinds.count("illustration")})')
    gk = [k for k in kinds if k in graphics.TYPES]
    if len(set(gk)) < int(rules.get("min_graphic_types", 3)):
        p.append(f'use at least {rules.get("min_graphic_types", 3)} different motion-graphic scene types (found {len(set(gk))})')
    for a, b in zip(kinds, kinds[1:]):
        if a == b and a in graphics.TYPES:
            p.append(f'two "{a}" scenes in a row')
            break
    return p


def validate(s: dict, grounding_text: str, words_target: int, subject: str = "", grounding_title: str | None = None,
             limits: tuple[int, int] | None = None, types: dict | None = None) -> list[str]:
    """types (None = legacy scripts without scene types): {"max_illustration": 3, "min_graphic_types": 3} switches on the scene-type rules."""
    p = []
    scenes = s.get("scenes")
    if not isinstance(scenes, list) or not 4 <= len(scenes) <= 10:
        return ["scenes must be a list of 4-10 items"]
    total = 0
    src_digits = _digits(grounding_text)
    for i, sc in enumerate(scenes):
        n = str(sc.get("narration", "")).strip()
        kind = str(sc.get("scene_type") or "photo")
        needs_query = kind == "photo"
        if not n or (needs_query and not str(sc.get("visual_query", "")).strip()):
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
    if types is not None:
        p += scene_type_problems(scenes, grounding_text, types)
    if limits:
        if not limits[0] <= total <= limits[1]:
            p.append(f"total {total} words, the video must be {limits[0]}-{limits[1]} words (about {words_target})")
        p += ending_problems(s)
    elif not 0.65 * words_target <= total <= 1.4 * words_target:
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


def generate(ch: dict, brief: dict, subject: str, grounding: dict, post=llm.http_post, tries: int = 3, feedback: list[str] | None = None):
    lim = word_limits(ch)
    words = max(lim[0], min(lim[1], target_words(brief["arms"]["length"], ch["lang"], (ch.get("quality") or {}).get("target_wpm"))))
    problems: list[str] | None = list(feedback) if feedback else None
    for attempt in range(tries):
        raw = llm.complete(ch["llm"], build_prompt(ch, brief, subject, grounding, words, problems, lim), post)
        try:
            s = llm.parse_json(raw)
        except Exception as e:
            problems = [f"invalid JSON ({e})"]
            continue
        q_ = ch.get("quality") or {}
        rules = {"max_illustration": q_.get("max_illustration_scenes", 3), "min_graphic_types": q_.get("min_graphic_types", 3)} \
            if q_.get("scene_types", True) else None
        problems = validate(s, grounding["text"], words, subject, grounding["title"], lim, rules)
        if not problems:
            floor = retention.MIN_TOTAL - (10 if attempt == tries - 1 else 0)   # last try: accept a slightly weaker script
            problems = retention.problems(s, ch["lang"], floor)
        if not problems:
            ok, why = ending_ok(ch, s, post)
            if not ok:
                problems = [f"the ending is not a complete closing sentence with a lesson ({why})"]
        if not problems:
            s = localize_numbers(s, ch["lang"])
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
