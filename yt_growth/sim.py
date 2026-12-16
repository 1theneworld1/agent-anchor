"""Synthetic channel: verifies the learning loop actually learns (and tracks drift)."""
from __future__ import annotations

import datetime as dt
import json
import math
import random
import tempfile
from pathlib import Path

from . import bandit, config, db, hooks, planner


def true_quality(truth: dict, arms: dict, tmpl_bonus: float, noise: float, rng) -> float:
    logit = sum(truth[d].get(v, 0.0) for d, v in arms.items()) + tmpl_bonus + rng.gauss(0, noise)
    return 1.0 / (1.0 + math.exp(-logit))


def make_truth(cfg: dict, rng: random.Random) -> dict:
    truth = {d: {v: rng.gauss(0, 0.25) for v in vals} for d, vals in cfg["dimensions"].items()}
    for d in ("hook", "topic", "length", "post_hour", "title_style"):
        best = rng.choice(list(truth[d]))
        truth[d][best] += 0.9      # one clearly better arm per dimension
        mu = sum(truth[d].values()) / len(truth[d])
        truth[d] = {v: x - mu for v, x in truth[d].items()}  # center: a random arm is ~average
    return truth


def metrics_from_quality(q: float, rng: random.Random) -> dict:
    views = 1000 * math.exp(3.0 * (q - 0.5) + rng.gauss(0, 0.3))
    j = lambda x: max(0.0, min(100.0, x + rng.gauss(0, 3)))
    return {"views": views, "impressions": views * 8, "stayed_pct": j(35 + 55 * q),
            "avg_view_pct": j(30 + 60 * q), "shares": views * 0.012 * q, "subs": views * 0.003 * q,
            "likes": views * 0.05 * q}


def run(cfg: dict, videos: int, seed: int, adaptive: bool = True, drift_at: int | None = None,
        batch: int = 3, workdir: Path | None = None) -> list[float]:
    """Returns the true quality of every produced video, in order."""
    rng = random.Random(seed)
    truth = make_truth(cfg, random.Random(seed + 1))
    tmp = None if workdir else tempfile.TemporaryDirectory()
    root = Path(workdir or tmp.name)
    store = db.Store(root)
    hooks.seed(store, cfg["lang"], cfg["dimensions"]["hook"])
    tbonus = {t["id"]: rng.gauss(0, 0.3) for t in store.templates()}
    qualities: list[float] = []
    now = dt.datetime(2026, 1, 1, 6, 0)
    cfg = dict(cfg, max_posts_per_day=50, novelty_threshold=0.99)
    produced, drifted = 0, False
    while produced < videos:
        if drift_at is not None and produced >= drift_at and not drifted:
            truth, drifted = make_truth(cfg, random.Random(seed + 99)), True
        n = min(batch, videos - produced)
        briefs = planner.plan_batch(store, cfg, n, rng, now)
        for b in briefs:
            arms = b["arms"]
            if not adaptive:
                arms = bandit.random_arms(cfg["dimensions"], rng)
                b["arms"] = arms
                store.db.execute("UPDATE briefs SET arms=? WHERE id=?", (json.dumps(arms), b["id"]))
            q = true_quality(truth, arms, tbonus.get(b["template_id"], 0.0), 0.35, rng)
            qualities.append(q)
            store.publish(b["id"], f"sim{b['id']}", now.isoformat())
            store.add_metric(b["id"], now.isoformat(), metrics_from_quality(q, rng))
        # self-improvement step between batches
        obs = planner.observations(store, cfg)
        if adaptive:
            hooks.evolve(store, planner._template_stats(obs, cfg))
            for t in store.templates():
                tbonus.setdefault(t["id"], rng.gauss(0, 0.3))
        produced += len(briefs)
        if not briefs:
            break
        now += dt.timedelta(days=1)
    store.close()
    if tmp:
        tmp.cleanup()
    return qualities
