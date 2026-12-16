"""Free visual assets with a license/attribution ledger.

Order per scene: grounding-article photo -> Pexels video -> Pixabay video/photo -> Wikimedia Commons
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

UA = os.environ.get("YTGROWTH_USER_AGENT", "yt-growth/0.1 (personal channel automation; set YTGROWTH_USER_AGENT with your contact)")
OK_LICENSES = re.compile(r"^(cc0|public domain|pd|cc[- ]by(?:[- ]sa)?(?:[- ][\d.]+)?)", re.I)


def http_get(url: str, headers: dict | None = None, timeout: int = 30, retries: int = 3) -> bytes:
    """GET with polite retry: Wikimedia/Pixabay answer 429/503 when asked too fast; honour Retry-After."""
    for attempt in range(retries):
        req = urllib.request.Request(url, headers={"User-Agent": UA, **(headers or {})})
        try:
            with urllib.request.urlopen(req, timeout=timeout) as r:
                return r.read()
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


def pixabay_videos(query: str, key: str, cache: Path, get=http_get, n: int = 4) -> list[dict]:
    """Pixabay stock clips (Pixabay Content License: free, no attribution required; we credit anyway).
    Pixabay has no portrait filter, so landscape clips are flagged and the renderer blur-pads them."""
    q = urllib.parse.quote(query[:100])
    data = json.loads(get(f"https://pixabay.com/api/videos/?key={key}&q={q}&per_page=20&safesearch=true"))
    out = []
    for v in data.get("hits", []):
        sizes = v.get("videos") or {}
        f = next((sizes[k] for k in ("medium", "large", "small", "tiny")
                  if sizes.get(k, {}).get("url") and sizes[k].get("size", 0) <= 25_000_000), None)   # skip 50 MB downloads
        if not f or v.get("duration", 5) < 3:
            continue
        out.append({"path": _download(f["url"], cache, ".mp4", get), "kind": "video", "source": "Pixabay",
                    "credit": f'Video by {v.get("user", "Pixabay contributor")} on Pixabay', "url": v.get("pageURL", ""),
                    "landscape": f.get("width", 0) >= f.get("height", 1)})
        if len(out) >= n:
            break
    return out


def pixabay_photos(query: str, key: str, cache: Path, get=http_get, n: int = 3) -> list[dict]:
    q = urllib.parse.quote(query[:100])
    data = json.loads(get(f"https://pixabay.com/api/?key={key}&q={q}&image_type=photo&orientation=vertical"
                          f"&min_height=1280&per_page=12&safesearch=true"))
    out = []
    for h in data.get("hits", []):
        url = h.get("largeImageURL") or h.get("webformatURL")
        if url:
            out.append({"path": _download(url, cache, ".jpg", get), "kind": "image", "source": "Pixabay",
                        "credit": f'Photo by {h.get("user", "Pixabay contributor")} on Pixabay', "url": h.get("pageURL", ""),
                        "landscape": False})
        if len(out) >= n:
            break
    return out


def wikimedia(query: str, cache: Path, get=http_get) -> dict | None:
    params = urllib.parse.urlencode({
        "action": "query", "generator": "search", "gsrnamespace": 6, "gsrlimit": 12, "format": "json",
        "gsrsearch": f"{query} filetype:bitmap", "prop": "imageinfo", "iiprop": "url|size|extmetadata", "iiurlwidth": 1600})
    data = json.loads(get("https://commons.wikimedia.org/w/api.php?" + params))
    for page in (data.get("query", {}).get("pages", {}) or {}).values():
        info = (page.get("imageinfo") or [{}])[0]
        meta = info.get("extmetadata", {})
        lic = meta.get("LicenseShortName", {}).get("value", "")
        if not OK_LICENSES.match(lic) or info.get("width", 0) < 1000:
            continue
        artist = re.sub(r"<[^>]+>", "", meta.get("Artist", {}).get("value", "Unknown"))
        url = info.get("thumburl") or info.get("url")
        return {"path": _download(url, cache, ".jpg", get), "kind": "image", "source": "Wikimedia Commons",
                "credit": f'{page.get("title", "").replace("File:", "")} by {artist.strip()} ({lic}), Wikimedia Commons',
                "url": info.get("descriptionurl", "")}
    return None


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


def pick_many(query: str, theme: dict, ch_assets: dict, cache: Path, seed: int, n: int, get=http_get,
              article: list[dict] | None = None) -> list[dict]:
    """n visuals for one scene, never repeating.
    Order: one unused photo from the grounding article (relevant by construction; `article` is consumed in place)
    -> Pexels footage -> Pixabay footage -> Pixabay photo -> Wikimedia search -> animated graphic."""
    key = os.environ.get(ch_assets.get("pexels_key_env", ""), "")
    pix = os.environ.get(ch_assets.get("pixabay_key_env", "PIXABAY_API_KEY"), "")
    got: list[dict] = []
    if article:
        got.append(article.pop(0))
    if key and len(got) < n:
        try:
            got += pexels_videos(query, key, cache, get, n - len(got))
        except Exception:
            pass
    if pix and len(got) < n:
        try:
            got += pixabay_videos(query, pix, cache, get, n - len(got))
        except Exception:
            pass
    if pix and len(got) < n:
        try:
            got += pixabay_photos(query, pix, cache, get, n - len(got))
        except Exception:
            pass
    if len(got) < n and ch_assets.get("use_wikimedia", True):
        try:
            w = wikimedia(query, cache, get)
            if w:
                got.append(w)
        except Exception:
            pass
    k = 0
    while len(got) < n:                      # fill the rest with animated motion graphics, never a static slide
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
