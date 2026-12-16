"""Free visual assets with a license/attribution ledger.

Order per scene: grounding-article photo -> Pexels video -> Wikimedia Commons
(CC0/PD/CC-BY/CC-BY-SA) -> animated background (always works, zero network). Every external asset records its
license and credit; credits are appended to the video description automatically.
"""
from __future__ import annotations

import hashlib
import json
import os
import random
import re
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

from PIL import Image, ImageDraw, ImageFilter

from . import metadata

UA = os.environ.get("YTGROWTH_USER_AGENT", "yt-growth/0.1 (personal channel automation; set YTGROWTH_USER_AGENT with your contact)")
OK_LICENSES = re.compile(r"^(cc0|public domain|pd|cc[- ]by(?:[- ]sa)?(?:[- ][\d.]+)?)", re.I)


MAX_BYTES = 40_000_000       # nothing we fetch (photo or clip) is legitimately bigger


def http_get(url: str, headers: dict | None = None, timeout: int = 30, retries: int = 3) -> bytes:
    """GET with polite retry: Wikimedia/Openverse answer 429/503 when asked too fast; honour Retry-After."""
    for attempt in range(retries):
        req = urllib.request.Request(url, headers={"User-Agent": UA, **(headers or {})})
        try:
            with urllib.request.urlopen(req, timeout=timeout) as r:
                data = r.read(MAX_BYTES + 1)
                if len(data) > MAX_BYTES:
                    raise OSError("response too large")
                return data
        except urllib.error.HTTPError as e:
            if e.code not in (429, 503) or attempt == retries - 1:
                raise
            try:
                wait = float(e.headers.get("Retry-After", ""))
            except ValueError:
                wait = 4.0 * (attempt + 1)
            time.sleep(min(wait, 30.0))


def _cache_path(cache: Path, url: str, ext: str) -> Path:
    return cache / (hashlib.sha1(url.encode()).hexdigest()[:16] + ext)


def _download(url: str, cache: Path, ext: str, get) -> Path:
    p = _cache_path(cache, url, ext)
    if not p.exists():
        cache.mkdir(parents=True, exist_ok=True)
        p.write_bytes(get(url))
    return p


def pexels_videos(query: str, key: str, cache: Path, get=http_get, n: int = 4) -> list[dict]:
    """Up to n distinct portrait stock clips (real motion footage, free licence)."""
    q = urllib.parse.quote(query)
    data = json.loads(get(f"https://api.pexels.com/videos/search?query={q}&orientation=portrait&size=medium&per_page=12",
                          {"Authorization": key}))
    out = []
    for v in data.get("videos", []):
        files = [f for f in v.get("video_files", []) if f.get("height", 0) >= 1280 and f.get("width", 0) < f.get("height", 0)]
        if files and v.get("duration", 5) >= 3:
            f = min(files, key=lambda f: abs(f["height"] - 1920))
            out.append({"path": _download(f["link"], cache, ".mp4", get), "kind": "video", "source": "Pexels",
                        "credit": f'Video by {v.get("user", {}).get("name", "Pexels contributor")} on Pexels',
                        "url": v.get("url", "")})
        if len(out) >= n:
            break
    return out


def pexels(query: str, key: str, cache: Path, get=http_get, videos: bool = True) -> dict | None:
    hdr = {"Authorization": key}
    q = urllib.parse.quote(query)
    if videos:
        vs = pexels_videos(query, key, cache, get, 1)
        return vs[0] if vs else None
    data = json.loads(get(f"https://api.pexels.com/v1/search?query={q}&orientation=portrait&per_page=8", hdr))
    for ph in data.get("photos", []):
        src = ph["src"].get("portrait") or ph["src"].get("large2x")
        if src:
            return {"path": _download(src, cache, ".jpg", get), "kind": "image", "source": "Pexels",
                    "credit": f'Photo by {ph.get("photographer", "Pexels contributor")} on Pexels', "url": ph.get("url", "")}
    return None


GENERIC = {"photo", "image", "picture", "file", "jpeg", "stock", "free", "view", "with", "from", "that", "this"}


def relevant(text: str, query: str, subject: str = "") -> bool:
    """A file's title/description/tags must mention the subject's name or (at least half of) the query keywords.
    Free-text search engines return loosely related pictures: this keeps out e.g. a stranger's conference photo."""
    body = metadata._words(text)
    subj = metadata._words(subject.split(" (")[0])
    if subj and any(metadata._supported(w, body) for w in subj):
        return True
    kws = [w for w in metadata._words(query) if w not in GENERIC]
    if not kws:
        return False
    return sum(1 for w in kws if metadata._supported(w, body)) >= max(1, (len(kws) + 1) // 2)


def _good_image(path: Path, long_side: int = 900, short_side: int = 500) -> bool:
    """Downloads from third-party hosts may be HTML error pages or thumbnails: verify before use, delete if bad."""
    try:
        with Image.open(path) as im:
            im.verify()
        with Image.open(path) as im:
            ok = max(im.size) >= long_side and min(im.size) >= short_side   # landscape 1024x576 is fine: shown whole over a blurred copy
    except Exception:
        ok = False
    if not ok:
        path.unlink(missing_ok=True)
    return ok


OPENVERSE_OK = {"cc0", "pdm", "by", "by-sa"}      # no NC, no ND: usable commercially and croppable


def openverse(query: str, cache: Path, get=http_get, n: int = 2, subject: str | None = None) -> list[dict]:
    """Openverse (CC search): real photos under CC0/PDM/CC-BY/CC-BY-SA, credit string from the API's attribution."""
    q = urllib.parse.urlencode({"q": query[:100], "license": "cc0,pdm,by,by-sa", "category": "photograph", "size": "large",
                                "page_size": 12, "mature": "false"})
    data = json.loads(get("https://api.openverse.org/v1/images/?" + q))
    out = []
    for r in data.get("results", []):
        if r.get("license") not in OPENVERSE_OK or not r.get("url") or r.get("mature"):
            continue
        if min(r.get("width") or 0, r.get("height") or 0) < 700:
            continue
        if subject is not None and not relevant(" ".join([r.get("title") or ""] + [t.get("name", "") for t in r.get("tags") or []]),
                                                query, subject):
            continue
        try:
            p = _download(r["url"], cache, ".jpg", get)
        except Exception:
            continue
        if not _good_image(p):
            continue
        lic = f'{str(r["license"]).upper()} {r.get("license_version", "")}'.strip()
        credit = (r.get("attribution") or f'"{r.get("title", "Untitled")}" by {r.get("creator") or "Unknown"}').strip()
        out.append({"path": p, "kind": "image", "source": "Openverse", "credit": f"{credit} ({lic}), via Openverse"[:300],
                    "url": r.get("foreign_landing_url", ""), "landscape": (r.get("width") or 1) >= (r.get("height") or 1)})
        if len(out) >= n:
            break
    return out


SPACE = re.compile(r"\b(space|rocket|moon|lunar|mars|planet|satellite|astronaut|galaxy|apollo|shuttle|orbit|telescope|nebula|"
                   r"solar|comet|asteroid|iss|nasa|launch|spacecraft|earth from)\b", re.I)


def nasa(query: str, cache: Path, get=http_get, n: int = 2, subject: str | None = None) -> list[dict]:
    """NASA Image and Video Library (images-api.nasa.gov, no key): public-domain space imagery.
    Only meaningful for space topics, so callers gate it with SPACE."""
    q = urllib.parse.urlencode({"q": query[:100], "media_type": "image", "page_size": 10})
    data = json.loads(get("https://images-api.nasa.gov/search?" + q))
    out = []
    for it in data.get("collection", {}).get("items", []):
        meta = (it.get("data") or [{}])[0]
        if subject is not None and not relevant(f'{meta.get("title", "")} {meta.get("description", "")} {" ".join(meta.get("keywords") or [])}',
                                                query, subject):
            continue
        url = next((lk["href"] for lk in it.get("links", []) if lk.get("render") == "image" or lk.get("rel") == "preview"), "")
        try:                                     # the preview is ~640px; ask the asset manifest for a bigger rendition
            files = json.loads(get(it["href"])) if it.get("href") else []
            big = next((f for k in ("~large.jpg", "~medium.jpg") for f in files if isinstance(f, str) and f.endswith(k)), "")
            url = big or url
        except Exception:
            pass
        if not url:
            continue
        try:
            p = _download(url.replace("http://", "https://"), cache, ".jpg", get)
        except Exception:
            continue
        if not _good_image(p):
            continue
        who = meta.get("photographer") or meta.get("secondary_creator") or meta.get("center") or "NASA"
        out.append({"path": p, "kind": "image", "source": "NASA", "credit": f'{meta.get("title", "NASA image")[:90]}: NASA / {who} '
                    f'({meta.get("nasa_id", "")}), public domain; NASA does not endorse this video',
                    "url": f'https://images.nasa.gov/details/{meta.get("nasa_id", "")}', "landscape": True})
        if len(out) >= n:
            break
    return out


def wikimedia_many(query: str, cache: Path, get=http_get, n: int = 3, subject: str | None = None) -> list[dict]:
    """Up to n Commons photos with an acceptable licence. With `subject` given, the file title, description and categories
    must also mention the subject or the query keywords (`relevant`)."""
    params = urllib.parse.urlencode({
        "action": "query", "generator": "search", "gsrnamespace": 6, "gsrlimit": 12, "format": "json",
        "gsrsearch": f"{query} filetype:bitmap", "prop": "imageinfo", "iiprop": "url|size|extmetadata", "iiurlwidth": 1600})
    data = json.loads(get("https://commons.wikimedia.org/w/api.php?" + params))
    out = []
    for page in (data.get("query", {}).get("pages", {}) or {}).values():
        info = (page.get("imageinfo") or [{}])[0]
        meta = info.get("extmetadata", {})
        lic = meta.get("LicenseShortName", {}).get("value", "")
        if not OK_LICENSES.match(lic) or info.get("width", 0) < 1000:
            continue
        if subject is not None:
            text = " ".join([page.get("title", "")] + [re.sub(r"<[^>]+>", " ", meta.get(k, {}).get("value", ""))
                                                       for k in ("ImageDescription", "ObjectName", "Categories")])
            if not relevant(text, query, subject):
                continue
        artist = re.sub(r"<[^>]+>", "", meta.get("Artist", {}).get("value", "Unknown"))
        url = info.get("thumburl") or info.get("url")
        out.append({"path": _download(url, cache, ".jpg", get), "kind": "image", "source": "Wikimedia Commons",
                    "credit": f'{page.get("title", "").replace("File:", "")} by {artist.strip()} ({lic}), Wikimedia Commons',
                    "url": info.get("descriptionurl", ""), "landscape": info.get("width", 0) >= info.get("height", 1)})
        if len(out) >= n:
            break
    return out


def wikimedia(query: str, cache: Path, get=http_get, subject: str | None = None) -> dict | None:
    out = wikimedia_many(query, cache, get, 1, subject)
    return out[0] if out else None


def procedural(theme: dict, seed: int, out: Path) -> dict:
    """Branded abstract background, 1296x2304 (room for Ken Burns). Never fails."""
    rng = random.Random(seed)
    w, h = 1296, 2304
    def rgb(x): x = x.lstrip("#"); return tuple(int(x[i:i + 2], 16) for i in (0, 2, 4))
    c1, c2, ac = rgb(theme["bg1"]), rgb(theme["bg2"]), rgb(theme["accent"])
    img = Image.new("RGB", (w, h))
    px = ImageDraw.Draw(img)
    for y in range(h):
        t = y / h
        px.line([(0, y), (w, y)], fill=tuple(int(c1[i] * (1 - t) + c2[i] * t) for i in range(3)))
    glow = Image.new("RGB", (w, h), (0, 0, 0))
    gd = ImageDraw.Draw(glow)
    for _ in range(3):
        cx, cy, r = rng.randint(0, w), rng.randint(300, h - 300), rng.randint(300, 600)
        gd.ellipse([cx - r, cy - r, cx + r, cy + r], fill=tuple(int(a * 0.95) for a in ac))
    glow = glow.filter(ImageFilter.GaussianBlur(190))
    img = Image.blend(img, glow, 0.62)
    ov = ImageDraw.Draw(img, "RGBA")
    cx, cy = rng.randint(300, w - 300), rng.randint(700, h - 900)
    for k, r in enumerate((260, 380, 500, 640)):          # concentric rings: depth without stock footage
        ov.ellipse([cx - r, cy - r, cx + r, cy + r], outline=(*ac, 90 - k * 18), width=4)
    for gx in range(0, w, 108):                           # faint grid
        ov.line([(gx, 0), (gx, h)], fill=(255, 255, 255, 10))
    for gy in range(0, h, 108):
        ov.line([(0, gy), (w, gy)], fill=(255, 255, 255, 10))
    out.parent.mkdir(parents=True, exist_ok=True)
    img.save(out, quality=92)
    return {"path": out, "kind": "image", "source": "generated", "credit": "", "url": ""}


def music_track(music_dir: str, rng: random.Random) -> Path | None:
    if not music_dir or not Path(music_dir).is_dir():
        return None
    files = [p for p in Path(music_dir).iterdir() if p.suffix.lower() in (".mp3", ".wav", ".m4a", ".ogg")]
    return rng.choice(files) if files else None


def motion(seed: int) -> dict:
    """Animated generated background; the renderer builds it per beat (no file needed)."""
    return {"path": None, "kind": "motion", "seed": seed, "source": "generated", "credit": "", "url": ""}


VARIANTS = ("wide establishing view", "tight close-up detail", "seen from above, dramatic angle", "low angle, strong silhouette")


def pick_many(query: str, theme: dict, ch_assets: dict, cache: Path, seed: int, n: int, get=http_get,
              article: list[dict] | None = None, *, subject: str = "", abstract: bool = False,
              gen_prompt: str = "", gen=None, seen: set | None = None, people=(), person_pool: list[dict] | None = None,
              scene_text: str = "", gen_prompts=(), illus: int = 0, illus_max: int = 3, fill: str = "motion") -> list[dict]:
    """Visuals for one scene (n shots), never repeating (`seen` spans the whole video).

    Every real PHOTO must pass `gen.check` (Gemini looks at it: related to the subject/scene? a recognisable person who is not
    the subject or an allowed person is rejected); without `gen` nothing is checked (tests, offline use).

    Scene that names real people (`people`): no search results at all. Only photos from those people's own Wikipedia articles
    (`person_pool`), else people-free illustrations, else the animated background.
    Concrete scene: grounding-article photo -> Wikimedia Commons -> Openverse -> NASA (space topics only); Wikimedia/Openverse files
    must mention the subject or the query keywords. Abstract scene: illustrations first, then the article photo.

    `illus` > 0: aim for that many stylised illustrations per scene (one style prompt, symbolic, no people/logos/text) and only
    n - illus real photos; when real photos run short, more illustrations fill in (up to `illus_max`, bounded by the generator's
    per-video count / USD / daily limits). `gen_prompts` are distinct prompts for the scene (variants are derived when fewer).
    fill="motion" pads with the animated background up to n (old behaviour); fill="reuse" returns only what was found and the
    renderer re-uses those pictures with a different camera move; the animated background is used only when nothing was found."""
    key = os.environ.get(ch_assets.get("pexels_key_env", ""), "")
    seen = seen if seen is not None else set()
    people = tuple(people or ())
    prompts = [p for p in (list(gen_prompts) or ([gen_prompt] if gen_prompt else [])) if p]
    got: list[dict] = []
    tried_prompts = 0

    def n_syn():
        return sum(1 for a in got if a.get("synthetic"))

    def n_real():
        return sum(1 for a in got if a["kind"] != "motion" and not a.get("synthetic"))

    real_goal = max(n - illus, 1) if illus else n

    def add(items):
        for a in items:
            if not a or len(got) >= n or str(a["path"]) in seen:
                continue
            real_photo = a["kind"] == "image" and not a.get("synthetic")
            if real_photo and gen is not None and not gen.check(a, subject, scene_text or query, people):
                continue
            seen.add(str(a["path"]))
            got.append(a)

    def attempt(fn):
        if len(got) < n:
            try:
                add(fn())
            except Exception:
                pass                          # network/API hiccup: next source, ultimately animated background

    def illustrate(want: int):
        """Up to `want` more illustrations in this scene (fewer when the generator's limits say stop)."""
        nonlocal tried_prompts
        if gen is None:
            return
        target = n_syn() + want
        while n_syn() < target and len(got) < n and tried_prompts < max(want * 2, 2) + len(prompts) and n_syn() < illus_max + (0 if illus else 99):
            i = tried_prompts
            tried_prompts += 1
            base = prompts[i] if i < len(prompts) else ((prompts[0] + ". " + VARIANTS[i % len(VARIANTS)]) if prompts else query)
            before = len(got)
            pth = gen.cache_path(base, subject, people)
            if pth is not None and str(pth) in seen:      # same picture already used in this video: skip, costs nothing
                continue
            attempt(lambda: [gen.image(base, subject, people)])
            if len(got) == before and not gen.available():
                break

    def real_sources(include_search: bool):
        for _ in range(3):                    # grounding-article photo: first candidate that passes the check
            if article and n_real() < real_goal and (illus or not any(a["source"] == "Wikipedia" for a in got)) and len(got) < n:
                add([article.pop(0)])
        if include_search:
            if n_real() < real_goal and ch_assets.get("use_wikimedia", True):
                attempt(lambda: wikimedia_many(query, cache, get, 3, subject))
            if n_real() < real_goal and ch_assets.get("use_openverse", True):
                attempt(lambda: openverse(query, cache, get, 3, subject))
            if n_real() < real_goal and ch_assets.get("use_nasa", True) and SPACE.search(f"{query} {subject}"):
                attempt(lambda: nasa(query, cache, get, 2, subject))
        if key and n_real() < real_goal:
            attempt(lambda: pexels_videos(query, key, cache, get, real_goal - n_real()))

    want_illus = illus or 1
    if people:
        for _ in range(3):                    # a person's own article: first portraits that pass the check
            if person_pool and len(got) < min(n, 2):
                add([person_pool.pop(0)])
        illustrate(want_illus if illus else 1)
    elif abstract:
        illustrate(want_illus)
        real_sources(False)
    else:
        real_sources(True)
        if illus:
            illustrate(max(illus - n_syn(), 0))
    if illus and len(got) < n:                # real photos ran short: more illustrations, within the generator's limits
        illustrate(min(n - len(got), max(illus_max - n_syn(), 0)))
    if fill == "reuse":
        if not got:
            got = [motion(seed * 31 + k) for k in range(n)]
        return got[:n]
    k = 0
    while len(got) < n:                      # animated motion graphics, never a static slide
        got.insert(1 if len(got) > 1 else len(got), motion(seed * 31 + k))
        k += 1
    return got[:n]


def pick(query: str, theme: dict, ch_assets: dict, cache: Path, seed: int, workdir: Path, get=http_get) -> dict:
    key = os.environ.get(ch_assets.get("pexels_key_env", ""), "")
    attempts = []
    if key:
        attempts += [lambda: pexels(query, key, cache, get, True), lambda: pexels(query, key, cache, get, False)]
    if ch_assets.get("use_wikimedia", True):
        attempts.append(lambda: wikimedia(query, cache, get))
    for fn in attempts:
        try:
            a = fn()
            if a:
                return a
        except Exception:
            continue  # network/API hiccup: next source, ultimately procedural
    return motion(seed)
