"""Retention blueprint: a pre-flight score for a script, built from curiosity/attention psychology,
and a calibration step that checks which parts actually predicted watch time on YOUR channel.

The rubric is a set of hypotheses, not facts. Evidence behind most of it is practitioner experience
plus classic lab findings; calibrate() replaces belief with your own data as videos accumulate.
"""
from __future__ import annotations

import math
import re

WEIGHTS = {"hook": 0.30, "loop": 0.20, "pacing": 0.15, "density": 0.15, "address": 0.10, "rehook": 0.10}
MIN_TOTAL = 55

BAD_OPENERS = {"tr": ["merhaba", "selam", "bu videoda", "bugün size", "hoş geldin", "herkese", "arkadaşlar", "şimdi anlatacağım"],
               "en": ["hello", "hey guys", "in this video", "today i", "welcome", "so today"]}
CONTRAST = {"tr": ["ama", "yanlış", "asla", "hiç", "sadece", "tek bir", "aslında", "değil"],
            "en": ["but", "wrong", "never", "only", "just one", "actually", "not"]}
REHOOK = {"tr": ["ama", "peki", "asıl", "işte", "ancak", "fakat", "ve sonra", "ters"],
          "en": ["but", "so", "here's", "the real", "and then", "however", "except"]}
ADDRESS = {"tr": ["sen", "senin", "sana", "seni", "siz", "sizin", "size"], "en": ["you", "your"]}


def _sents(text: str) -> list[str]:
    return [s for s in re.split(r"(?<=[.!?…])\s+", text.strip()) if s]


def _wc(s: str) -> int:
    return len(s.split())


def _concrete(s: str) -> bool:
    """A number, a quoted thing or a proper noun mid-sentence = something specific to picture."""
    if re.search(r"\d", s) or re.search(r"[\"“«]", s):
        return True
    toks = s.split()
    return any(t[:1].isupper() and len(t) > 2 for t in toks[1:])


def _has(text: str, words: list[str]) -> bool:
    low = " " + re.sub(r"[^\w\s']", " ", text.lower()) + " "
    return any(f" {w} " in low or f" {w}" in low and w.endswith("'") for w in words)


def _kw(s: str) -> set[str]:
    return {w for w in re.findall(r"\w+", s.lower()) if len(w) >= 4}


def score(sc: dict, lang: str) -> dict:
    scenes = [str(x.get("narration", "")).strip() for x in sc.get("scenes", [])]
    n = len(scenes)
    if n < 2:
        return {"components": {k: 0.0 for k in WEIGHTS}, "total": 0, "notes": ["too few scenes"]}
    notes: list[str] = []
    first = _sents(scenes[0])[0] if _sents(scenes[0]) else ""
    fw = _wc(first)
    len_ok = max(0.0, min(1.0, (18 - fw) / 8))
    no_bad = 0.0 if _has(first, BAD_OPENERS.get(lang, [])) else 1.0
    feature = 1.0 if ("?" in first or _concrete(first) or _has(first, CONTRAST.get(lang, []))) else 0.0
    hook = 0.4 * len_ok + 0.3 * no_bad + 0.3 * feature
    if len_ok < 0.7:
        notes.append(f"hook: first sentence is {fw} words, aim for 10 or fewer")
    if not no_bad:
        notes.append("hook: do not open with a greeting or 'in this video'")
    if not feature:
        notes.append("hook: first sentence needs a question, a concrete number/name, or a contradiction")

    loops = [l for l in sc.get("open_loops", []) if isinstance(l, dict)]
    valid = [l for l in loops if isinstance(l.get("opens"), int) and isinstance(l.get("closes"), int)
             and 1 <= l["opens"] < l["closes"] <= n]
    loop = 0.0
    if valid:
        loop += 0.4
        loop += 0.2 if any(l["opens"] <= 2 for l in valid) else 0
        loop += 0.2 if any(l["closes"] >= n - 1 for l in valid) else 0
    ll = str(sc.get("loop_line") or scenes[-1])
    loop += 0.2 if len(_kw(ll) & _kw(first)) >= 1 else 0
    if loop < 0.8:
        notes.append("loop: open a question in scene 1-2, pay it off in the last two scenes, and echo the first line at the end")

    sents = [s for sc_ in scenes for s in _sents(sc_)]
    short_frac = sum(_wc(s) <= 12 for s in sents) / max(1, len(sents))
    avg = sum(_wc(s) for s in sents) / max(1, len(sents))
    pacing = max(0.0, min(1.0, short_frac * 0.7 + (1.0 if avg <= 12 else max(0.0, 1 - (avg - 12) / 8)) * 0.3))
    if pacing < 0.7:
        notes.append(f"pacing: average sentence {avg:.1f} words; shorten (aim for 12 or fewer)")

    density = sum(_concrete(s) for s in scenes) / n
    if density < 0.7:
        notes.append("density: some scenes carry no concrete fact (number, name, quote)")

    addr = sum(_has(s, ADDRESS.get(lang, [])) for s in scenes)
    address = 0.5 * min(1.0, addr / 2) + 0.5 * (1.0 if any("?" in s for s in scenes) else 0.0)
    if address < 0.6:
        notes.append("address: speak to the viewer (you) and ask at least one real question")

    mids = scenes[1:-1]
    rehook = min(1.0, (sum(_has(_sents(m)[0] if _sents(m) else m, REHOOK.get(lang, [])) for m in mids) / max(1, len(mids))) / 0.5)
    if rehook < 0.6:
        notes.append("rehook: start middle scenes with a turn ('but', 'so', 'the real reason') to reset attention")

    comps = {"hook": hook, "loop": loop, "pacing": pacing, "density": density, "address": address, "rehook": rehook}
    total = round(100 * sum(WEIGHTS[k] * v for k, v in comps.items()))
    return {"components": comps, "total": total, "notes": notes}


HARD = {"hook": 0.6, "loop": 0.4}      # a weak hook or no open loop cannot be rescued by a good average


def problems(sc: dict, lang: str, minimum: int = MIN_TOTAL) -> list[str]:
    r = score(sc, lang)
    p = [f"retention: {k} component {r['components'][k]:.2f} < {v} (required)" for k, v in HARD.items()
         if r["components"][k] < v]
    if r["total"] < minimum:
        p.append(f"retention score {r['total']} < {minimum}")
    return [x + ". " + "; ".join(r["notes"]) for x in p[:1]] if p else []


def pearson(xs: list[float], ys: list[float]) -> float | None:
    n = len(xs)
    if n < 3:
        return None
    mx, my = sum(xs) / n, sum(ys) / n
    sx = math.sqrt(sum((x - mx) ** 2 for x in xs))
    sy = math.sqrt(sum((y - my) ** 2 for y in ys))
    if sx == 0 or sy == 0:
        return None
    return sum((x - mx) * (y - my) for x, y in zip(xs, ys)) / (sx * sy)


def calibrate(samples: list[tuple[dict, float]], min_n: int = 8) -> dict:
    """samples: (rubric components, real reward). Which hypotheses predicted real watch quality here?"""
    if len(samples) < min_n:
        return {}
    out = {}
    for k in WEIGHTS:
        r = pearson([c[k] for c, _ in samples], [rw for _, rw in samples])
        if r is not None:
            out[k] = round(r, 2)
    return out


def drop_points(rows: list[list[float]], top: int = 2) -> list[tuple[float, float]]:
    """rows: [elapsedRatio, audienceWatchRatio, ...] sorted by ratio. Biggest steps down in the curve."""
    drops = []
    for a, b in zip(rows, rows[1:]):
        d = a[1] - b[1]
        if d > 0:
            drops.append((b[0], d))
    return sorted(drops, key=lambda x: -x[1])[:top]


def scene_at(ratio: float, scene_ends: list[float]) -> int:
    for i, e in enumerate(scene_ends):
        if ratio <= e:
            return i + 1
    return len(scene_ends)
