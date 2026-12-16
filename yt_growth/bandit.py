"""Factored Thompson sampling with time decay (non-stationary world)."""
from __future__ import annotations

import random
from typing import Callable, Iterable


def weighted_stats(obs: list[dict], keyfn: Callable[[dict], Iterable], half_life: float) -> dict:
    """key -> [alpha, beta, n]. obs must be ordered oldest -> newest.

    Rewards in [0,1] are treated as fractional successes. Older observations
    are discounted by 0.5 ** (age / half_life) so the engine tracks drift
    (algorithm changes, audience fatigue, seasonality).
    """
    stats: dict = {}
    n = len(obs)
    for rank, o in enumerate(obs):
        w = 0.5 ** ((n - 1 - rank) / half_life)
        for key in keyfn(o):
            s = stats.setdefault(key, [1.0, 1.0, 0])
            s[0] += w * o["reward"]
            s[1] += w * (1.0 - o["reward"])
            s[2] += 1
    return stats


def build(obs: list[dict], dims: dict, half_life: float) -> dict:
    stats = weighted_stats(obs, lambda o: o["arms"].items(), half_life)
    return {d: {v: stats.get((d, v), [1.0, 1.0, 0]) for v in vals} for d, vals in dims.items()}


def pick(candidates: dict, rng: random.Random) -> object:
    """candidates: value -> [a, b, n]. Returns the Thompson-sampled winner."""
    return max(candidates, key=lambda v: rng.betavariate(candidates[v][0], candidates[v][1]))


def sample_arms(post: dict, rng: random.Random, flatten: tuple = ()) -> dict:
    arms = {}
    for d, cands in post.items():
        if d in flatten:
            arms[d] = rng.choice(list(cands))
        else:
            arms[d] = pick(cands, rng)
    return arms


def random_arms(dims: dict, rng: random.Random) -> dict:
    return {d: rng.choice(vals) for d, vals in dims.items()}


def mean(stat: list) -> float:
    return stat[0] / (stat[0] + stat[1])
