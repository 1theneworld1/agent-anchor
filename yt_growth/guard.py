"""Originality and cadence guard.

YouTube demonetises channels whose output is mass-produced or repetitive.
This guard makes the engine refuse to emit near-duplicate briefs or flood the
channel, which also keeps the experiment data clean.
"""
from __future__ import annotations

import re


def _tokens(text: str) -> set:
    words = re.findall(r"\w+", text.lower())
    return set(words) | {a + " " + b for a, b in zip(words, words[1:])}


def similarity(a: str, b: str) -> float:
    ta, tb = _tokens(a), _tokens(b)
    if not ta or not tb:
        return 0.0
    return len(ta & tb) / len(ta | tb)


def novelty_problems(text: str, recent: list[str], threshold: float) -> list[str]:
    worst = max((similarity(text, r) for r in recent), default=0.0)
    if worst >= threshold:
        return [f"too similar to a recent brief (similarity {worst:.2f} >= {threshold})"]
    return []
