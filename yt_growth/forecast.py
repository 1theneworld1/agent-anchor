"""Revenue reality check and projection. RPM / FX are assumptions in config."""
from __future__ import annotations

import datetime as dt


def required_views(goal_try: float, rpm_usd: float, usd_try: float) -> float:
    return goal_try / usd_try / rpm_usd * 1000.0


def days_to_goal(rev_per_day: float, daily_growth: float, goal: float, cap_days: int = 3650):
    total, d, r = 0.0, 0, rev_per_day
    if r <= 0:
        return None
    while total < goal and d < cap_days:
        total += r
        r *= daily_growth
        d += 1
    return d if total >= goal else None


def project(store, cfg, today: dt.date | None = None) -> dict:
    today = today or dt.date.today()
    rows = [r for r in store.latest_metrics() if r.get("published_at") and r.get("views") is not None]
    def in_window(r, a, b):
        d = dt.date.fromisoformat(r["published_at"][:10])
        return a <= (today - d).days < b
    recent = sum(r["views"] for r in rows if in_window(r, 0, 14))
    prior = sum(r["views"] for r in rows if in_window(r, 14, 28))
    vpd = recent / 14.0
    growth_14 = (recent / prior) if prior > 0 else 1.0
    growth_14 = max(0.5, min(growth_14, 2.0))
    daily_growth = growth_14 ** (1 / 14.0)
    real_rev = sum((r.get("revenue_usd") or 0) + (r.get("other_revenue_usd") or 0)
                   for r in rows if in_window(r, 0, 14)) / 14.0
    rev_usd_pd = real_rev if real_rev > 0 else vpd * cfg["rpm_usd"] / 1000.0
    goal_usd = cfg["goal_try"] / cfg["usd_try"]
    need = required_views(cfg["goal_try"], cfg["rpm_usd"], cfg["usd_try"])
    return {
        "views_per_day": vpd, "growth_per_14d": growth_14, "revenue_usd_per_day": rev_usd_pd,
        "revenue_source": "actual" if real_rev > 0 else f"estimated at rpm_usd={cfg['rpm_usd']}",
        "goal_try": cfg["goal_try"], "goal_usd": goal_usd,
        "total_views_needed_at_rpm": need,
        "days_flat": days_to_goal(rev_usd_pd, 1.0, goal_usd),
        "days_trend": days_to_goal(rev_usd_pd, daily_growth, goal_usd),
        "views_per_day_for_12_months": need / 365.0,
    }


def render(p: dict, cfg: dict) -> str:
    f = lambda d: "never (>10 years)" if d is None else f"{d} days (~{d / 30:.1f} months)"
    return "\n".join([
        f"Goal: {p['goal_try']:,.0f} TRY = {p['goal_usd']:,.0f} USD (usd_try={cfg['usd_try']}, ASSUMPTION)",
        f"Last 14d: {p['views_per_day']:,.0f} views/day, revenue/day ${p['revenue_usd_per_day']:.2f} [{p['revenue_source']}]",
        f"Trend (14d growth x{p['growth_per_14d']:.2f}, capped 0.5-2.0)",
        f"  flat:  {f(p['days_flat'])}",
        f"  trend: {f(p['days_trend'])}",
        f"At Shorts RPM ${cfg['rpm_usd']} you need {p['total_views_needed_at_rpm']:,.0f} total views "
        f"= {p['views_per_day_for_12_months']:,.0f} views/day for a year.",
        "Reality check: if that is out of reach, Shorts ad revenue alone will not get you there. Use Shorts as the",
        "top of the funnel (subs, long-form, sponsors, affiliate, own product) and log those under other_revenue_usd.",
    ])
