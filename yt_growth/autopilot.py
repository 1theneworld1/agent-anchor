"""The daily loop: harvest metrics -> evolve -> plan -> script -> render -> gate -> upload (scheduled)."""
from __future__ import annotations

import datetime as dt
import json
import random
import shutil
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

from . import analytics, assets, channels, config, db, hooks, llm, planner, render, research, script, upload

MIN_SEC, MAX_SEC = 12.0, 179.0


@dataclass
class Deps:
    """Everything that touches the outside world is injectable (tests use fakes)."""
    http_get: Callable = assets.http_get
    llm_post: Callable = llm.http_post
    token: Callable[[str], str] = upload.access_token
    upload: Callable = upload.upload
    fetch_metrics: Callable = analytics.fetch
    render: Callable = render.render
    extra: dict = field(default_factory=dict)


def _utc(local_iso: str, offset_h: float) -> str:
    t = dt.datetime.fromisoformat(local_iso) - dt.timedelta(hours=offset_h)
    return t.strftime("%Y-%m-%dT%H:%M:%S.000Z")


def pick_subject(ch, cfg, store, area, deps) -> tuple[str, dict] | None:
    used = store.used_subjects()
    cands = [s for s in ch["subjects"].get(area, []) if s not in used]
    if not cands:
        try:
            cands = script.propose_subjects(ch, area, used, post=deps.llm_post)
        except llm.LLMError:
            cands = []
    for subj in cands[:6]:
        try:
            g = research.wikipedia(subj, ch["research_lang"], deps.http_get)
        except Exception:
            g = None
        if g:
            return subj, g
    return None


def gate(duration: float, sc: dict, grounding: dict) -> list[str]:
    p = []
    if not MIN_SEC <= duration <= MAX_SEC:
        p.append(f"duration {duration:.1f}s outside {MIN_SEC}-{MAX_SEC}")
    if not grounding.get("credit"):
        p.append("no source credit")
    return p


def produce(ch, cfg, store, ws: Path, brief: dict, deps: Deps) -> dict:
    picked = pick_subject(ch, cfg, store, brief["arms"]["topic"], deps)
    if not picked:
        raise RuntimeError(f'no groundable subject for area "{brief["arms"]["topic"]}"')
    subject, grounding = picked
    sc = script.generate(ch, brief, subject, grounding, deps.llm_post)
    vdir = ws / "videos" / brief["id"]
    cache = ws.parent / "_assets_cache"
    scenes, credits = [], []
    for i, s in enumerate(sc["scenes"]):
        text = s["narration"].strip()
        pool = assets.pick_many(s["visual_query"], ch["theme"], ch["assets"], cache,
                                int(brief["id"][2:]) * 10 + i, len(render.split_beats(text)), deps.http_get)
        scenes.append({"text": text, "assets": pool})
        for a in pool:
            if a["credit"] and a["credit"] not in credits:
                credits.append(a["credit"])
    music = assets.music_track(ch["assets"].get("music_dir", ""), random.Random(brief["id"]))
    out = vdir / "final.mp4"
    res = deps.render(scenes, ch["theme"], ch["tts"], vdir / "work", out, hook=sc.get("hook_overlay"), music=music)
    problems = gate(res["duration"], sc, grounding)
    if problems:
        raise RuntimeError("quality gate: " + "; ".join(problems))
    desc = "\n\n".join([sc.get("description", "").strip(), grounding["credit"] + f" - {grounding['url']}",
                        *(["Visuals: " + " | ".join(credits)] if credits else []),
                        "Narration generated with a synthetic voice. #Shorts"])
    meta = {"title": sc["title"].strip(), "description": desc, "tags": sc.get("tags", []), "subject": subject,
            "video": str(out), "duration": res["duration"], "source_url": grounding["url"]}
    shutil.rmtree(vdir / "work", ignore_errors=True)
    return meta


def _uploads_today(ws: Path, today: str) -> int:
    f = ws / "uploads.json"
    return json.loads(f.read_text()).get(today, 0) if f.exists() else 0


def _count_upload(ws: Path, today: str):
    f = ws / "uploads.json"
    d = json.loads(f.read_text()) if f.exists() else {}
    d[today] = d.get(today, 0) + 1
    f.write_text(json.dumps(d))


def harvest(ch, store, now: dt.datetime, deps: Deps, log: list[str]):
    due = store.harvest_due(now.isoformat(timespec="seconds"))
    if not due:
        return
    token = deps.token(ch["slug"])
    for r in due:
        pub = dt.date.fromisoformat(r["published_at"][:10]).isoformat()
        m = deps.fetch_metrics(token, r["video_id"], pub, now.date().isoformat())
        if m:
            store.add_metric(r["id"], now.isoformat(timespec="seconds"), m)
            log.append(f'{ch["slug"]}: metrics {r["id"]} views={m.get("views")}')


def tick(root: Path, now: dt.datetime, deps: Deps | None = None, live: bool = False,
         only: str | None = None, seed: int | None = None) -> list[str]:
    deps, log, root = deps or Deps(), [], Path(root)
    if (root / "PAUSE").exists():
        return ["PAUSE file present: nothing done"]
    for ch in channels.load_all(root):
        if not ch["enabled"] or (only and ch["slug"] != only):
            continue
        ws = channels.workspace(root, ch)
        cfg = config.load(ws)
        store = db.Store(ws)
        try:
            if live:
                try:
                    harvest(ch, store, now, deps, log)
                except Exception as e:
                    log.append(f'{ch["slug"]}: harvest skipped ({type(e).__name__}: {e})')
            marker = ws / "evolved.txt"
            if not marker.exists() or marker.read_text() != now.date().isoformat():
                obs = planner.observations(store, cfg)
                for line in hooks.evolve(store, planner._template_stats(obs, cfg)):
                    log.append(f'{ch["slug"]}: evolve {line}')
                marker.write_text(now.date().isoformat())
            horizon = [(now.date() + dt.timedelta(days=d)).isoformat() for d in range(0, 2)]
            queued = sum(store.scheduled_count(d) for d in horizon)
            need = max(0, ch["max_posts_per_day"] * 2 - queued)
            if not need:
                log.append(f'{ch["slug"]}: queue full ({queued} scheduled)')
                continue
            briefs = planner.plan_batch(store, cfg, need, random.Random(seed), now)
            for b in briefs:
                try:
                    meta = produce(ch, cfg, store, ws, b, deps)
                    store.update_brief(b["id"], **{k: meta[k] for k in ("subject", "title", "source_url")})
                    store.set_status(b["id"], "produced")
                    if not live:
                        log.append(f'{ch["slug"]}: DRY-RUN {b["id"]} "{meta["title"]}" -> {meta["video"]} (not uploaded)')
                        continue
                    today = now.date().isoformat()
                    if _uploads_today(ws, today) >= ch["upload"]["max_per_day"]:
                        log.append(f'{ch["slug"]}: daily upload cap reached, {b["id"]} kept as produced')
                        continue
                    when = max(dt.datetime.fromisoformat(b["scheduled"]), now + dt.timedelta(minutes=30))
                    vid = deps.upload(Path(meta["video"]), upload.metadata(
                        meta["title"], meta["description"], meta["tags"], ch["upload"]["category_id"],
                        _utc(when.isoformat(timespec="seconds"), ch["upload"]["utc_offset_hours"]),
                        ch["upload"]["synthetic_disclosure"]), deps.token(ch["slug"]))
                    store.publish(b["id"], vid, when.isoformat(timespec="seconds"))
                    _count_upload(ws, today)
                    log.append(f'{ch["slug"]}: uploaded {b["id"]} as {vid}, scheduled {when:%Y-%m-%d %H:%M}')
                except Exception as e:  # one bad video must never stop the other channels
                    store.set_status(b["id"], "failed")
                    log.append(f'{ch["slug"]}: FAILED {b["id"]}: {type(e).__name__}: {e}')
        finally:
            store.close()
    return log
