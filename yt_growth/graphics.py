"""Motion-graphic scenes drawn with Pillow and piped to ffmpeg: no images, no network, no cost.

Six scene types ("counter", "bars", "timeline", "kinetic", "versus", "chart"). Each is a small JSON spec the script writes
and each animates over the whole scene; a scene that is cut into several shots renders consecutive slices of one animation, so the
motion never restarts at a cut. Content stays inside y 380-1290: the brand tag sits above and the captions below."""
from __future__ import annotations

import math
import re
import subprocess
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

W, H, FPS = 1080, 1920, 30
TYPES = ("counter", "bars", "timeline", "kinetic", "versus", "chart")
LIMITS = {"bars": 5, "timeline": 4, "kinetic": 4}
WHITE = (245, 245, 247)
GREEN = (52, 199, 120)


# ---------- spec checking (used by the script validator) ----------
def spec_problems(spec) -> list[str]:
    """Why a spec cannot be drawn (empty = fine). Wrong data would otherwise show up on screen as nonsense."""
    if not isinstance(spec, dict) or spec.get("type") not in TYPES:
        return [f"graphic type must be one of {', '.join(TYPES)}"]
    t = spec["type"]
    p: list[str] = []

    def num(v):
        return isinstance(v, (int, float)) and not isinstance(v, bool)

    if t == "counter":
        if not num(spec.get("value")):
            p.append("counter needs a numeric value")
    elif t == "bars":
        items = spec.get("items")
        if not isinstance(items, list) or not 2 <= len(items) <= LIMITS["bars"] or not all(
                isinstance(i, dict) and str(i.get("label", "")).strip() and num(i.get("value")) and i["value"] >= 0 for i in items):
            p.append(f"bars needs 2-{LIMITS['bars']} items with a label and a non-negative value")
    elif t == "timeline":
        ev = spec.get("events")
        if not isinstance(ev, list) or not 2 <= len(ev) <= LIMITS["timeline"] or not all(
                isinstance(e, dict) and str(e.get("when", "")).strip() and str(e.get("text", "")).strip() for e in ev):
            p.append(f"timeline needs 2-{LIMITS['timeline']} events with when and text")
    elif t == "kinetic":
        w = spec.get("words")
        if not isinstance(w, list) or not 2 <= len(w) <= LIMITS["kinetic"] or not all(isinstance(x, str) and x.strip() for x in w):
            p.append(f"kinetic needs 2-{LIMITS['kinetic']} short phrases")
    elif t == "versus":
        for side in ("left", "right"):
            s = spec.get(side)
            if not isinstance(s, dict) or not str(s.get("title", "")).strip() or not isinstance(s.get("points", []), list):
                p.append(f"versus.{side} needs a title and a points list")
    elif t == "chart":
        if spec.get("direction") not in ("up", "down"):
            p.append('chart direction must be "up" or "down"')
    return p


def spec_texts(spec: dict) -> list[str]:
    """Every string a viewer will read in a spec (to check numbers against the source and to localise them)."""
    out: list[str] = []

    def walk(v):
        if isinstance(v, str):
            out.append(v)
        elif isinstance(v, dict):
            for x in v.values():
                walk(x)
        elif isinstance(v, list):
            for x in v:
                walk(x)
    walk({k: v for k, v in spec.items() if k != "type"})
    return out


def spec_numbers(spec: dict) -> list[str]:
    """Digit strings written inside the spec's text fields (labels, dates, phrases)."""
    nums: list[str] = []
    for t in spec_texts(spec):
        nums += re.findall(r"\d+", t)
    return nums


def spec_values(spec: dict) -> list[float]:
    """Numeric data fields (counter value, bar values): what the animation actually shows as numbers."""
    vals: list[float] = []

    def walk(v, key=""):
        if isinstance(v, bool):
            return
        if isinstance(v, (int, float)):
            if key not in ("start", "decimals"):
                vals.append(float(v))
        elif isinstance(v, dict):
            for k, x in v.items():
                walk(x, k)
        elif isinstance(v, list):
            for x in v:
                walk(x, key)
    walk(spec)
    return vals


def localize(spec: dict, fn) -> dict:
    """Copy of a spec with fn (Turkish number/currency text) applied to every string."""
    def walk(v):
        if isinstance(v, str):
            return fn(v)
        if isinstance(v, dict):
            return {k: (x if k == "type" else walk(x)) for k, x in v.items()}
        if isinstance(v, list):
            return [walk(x) for x in v]
        return v
    return walk(spec)


# ---------- drawing helpers ----------
def _fmt(v: float, decimals: int = 0) -> str:
    s = f"{v:,.{decimals}f}"
    return s.replace(",", "\u0001").replace(".", ",").replace("\u0001", ".")


def ease(x: float) -> float:
    x = min(1.0, max(0.0, x))
    return 1 - (1 - x) ** 3


def seg(p: float, a: float, b: float) -> float:
    """0..1 progress of p inside the window [a, b]."""
    return 0.0 if b <= a else min(1.0, max(0.0, (p - a) / (b - a)))


def _lerp(c1, c2, t):
    return tuple(int(round(a + (b - a) * t)) for a, b in zip(c1, c2))


def _rgb(h: str):
    h = h.lstrip("#")
    return tuple(int(h[i:i + 2], 16) for i in (0, 2, 4))


class Canvas:
    def __init__(self, theme: dict):
        from .render import FONT_DIR
        self.accent = _rgb(theme.get("accent") or "#FF3B30")
        self.bg1, self.bg2 = _rgb(theme.get("bg1") or "#0B0F1A"), _rgb(theme.get("bg2") or "#2A1020")
        ramp = Image.linear_gradient("L").resize((W, H))                  # black -> white, top -> bottom
        self.base = Image.composite(Image.new("RGB", (W, H), self.bg2), Image.new("RGB", (W, H), self.bg1), ramp)
        glow = Image.radial_gradient("L").resize((1400, 1400)).point(lambda v: int(max(0, 255 - v) * 0.16))
        self.base.paste(Image.new("RGB", (1400, 1400), self.accent), (W // 2 - 700, 760 - 700), glow)
        self.fonts: dict[int, ImageFont.FreeTypeFont] = {}
        self._files = [theme.get("font_file"), FONT_DIR / "Inter-Black.otf", "C:/Windows/Fonts/arialbd.ttf"]
        self.new_frame()

    def new_frame(self):
        self.img = self.base.copy()
        self.d = ImageDraw.Draw(self.img)

    def font(self, size: float):
        size = max(8, int(size))
        if size not in self.fonts:
            for cand in self._files:
                if cand and Path(cand).exists():
                    self.fonts[size] = ImageFont.truetype(str(cand), size)
                    break
            else:
                self.fonts[size] = ImageFont.load_default()
        return self.fonts[size]

    def bg_at(self, y: float):
        return _lerp(self.bg1, self.bg2, min(1, max(0, y / H)))

    def fade(self, color, alpha: float, y: float = 800):
        """A colour mixed toward the local background: cheap fade without a per-element alpha layer."""
        return _lerp(self.bg_at(y), color, min(1.0, max(0.0, alpha)))

    def fit(self, text: str, size: int, max_w: int, min_size: int = 40):
        while size > min_size and self.d.textlength(text, font=self.font(size)) > max_w:
            size -= 4
        return self.font(size)

    def wrap(self, text: str, font, max_w: int, lines: int = 3) -> list[str]:
        out, cur = [], ""
        for w in text.split():
            t = (cur + " " + w).strip()
            if self.d.textlength(t, font=font) <= max_w or not cur:
                cur = t
            else:
                out.append(cur)
                cur = w
        out.append(cur)
        return out[:lines]

    def text(self, xy, s: str, font, color, alpha: float = 1.0, anchor: str = "la"):
        self.d.text(xy, s, font=font, fill=self.fade(color, alpha, xy[1]), anchor=anchor)

    def title(self, spec: dict, p: float):
        t = str(spec.get("title", "")).strip()
        if t:
            f = self.font(54)
            for i, line in enumerate(self.wrap(t, f, 900, 2)):
                self.text((W // 2, 420 + i * 66), line, f, WHITE, ease(seg(p, 0.0, 0.12)) * 0.9, "ma")


# ---------- the six scene types ----------
def draw_counter(c: Canvas, s: dict, p: float):
    start, value, dec = float(s.get("start", 0)), float(s["value"]), int(s.get("decimals", 0))
    cur = start + (value - start) * ease(seg(p, 0.04, 0.72))
    prefix, suffix = str(s.get("prefix", "")), str(s.get("suffix", "")).strip()
    f = c.fit(prefix + _fmt(value, dec), 250, 900, 90)
    f = c.font(f.size * (1 + 0.06 * math.sin(math.pi * seg(p, 0.72, 0.86))))      # a small beat when the count lands
    c.text((W // 2, 760), prefix + _fmt(cur, dec), f, WHITE, ease(seg(p, 0.0, 0.06)), "mm")
    y = 760 + f.size * 0.62
    if suffix:
        c.text((W // 2, y), suffix, c.font(96), c.accent, ease(seg(p, 0.1, 0.25)), "ma")
        y += 120
    w = 520 * ease(seg(p, 0.1, 0.5))
    c.d.rounded_rectangle([W // 2 - w / 2, y + 10, W // 2 + w / 2, y + 22], radius=6, fill=c.accent)
    lf = c.font(58)
    for i, line in enumerate(c.wrap(str(s.get("label", "")), lf, 900, 2) if s.get("label") else []):
        c.text((W // 2, y + 56 + i * 70), line, lf, WHITE, ease(seg(p, 0.3, 0.5)) * 0.92, "ma")
    c.title(s, p)


def draw_bars(c: Canvas, s: dict, p: float):
    items = s["items"]
    n = len(items)
    top, row = 540, min(130, 640 // n)
    vmax = max(i["value"] for i in items) or 1
    unit = str(s.get("unit", ""))
    c.title(s, p)
    lf, vf = c.font(46), c.font(50)
    for i, it in enumerate(items):
        y = top + i * row
        a = 0.1 + 0.13 * i
        k = ease(seg(p, a, a + 0.4))
        hot = it["value"] == vmax
        c.text((90, y), str(it["label"]), lf, WHITE, ease(seg(p, a - 0.04, a + 0.06)) * 0.92, "la")
        c.d.rounded_rectangle([90, y + 62, 990, y + 92], radius=15, fill=c.fade((255, 255, 255), 0.10, y))
        w = 900 * it["value"] / vmax * k
        if w > 2:
            c.d.rounded_rectangle([90, y + 62, 90 + w, y + 92], radius=15, fill=c.accent if hot else c.fade(WHITE, 0.8, y))
        dec = 0 if float(it["value"]).is_integer() else 1
        c.text((990, y), _fmt(it["value"] * k, dec) + (" " + unit if unit else ""), vf, c.accent if hot else WHITE,
               ease(seg(p, a, a + 0.1)), "ra")


def draw_timeline(c: Canvas, s: dict, p: float):
    ev = s["events"]
    n = len(ev)
    top, gap, x = 480, 190, 190
    c.title(s, p)
    c.d.line([x, top, x, top + gap * (n - 1) * ease(seg(p, 0.05, 0.85)) + 6], fill=c.fade(WHITE, 0.35), width=6)
    wf, tf = c.font(66), c.font(46)
    for i, e in enumerate(ev):
        a = 0.08 + 0.8 * i / n
        k = ease(seg(p, a, a + 0.1))
        if k <= 0:
            continue
        y = top + gap * i
        r = 18 * (0.4 + 0.6 * k) + 5 * math.sin(math.pi * seg(p, a, a + 0.14))
        c.d.ellipse([x - r, y - r, x + r, y + r], fill=c.accent)
        dx = 40 * (1 - k)
        c.text((x + 60 + dx, y - 38), str(e["when"]), wf, c.accent, k, "la")
        for j, line in enumerate(c.wrap(str(e["text"]), tf, 760, 2)):
            c.text((x + 60 + dx, y + 40 + j * 54), line, tf, WHITE, k * 0.95, "la")


def draw_kinetic(c: Canvas, s: dict, p: float):
    words = s["words"]
    n = len(words)
    i = min(n - 1, int(p * n))
    q = p * n - i
    enter, leave = ease(seg(q, 0.0, 0.28)), (seg(q, 0.82, 1.0) if i < n - 1 else 0.0)   # the last phrase stays
    txt = str(words[i]).upper()
    f = c.fit(txt, 210, 940, 80)
    lines = c.wrap(txt, f, 940, 3) if c.d.textlength(txt, font=f) > 940 else [txt]
    f = c.font(f.size * (0.72 + 0.28 * enter) * (1 + 0.08 * leave))
    alpha = enter * (1 - leave)
    ytop = 830 - len(lines) * f.size * 0.55 + (1 - enter) * 90 - leave * 60
    for j, line in enumerate(lines):
        c.text((W // 2, ytop + j * f.size * 1.1), line, f, c.accent if i % 2 else WHITE, alpha, "ma")
    bw = 160 + 360 * enter
    c.d.rounded_rectangle([W // 2 - bw / 2, 1110, W // 2 + bw / 2, 1120], radius=5, fill=c.fade(c.accent, alpha, 1110))
    for j in range(n):                                          # progress dots
        x = W // 2 + (j - (n - 1) / 2) * 30
        c.d.ellipse([x - 7, 1153, x + 7, 1167], fill=c.accent if j == i else c.fade(WHITE, 0.3, 1160))


def draw_versus(c: Canvas, s: dict, p: float):
    c.title(s, p)
    tf, pf = c.font(54), c.font(40)
    for side, x0, color in (("left", 60, WHITE), ("right", 570, c.accent)):
        sp = s[side]
        k = ease(seg(p, 0.02, 0.28))
        x = x0 + (-1 if side == "left" else 1) * (1 - k) * 520
        c.d.rounded_rectangle([x, 580, x + 450, 1110], radius=36, fill=c.fade(color, 0.14, 900), outline=c.fade(color, 0.55, 900), width=3)
        title = c.wrap(str(sp["title"]), tf, 390, 3)
        for j, line in enumerate(title):
            c.text((x + 225, 620 + j * 64), line, tf, color, k, "ma")
        yy = 620 + 64 * len(title) + 30
        c.d.rectangle([x + 60, yy, x + 390, yy + 4], fill=c.fade(color, 0.6 * k, yy))
        yy += 34
        for j, pt in enumerate(list(sp.get("points", []))[:3]):
            a = 0.3 + 0.17 * j
            kk = ease(seg(p, a, a + 0.12))
            lines = c.wrap(str(pt), pf, 380, 3)
            for m, line in enumerate(lines):
                c.text((x + 225, yy + m * 50 + (1 - kk) * 24), line, pf, WHITE, kk * 0.95, "ma")
            yy += 50 * len(lines) + 34
    v = ease(seg(p, 0.22, 0.36))
    if v > 0:
        r = 62 * (0.3 + 0.7 * v) + 6 * math.sin(math.pi * seg(p, 0.22, 0.42))
        c.d.ellipse([W // 2 - r, 855 - r, W // 2 + r, 855 + r], fill=c.bg_at(855), outline=c.accent, width=6)
        c.text((W // 2, 855), "VS", c.font(60 * v), c.accent, 1, "mm")


def draw_chart(c: Canvas, s: dict, p: float):
    up = s["direction"] == "up"
    color = GREEN if up else c.accent
    c.title(s, p)
    x0, x1, y0, y1 = 130, 950, 680, 1120
    for g in range(5):                                          # grid
        y = y0 + (y1 - y0) * g / 4
        c.d.line([x0, y, x1, y], fill=c.fade(WHITE, 0.10, y), width=2)
    c.d.line([x0, y1, x1, y1], fill=c.fade(WHITE, 0.4, y1), width=4)
    c.d.line([x0, y0, x0, y1], fill=c.fade(WHITE, 0.4, 900), width=4)
    wob = [0.0, 0.07, -0.05, 0.10, -0.03, 0.06, -0.08, 0.04, 0.0]
    n = len(wob)
    pts = []
    for i in range(n):
        t = i / (n - 1)
        base = t ** 1.7 if up else 1 - t ** 0.55
        val = min(1.0, max(0.0, base + (0 if i in (0, n - 1) else wob[i])))
        pts.append((x0 + (x1 - x0) * t, y1 - (y1 - y0 - 40) * val - 20))
    k = ease(seg(p, 0.06, 0.78)) * (n - 1)
    drawn = [pts[0]]
    for i in range(1, n):
        if k >= i:
            drawn.append(pts[i])
        else:
            if k > i - 1:
                f = k - (i - 1)
                drawn.append((pts[i - 1][0] + (pts[i][0] - pts[i - 1][0]) * f, pts[i - 1][1] + (pts[i][1] - pts[i - 1][1]) * f))
            break
    if len(drawn) > 1:
        c.d.line(drawn, fill=color, width=12, joint="curve")
        hx, hy = drawn[-1]
        c.d.ellipse([hx - 17, hy - 17, hx + 17, hy + 17], fill=color)
        if k >= n - 1:
            a, dy = ease(seg(p, 0.78, 0.9)), (-1 if up else 1)
            c.d.polygon([(hx, hy + dy * 62), (hx - 38, hy + dy * 12), (hx + 38, hy + dy * 12)], fill=c.fade(color, a, hy))
    sl, el = str(s.get("start_label", "")), str(s.get("end_label", ""))
    if sl:
        c.text((x0, y1 + 30), sl, c.font(44), WHITE, ease(seg(p, 0.0, 0.15)) * 0.9, "la")
    if el:
        c.text((x1, y1 + 30), el, c.font(44), color, ease(seg(p, 0.7, 0.9)), "ra")
    big = str(s.get("value_text", "")).strip()
    if big:
        c.text((W // 2, 590), big, c.fit(big, 120, 900, 60), color, ease(seg(p, 0.6, 0.8)), "mm")


DRAW = {"counter": draw_counter, "bars": draw_bars, "timeline": draw_timeline, "kinetic": draw_kinetic,
        "versus": draw_versus, "chart": draw_chart}
_CANVAS: dict[tuple, Canvas] = {}


def canvas_for(theme: dict) -> Canvas:
    key = tuple(theme.get(k) or "" for k in ("accent", "bg1", "bg2", "font_file"))
    if key not in _CANVAS:
        _CANVAS[key] = Canvas(theme)
    return _CANVAS[key]


def frame(canvas: Canvas, spec: dict, p: float) -> Image.Image:
    canvas.new_frame()
    DRAW[spec["type"]](canvas, spec, p)
    return canvas.img


def clip(spec: dict, t0: float, dur: float, scene_dur: float, workdir: Path, name: str, theme: dict, grade: str) -> Path:
    """Renders the slice [t0, t0+dur] of a scene-long animation as an mp4 (frames are streamed to ffmpeg, no temp files)."""
    from .render import RenderError
    canvas = canvas_for(theme)
    frames = max(2, int(round(dur * FPS)))
    out = workdir / name
    proc = subprocess.Popen(["ffmpeg", "-y", "-loglevel", "error", "-f", "rawvideo", "-pix_fmt", "rgb24", "-s", f"{W}x{H}", "-r", str(FPS),
                             "-i", "-", "-vf", f"{grade},format=yuv420p", "-an", "-c:v", "libx264", "-preset", "veryfast", "-crf", "19",
                             out.name], cwd=workdir, stdin=subprocess.PIPE, stderr=subprocess.PIPE)
    try:
        for f in range(frames):
            p = min(1.0, (t0 + f / FPS) / max(scene_dur, 0.1))
            proc.stdin.write(frame(canvas, spec, p).tobytes())
        proc.stdin.close()
        err = proc.stderr.read().decode("utf-8", "replace")
        if proc.wait() != 0:
            raise RenderError(err[-1200:])
    finally:
        if proc.poll() is None:
            proc.kill()
    return out
