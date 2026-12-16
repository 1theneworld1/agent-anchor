"""Gemini for pictures: (1) stylised illustrations for ABSTRACT scenes, (2) a vision check on every real photo.

Generation: model ids and the request shape were checked against the official Gemini API docs (Interactions API,
`POST /v1beta/interactions`, `response_format: {type: image, aspect_ratio, image_size}`) and the account's ListModels.
Every generated asset is flagged synthetic and carries Google's SynthID watermark.

Vision check: each real photo that is about to be used is shown to Gemini (`generateContent`, small JPEG): is it about the
subject / the scene, and if a recognisable real person is visible, is that person the subject or an allowed person?
FAIL-CLOSED: when the check cannot run (no key, budget used up, credits/quota error, bad answer) the photo is NOT used.

Both calls share one budget file (per video and per day) and one bounded-wait policy: 402/429/503 waits a little, then gives
up and the scene falls back (illustration -> animated background). Nothing here can block or break a video.
"""
from __future__ import annotations

import base64
import datetime as dt
import hashlib
import io
import json
import os
import re
import time
import urllib.error
import urllib.request
from pathlib import Path

ENDPOINT = "https://generativelanguage.googleapis.com/v1beta/interactions"
VISION_URL = "https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
API_REVISION = "2026-05-20"
DEFAULTS = {"enabled": True, "model": "gemini-3.1-flash-lite-image", "image_size": "1K", "aspect_ratio": "9:16",
            "max_per_video": 16, "max_per_day": 48, "max_usd_per_video": 0.55, "per_scene": 2, "per_scene_max": 3,
            "max_wait_sec": 60, "key_env": "GEMINI_API_KEY", "check_images": True, "vision_model": "gemini-flash-latest", "max_checks_per_video": 20, "max_checks_per_day": 200}
CREDIT = "AI-generated illustration (Google Gemini, SynthID watermarked)"
IMAGE_USD = {"gemini-3.1-flash-lite-image": 0.0336}    # per 1K image, from the pricing page (see README note: verify before relying on it)

STYLE = ("Flat stylised editorial illustration, bold simple shapes, soft cinematic lighting, vertical composition, "
         "palette of {palette}. Symbolic and abstract. ")
FORBIDDEN = ("STRICT RULES: do not depict any real or recognisable person, celebrity or public figure, and no human figures at all; "
             "no brand logos, trademarks or product packaging; no readable text, letters, numbers or captions; no documents, contracts, "
             "screenshots, charts, newspaper pages or news photography; not a photograph, never a fake piece of evidence. Illustration only.")
# Words that would steer the model towards a fake photo, a logo, a document or a real person.
BAD_WORDS = re.compile(r"\b(logo|trademark|brand|screenshot|newspaper|headline|document|contract|passport|id card|receipt|"
                       r"photo|photograph|photorealistic|realistic|real footage|news|ceo|president|celebrity|portrait|face|"
                       r"signature|certificate|invoice|tweet|post)\b", re.I)

VISION_PROMPT = """You are a strict picture editor for a short factual video. Decide whether this photo may be used.
VIDEO SUBJECT: "{subject}"
SCENE NARRATION: "{scene}"
PHOTO CAPTION / CREDIT: "{label}"
ALLOWED REAL PEOPLE (may appear): {allowed}

Rules:
- relevant = true only if the photo clearly shows, or directly illustrates, the subject or what the narration says. A generic or
  unrelated photo, another company's logo, a screenshot of text, or anything you cannot tie to the subject is NOT relevant.
- If a real person is recognisable (by face or by a visible name/caption), set recognizable_person = true and give person_name if
  you know it, else null. person_is_allowed = true ONLY if that person is the video subject or is listed under ALLOWED REAL PEOPLE.
  A recognisable person who is not allowed must make the photo unusable.
Return ONLY JSON: {{"relevant": true|false, "recognizable_person": true|false, "person_name": "<name or null>", "person_is_allowed": true|false, "reason": "<one short sentence>"}}"""


def safe_prompt(prompt: str, subject: str = "", avoid=()) -> str | None:
    """Cleaned scene description, or None when it could produce a person, logo, document or fake photo.
    The subject's own name and any person named in the scene are rejected too (real brands or people)."""
    p = re.sub(r"\s+", " ", str(prompt or "")).strip()[:300]
    if len(p) < 8 or BAD_WORDS.search(p):
        return None
    for tok in re.findall(r"\w+", " ".join([subject or "", *avoid]), flags=re.U):
        if len(tok) >= 4 and re.search(rf"\b{re.escape(tok)}\b", p, re.I):
            return None
    return p


def http_post(url: str, payload: dict, headers: dict, timeout: int = 180) -> dict:
    req = urllib.request.Request(url, data=json.dumps(payload).encode(), method="POST",
                                 headers={"Content-Type": "application/json", **headers})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read())


def _find_image(o):
    if isinstance(o, dict):
        if o.get("type") == "image" and isinstance(o.get("data"), str):
            return o
        for v in o.values():
            r = _find_image(v)
            if r:
                return r
    elif isinstance(o, list):
        for v in o:
            r = _find_image(v)
            if r:
                return r
    return None


def _jpeg_b64(path: Path, side: int = 768) -> str:
    from PIL import Image
    with Image.open(path) as im:
        im = im.convert("RGB")
        im.thumbnail((side, side))
        buf = io.BytesIO()
        im.save(buf, "JPEG", quality=80)
    return base64.b64encode(buf.getvalue()).decode()


class Generator:
    """Per-video and per-day budgets, bounded waiting, usage ledger. `post` is injectable for tests."""

    def __init__(self, cfg: dict | None, cache: Path, ledger: Path, palette: str = "deep navy and red",
                 post=http_post, sleep=None, today: str | None = None):
        self.cfg = {**DEFAULTS, **(cfg or {})}
        self.cache, self.ledger, self.palette, self.post = Path(cache), Path(ledger), palette, post
        self.sleep = sleep or (lambda s: time.sleep(s))      # resolved late so tests/callers can patch time.sleep
        self.today = today or dt.date.today().isoformat()
        self.used_video = 0
        self.fresh_video = 0       # only these cost money
        self.checks_video = 0
        self.check_tokens_video = 0
        self.blocked = ""          # reason string once credits/quota gave up: no more waiting for the rest of the run
        self.log: list[str] = []
        self._verdicts: dict = {}

    @property
    def key(self) -> str:
        return os.environ.get(self.cfg["key_env"], "")

    # ---------- ledger (one file, per day: images, checks, check tokens) ----------
    def _read(self) -> dict:
        try:
            raw = json.loads(self.ledger.read_text())
        except (OSError, ValueError):
            return {}
        return {k: (v if isinstance(v, dict) else {"images": int(v)}) for k, v in raw.items()}   # legacy files stored a bare int

    def _bump(self, **inc):
        d = self._read()
        keep = (dt.date.fromisoformat(self.today) - dt.timedelta(days=7)).isoformat()
        d = {k: v for k, v in d.items() if k >= keep}
        day = d.setdefault(self.today, {})
        for k, v in inc.items():
            day[k] = int(day.get(k, 0)) + int(v)
        self.ledger.parent.mkdir(parents=True, exist_ok=True)
        self.ledger.write_text(json.dumps(d))

    def used_today(self) -> int:
        return int(self._read().get(self.today, {}).get("images", 0))

    def checks_today(self) -> int:
        return int(self._read().get(self.today, {}).get("checks", 0))

    # ---------- shared HTTP with bounded wait ----------
    def _post(self, url: str, body: dict, headers: dict | None = None, block_on_error: bool = True) -> dict | None:
        waited, attempt = 0.0, 0
        while True:
            try:
                return self.post(url, body, {"x-goog-api-key": self.key, **(headers or {})})
            except urllib.error.HTTPError as e:
                if e.code not in (402, 429, 503):
                    if block_on_error:
                        self.blocked = f"HTTP {e.code}"
                    self.log.append(f"gemini call failed: HTTP {e.code}")
                    return None
                try:
                    wait = float(e.headers.get("Retry-After", ""))
                except (ValueError, TypeError, AttributeError):
                    wait = 5.0 * 2 ** attempt
                attempt += 1
                if attempt > 3 or waited + wait > float(self.cfg["max_wait_sec"]):
                    self.blocked = f"HTTP {e.code}"
                    self.log.append(f"gemini gave up after waiting: HTTP {e.code}")
                    return None
                self.log.append(f"gemini HTTP {e.code}: waiting {wait:.0f}s")
                self.sleep(wait)
                waited += wait
            except Exception as e:      # network, bad payload: skip this call only
                self.log.append(f"gemini call failed: {type(e).__name__}")
                return None

    # ---------- illustrations ----------
    def est_usd(self, extra: int = 0) -> float | None:
        usd = IMAGE_USD.get(self.cfg["model"])
        return None if usd is None else round((self.fresh_video + extra) * usd, 4)

    def cost_capped(self) -> bool:
        """Per-video spend ceiling (only fresh generations cost money; cache hits are free)."""
        cap, nxt = self.cfg.get("max_usd_per_video"), self.est_usd(1)
        return bool(cap is not None and nxt is not None and nxt > float(cap))

    def available(self) -> bool:
        c = self.cfg
        return bool(c["enabled"] and self.key and not self.blocked and self.used_video < int(c["max_per_video"])
                    and self.used_today() < int(c["max_per_day"]) and not self.cost_capped())

    def day_limit_hit(self) -> bool:
        """Today's image budget is used up (the only reason a missing picture means "continue tomorrow")."""
        c = self.cfg
        return bool(c["enabled"] and self.key and self.used_today() >= int(c["max_per_day"]))

    def cache_path(self, prompt: str, subject: str = "", avoid=()) -> Path | None:
        """Where this prompt's picture lives/would live (None when the prompt is unusable): lets callers skip duplicates for free."""
        p = safe_prompt(prompt, subject, avoid)
        if not p:
            return None
        c = self.cfg
        return self.cache / ("gen_" + hashlib.sha1(f'{c["model"]}|{c["image_size"]}|{p}'.encode()).hexdigest()[:16] + ".jpg")

    def image(self, prompt: str, subject: str = "", avoid=()) -> dict | None:
        """One synthetic illustration asset, or None (caller falls back to motion graphics)."""
        p = safe_prompt(prompt, subject, avoid)
        if not p or not self.available():
            return None
        c = self.cfg
        path = self.cache / ("gen_" + hashlib.sha1(f'{c["model"]}|{c["image_size"]}|{p}'.encode()).hexdigest()[:16] + ".jpg")
        fresh = not path.exists()
        if fresh:
            body = {"model": c["model"], "input": [{"type": "text", "text": STYLE.format(palette=self.palette) + p + " " + FORBIDDEN}],
                    "response_format": {"type": "image", "aspect_ratio": c["aspect_ratio"], "image_size": c["image_size"]}}
            d = self._post(ENDPOINT, body, {"Api-Revision": API_REVISION})
            im = _find_image(d) if d else None
            if not im:
                if d is not None:
                    self.log.append("image generation returned no image")
                return None
            self.cache.mkdir(parents=True, exist_ok=True)
            path.write_bytes(base64.b64decode(im["data"]))
        self.used_video += 1
        if fresh:                    # a cache hit costs nothing, so it does not eat the daily budget
            self._bump(images=1)
            self.fresh_video += 1
        return {"path": path, "kind": "image", "source": "Gemini", "credit": CREDIT, "url": "", "landscape": False,
                "synthetic": True, "prompt": p, "model": c["model"]}

    # ---------- vision check of real photos ----------
    def check(self, asset: dict, subject: str, scene: str = "", allowed=()) -> bool:
        """May this real photo be used? Records the verdict on the asset (`ai_check`). Fail-closed."""
        c = self.cfg
        if not c["check_images"]:
            asset["ai_check"] = "check disabled"
            return True
        key = (str(asset["path"]), subject, tuple(sorted(allowed)), scene[:120])
        if key in self._verdicts:                      # same photo, same context: free
            asset["ai_check"] = self._verdicts[key][1]
            return self._verdicts[key][0]

        def done(ok: bool, why: str, cache: bool = True) -> bool:
            asset["ai_check"] = why
            if cache:
                self._verdicts[key] = (ok, why)
            return ok

        if not self.key or self.blocked:
            return done(False, "unverified: Gemini unavailable", cache=False)
        if self.checks_video >= int(c["max_checks_per_video"]) or self.checks_today() >= int(c["max_checks_per_day"]):
            return done(False, "unverified: check budget used up", cache=False)
        try:
            data = _jpeg_b64(Path(asset["path"]))
        except Exception:
            return done(False, "unverified: image unreadable")
        body = {"contents": [{"parts": [
            {"text": VISION_PROMPT.format(subject=subject, scene=scene[:300], label=str(asset.get("credit", ""))[:200],
                                          allowed=", ".join(allowed) if allowed else "none")},
            {"inline_data": {"mime_type": "image/jpeg", "data": data}}]}],
            "generationConfig": {"responseMimeType": "application/json", "temperature": 0}}
        d = self._post(VISION_URL.format(model=c["vision_model"]), body, block_on_error=False)
        if d is None:
            return done(False, "unverified: check failed", cache=False)
        tokens = int((d.get("usageMetadata") or {}).get("totalTokenCount", 0))
        self.checks_video += 1
        self.check_tokens_video += tokens
        self._bump(checks=1, check_tokens=tokens)                    # a check costs money like an image: it is counted
        try:
            v = json.loads(re.sub(r"^```(?:json)?|```$", "", d["candidates"][0]["content"]["parts"][0]["text"].strip(), flags=re.M).strip())
            relevant, person, allowed_ok = v.get("relevant") is True, v.get("recognizable_person") is True, v.get("person_is_allowed") is True
        except Exception:
            return done(False, "unverified: unreadable check answer")
        reason = str(v.get("reason", ""))[:160]
        if not relevant:
            return done(False, f"rejected, not relevant: {reason}")
        if person and not allowed_ok:
            return done(False, f"rejected, recognisable person who is not the subject ({v.get('person_name') or 'unknown'}): {reason}")
        return done(True, f"approved: {reason}")

    def summary(self) -> dict:
        c = self.cfg
        usd = IMAGE_USD.get(c["model"])
        return {"images_generated": self.used_video, "photo_checks": self.checks_video, "check_tokens": self.check_tokens_video,
                "est_image_cost_usd": round(self.fresh_video * usd, 4) if usd is not None else None,
                "max_usd_per_video": c.get("max_usd_per_video"), "cost_cap_hit": self.cost_capped(),
                "image_model": c["model"], "vision_model": c["vision_model"]}
