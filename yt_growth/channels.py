"""Multi-channel registry. Each channel gets its own workspace (own bandit, own DB)."""
from __future__ import annotations

import json
import re
from pathlib import Path

from . import config, db, hooks

THEME_DEFAULT = {"accent": "#FF3B30", "bg1": "#0B0F1A", "bg2": "#1D2B4F", "font": "Inter Black",
                 "fontsdir": "", "font_file": "", "brand_tag": ""}
CHANNEL_DEFAULTS = {
    "enabled": True, "name": "", "slug": "", "niche": "", "lang": "tr", "topics": [],
    "theme": THEME_DEFAULT,
    "tts": {"backend": "piper", "model": "", "voice": "tr-TR-AhmetNeural", "bin": "piper", "speed": 1.08},
    "llm": {"provider": "ollama", "model": "llama3.1", "url": "http://localhost:11434", "command": []},
    "assets": {"pexels_key_env": "PEXELS_API_KEY", "music_dir": "",
              "use_wikimedia": True, "use_article_images": True, "use_openverse": True, "use_nasa": True,
              "image_gen": {"enabled": True, "model": "gemini-3.1-flash-lite-image", "image_size": "1K",
                            "per_scene": 2, "per_scene_max": 2, "max_per_video": 4, "max_per_day": 48, "max_usd_per_video": 0.55,
                            "max_wait_sec": 60, "key_env": "GEMINI_API_KEY"}},
    # Targets from research/brand-autopsy/style_targets.json. A video that misses the gate is not put in the production queue.
    "quality": {"max_sec_per_cut": 2.6, "target_wpm": 128, "wpm_min": 115, "wpm_max": 180, "min_tts_speed": 1.15, "max_tts_speed": 1.25, "max_plain_pct": 10,
                "min_sec": 25, "max_sec": 45, "max_retries": 2, "scene_types": True, "max_illustration_scenes": 3, "min_graphic_types": 3,
                "critic": {"enabled": True, "model": "gemini-flash-latest", "min_overall": 6.0, "min_each": 4.0, "min_story": 5.0}},
    "upload": {"client_secret": "", "utc_offset_hours": 3, "privacy_when_unaudited": "private",
               "synthetic_disclosure": True, "category_id": "27", "max_per_day": 6},
    "research_lang": "en", "subjects": {},
    "max_posts_per_day": 2, "length_buckets": ["15-25", "25-40"],
}


def slugify(name: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")


def _merge(base: dict, over: dict) -> dict:
    out = json.loads(json.dumps(base))
    for k, v in over.items():
        out[k] = _merge(out[k], v) if isinstance(v, dict) and isinstance(out.get(k), dict) else v
    return out


def load_all(root: Path) -> list[dict]:
    p = Path(root) / "channels.json"
    if not p.exists():
        raise config.ConfigError(f"{p} not found. Copy examples/channels.example.json there and edit it.")
    chans = []
    for raw in json.loads(p.read_text(encoding="utf-8")):
        ch = _merge(CHANNEL_DEFAULTS, raw)
        ch["slug"] = ch["slug"] or slugify(ch["name"])
        chans.append(ch)
    return chans


def workspace(root: Path, ch: dict) -> Path:
    """Create/refresh the channel's workspace (config + seeded hook templates)."""
    ws = Path(root) / ch["slug"]
    cfg_path = config.path(ws)
    cfg = json.loads(json.dumps(config.DEFAULTS))
    if cfg_path.exists():
        cfg = json.loads(cfg_path.read_text(encoding="utf-8"))
    cfg.update(lang=ch["lang"], niche=ch["niche"], topics=ch["topics"], max_posts_per_day=ch["max_posts_per_day"])
    cfg.setdefault("dimensions", {})["length"] = ch["length_buckets"]
    config.save(ws, {**config.DEFAULTS, **cfg})
    store = db.Store(ws)
    hooks.seed(store, ch["lang"], config.DEFAULTS["dimensions"]["hook"])
    store.close()
    return ws
