from __future__ import annotations

import json
from pathlib import Path

DEFAULTS = {
    "lang": "tr",
    "niche": "",
    "topics": [],
    "dimensions": {
        "hook": ["question", "mistake", "contrarian", "story", "challenge", "cold_open", "stakes", "myth_bust"],
        "length": ["15-25", "25-40", "40-60"],
        "post_hour": [8, 12, 18, 21],
        "title_style": ["curiosity", "number", "direct"],
    },
    "max_posts_per_day": 2,
    "novelty_threshold": 0.6,
    "half_life": 40,
    "explore_slots": 1,
    "weights": {"stayed": 0.25, "avg_view": 0.25, "shares": 0.15, "subs": 0.15, "views": 0.20},
    # ASSUMPTIONS, not facts. Replace with your own Studio numbers.
    "rpm_usd": 0.04,
    "usd_try": 40.0,
    "goal_try": 10_000_000,
    "writer_cmd": [],
}


class ConfigError(Exception):
    pass


def path(root: Path) -> Path:
    return Path(root) / "config.json"


def load(root: Path) -> dict:
    p = path(root)
    if not p.exists():
        raise ConfigError(f"No workspace at {root}. Run: ytgrowth init --topics a,b,c")
    user = json.loads(p.read_text(encoding="utf-8"))
    cfg = json.loads(json.dumps(DEFAULTS))
    for k, v in user.items():
        if isinstance(v, dict) and isinstance(cfg.get(k), dict):
            cfg[k].update(v)
        else:
            cfg[k] = v
    if not cfg["topics"]:
        raise ConfigError("config.json has no topics.")
    cfg["dimensions"]["topic"] = list(cfg["topics"])
    return cfg


def save(root: Path, cfg: dict) -> None:
    root = Path(root)
    root.mkdir(parents=True, exist_ok=True)
    out = {k: v for k, v in cfg.items()}
    out["dimensions"] = {k: v for k, v in cfg["dimensions"].items() if k != "topic"}
    path(root).write_text(json.dumps(out, indent=2, ensure_ascii=False), encoding="utf-8")
