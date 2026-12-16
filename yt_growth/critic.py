"""The Critic (QC): Gemini watches a finished Short and scores it on a fixed rubric.

The same prompt scores reference Shorts (given as a YouTube link) and our own renders (small inline mp4), so scores are
comparable. The prompt is blind to who made the video. The overall score is computed HERE from the sub-scores (weights below),
never by the model. Calibration (reference mean must beat a plain-background render by >= 2 points) lives in
research/brand-autopsy/calibration.json.

Cost: ~4.5k video tokens per 50 s + ~0.5k prompt + ~1.5-2.5k output/thinking ≈ 7k tokens per review.
"""
from __future__ import annotations

import base64
import json
import os
import re
import subprocess
import tempfile
import time
import urllib.error
import urllib.request
from pathlib import Path

URL = "https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
DEFAULTS = {"enabled": True, "model": "gemini-flash-latest", "min_overall": 6.0, "min_each": 4.0, "min_story": 5.0, "max_revisions": 0}
WEIGHTS = {"hook": 0.20, "pace": 0.20, "visuals": 0.20, "audio": 0.15, "captions": 0.10, "story": 0.15}

PROMPT = """You are a demanding quality reviewer of vertical short-form videos (YouTube Shorts, 20-75 s) in the
"why did this brand/company fail" business-story niche. Watch the video fully, with sound, and score what you SEE and HEAR.
You do not know who made it; never reward or punish production method (AI voice, stock footage, illustrations are all fine
if they WORK for the viewer). Score the viewer experience only.

Scale for every score (integers 0-10): 0-2 unwatchable, 3-4 clearly weak, 5 acceptable but forgettable, 6-7 solid,
8 strong (would hold a cold viewer), 9-10 exceptional for the niche. Use the whole scale; do not cluster around 7.

Score these six dimensions:
- hook: do the first 3 seconds make a cold viewer stay? (specific brand + surprising fact/number/question spoken AND visible,
  something changes on screen within ~2 s). A slow, generic or text-only opening is 2-4.
- pace: rhythm of cuts and speech. Ideal = a new shot or movement every ~1.5-2.6 s and a lively natural speaking pace
  (~150-175 words/min). Long static stretches (>3.5 s on one still frame/background) or sleepy narration are penalised hard.
- visuals: variety, relevance and finish of what is on screen. Footage/photos/illustrations that illustrate each sentence score
  high. Large stretches of plain gradient/solid background, empty text cards, repeated frames, irrelevant or low-quality images score low.
- audio: voice naturalness and energy, clear mix, music/sfx supporting not distracting, no robotic cadence or odd pronunciation.
- captions: legibility, size, timing sync with speech, safe placement; absent captions on a speech-only video = 3 unless the
  visuals carry the words some other way.
- story: clear arc (hook -> setup -> escalation -> turn/payoff -> ending), concrete facts and numbers, one clear lesson, satisfying end.

Also MEASURE (best estimates):
- cuts_total, avg_seconds_per_cut
- plain_screen_pct: % of the running time showing only a gradient/solid/blank background or a text-only card (no photo/footage/illustration)
- words_per_minute
- numbers_shown_on_screen
- ending_complete: true only if the LAST spoken sentence is finished (not cut off, no trailing off) and the video closes with a point/lesson

Return ONLY this JSON:
{"scores": {"hook": int, "pace": int, "visuals": int, "audio": int, "captions": int, "story": int},
 "measured": {"cuts_total": int, "avg_seconds_per_cut": number, "plain_screen_pct": number, "words_per_minute": number, "numbers_shown_on_screen": int, "ending_complete": true|false},
 "reasons": {"hook": "<one sentence>", "pace": "...", "visuals": "...", "audio": "...", "captions": "...", "story": "..."},
 "fixes": ["<most valuable concrete fix>", "<second>", "<third>"]}"""


def overall(scores: dict) -> float:
    return round(sum(WEIGHTS[k] * float(scores.get(k, 0)) for k in WEIGHTS), 2)


def key(env: str = "GEMINI_API_KEY") -> str:
    return os.environ.get(env, "")


def small_copy(src: Path, height: int = 540) -> Path:
    """540p copy so the whole video fits a normal inline request (limit ~20 MB)."""
    out = Path(tempfile.mkdtemp()) / "review.mp4"
    r = subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-i", str(src), "-vf", f"scale={height}:-2", "-crf", "28",
                        "-c:a", "aac", "-b:a", "96k", str(out)], capture_output=True, text=True)
    if r.returncode:
        raise RuntimeError("ffmpeg: " + r.stderr[-300:])
    return out


def _http(url: str, body: dict, api_key: str, timeout: int = 300) -> dict:
    req = urllib.request.Request(url, json.dumps(body).encode(), {"Content-Type": "application/json", "x-goog-api-key": api_key})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.load(r)


def review(source: str | Path, cfg: dict | None = None, post=_http, api_key: str | None = None, sleep=time.sleep) -> dict:
    """source: a YouTube URL/ID ('https://...' or 11-char id) or a local mp4 path.
    Returns {scores, measured, reasons, fixes, overall, tokens} or {error}. Never raises."""
    c = {**DEFAULTS, **(cfg or {})}
    k = api_key if api_key is not None else key()
    if not k:
        return {"error": "no GEMINI_API_KEY"}
    s = str(source)
    try:
        if s.startswith("http"):
            part = {"file_data": {"file_uri": s}}
        elif re.fullmatch(r"[\w-]{11}", s):
            part = {"file_data": {"file_uri": f"https://www.youtube.com/shorts/{s}"}}
        else:
            small = small_copy(Path(s))
            part = {"inline_data": {"mime_type": "video/mp4", "data": base64.b64encode(small.read_bytes()).decode()}}
    except Exception as e:
        return {"error": f"{type(e).__name__}: {e}"}
    body = {"contents": [{"parts": [part, {"text": PROMPT}]}], "generationConfig": {"responseMimeType": "application/json", "temperature": 0}}
    last = ""
    for n in range(3):
        try:
            d = post(URL.format(model=c["model"]), body, k)
            res = json.loads(d["candidates"][0]["content"]["parts"][0]["text"])
            sc = {kk: max(0, min(10, int(res["scores"][kk]))) for kk in WEIGHTS}
            return {"scores": sc, "overall": overall(sc), "measured": res.get("measured", {}), "reasons": res.get("reasons", {}),
                    "fixes": list(res.get("fixes", []))[:3], "tokens": (d.get("usageMetadata") or {}).get("totalTokenCount", 0)}
        except urllib.error.HTTPError as e:
            last = f"HTTP {e.code}"
            if e.code in (429, 500, 503) and n < 2:
                sleep(8 * (n + 1))
                continue
            break
        except Exception as e:
            last = f"{type(e).__name__}: {e}"
            if n < 2:
                continue
    return {"error": last}


def verdict(res: dict, cfg: dict | None = None) -> tuple[bool, list[str]]:
    """Gate decision: overall >= min_overall and no single dimension below min_each."""
    c = {**DEFAULTS, **(cfg or {})}
    if c.get("advisory"):                       # information only: the score is recorded, it never rejects
        return True, []
    if "error" in res:
        return False, [f"critic unavailable: {res['error']}"]
    why = []
    if res["overall"] < c["min_overall"]:
        why.append(f'critic overall {res["overall"]} < {c["min_overall"]}')
    for k, v in res["scores"].items():
        floor = max(c["min_each"], c["min_story"]) if k == "story" else c["min_each"]
        if v < floor:
            why.append(f"critic {k} {v} < {floor}")
    if (res.get("measured") or {}).get("ending_complete") is False:
        why.append("critic: the last sentence is cut off / no closing")
    return (not why), why
