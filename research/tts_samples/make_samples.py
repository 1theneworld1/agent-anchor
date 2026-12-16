"""Writes the same Turkish text at three speeds (edge-tts, tr-TR-AhmetNeural) so they can be compared by ear."""
import sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from yt_growth import tts

TEXT = ("Quibi tam 1,75 milyar dolar topladı. Peki bu dev bütçe neden sekiz ayda battı? "
        "Liderler gençler için on dakikalık kısa bölümler hazırladı, ama izleyici mobilde bunu istemedi. "
        "Sonunda Aralık 2020'de kapandılar ve içerikleri 100 milyon dolardan azına sattılar.")
out = Path(__file__).parent
for sp in (1.0, 1.15, 1.25):
    f = out / f"ahmet_hiz_{sp:.2f}.wav"
    d = tts.synth(TEXT, f, {"backend": "edge", "voice": "tr-TR-AhmetNeural", "speed": sp}, 0.0)
    print(f.name, f"{d:.1f}s", round(len(TEXT.split()) / d * 60), "kelime/dk")
