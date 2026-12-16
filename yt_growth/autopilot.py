"""The daily loop: harvest metrics -> evolve -> plan -> script -> render -> gate -> upload (scheduled)."""
from __future__ import annotations

import datetime as dt
import json
import random
import shutil
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

from . import graphics, analytics, assets, channels, config, critic, db, hooks, imagegen, llm, metadata, planner, render, research, script, thumbnail, upload

MIN_SEC, MAX_SEC = 12.0, 179.0
_upload_mod = upload  # Deps has a field named `upload`, which shadows the module inside the class body


class GateRejected(RuntimeError):
    """The finished video missed a quality gate (measured targets, title coherence, Critic). Carries the reasons."""
    def __init__(self, problems: list[str]):
        super().__init__("quality gate: " + "; ".join(problems))
        self.problems = problems


class PausedForLimit(RuntimeError):
    """Today's image budget is used up and some scenes would have no picture: stop, continue tomorrow (no retry, no rewrite)."""


@dataclass
class Deps:
    """Everything that touches the outside world is injectable (tests use fakes)."""
    http_get: Callable = assets.http_get
    llm_post: Callable = llm.http_post
    image_post: Callable = imagegen.http_post
    token: Callable[[str], str] = upload.access_token
    upload: Callable = upload.upload
    fetch_metrics: Callable = analytics.fetch
    fetch_curve: Callable = analytics.fetch_curve
    render: Callable = render.render
    critic: Callable | None = critic.review       # None only in tests; the gate fails closed when the critic cannot run
    set_thumbnail: Callable = _upload_mod.set_thumbnail
    media_checks: bool = True
    extra: dict = field(default_factory=dict)


def quality_problems(report: dict | None, q: dict) -> list[str]:
    """Measured gate (from the renderer, not from a model): cut speed, plain-background share, speaking pace."""
    if not report:
        return []                                  # test renderers without a report
    p = []
    if not q["min_sec"] <= report["duration"] <= q["max_sec"]:
        p.append(f'duration {report["duration"]:.1f}s outside {q["min_sec"]}-{q["max_sec"]}s')
    if report["avg_sec_per_cut"] > q["max_sec_per_cut"]:
        p.append(f'cuts too slow: {report["avg_sec_per_cut"]} s/cut > {q["max_sec_per_cut"]}')
    if report["max_sec_per_cut"] > q["max_sec_per_cut"] + 0.4:
        p.append(f'a shot lasts {report["max_sec_per_cut"]} s')
    if report["plain_pct"] > q["max_plain_pct"]:
        p.append(f'plain background/text scenes {report["plain_pct"]}% > {q["max_plain_pct"]}%')
    if not q["wpm_min"] <= report["wpm"] <= q["wpm_max"]:
        p.append(f'speaking pace {report["wpm"]} wpm outside {q["wpm_min"]}-{q["wpm_max"]}')
    return p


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
            g = research.wikipedia(subj, ch["research_lang"], deps.http_get)   # None unless the article IS the subject
        except Exception:
            g = None
        if not g:
            continue
        ok, why = script.subject_fits(ch, area, subj, g, deps.llm_post)
        if ok:
            return subj, g
        deps.extra.setdefault("rejected_subjects", []).append(f"{subj}: {why}")
    return None


def media_problems(path: Path) -> list[str]:
    """Measure the real file: loudness near -14 LUFS, no dead air."""
    import re, subprocess
    r = subprocess.run(["ffmpeg", "-nostats", "-i", str(path), "-af", "ebur128=peak=true,silencedetect=n=-45dB:d=1.5",
                        "-f", "null", "-"], capture_output=True, text=True)
    p = []
    m = re.findall(r"I:\s+(-?\d+\.\d+) LUFS", r.stderr)
    if not m:
        return ["could not measure loudness"]
    if not -16.5 <= float(m[-1]) <= -12.0:
        p.append(f"loudness {m[-1]} LUFS outside -16.5..-12")
    for d in re.findall(r"silence_duration: (\d+\.\d+)", r.stderr):
        p.append(f"{float(d):.1f}s of dead air")
    return p


def gate(duration: float, sc: dict, grounding: dict) -> list[str]:
    p = []
    if not MIN_SEC <= duration <= MAX_SEC:
        p.append(f"duration {duration:.1f}s outside {MIN_SEC}-{MAX_SEC}")
    if not grounding.get("credit"):
        p.append("no source credit")
    return p


def plan_fix(problems: list[str], report: dict | None, speed: float, q: dict) -> dict | None:
    """Cheapest repair for a rejected render. Only pace and plain-background misses are repaired without rewriting:
    pace -> same script and pictures, voice re-synthesised at speed * target/measured; plain -> motion shots replaced by
    pictures that already exist. Anything else (story, duration, cuts, hook, title, critic...) returns None = rewrite."""
    if not problems or not report:
        return None
    fix: dict = {}
    for p in problems:
        if p.startswith("speaking pace"):
            wpm = float(report.get("wpm") or 0)
            if wpm <= 0:
                return None
            fix["speed"] = round(min(max(speed * q["target_wpm"] / wpm, q.get("min_tts_speed", 1.0)), q.get("max_tts_speed", 1.55)), 3)
        elif p.startswith("plain background"):
            fix["reuse"] = True
        else:
            return None
    if "speed" in fix and abs(fix["speed"] - speed) < 0.01:
        return None                                   # speed already at its limit: a rewrite is the only way left
    return fix or None


def produce(ch, cfg, store, ws: Path, brief: dict, deps: Deps) -> dict:
    if brief.get("subject"):          # a remake of an existing brief keeps its subject
        try:
            g = research.wikipedia(brief["subject"], ch["research_lang"], deps.http_get)
        except Exception:
            g = None
        picked = (brief["subject"], g) if g else None
    else:
        picked = pick_subject(ch, cfg, store, brief["arms"]["topic"], deps)
    if not picked:
        raise RuntimeError(f'no groundable subject for area "{brief["arms"]["topic"]}"')
    subject, grounding = picked
    vdir = ws / "videos" / brief["id"]
    vdir.mkdir(parents=True, exist_ok=True)

    cache = ws.parent / "_assets_cache"
    article: list[dict] = []
    if ch["assets"].get("use_article_images", True):
        try:
            article = research.article_images(grounding["title"], ch["research_lang"], cache, deps.http_get)
        except Exception:
            article = []
    q = ch["quality"]
    th = ch["theme"]
    # ONE generator for all attempts of this video: the per-video image count and the USD ceiling cover the retries together.
    gen = imagegen.Generator(ch["assets"].get("image_gen"), cache, ws.parent / "imagegen_usage.json",
                             palette=f'{th.get("bg1", "#0B0F1A")}, {th.get("bg2", "#2A1020")} and accent {th.get("accent", "#FF3B30")}',
                             post=deps.image_post)
    persons: dict[str, list] = {}
    sc: dict = {}
    attempts: list[dict] = []
    state: dict = {}

    def cost_total() -> dict:
        tot = {k: sum(a_["cost"][k] for a_ in attempts) for k in ("images", "photo_checks", "check_tokens", "critic_tokens")}
        tot["image_usd"] = round(sum(a_["cost"]["image_usd"] or 0 for a_ in attempts), 4)
        tot["max_usd_per_video"] = gen.cfg.get("max_usd_per_video")
        return tot

    def save_script(extra: dict):
        """Full, human-readable record of what the video says: kept even when a later gate rejects the video."""
        rec = {"brief_id": brief["id"], "subject": subject, "area": brief["arms"]["topic"], "arms": brief["arms"],
               "source": {"title": grounding["title"], "url": grounding["url"], "verified": grounding.get("verified")},
               "hook_text": brief.get("hook_text"), **sc, **extra, "attempts": attempts, "cost_total": cost_total()}
        (vdir / "script.json").write_text(json.dumps(rec, ensure_ascii=False, indent=2), encoding="utf-8")

    def person_photos(name: str) -> list[dict]:
        """Photos from the person's OWN Wikipedia article (verified title); two-word names only, a lone surname is ambiguous."""
        if name not in persons:
            persons[name] = []
            if len(name.split()) >= 2:
                try:
                    g = research.wikipedia(name, ch["research_lang"], deps.http_get)
                    if g:
                        persons[name] = research.article_images(g["title"], ch["research_lang"], cache, deps.http_get, n=4)
                except Exception:
                    pass
        return list(persons[name])

    built: dict = {}
    tts_now = dict(ch["tts"])

    def asset_rec(a: dict) -> dict:
        return {"source": a["source"], "kind": a["kind"], "credit": a["credit"], "url": a["url"], "synthetic": bool(a.get("synthetic")),
                **({"ai_check": a["ai_check"]} if a.get("ai_check") else {}),
                **({"prompt": a["prompt"], "model": a["model"]} if a.get("synthetic") else {}),
                **({"reused_from_scene": a["reused_from_scene"]} if a.get("reused_from_scene") else {}),
                **({"graphic": a["graphic"], "spec": a["spec"]} if a.get("graphic") else {})}

    def reuse_visuals() -> int:
        """Plain-scene fix with ZERO new images: every motion-background shot is swapped for a picture already made for another
        scene (nearest scenes first). Photos of a named person are never moved to a scene that is not about that person."""
        sc_list, vis = built["scenes"], built["visuals"]
        swapped = 0
        for i, scn in enumerate(sc_list):
            if not any(a["kind"] == "motion" for a in scn["assets"]):
                continue
            order = sorted((j for j in range(len(sc_list)) if j != i), key=lambda j: (abs(j - i), j))
            donors = [dict(a, reused_from_scene=j + 1) for j in order for a in sc_list[j]["assets"]
                      if a["kind"] not in ("motion", "graphic") and (a.get("synthetic") or not vis[j]["people"])]
            if not donors:
                continue
            have = {str(a.get("path")) for a in scn["assets"] if a["kind"] != "motion"}
            donors = [d for d in donors if str(d.get("path")) not in have] or donors
            new, k = [], 0
            for a in scn["assets"]:
                if a["kind"] == "motion":
                    new.append(donors[k % len(donors)])
                    k += 1
                    swapped += 1
                else:
                    new.append(a)
            scn["assets"] = new
            vis[i]["assets"] = [asset_rec(a) for a in new]
        return swapped

    def build(feedback: list[str] | None):
        nonlocal sc
        sc = script.generate(ch, brief, subject, grounding, deps.llm_post, feedback=feedback)
        save_script({"status": "script_generated"})
        seen: set = set()
        scenes, credits, visuals = [], [], []
        for i, s in enumerate(sc["scenes"]):
            text = s["narration"].strip()
            who = script.scene_people(s, subject)
            kind = str(s.get("scene_type") or "legacy")
            if kind in graphics.TYPES:                   # motion graphic: drawn by the renderer, no image, no cost
                pool = [{"path": None, "kind": "graphic", "spec": s["graphic"], "source": "motion graphic", "credit": "", "url": "",
                         "graphic": kind}]
            else:
                igc = {**imagegen.DEFAULTS, **(ch["assets"].get("image_gen") or {})}
                est = max(len(text.split()) / (q["target_wpm"] / 60), 1.2)
                n_beats = len(render.plan_beats(text, est, q["max_sec_per_cut"])[0])
                if kind == "illustration":               # emphasis scene: drawings only here (the per-video cap bounds the total)
                    illus, prompts = int(igc["per_scene"]), script.scene_illustrations(s)
                elif kind == "photo":
                    illus, prompts = 0, []
                else:                                     # legacy scripts without scene types
                    illus, prompts = int(igc["per_scene"]) + (1 if i in (0, len(sc["scenes"]) - 1) else 0), script.scene_illustrations(s)
                pool = assets.pick_many(s.get("visual_query") or "abstract", ch["theme"], ch["assets"], cache,
                                        int(brief["id"][2:]) * 10 + i, n_beats, deps.http_get, article,
                                        subject=subject, abstract=bool(s.get("abstract")) or kind == "illustration", gen_prompts=prompts,
                                        gen=gen, seen=seen, people=who, scene_text=text, fill="reuse",
                                        illus=illus, illus_max=int(igc["per_scene_max"]),
                                        person_pool=[a for n_ in who for a in person_photos(n_)] if who else None)
            visuals.append({"people": who, "scene_type": kind, "assets": [asset_rec(a) for a in pool]})
            scenes.append({"text": text, "assets": pool})
            for a in pool:
                if a["credit"] and a["credit"] not in credits:
                    credits.append(a["credit"])
        built.clear()
        built.update(scenes=scenes, credits=credits, visuals=visuals)
        if gen.day_limit_hit():
            bare = [i + 1 for i, scn in enumerate(scenes) if not any(a["kind"] != "motion" for a in scn["assets"])]   # graphics count as pictures
            if bare:
                raise PausedForLimit(f"daily image limit reached ({gen.used_today()}/{gen.cfg['max_per_day']}) and scene(s) {bare} have no "
                                     f"picture even from the cache: stopped, continue tomorrow (yarın devam)")

    def attempt(feedback: list[str] | None, fix: dict | None = None) -> dict:
        """fix=None: write the script and make the visuals. fix={"speed":..,"reuse":..}: keep script and visuals, only re-synthesise
        the voice at the new speed and/or swap plain shots for existing pictures, then render again (no image cost)."""
        if fix is None or not built:
            tts_now.update(ch["tts"])
            build(feedback)
        else:
            if fix.get("reuse"):
                reuse_visuals()
            if fix.get("speed"):
                tts_now["speed"] = fix["speed"]
        scenes, credits, visuals = built["scenes"], built["credits"], built["visuals"]
        music = assets.music_track(ch["assets"].get("music_dir", ""), random.Random(brief["id"]))
        out = vdir / "final.mp4"
        theme = {**ch["theme"], "lang": ch["lang"]}
        res = deps.render(scenes, theme, tts_now, vdir / "work", out, hook=sc.get("hook_overlay"), music=music, quality=q)
        state.update(report=res.get("report"), duration=res["duration"])
        problems = gate(res["duration"], sc, grounding)
        problems += quality_problems(res.get("report"), q)
        if deps.media_checks:
            problems += media_problems(out)
        try:
            title = metadata.choose_title(sc, subject, ch["lang"], grounding["text"], grounding["title"])
        except ValueError as e:
            save_script({"status": "rejected", "problems": problems + [str(e)], "render_report": res.get("report")})
            raise GateRejected(problems + [str(e)]) from e
        if metadata.score_title(title, subject, ch["lang"], grounding["text"]) < 1:
            problems.append(f'weak title "{title}"')
        problems += metadata.coherence_problems(title, sc, subject, grounding["title"], sc.get("hook_overlay"))
        if grounding.get("verified") not in ("exact", "search"):
            problems.append("subject was not verified against its source article")
        review = None
        if not problems and deps.critic and (q.get("critic") or {}).get("enabled", True):
            review = deps.critic(str(out), q.get("critic"))
            state.update(critic_tokens=int(review.get("tokens", 0)), critic_overall=review.get("overall"))
            ok, why = critic.verdict(review, q.get("critic"))
            problems += why
            if not ok and review.get("fixes"):
                state["fixes"] = review["fixes"]
        if problems:
            save_script({"status": "rejected", "title": title, "problems": problems, "render_report": res.get("report"), "critic": review,
                         "ai_usage": gen.summary()})
            raise GateRejected(problems)
        tags = metadata.clean_tags(sc.get("tags", []) + [subject])
        desc = metadata.build_description(sc, ch["lang"], subject, grounding, credits, sc.get("tags", []))
        thumb = None
        raw = res.get("raw")
        if raw and Path(raw).exists():
            thumb = thumbnail.make(Path(raw), sc.get("thumbnail_text") or sc.get("hook_overlay") or title, theme,
                                   vdir / "thumb_work", vdir / "thumbnail.jpg")
        meta = {"title": title, "description": desc, "tags": tags, "subject": subject, "video": str(out),
                "thumbnail": str(thumb) if thumb else None, "duration": res["duration"], "source_url": grounding["url"],
                "retention": sc.get("_retention"), "scene_ends": res.get("scene_ends")}
        state["final"] = {"status": "produced", "visuals": visuals,
                          "synthetic_visuals": sum(v["synthetic"] for sc_v in visuals for v in sc_v["assets"]),
                          "ai_usage": gen.summary(), "render_report": res.get("report"), "critic": review,
                          "contains_synthetic_media": True, "image_generation_log": gen.log, "title": title, "description": desc,
                          "tags": tags, "credits": credits, "duration": res["duration"], "hook_overlay_on_screen": sc.get("hook_overlay")}
        return meta

    def snap() -> tuple:
        return (gen.fresh_video, gen.checks_video, gen.check_tokens_video, gen.est_usd() or 0.0)

    feedback: list[str] | None = None
    fix: dict | None = None
    max_retries = int(q.get("max_retries", 2))
    stop = ""
    for n in range(1 + max_retries):
        before = snap()
        state.clear()
        try:
            meta = attempt(feedback, fix)
            err = None
        except GateRejected as e:
            meta, err = None, e
        except PausedForLimit as e:
            save_script({"status": "paused_daily_limit", "stop_reason": str(e), "ai_usage": gen.summary()})
            shutil.rmtree(vdir / "work", ignore_errors=True)
            raise
        after = snap()
        attempts.append({"attempt": n + 1, "mode": "rewrite" if fix is None else "re-render (script and visuals kept)",
                         "fix": fix, "status": "produced" if err is None else "rejected",
                         "problems": list(err.problems) if err else [],
                         "duration": state.get("duration"), "render_report": state.get("report"), "critic_overall": state.get("critic_overall"),
                         "tts_speed": tts_now.get("speed"),
                         "cost": {"images": after[0] - before[0], "image_usd": round(after[3] - before[3], 4),
                                  "photo_checks": after[1] - before[1], "check_tokens": after[2] - before[2],
                                  "critic_tokens": state.get("critic_tokens", 0)}})
        if err is None:
            save_script(state["final"])
            shutil.rmtree(vdir / "work", ignore_errors=True)
            return meta
        if n == max_retries:
            stop = f"{max_retries} retries used up"
            break
        fix = plan_fix(err.problems, state.get("report"), tts_now.get("speed", 1.0), q) if built else None
        if fix is None:                               # structural flaw (story, duration, hook, title...): rewrite from scratch
            if gen.cost_capped():
                stop = f'stopped: the {gen.cfg.get("max_usd_per_video")} USD per-video limit is reached ({gen.est_usd()} USD spent on images)'
                break
            feedback = list(err.problems) + [f"critic suggestion: {x}" for x in state.get("fixes", [])[:2]]
        else:
            feedback = None
    shutil.rmtree(vdir / "work", ignore_errors=True)
    rec = json.loads((vdir / "script.json").read_text(encoding="utf-8"))
    rec.update(stop_reason=stop, attempts=attempts, cost_total=cost_total())
    (vdir / "script.json").write_text(json.dumps(rec, ensure_ascii=False, indent=2), encoding="utf-8")
    raise GateRejected(attempts[-1]["problems"] + [f"gave up after {len(attempts)} attempt(s): {stop}"])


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
            try:
                curve = deps.fetch_curve(token, r["video_id"], pub, now.date().isoformat())
                if curve:
                    store.add_curve(r["id"], now.isoformat(timespec="seconds"), curve)
            except Exception as e:
                log.append(f'{ch["slug"]}: retention curve skipped ({type(e).__name__})')


def reject_legacy(root: Path, slug: str, brief_ids: list[str]) -> list[str]:
    """Videos produced before the quality gates existed: status rejected_legacy, out of the upload queue and out of the queue count."""
    ch = next((c for c in channels.load_all(Path(root)) if c["slug"] == slug), None)
    if not ch:
        return [f"unknown channel {slug}"]
    store = db.Store(channels.workspace(Path(root), ch))
    try:
        out = []
        for b in brief_ids:
            ok = store.reject_legacy(b)
            out.append(f"{slug}: {b} -> rejected_legacy" if ok else f"{slug}: {b} unchanged (missing, published or already rejected_legacy)")
        return out
    finally:
        store.close()


def remake(root: Path, slug: str, brief_id: str, deps: Deps | None = None) -> list[str]:
    """Produce an existing brief again (same subject, fresh script and visuals). Dry run: never uploads."""
    deps, root = deps or Deps(), Path(root)
    ch = next((c for c in channels.load_all(root) if c["slug"] == slug), None)
    if not ch:
        return [f"unknown channel {slug}"]
    ws = channels.workspace(root, ch)
    cfg, store = config.load(ws), db.Store(ws)
    try:
        row = store.get_brief(brief_id)
        if not row:
            return [f"{slug}: no brief {brief_id}"]
        try:
            meta = produce(ch, cfg, store, ws, json.loads(row["brief"]), deps)
            store.update_brief(brief_id, **{k: meta[k] for k in ("subject", "title", "source_url", "retention", "scene_ends")})
            store.set_status(brief_id, "produced")
            return [f'{slug}: REMADE {brief_id} "{meta["title"]}" -> {meta["video"]} (not uploaded)']
        except Exception as e:
            return [f"{slug}: FAILED {brief_id}: {type(e).__name__}: {e}"]
    finally:
        store.close()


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
                    store.update_brief(b["id"], **{k: meta[k] for k in ("subject", "title", "source_url", "retention", "scene_ends")})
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
                        ch["upload"]["synthetic_disclosure"], ch["lang"]), deps.token(ch["slug"]))
                    store.publish(b["id"], vid, when.isoformat(timespec="seconds"))
                    if meta.get("thumbnail"):
                        try:
                            if not deps.set_thumbnail(vid, Path(meta["thumbnail"]), deps.token(ch["slug"])):
                                log.append(f'{ch["slug"]}: thumbnail not accepted for {vid} (channel verified for custom thumbnails?)')
                        except Exception as e:
                            log.append(f'{ch["slug"]}: thumbnail failed for {vid}: {type(e).__name__}')
                    _count_upload(ws, today)
                    log.append(f'{ch["slug"]}: uploaded {b["id"]} as {vid}, scheduled {when:%Y-%m-%d %H:%M}')
                except Exception as e:  # one bad video must never stop the other channels
                    store.set_status(b["id"], "failed")
                    log.append(f'{ch["slug"]}: FAILED {b["id"]}: {type(e).__name__}: {e}')
        finally:
            store.close()
    return log
