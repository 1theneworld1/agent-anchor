"""Turn raw Studio metrics into a single reward in [0, 1].

Shorts revenue is pooled and noisy, so the learning signal is engagement
quality (hook hold, retention, shares, subscribers, relative reach). Revenue is
stored and used for forecasting, not for steering.
"""
from __future__ import annotations

import math
import statistics

FIELDS = ("views", "impressions", "stayed_pct", "avg_view_pct", "likes", "comments",
          "shares", "subs", "revenue_usd", "other_revenue_usd")


def _clamp(x: float, lo: float = 0.0, hi: float = 1.0) -> float:
    return max(lo, min(hi, x))


def _sat(x: float, k: float) -> float:
    return 1.0 - math.exp(-max(x, 0.0) / k)


def components(m: dict, median_views: float) -> dict:
    views = m.get("views")
    out: dict[str, float] = {}
    if m.get("stayed_pct") is not None:
        out["stayed"] = _clamp(m["stayed_pct"] / 100.0)
    if m.get("avg_view_pct") is not None:
        out["avg_view"] = _clamp(m["avg_view_pct"] / 100.0, 0.0, 1.2) / 1.2
    if views:
        if m.get("shares") is not None:
            out["shares"] = _sat(m["shares"] / views, 0.005)
        if m.get("subs") is not None:
            out["subs"] = _sat(m["subs"] / views * 1000.0, 2.0)
        if median_views > 0:
            out["views"] = 1.0 / (1.0 + math.exp(-math.log(views / median_views)))
    elif views == 0:
        out["views"] = 0.0
    return out


def reward(m: dict, median_views: float, weights: dict) -> float | None:
    comps = components(m, median_views)
    wsum = sum(weights[k] for k in comps if k in weights)
    if not comps or wsum <= 0:
        return None
    return sum(weights[k] * v for k, v in comps.items() if k in weights) / wsum


def median_views(metrics: list[dict]) -> float:
    vs = [m["views"] for m in metrics if m.get("views")]
    return statistics.median(vs) if vs else 0.0


def diagnose(m: dict, median: float) -> list[str]:
    """Rule-of-thumb diagnosis. Thresholds are heuristics, not YouTube rules."""
    tips = []
    stayed, avg, views = m.get("stayed_pct"), m.get("avg_view_pct"), m.get("views") or 0
    if stayed is not None and stayed < 60:
        tips.append("HOOK: under 60% stayed to watch. Rewrite the first 2 seconds, show the payoff first.")
    if stayed is not None and avg is not None and stayed >= 70 and avg < 55:
        tips.append("PACING: good hook, viewers leave mid-video. Cut 20-30% or add a pattern break at 40%.")
    if avg is not None and avg >= 80 and views:
        sr = (m.get("shares") or 0) / views
        if sr < 0.002:
            tips.append("SHAREABILITY: retention is high but few shares. Add a line people want to send to someone.")
    if median and views and views < 0.3 * median:
        tips.append("REACH: far below your median. Test topic/title; check whether the topic is saturated.")
    if not tips:
        tips.append("No obvious weakness. Keep as a reference sample.")
    return tips
