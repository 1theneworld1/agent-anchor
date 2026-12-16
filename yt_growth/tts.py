"""Free text-to-speech backends. Output is always 44.1 kHz mono WAV + exact duration."""
from __future__ import annotations

import shutil
import subprocess
from pathlib import Path


class TTSError(Exception):
    pass


def _run(cmd, **kw):
    r = subprocess.run(cmd, capture_output=True, text=True, **kw)
    if r.returncode != 0:
        raise TTSError(f"{cmd[0]} failed: {r.stderr[-400:]}")
    return r


def duration(path: Path) -> float:
    r = _run(["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", str(path)])
    return float(r.stdout.strip())


def _normalize(src: Path, out: Path, pad: float = 0.08):
    _run(["ffmpeg", "-y", "-loglevel", "error", "-i", str(src), "-ar", "44100", "-ac", "1",
          "-af", f"silenceremove=start_periods=1:start_threshold=-48dB:start_silence=0.03,apad=pad_dur={pad}", str(out)])


def synth(text: str, out_wav: Path, cfg: dict, pad: float = 0.08) -> float:
    """Synthesize one scene. cfg = channel['tts']. Returns duration in seconds."""
    backend = cfg.get("backend", "piper")
    raw = out_wav.with_name(out_wav.stem + "_raw")
    if backend == "piper":
        if not cfg.get("model"):
            raise TTSError("tts.model (.onnx voice file) is not set for Piper")
        raw = raw.with_suffix(".wav")
        subprocess.run([cfg.get("bin", "piper"), "--model", cfg["model"], "--length_scale", f"{1 / cfg.get('speed', 1.0):.3f}",
                        "--output_file", str(raw)],
                       input=text, text=True, capture_output=True, check=True)
    elif backend == "edge":  # pip install edge-tts (unofficial free service; fine for personal use, may change)
        raw = raw.with_suffix(".mp3")
        _run(["edge-tts", "--voice", cfg.get("voice", "tr-TR-AhmetNeural"), "--text", text, "--rate", f"{round((cfg.get('speed', 1.0) - 1) * 100):+d}%", "--write-media", str(raw)])
    elif backend == "espeak":
        raw = raw.with_suffix(".wav")
        exe = shutil.which("espeak-ng") or shutil.which("espeak")
        if not exe:
            raise TTSError("espeak-ng not installed")
        _run([exe, "-v", cfg.get("voice", "tr"), "-s", str(int(175 * cfg.get("speed", 1.0))), "-w", str(raw), text])
    elif backend == "silent":  # tests only: a quiet tone sized to the text
        raw = raw.with_suffix(".wav")
        secs = max(1.2, len(text.split()) / 2.6)
        _run(["ffmpeg", "-y", "-loglevel", "error", "-f", "lavfi", "-i", f"sine=f=170:d={secs:.2f}",
              "-af", "volume=0.15", str(raw)])
    else:
        raise TTSError(f"unknown tts backend {backend}")
    _normalize(raw, out_wav, pad)
    raw.unlink(missing_ok=True)
    return duration(out_wav)


def word_timings(text: str, start: float, dur: float, pad: float = 0.08) -> list[tuple[str, float, float]]:
    """Proportional word timing inside a scene (TTS engines rarely expose alignments)."""
    words = text.split()
    if not words:
        return []
    weights = [len(w) + (5 if w[-1] in ".,;:!?…" else 0) + 1 for w in words]
    total, t, out = sum(weights), start, []
    span = max(dur - pad, 0.3)
    for w, wt in zip(words, weights):
        d = span * wt / total
        out.append((w, t, t + d))
        t += d
    return out
