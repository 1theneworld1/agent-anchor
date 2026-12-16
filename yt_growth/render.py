"""ffmpeg renderer: 1080x1920, Ken Burns / b-roll, branded frame, word-highlight captions,
progress bar, ducked music and -14 LUFS audio. Pure ffmpeg + Pillow."""
from __future__ import annotations

import subprocess
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

from . import captions, tts

W, H, FPS = 1080, 1920, 30


class RenderError(Exception):
    pass


def ffmpeg(args: list[str], cwd: Path):
    r = subprocess.run(["ffmpeg", "-y", "-loglevel", "error", *args], cwd=cwd, capture_output=True, text=True)
    if r.returncode != 0:
        raise RenderError(r.stderr[-1200:])


def _rgb(hexs: str):
    h = hexs.lstrip("#")
    return tuple(int(h[i:i + 2], 16) for i in (0, 2, 4))


def _font(theme: dict, size: int):
    for cand in (theme.get("font_file"), "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
                 "C:/Windows/Fonts/arialbd.ttf", "/System/Library/Fonts/Helvetica.ttc"):
        if cand and Path(cand).exists():
            return ImageFont.truetype(cand, size)
    return ImageFont.load_default()


def brand_overlay(theme: dict, out: Path):
    """Transparent frame: top/bottom legibility gradients + brand tag. Respects Shorts UI safe zones."""
    img = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    px = img.load()
    for y in range(H):
        a_top = max(0.0, 1 - y / 420) * 0.55
        a_bot = max(0.0, (y - (H - 900)) / 900) * 0.70
        a = int(255 * min(0.8, a_top + a_bot))
        if a:
            for x in range(0, W):
                px[x, y] = (0, 0, 0, a)
    d = ImageDraw.Draw(img)
    tag = (theme.get("brand_tag") or "").upper()
    if tag:
        f = _font(theme, 34)
        tw = d.textlength(tag, font=f)
        d.rounded_rectangle([60, 150, 60 + tw + 56, 150 + 66], radius=33, fill=(*_rgb(theme["accent"]), 235))
        d.text((88, 164), tag, font=f, fill=(255, 255, 255, 255))
    img.save(out)


def scene_clip(a: dict, idx: int, dur: float, workdir: Path, grade: str, theme: dict | None = None) -> Path:
    out = workdir / f"beat_{idx:03d}.mp4"
    frames = max(2, int(round(dur * FPS)))
    if a["kind"] == "motion":
        return motion_clip(theme, a["seed"], dur, workdir, out.name, grade)
    if a["kind"] == "video":
        vf = f"scale={W}:{H}:force_original_aspect_ratio=increase,crop={W}:{H},fps={FPS},{grade},format=yuv420p"
        ffmpeg(["-stream_loop", "-1", "-i", str(a["path"]), "-t", f"{dur:.3f}", "-vf", vf, "-an",
                "-c:v", "libx264", "-preset", "veryfast", "-crf", "17", str(out.name)], workdir)
    else:
        img = Image.open(a["path"]).convert("RGB")
        s = max(1296 / img.width, 2304 / img.height)
        img = img.resize((int(img.width * s) + 1, int(img.height * s) + 1), Image.LANCZOS)
        left, top = (img.width - 1296) // 2, (img.height - 2304) // 2
        prep = workdir / f"prep_{idx:02d}.png"
        img.crop((left, top, left + 1296, top + 2304)).save(prep)
        z_in = idx % 2 == 0
        zexpr = f"'1+0.14*on/{frames}'" if z_in else f"'1.14-0.14*on/{frames}'"
        pan = ("iw/2-(iw/zoom/2)", "ih/2-(ih/zoom/2)") if idx % 3 else (f"(iw-iw/zoom)*on/{frames}", "ih/2-(ih/zoom/2)")
        vf = (f"zoompan=z={zexpr}:x='{pan[0]}':y='{pan[1]}':d={frames}:s={W}x{H}:fps={FPS},{grade},format=yuv420p")
        ffmpeg(["-i", prep.name, "-vf", vf, "-frames:v", str(frames), "-an", "-c:v", "libx264",
                "-preset", "veryfast", "-crf", "17", out.name], workdir)
    return out



def split_beats(text: str, max_words: int = 8) -> list[str]:
    """Cut a narration into visual beats (a new shot every ~2-3 s): clause first, then size."""
    import re
    parts = [p.strip() for p in re.split(r"(?<=[,;:.!?…])\s+", text.strip()) if p.strip()]
    beats: list[str] = []
    for part in parts:
        w = part.split()
        if beats and len(beats[-1].split()) + len(w) <= 4:      # never leave 1-2 word orphans
            beats[-1] += " " + part
            continue
        for i in range(0, len(w), max_words):
            beats.append(" ".join(w[i:i + max_words]))
    if len(beats) > 1 and len(beats[-1].split()) <= 2:
        beats[-2] += " " + beats.pop()
    return beats or [text]


def beat_durations(beats: list[str], total: float, min_dur: float = 1.1) -> list[float]:
    wts = [max(1, len(b.split())) for b in beats]
    raw = [total * w / sum(wts) for w in wts]
    short = [i for i, d in enumerate(raw) if d < min_dur]
    if short and total >= min_dur * len(beats):
        extra = sum(min_dur - raw[i] for i in short)
        longs = [i for i in range(len(raw)) if i not in short]
        pool = sum(raw[i] for i in longs)
        raw = [min_dur if i in short else raw[i] - extra * raw[i] / pool for i in range(len(raw))]
    return raw


def motion_clip(theme: dict, seed: int, dur: float, workdir: Path, name: str, grade: str) -> Path:
    """Genuinely animated background (flowing gradient + travelling ripples + grain). No network needed."""
    import random
    rng = random.Random(seed)
    bg1, bg2, ac = _rgb(theme["bg1"]), _rgb(theme["bg2"]), _rgb(theme["accent"])
    mix = tuple(int(0.55 * a + 0.45 * b) for a, b in zip(ac, bg2))
    hx = lambda c: "0x%02X%02X%02X" % c
    kind = rng.choice(["radial", "spiral", "circular", "linear"])
    cx, cy = rng.uniform(0.25, 0.75), rng.uniform(0.3, 0.7)
    src = (f"gradients=s=270x480:r={FPS}:d={dur:.3f}:c0={hx(bg2)}:c1={hx(mix)}:c2={hx(bg1)}:nb_colors=3:"
           f"seed={seed % 9999}:speed=0.06:type={kind}")
    vf = (f"format=yuv420p,geq=lum='clip(lum(X,Y)+30*sin(hypot(X-W*{cx:.2f},Y-H*{cy:.2f})/9-T*3.4),0,255)':cb='cb(X,Y)':cr='cr(X,Y)',"
          f"scale={W}:{H}:flags=bicubic,noise=alls=7:allf=t,{grade},format=yuv420p")
    out = workdir / name
    ffmpeg(["-f", "lavfi", "-i", src, "-vf", vf, "-t", f"{dur:.3f}", "-an", "-c:v", "libx264", "-preset", "veryfast",
            "-crf", "17", out.name], workdir)
    return out


def render(scenes: list[dict], theme: dict, tts_cfg: dict, workdir: Path, out: Path,
           hook: str | None = None, music: Path | None = None) -> dict:
    """scenes: [{text, asset:{path,kind}}]. Returns {path, duration, words}."""
    workdir.mkdir(parents=True, exist_ok=True)
    grade = "eq=contrast=1.07:saturation=1.12:brightness=-0.02,vignette=PI/5"
    clips, wavs, words, t, k = [], [], [], 0.0, 0
    for i, sc in enumerate(scenes):
        wav = workdir / f"voice_{i:02d}.wav"
        dur = tts.synth(sc["text"], wav, tts_cfg)
        words += tts.word_timings(sc["text"], t, dur)
        beats = split_beats(sc["text"])
        pool = sc.get("assets") or [sc["asset"]]
        for b, bd in zip(beats, beat_durations(beats, dur)):
            clips.append(scene_clip(pool[k % len(pool)], k, bd, workdir, grade, theme))
            k += 1
        wavs.append(wav)
        t += dur
    total = t
    (workdir / "clips.txt").write_text("".join(f"file '{c.name}'\n" for c in clips))
    (workdir / "voice.txt").write_text("".join(f"file '{w.name}'\n" for w in wavs))
    ffmpeg(["-f", "concat", "-safe", "0", "-i", "clips.txt", "-c", "copy", "video_raw.mp4"], workdir)
    ffmpeg(["-f", "concat", "-safe", "0", "-i", "voice.txt", "-c", "copy", "voice.wav"], workdir)
    brand_overlay(theme, workdir / "brand.png")
    (workdir / "subs.ass").write_text(captions.build(words, theme, hook=hook), encoding="utf-8")
    fonts = f":fontsdir={theme['fontsdir']}" if theme.get("fontsdir") else ""
    acc = theme["accent"].lstrip("#")
    inputs = ["-i", "video_raw.mp4", "-i", "brand.png", "-f", "lavfi", "-i", f"color=c=0x{acc}:s={W}x12:r={FPS}", "-i", "voice.wav"]
    vgraph = (f"[0:v][1:v]overlay=0:0[a];[a][2:v]overlay=x='-w+w*t/{total:.3f}':y=0:shortest=1[b];"
              f"[b]ass=subs.ass{fonts}[v]")
    if music:
        inputs += ["-stream_loop", "-1", "-i", str(music)]
        agraph = ("[3:a]asplit[va][vs];[4:a]volume=0.5[m];[m][vs]sidechaincompress=threshold=0.04:ratio=10:attack=20:release=400[md];"
                  "[va][md]amix=inputs=2:weights=1 0.35:duration=first:normalize=0,loudnorm=I=-14:TP=-1.5:LRA=11[aud]")
    else:
        agraph = "[3:a]loudnorm=I=-14:TP=-1.5:LRA=11[aud]"
    ffmpeg([*inputs, "-filter_complex", f"{vgraph};{agraph}", "-map", "[v]", "-map", "[aud]", "-t", f"{total:.3f}",
            "-c:v", "libx264", "-preset", "medium", "-crf", "18", "-pix_fmt", "yuv420p", "-r", str(FPS),
            "-c:a", "aac", "-b:a", "192k", "-ar", "44100", "-movflags", "+faststart", str(out.resolve())], workdir)
    return {"path": out, "duration": total, "words": words}
