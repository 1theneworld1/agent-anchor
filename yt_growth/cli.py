from __future__ import annotations

import argparse
import datetime as dt
import json
import random
import statistics
import sys
from pathlib import Path

from . import retention, autopilot, bandit, channels, config, db, forecast, hooks, ingest, planner, scoring, sim, upload

DEFAULT_DIR = ".ytgrowth"


_OPEN: list = []


def _store(args):
    root = Path(args.dir)
    cfg = config.load(root)
    store = db.Store(root)
    _OPEN.append(store)
    return store, cfg, root


def cmd_init(args):
    root = Path(args.dir)
    cfg = json.loads(json.dumps(config.DEFAULTS))
    cfg["lang"] = args.lang
    cfg["niche"] = args.niche or ""
    cfg["topics"] = [t.strip() for t in args.topics.split(",") if t.strip()]
    if not cfg["topics"]:
        print("error: --topics needs at least one topic", file=sys.stderr)
        return 2
    config.save(root, cfg)
    cfg = config.load(root)
    store = db.Store(root)
    _OPEN.append(store)
    n = hooks.seed(store, cfg["lang"], cfg["dimensions"]["hook"])
    print(f"workspace {root}: {len(cfg['topics'])} topics, {n} seed hook templates")
    return 0


def cmd_plan(args):
    store, cfg, root = _store(args)
    rng = random.Random(args.seed)
    briefs = planner.plan_batch(store, cfg, args.n, rng)
    md = planner.to_markdown(briefs)
    (root / "next_batch.md").write_text(md, encoding="utf-8")
    print(md)
    if len(briefs) < args.n:
        print(f"note: {args.n - len(briefs)} brief(s) dropped by the originality guard. Add topics or templates.")
    return 0


def cmd_publish(args):
    store, cfg, _ = _store(args)
    if not store.publish(args.brief_id, args.video_id, args.at or dt.datetime.now().isoformat(timespec="seconds")):
        print(f"error: unknown brief {args.brief_id}", file=sys.stderr)
        return 1
    print(f"{args.brief_id} -> video {args.video_id}")
    return 0


def cmd_log(args):
    store, cfg, _ = _store(args)
    if not store.get_brief(args.brief_id):
        print(f"error: unknown brief {args.brief_id}", file=sys.stderr)
        return 1
    m = {k: getattr(args, k) for k in scoring.FIELDS if getattr(args, k, None) is not None}
    store.add_metric(args.brief_id, dt.datetime.now().isoformat(timespec="seconds"), m)
    print(f"logged {len(m)} fields for {args.brief_id}")
    return 0


def cmd_ingest(args):
    store, cfg, _ = _store(args)
    res = ingest.ingest(store, Path(args.csv), dt.datetime.now().isoformat(timespec="seconds"))
    print(f"matched {res['matched']} rows; columns used: {', '.join(res['columns'])}")
    if res["unmatched"]:
        print(f"unmatched video ids (run `ytgrowth publish <brief> <video_id>` first): {res['unmatched'][:10]}")
    return 0


def cmd_evolve(args):
    store, cfg, _ = _store(args)
    obs = planner.observations(store, cfg)
    log = hooks.evolve(store, planner._template_stats(obs, cfg))
    print("\n".join(log) if log else "no template changes (need >=3 scored uses per template)")
    return 0


def cmd_report(args):
    store, cfg, _ = _store(args)
    obs = planner.observations(store, cfg)
    if not obs:
        print("No scored videos yet. Plan, publish, then ingest/log metrics.")
        return 0
    post = bandit.build(obs, cfg["dimensions"], cfg["half_life"])
    med = scoring.median_views([o["row"] for o in obs])
    print(f"{len(obs)} scored videos · median views {med:,.0f} · mean reward {statistics.mean(o['reward'] for o in obs):.3f}\n")
    for d, vals in post.items():
        ranked = sorted(vals.items(), key=lambda kv: -bandit.mean(kv[1]))
        print(f"{d}:")
        for v, s in ranked:
            bar = "#" * int(bandit.mean(s) * 20)
            print(f"  {str(v):<22} est {bandit.mean(s):.2f}  n={s[2]:<3} {bar}")
    samples = []
    for o in obs:
        b = json.loads(store.get_brief(o["row"]["brief_id"])["brief"])
        if b.get("retention"):
            samples.append((b["retention"]["components"], o["reward"]))
    cal = retention.calibrate(samples)
    if cal:
        print("\nPsychology rubric vs your real results (correlation with reward, n=%d):" % len(samples))
        for k, r in sorted(cal.items(), key=lambda kv: -kv[1]):
            print(f"  {k:<8} {r:+.2f}  {'predicts well here' if r > 0.3 else 'weak/none here' if r > -0.1 else 'works AGAINST here'}")
    print("\nLatest videos & diagnosis:")
    for o in obs[-5:]:
        r = o["row"]
        print(f"  {r['brief_id']} reward={o['reward']:.2f} views={r['views'] or 0:,.0f}")
        for tip in scoring.diagnose(r, med):
            print(f"     - {tip}")
        curve = store.latest_curve(r["brief_id"])
        ends = json.loads(store.get_brief(r["brief_id"])["brief"]).get("scene_ends")
        if curve and len(curve) > 3:
            for ratio, d in retention.drop_points(curve, 1):
                where = f" (scene {retention.scene_at(ratio, ends)})" if ends else ""
                print(f"     - biggest drop-off at {ratio:.0%} of the video{where}: -{d:.0%} of viewers")
    return 0


def cmd_cycle(args):
    """One full self-improvement turn: ingest -> evolve -> plan."""
    store, cfg, root = _store(args)
    if args.metrics:
        res = ingest.ingest(store, Path(args.metrics), dt.datetime.now().isoformat(timespec="seconds"))
        print(f"ingested {res['matched']} rows")
    obs = planner.observations(store, cfg)
    log = hooks.evolve(store, planner._template_stats(obs, cfg))
    for line in log:
        print("evolve:", line)
    briefs = planner.plan_batch(store, cfg, args.n, random.Random(args.seed))
    md = planner.to_markdown(briefs)
    (root / "next_batch.md").write_text(md, encoding="utf-8")
    print(f"planned {len(briefs)} briefs -> {root / 'next_batch.md'}")
    return 0


def cmd_forecast(args):
    store, cfg, _ = _store(args)
    for k in ("rpm_usd", "usd_try", "goal_try"):
        if getattr(args, k) is not None:
            cfg[k] = getattr(args, k)
    print(forecast.render(forecast.project(store, cfg), cfg))
    return 0


def cmd_simulate(args):
    cfg = json.loads(json.dumps(config.DEFAULTS))
    cfg["topics"] = [f"topic{i}" for i in range(args.topics)]
    cfg["dimensions"]["topic"] = list(cfg["topics"])
    tail = args.videos // 4
    a = sim.run(cfg, args.videos, args.seed, adaptive=True)
    b = sim.run(cfg, args.videos, args.seed, adaptive=False)
    ma, mb = statistics.mean(a[-tail:]), statistics.mean(b[-tail:])
    print(f"avg true quality of last {tail} videos: adaptive {ma:.3f} vs random {mb:.3f} ({(ma - mb) / mb:+.1%})")
    return 0


def cmd_channels(args):
    root = Path(args.dir)
    for ch in channels.load_all(root):
        print(f"{'on ' if ch['enabled'] else 'off'} {ch['slug']:<22} {ch['name']:<20} {ch['niche']}")
    return 0


def cmd_auth(args):
    root = Path(args.dir)
    ch = next((c for c in channels.load_all(root) if c["slug"] == args.slug), None)
    if not ch:
        print(f"error: unknown channel {args.slug}", file=sys.stderr)
        return 1
    p = upload.authorize(ch["upload"]["client_secret"], ch["slug"])
    print(f"token saved: {p}")
    return 0


def cmd_autopilot(args):
    import time
    root = Path(args.dir)
    while True:
        for line in autopilot.tick(root, dt.datetime.now(), live=args.live, only=args.only):
            print(line, flush=True)
        if args.once:
            return 0
        time.sleep(args.every * 60)


def cmd_make(args):
    """Produce one video now, never uploads. For previewing the look and the script quality."""
    root = Path(args.dir)
    log = autopilot.tick(root, dt.datetime.now(), live=False, only=args.slug)
    print("\n".join(log))
    return 0


def cmd_remake(args):
    """Produce an existing brief again (same subject), never uploads."""
    print("\n".join(autopilot.remake(Path(args.dir), args.slug, args.brief_id)))
    return 0


def cmd_legacy(args):
    print("\n".join(autopilot.reject_legacy(Path(args.dir), args.slug, args.brief_ids)))
    return 0


def build_parser():
    p = argparse.ArgumentParser(prog="ytgrowth", description="Self-improving YouTube Shorts experiment engine")
    p.add_argument("--dir", default=DEFAULT_DIR)
    sub = p.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("init"); s.add_argument("--topics", required=True); s.add_argument("--lang", default="tr", choices=["tr", "en"]); s.add_argument("--niche"); s.set_defaults(fn=cmd_init)
    s = sub.add_parser("plan"); s.add_argument("-n", type=int, default=3); s.add_argument("--seed", type=int); s.set_defaults(fn=cmd_plan)
    s = sub.add_parser("publish"); s.add_argument("brief_id"); s.add_argument("video_id"); s.add_argument("--at"); s.set_defaults(fn=cmd_publish)
    s = sub.add_parser("log"); s.add_argument("brief_id")
    for f in scoring.FIELDS:
        s.add_argument("--" + f.replace("_", "-"), dest=f, type=float)
    s.set_defaults(fn=cmd_log)
    s = sub.add_parser("ingest"); s.add_argument("csv"); s.set_defaults(fn=cmd_ingest)
    s = sub.add_parser("evolve"); s.set_defaults(fn=cmd_evolve)
    s = sub.add_parser("report"); s.set_defaults(fn=cmd_report)
    s = sub.add_parser("cycle"); s.add_argument("--metrics"); s.add_argument("-n", type=int, default=3); s.add_argument("--seed", type=int); s.set_defaults(fn=cmd_cycle)
    s = sub.add_parser("forecast"); [s.add_argument("--" + k.replace("_", "-"), dest=k, type=float) for k in ("rpm_usd", "usd_try", "goal_try")]; s.set_defaults(fn=cmd_forecast)
    s = sub.add_parser("simulate"); s.add_argument("--videos", type=int, default=200); s.add_argument("--topics", type=int, default=8); s.add_argument("--seed", type=int, default=7); s.set_defaults(fn=cmd_simulate)
    s = sub.add_parser("channels"); s.set_defaults(fn=cmd_channels)
    s = sub.add_parser("auth"); s.add_argument("slug"); s.set_defaults(fn=cmd_auth)
    s = sub.add_parser("make"); s.add_argument("slug"); s.set_defaults(fn=cmd_make)
    s = sub.add_parser("legacy"); s.add_argument("slug"); s.add_argument("brief_ids", nargs="+"); s.set_defaults(fn=cmd_legacy)
    s = sub.add_parser("remake"); s.add_argument("slug"); s.add_argument("brief_id"); s.set_defaults(fn=cmd_remake)
    s = sub.add_parser("autopilot")
    s.add_argument("--live", action="store_true", help="really upload (default: dry run)")
    s.add_argument("--once", action="store_true"); s.add_argument("--every", type=int, default=180, help="minutes between ticks")
    s.add_argument("--only"); s.set_defaults(fn=cmd_autopilot)
    return p


def main(argv=None):
    args = build_parser().parse_args(argv)
    try:
        return args.fn(args)
    except config.ConfigError as e:
        print(f"error: {e}", file=sys.stderr)
        return 2
    finally:
        while _OPEN:
            _OPEN.pop().close()


if __name__ == "__main__":
    raise SystemExit(main())
