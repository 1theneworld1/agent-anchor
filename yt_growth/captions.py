"""ASS captions: chunked, active word highlighted and slightly enlarged (Shorts style)."""
from __future__ import annotations


def _ass_color(hex_rgb: str, alpha: int = 0) -> str:
    h = hex_rgb.lstrip("#")
    r, g, b = h[0:2], h[2:4], h[4:6]
    return f"&H{alpha:02X}{b}{g}{r}".upper()


def _t(sec: float) -> str:
    cs = int(round(sec * 100))
    return f"{cs // 360000}:{cs // 6000 % 60:02d}:{cs // 100 % 60:02d}.{cs % 100:02d}"


def _esc(w: str) -> str:
    return w.replace("{", "(").replace("}", ")").replace("\\", "")


def build(words: list[tuple[str, float, float]], theme: dict, hook: str | None = None,
          hook_secs: float = 2.4, chunk: int = 3, margin_v: int = 600) -> str:
    font, accent = theme["font"], _ass_color(theme["accent"])
    white, black = _ass_color("#FFFFFF"), _ass_color("#000000")
    out = [
        "[Script Info]", "ScriptType: v4.00+", "PlayResX: 1080", "PlayResY: 1920", "WrapStyle: 0", "",
        "[V4+ Styles]",
        "Format: Name,Fontname,Fontsize,PrimaryColour,SecondaryColour,OutlineColour,BackColour,Bold,Italic,"
        "Underline,StrikeOut,ScaleX,ScaleY,Spacing,Angle,BorderStyle,Outline,Shadow,Alignment,MarginL,MarginR,MarginV,Encoding",
        f"Style: Cap,{font},84,{white},{white},{black},&H64000000,-1,0,0,0,100,100,0,0,1,7,3,2,70,70,{margin_v},1",
        f"Style: Hook,{font},92,{white},{white},{black},&H64000000,-1,0,0,0,100,100,0,0,1,8,3,8,70,70,260,1",
        "", "[Events]", "Format: Layer,Start,End,Style,Name,MarginL,MarginR,MarginV,Effect,Text",
    ]
    if hook:
        text = _esc(hook.strip())
        out.append(f"Dialogue: 1,{_t(0.0)},{_t(hook_secs)},Hook,,0,0,0,,{{\\fad(180,260)\\1c{accent}}}{text}")
    for i in range(0, len(words), chunk):
        group = words[i:i + chunk]
        for j, (w, s, e) in enumerate(group):
            end = group[j + 1][1] if j + 1 < len(group) else e
            parts = []
            for k, (gw, _, _) in enumerate(group):
                gw = _esc(gw).upper() if len(gw) < 40 else _esc(gw)
                if k == j:
                    parts.append(f"{{\\1c{accent}\\fscx112\\fscy112}}{gw}{{\\1c{white}\\fscx100\\fscy100}}")
                else:
                    parts.append(gw)
            out.append(f"Dialogue: 0,{_t(s)},{_t(max(end, s + 0.05))},Cap,,0,0,0,,{' '.join(parts)}")
    return "\n".join(out) + "\n"
