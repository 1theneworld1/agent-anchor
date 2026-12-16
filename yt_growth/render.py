"""ffmpeg renderer: 1080x1920, Ken Burns / b-roll, branded frame, word-highlight captions,
progress bar, ducked music and -14 LUFS audio. Pure ffmpeg + Pillow."""
from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

from PIL import Image, ImageDraw, ImageFilter, ImageFont

from . import captions, graphics, tts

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


FONT_DIR = Path(__file__).parent / "fonts"


def fonts_dir(theme: dict) -> str:
    return theme.get("fontsdir") or str(FONT_DIR)


def _font(theme: dict, size: int):
    for cand in (theme.get("font_file"), FONT_DIR / "Inter-Black.otf", "C:/Windows/Fonts/arialbd.ttf"):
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


# (zoom mode, focus x, focus y): every shot moves differently so consecutive cuts never feel like the same push-in
DIRECTIONS = [("in", 0.5, 0.5), ("in", 0.15, 0.3), ("out", 0.5, 0.5), ("in", 0.85, 0.7), ("in", 0.5, 0.1), ("out", 0.2, 0.5),
              ("in", 0.8, 0.25), ("in", 0.5, 0.9)]


def scene_clip(a: dict, idx: int, dur: float, workdir: Path, grade: str, theme: dict | None = None, parallax: bool = True,
               t0: float = 0.0, scene_dur: float | None = None) -> Path:
    out = workdir / f"beat_{idx:03d}.mp4"
    frames = max(2, int(round(dur * FPS)))
    if a["kind"] == "graphic":           # a slice of the scene-long animation, so the motion continues across the cuts
        return graphics.clip(a["spec"], t0, dur, scene_dur or dur, workdir, out.name, theme or {}, grade)
    if a["kind"] == "motion":
        return motion_clip(theme, a["seed"], dur, workdir, out.name, grade)
    if a["kind"] == "video":
        if a.get("landscape"):      # whole frame centred over a blurred, darkened copy of itself (no brutal centre crop)
            vf = (f"split[a][b];[a]scale={W}:{H}:force_original_aspect_ratio=increase,crop={W}:{H},boxblur=30:2,eq=brightness=-0.15[bg];"
                  f"[b]scale={W}:-2[fg];[bg][fg]overlay=(W-w)/2:(H-h)/2,fps={FPS},{grade},format=yuv420p")
        else:
            vf = f"scale={W}:{H}:force_original_aspect_ratio=increase,crop={W}:{H},fps={FPS},{grade},format=yuv420p"
        ffmpeg(["-stream_loop", "-1", "-i", str(a["path"]), "-t", f"{dur:.3f}", "-vf", vf, "-an",
                "-c:v", "libx264", "-preset", "veryfast", "-crf", "19", str(out.name)], workdir)
    else:
        img = Image.open(a["path"]).convert("RGB")
        prep = workdir / f"prep_{idx:02d}.png"
        landscape = img.width / img.height > 0.8
        if landscape:                        # landscape photo: show it whole over a blurred cover copy
            s = max(1296 / img.width, 2304 / img.height)
            bg = img.resize((int(img.width * s) + 1, int(img.height * s) + 1), Image.LANCZOS)
            left, top = (bg.width - 1296) // 2, (bg.height - 2304) // 2
            bg = bg.crop((left, top, left + 1296, top + 2304)).filter(ImageFilter.GaussianBlur(36))
            bg = Image.eval(bg, lambda v: int(v * 0.55))
            fg = img.resize((1296, max(1, int(img.height * 1296 / img.width))), Image.LANCZOS)
            bg.paste(fg, (0, (2304 - fg.height) // 2))
            bg.save(prep)
        else:
            s = max(1296 / img.width, 2304 / img.height)
            img = img.resize((int(img.width * s) + 1, int(img.height * s) + 1), Image.LANCZOS)
            left, top = (img.width - 1296) // 2, (img.height - 2304) // 2
            img.crop((left, top, left + 1296, top + 2304)).save(prep)
        mode, ax, ay = DIRECTIONS[idx % len(DIRECTIONS)]
        if landscape or not parallax:        # one layer, directional zoom towards (ax, ay)
            z = f"'1+0.16*on/{frames}'" if mode == "in" else f"'1.16-0.16*on/{frames}'"
            vf = (f"zoompan=z={z}:x='(iw-iw/zoom)*{ax}':y='(ih-ih/zoom)*{ay}':d={frames}:s={W}x{H}:fps={FPS},{grade},format=yuv420p")
            ffmpeg(["-i", prep.name, "-vf", vf, "-frames:v", str(frames), "-an", "-c:v", "libx264",
                    "-preset", "veryfast", "-crf", "19", out.name], workdir)
        else:                                # 2.5D parallax: soft-blurred background drifts slowly, the centre layer moves faster
            base = Image.open(prep).convert("RGB")
            bgp = workdir / f"pbg_{idx:02d}.png"
            Image.eval(base.filter(ImageFilter.GaussianBlur(10)), lambda v: int(v * 0.8)).save(bgp)
            mask = Image.new("L", base.size, 0)
            ImageDraw.Draw(mask).ellipse([base.width * 0.12, base.height * 0.2, base.width * 0.88, base.height * 0.8], fill=255)
            fgp = workdir / f"pfg_{idx:02d}.png"
            fg = base.convert("RGBA")
            fg.putalpha(mask.filter(ImageFilter.GaussianBlur(120)))
            fg.save(fgp)
            zb = f"'1+0.06*on/{frames}'" if mode == "in" else f"'1.06-0.06*on/{frames}'"
            zf = f"'1+0.2*on/{frames}'" if mode == "in" else f"'1.2-0.2*on/{frames}'"
            g = (f"[0:v]zoompan=z={zb}:x='(iw-iw/zoom)*{1 - ax}':y='(ih-ih/zoom)*{ay}':d={frames}:s={W}x{H}:fps={FPS}[b];"
                 f"[1:v]format=rgba,zoompan=z={zf}:x='(iw-iw/zoom)*{ax}':y='(ih-ih/zoom)*{ay}':d={frames}:s={W}x{H}:fps={FPS}[f];"
                 f"[b][f]overlay=format=auto,{grade},format=yuv420p")
            ffmpeg(["-i", bgp.name, "-i", fgp.name, "-filter_complex", g, "-frames:v", str(frames), "-an", "-c:v", "libx264",
                    "-preset", "veryfast", "-crf", "19", out.name], workdir)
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
        last = beats.pop()
        beats[-1] += " " + last
    return beats or [text]


def plan_beats(text: str, dur: float, max_cut: float = 2.6, min_dur: float = 1.1) -> tuple[list[str], list[float]]:
    """Split a scene so that NO shot is longer than max_cut seconds: shrink the words-per-shot until every shot fits."""
    best = None
    for mw in range(8, 2, -1):
        beats = split_beats(text, mw)
        durs = beat_durations(beats, dur, min_dur)
        best = (beats, durs)
        if max(durs) <= max_cut:
            break
    return best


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
    """Modern mesh-gradient motion: two soft light sources drifting on Lissajous paths over a deep base,
    fine grid, film grain. Calm and premium instead of busy. No network, no assets."""
    import random
    rng = random.Random(seed)
    bg1, bg2, ac = _rgb(theme["bg1"]), _rgb(theme["bg2"]), _rgb(theme["accent"])
    ph = [rng.uniform(0, 6.28) for _ in range(4)]
    f1, f2 = rng.uniform(0.35, 0.6), rng.uniform(0.25, 0.5)
    def chan(i):
        base = f"{bg1[i]}+({bg2[i]}-{bg1[i]})*Y/H"
        g1 = f"{ac[i] * 0.9:.0f}*exp(-((X-W*(0.5+0.32*sin(T*{f1:.2f}+{ph[0]:.2f})))^2+(Y-H*(0.38+0.22*sin(T*{f2:.2f}+{ph[1]:.2f})))^2)/(W*W*0.11))"
        g2 = f"{min(255, bg2[i] * 2.2 + 25):.0f}*exp(-((X-W*(0.5+0.35*cos(T*{f2:.2f}+{ph[2]:.2f})))^2+(Y-H*(0.72+0.18*cos(T*{f1:.2f}+{ph[3]:.2f})))^2)/(W*W*0.16))"
        return f"clip({base}+{g1}+{g2},0,255)"
    src = f"color=c=black:s=108x192:r={FPS}:d={dur:.3f},format=gbrp,geq=r='{chan(0)}':g='{chan(1)}':b='{chan(2)}'"
    vf = (f"scale={W}:{H}:flags=bicubic,format=yuv420p,{grade},format=yuv420p")
    out = workdir / name
    ffmpeg(["-f", "lavfi", "-i", src, "-vf", vf, "-t", f"{dur:.3f}", "-an", "-c:v", "libx264", "-preset", "veryfast",
            "-crf", "17", out.name], workdir)
    return out


VOICE_CHAIN = ("highpass=f=75,acompressor=threshold=0.1:ratio=3:attack=8:release=120:makeup=2,"
               "equalizer=f=3200:t=q:w=1.2:g=2.5,alimiter=limit=0.92")


def make_sfx(cuts: list[float], total: float, workdir: Path) -> Path:
    """Subtle procedural whoosh into every scene change (no sound assets needed)."""
    out = workdir / "sfx.wav"
    if not cuts:
        ffmpeg(["-f", "lavfi", "-i", f"anullsrc=r=44100:cl=mono", "-t", f"{total:.3f}", str(out.name)], workdir)
        return out
    ffmpeg(["-f", "lavfi", "-i", "anoisesrc=d=0.5:c=pink:a=0.6:r=44100",
            "-af", "highpass=f=250,lowpass=f=7000,afade=t=in:d=0.2,afade=t=out:st=0.2:d=0.3,volume=0.5", "whoosh.wav"], workdir)
    n = len(cuts)
    delays = [max(0, int((c - 0.3) * 1000)) for c in cuts]
    if n == 1:
        g = f"[0:a]adelay={delays[0]}|{delays[0]},apad=whole_dur={total:.3f}[o]"
    else:
        g = (f"[0:a]asplit={n}" + "".join(f"[s{i}]" for i in range(n)) + ";" +
             "".join(f"[s{i}]adelay={d}|{d}[d{i}];" for i, d in enumerate(delays)) +
             "".join(f"[d{i}]" for i in range(n)) + f"amix=inputs={n}:normalize=0:dropout_transition=0,apad=whole_dur={total:.3f}[o]")
    ffmpeg(["-i", "whoosh.wav", "-filter_complex", g, "-map", "[o]", "-t", f"{total:.3f}", "-ar", "44100", "-ac", "1", out.name], workdir)
    return out


def render(scenes: list[dict], theme: dict, tts_cfg: dict, workdir: Path, out: Path,
           hook: str | None = None, music: Path | None = None, quality: dict | None = None) -> dict:
    """scenes: [{text, asset:{path,kind}}]. Returns {path, duration, words}."""
    workdir.mkdir(parents=True, exist_ok=True)
    grade = "eq=contrast=1.08:saturation=1.05:brightness=-0.03,vignette=PI/4.5"
    max_cut = float((quality or {}).get("max_sec_per_cut", 2.6))
    clips, wavs, words, t, k, cuts, shots, quiet = [], [], [], 0.0, 0, [], [], []
    for i, sc in enumerate(scenes):
        wav = workdir / f"voice_{i:02d}.wav"
        pad = 0.0 if i == len(scenes) - 1 else 0.08            # no dead air at the end: the loop restarts instantly
        dur = tts.synth(sc["text"], wav, tts_cfg, pad)
        words += tts.word_timings(sc["text"], t, dur, pad)
        beats, bdurs = plan_beats(sc["text"], dur, max_cut)
        pool = sc.get("assets") or [sc["asset"]]
        if all(a["kind"] == "graphic" for a in pool):
            quiet.append((t, t + dur))
        at = 0.0
        for b, bd in zip(beats, bdurs):
            a = pool[k % len(pool)]
            clips.append(scene_clip(a, k, bd, workdir, grade, theme, t0=at, scene_dur=dur))
            at += bd
            shots.append((bd, a["kind"]))
            k += 1
        wavs.append(wav)
        t += dur
        cuts.append(t)
    total = t
    sfx = make_sfx(cuts[:-1], total, workdir)
    (workdir / "clips.txt").write_text("".join(f"file '{c.name}'\n" for c in clips))
    (workdir / "voice.txt").write_text("".join(f"file '{w.name}'\n" for w in wavs))
    ffmpeg(["-f", "concat", "-safe", "0", "-i", "clips.txt", "-c", "copy", "video_raw.mp4"], workdir)
    ffmpeg(["-f", "concat", "-safe", "0", "-i", "voice.txt", "-c", "copy", "voice.wav"], workdir)
    brand_overlay(theme, workdir / "brand.png")
    (workdir / "subs.ass").write_text(captions.build(words, theme, hook=hook, quiet=quiet), encoding="utf-8")
    # Windows: absolute paths (drive colon, non-ASCII user names) break libass/filtergraph escaping;
    # copy fonts next to subs.ass and use a relative dir (ffmpeg runs with cwd=workdir).
    shutil.copytree(fonts_dir(theme), workdir / "fonts", dirs_exist_ok=True)
    fonts = ":fontsdir=fonts"
    acc = theme["accent"].lstrip("#")
    inputs = ["-i", "video_raw.mp4", "-i", "brand.png", "-f", "lavfi", "-i", f"color=c=0x{acc}:s={W}x12:r={FPS}", "-i", "voice.wav", "-i", sfx.name]
    vgraph = (f"[0:v][1:v]overlay=0:0[a];[a][2:v]overlay=x='-w+w*t/{total:.3f}':y=0:shortest=1[b];"
              f"[b]ass=subs.ass{fonts},noise=alls=2:allf=t[v]")
    if music:
        inputs += ["-stream_loop", "-1", "-i", str(music)]
        agraph = (f"[3:a]{VOICE_CHAIN},asplit=2[vo][vs];[4:a]volume=0.55[sx];[5:a]volume=0.5[m];"
                  "[m][vs]sidechaincompress=threshold=0.04:ratio=10:attack=20:release=400[md];"
                  "[vo][sx][md]amix=inputs=3:weights=1 1 0.35:duration=first:normalize=0,loudnorm=I=-14:TP=-1.5:LRA=11[aud]")
    else:
        agraph = (f"[3:a]{VOICE_CHAIN}[vo];[4:a]volume=0.55[sx];"
                  "[vo][sx]amix=inputs=2:weights=1 1:duration=first:normalize=0,loudnorm=I=-14:TP=-1.5:LRA=11[aud]")
    ffmpeg([*inputs, "-filter_complex", f"{vgraph};{agraph}", "-map", "[v]", "-map", "[aud]", "-t", f"{total:.3f}",
            "-c:v", "libx264", "-preset", "medium", "-crf", "20", "-maxrate", "10M", "-bufsize", "20M", "-pix_fmt", "yuv420p", "-r", str(FPS),
            "-c:a", "aac", "-b:a", "192k", "-ar", "44100", "-movflags", "+faststart", str(out.resolve())], workdir)
    nwords = sum(len(sc["text"].split()) for sc in scenes)
    report = {"cuts": len(shots), "avg_sec_per_cut": round(total / len(shots), 2), "max_sec_per_cut": round(max(d for d, _ in shots), 2),
              "plain_pct": round(100 * sum(d for d, kd in shots if kd == "motion") / total, 1),
              "wpm": round(nwords / total * 60), "words": nwords, "duration": round(total, 2)}
    return {"path": out, "duration": total, "words": words, "raw": workdir / "video_raw.mp4", "scene_ends": [round(c / total, 4) for c in cuts],
            "report": report}
