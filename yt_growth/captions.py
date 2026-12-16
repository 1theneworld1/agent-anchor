"""ASS captions: chunked, active word highlighted and slightly enlarged (Shorts style)."""
from __future__ import annotations

import re


def _ass_color(hex_rgb: str, alpha: int = 0) -> str:
    h = hex_rgb.lstrip("#")
    r, g, b = h[0:2], h[2:4], h[4:6]
    return f"&H{alpha:02X}{b}{g}{r}".upper()


def _t(sec: float) -> str:
    cs = int(round(sec * 100))
    return f"{cs // 360000}:{cs // 6000 % 60:02d}:{cs // 100 % 60:02d}.{cs % 100:02d}"


def upper(text: str, lang: str | None) -> str:
    """str.upper() turns i into I; Turkish needs i -> İ and ı -> I."""
    return text.replace("i", "İ").replace("ı", "I").upper() if lang == "tr" else text.upper()


def _esc(w: str) -> str:
    return w.replace("{", "(").replace("}", ")").replace("\\", "")


def build(words: list[tuple[str, float, float]], theme: dict, hook: str | None = None,
          hook_secs: float = 2.4, chunk: int = 3, margin_v: int = 600,
          quiet: list[tuple[float, float]] | None = None) -> str:
    font, accent = theme["font"], _ass_color(theme["accent"])
    white, black = _ass_color("#FFFFFF"), _ass_color("#000000")
    out = [
        "[Script Info]", "ScriptType: v4.00+", "PlayResX: 1080", "PlayResY: 1920", "WrapStyle: 0", "",
        "[V4+ Styles]",
        "Format: Name,Fontname,Fontsize,PrimaryColour,SecondaryColour,OutlineColour,BackColour,Bold,Italic,"
        "Underline,StrikeOut,ScaleX,ScaleY,Spacing,Angle,BorderStyle,Outline,Shadow,Alignment,MarginL,MarginR,MarginV,Encoding",
        f"Style: Cap,{font},84,{white},{white},{black},&H64000000,-1,0,0,0,100,100,0,0,1,7,3,2,70,70,{margin_v},1",
        f"Style: Stat,{font},190,{accent},{accent},{black},&H64000000,-1,0,0,0,100,100,0,0,1,9,4,8,70,70,520,1",
        f"Style: Hook,{font},92,{white},{white},{black},&H64000000,-1,0,0,0,100,100,0,0,1,8,3,8,70,70,260,1",
        "", "[Events]", "Format: Layer,Start,End,Style,Name,MarginL,MarginR,MarginV,Effect,Text",
    ]
    if hook:
        text = _esc(hook.strip())
        out.append(f"Dialogue: 1,{_t(0.0)},{_t(hook_secs)},Hook,,0,0,0,,{{\\fad(180,260)\\1c{accent}}}{text}")
    for w, s0, _e in words:                       # numbers pop in big the moment they are spoken (not over a motion graphic: it shows them)
        if any(a <= s0 < b for a, b in (quiet or [])):
            continue
        m = re.search(r"\d[\d.,%]*\d%?|\d", w)
        if m and len(re.sub(r"\D", "", m.group())) >= 2:
            out.append(f"Dialogue: 2,{_t(s0)},{_t(s0 + 1.7)},Stat,,0,0,0,,"
                       f"{{\\fad(60,220)\\fscx55\\fscy55\\t(0,170,\\fscx100\\fscy100)}}{_esc(m.group().rstrip('.,'))}")
            out.append(f"Dialogue: 3,{_t(s0 + 0.12)},{_t(s0 + 1.7)},Stat,,0,0,0,,"
                       f"{{\\an8\\pos(540,745)\\p1\\1c{accent}\\bord0\\shad0\\fscx0\\fad(0,220)\\t(0,320,\\fscx100)}}"
                       "m 0 0 l 300 0 300 14 0 14")
    for i in range(0, len(words), chunk):
        group = words[i:i + chunk]
        for j, (w, s, e) in enumerate(group):
            end = group[j + 1][1] if j + 1 < len(group) else e
            parts = []
            for k, (gw, _, _) in enumerate(group):
                gw = upper(_esc(gw), theme.get("lang")) if len(gw) < 40 else _esc(gw)
                if k == j:
                    parts.append(f"{{\\1c{accent}\\fscx112\\fscy112}}{gw}{{\\1c{white}\\fscx100\\fscy100}}")
                else:
                    parts.append(gw)
            out.append(f"Dialogue: 0,{_t(s)},{_t(max(end, s + 0.05))},Cap,,0,0,0,,{' '.join(parts)}")
    return "\n".join(out) + "\n"
