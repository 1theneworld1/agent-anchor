"""Thumbnail: best caption-free frame, cinematic crop, big readable hook, brand pill. 1280x720 JPEG <2 MB."""
from __future__ import annotations

import subprocess
from pathlib import Path

from PIL import Image, ImageDraw, ImageEnhance, ImageFilter, ImageStat

from . import captions, tts
from .render import _font, _rgb

TW, TH = 1280, 720


def _frames(video: Path, workdir: Path, n: int = 8) -> list[Path]:
    dur = tts.duration(video)
    out = []
    for i in range(n):
        p = workdir / f"cand_{i}.jpg"
        t = dur * (0.12 + 0.76 * i / max(1, n - 1))
        r = subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-ss", f"{t:.2f}", "-i", str(video),
                            "-frames:v", "1", "-q:v", "2", str(p)], capture_output=True)
        if r.returncode == 0 and p.exists():
            out.append(p)
    return out


def _score(p: Path) -> float:
    im = Image.open(p).convert("L").resize((270, 480))
    edges = ImageStat.Stat(im.filter(ImageFilter.FIND_EDGES)).mean[0]       # detail
    bright = ImageStat.Stat(im).mean[0]
    contrast = ImageStat.Stat(im).stddev[0]
    return edges * 2 + contrast - abs(bright - 110) * 0.5                   # detailed, contrasty, not too dark/bright


def best_frame(video: Path, workdir: Path) -> Path | None:
    c = _frames(video, workdir)
    return max(c, key=_score) if c else None


def _wrap(draw, text, font, max_w):
    lines, cur = [], ""
    for w in text.split():
        t = (cur + " " + w).strip()
        if draw.textlength(t, font=font) <= max_w or not cur:
            cur = t
        else:
            lines.append(cur); cur = w
    return lines + ([cur] if cur else [])


def compose(frame: Path, text: str, theme: dict, out: Path) -> Path:
    img = Image.open(frame).convert("RGB")
    h = int(img.width * 9 / 16)
    top = min(int(img.height * 0.28), img.height - h)
    img = img.crop((0, top, img.width, top + h)).resize((TW, TH), Image.LANCZOS)
    img = ImageEnhance.Contrast(img).enhance(1.15)
    img = ImageEnhance.Color(img).enhance(1.1)
    accent = _rgb(theme["accent"])
    # left-weighted shadow so the headline always reads, whatever the photo is
    shade = Image.new("L", (TW, 1))
    shade.putdata([int(235 * max(0.0, 1 - x / (TW * 0.82)) ** 1.25) for x in range(TW)])
    shade = shade.resize((TW, TH))
    black = Image.new("RGB", (TW, TH), (0, 0, 0))
    img = Image.composite(black, img, shade)
    vig = Image.new("L", (TW, TH), 0)
    ImageDraw.Draw(vig).ellipse([-260, -200, TW + 260, TH + 200], fill=255)
    vig = vig.filter(ImageFilter.GaussianBlur(120))
    img = Image.composite(img, Image.new("RGB", (TW, TH), (0, 0, 0)), vig.point(lambda v: int(150 + v * 105 / 255)))
    d = ImageDraw.Draw(img, "RGBA")
    text = captions.upper(text.strip(), theme.get("lang"))
    for size in range(172, 60, -4):                       # biggest size that fits 3 lines
        f = _font(theme, size)
        lines = _wrap(d, text, f, 740)
        if len(lines) <= 3 and len(lines) * size * 1.04 <= 470:
            break
    block = len(lines) * size * 1.04
    y0 = (TH - block) / 2 + 6
    d.rectangle([72, y0 - 34, 72 + 120, y0 - 24], fill=(*accent, 255))            # accent bar above headline
    for i, line in enumerate(lines):
        fill = (*accent, 255) if i == len(lines) - 1 else (255, 255, 255, 255)
        d.text((70, y0 + i * size * 1.04), line, font=f, fill=fill, stroke_width=max(4, size // 22), stroke_fill=(0, 0, 0, 255))
    tag = (theme.get("brand_tag") or "").upper()
    if tag:
        ft = _font(theme, 30)
        tw = d.textlength(tag, font=ft)
        d.rounded_rectangle([70, 56, 70 + tw + 44, 56 + 56], radius=28, fill=(*accent, 245))
        d.text((92, 66), tag, font=ft, fill=(255, 255, 255, 255))
    out.parent.mkdir(parents=True, exist_ok=True)
    for q in (93, 86, 76, 62):                            # YouTube limit is 2 MB
        img.save(out, quality=q, optimize=True, subsampling=0)
        if out.stat().st_size < 1_900_000:
            break
    return out


def make(raw_video: Path, text: str, theme: dict, workdir: Path, out: Path) -> Path | None:
    workdir.mkdir(parents=True, exist_ok=True)
    frame = best_frame(raw_video, workdir)
    return compose(frame, text, theme, out) if frame else None
