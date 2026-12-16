"""Plan the next batch of videos: sample, render, guard, schedule."""
from __future__ import annotations

import datetime as dt
import json
import random
import subprocess

from . import bandit, guard, hooks, scoring

BEATS = {
    "tr": {
        "15-25": ["0-2sn: kanca (ilk cümle ekranda yazılı)", "2-18sn: tek vaat, tek kanıt, kesme yok", "son 3sn: döngü cümlesi (başa bağla)"],
        "25-40": ["0-2sn: kanca", "2-10sn: sorunu somutla", "10-30sn: çözüm 2-3 adım, her 5sn'de görsel değişim", "son 4sn: döngü/yorum sorusu"],
        "40-60": ["0-2sn: kanca", "2-12sn: hikaye/bağlam", "12-45sn: 3 adım, 15. ve 30. sn'de beklenmedik bilgi", "son 5sn: sonuç + soru"],
    },
    "en": {
        "15-25": ["0-2s: hook (first line on screen)", "2-18s: one promise, one proof, no cuts", "last 3s: loop line"],
        "25-40": ["0-2s: hook", "2-10s: make the problem concrete", "10-30s: 2-3 steps, visual change every 5s", "last 4s: loop/comment question"],
        "40-60": ["0-2s: hook", "2-12s: story/context", "12-45s: 3 steps, surprise at 15s and 30s", "last 5s: result + question"],
    },
}
TITLES = {
    "tr": {"curiosity": "{topic}: kimsenin söylemediği kısım", "number": "{topic} için 3 şey",
           "direct": "{topic} nasıl yapılır"},
    "en": {"curiosity": "{topic}: the part nobody tells you", "number": "3 things about {topic}",
           "direct": "How to do {topic}"},
}
HUMAN_MUST_ADD = {
    "tr": ["Kendi sesin/yüzün veya özgün çekimin (stok + sentetik ses tek başına yetmez)",
           "Doğrulanmış gerçek bir veri/örnek: {fact} {result} alanlarını gerçekle doldur",
           "Derleme değil, kendi yorumun/deneyimin"],
    "en": ["Your own voice/face or original footage (stock + synthetic voice alone is not enough)",
           "A verified real fact/example: fill {fact} {result} with real things",
           "Your own commentary/experience, not a compilation"],
}


def _slot(store, cfg, hour: int, now: dt.datetime) -> str:
    day = now.date()
    if now.hour >= hour:
        day += dt.timedelta(days=1)
    for _ in range(60):
        if store.scheduled_count(day.isoformat()) < cfg["max_posts_per_day"]:
            break
        day += dt.timedelta(days=1)
    return f"{day.isoformat()}T{hour:02d}:00"


def _template_stats(obs, cfg):
    return bandit.weighted_stats(
        [o for o in obs if o.get("template_id") is not None],
        lambda o: [o["template_id"]], cfg["half_life"])


def _call_writer(cmd: list[str], brief: dict) -> dict:
    try:
        r = subprocess.run(cmd, input=json.dumps(brief, ensure_ascii=False), capture_output=True,
                           text=True, timeout=120)
        data = json.loads(r.stdout)
        return {k: data[k] for k in ("hook_text", "title", "script", "description") if isinstance(data.get(k), str)}
    except Exception as e:  # writer is optional; never block planning
        brief.setdefault("warnings", []).append(f"writer_cmd failed ({type(e).__name__}); used templates")
        return {}


def make_brief(store, cfg, post, tstats, rng, now, wildcard=False, attempt=0) -> dict:
    dims = cfg["dimensions"]
    flatten = ("topic",) if attempt >= 4 else ()
    arms = bandit.random_arms(dims, rng) if wildcard else bandit.sample_arms(post, rng, flatten)
    cands = store.templates(arms["hook"])
    cstat = {t["id"]: tstats.get(t["id"], [1.0, 1.0, 0]) for t in cands}
    tid = bandit.pick(cstat, rng) if not wildcard else rng.choice(list(cstat))
    tmpl = next(t for t in cands if t["id"] == tid)
    lang = cfg["lang"]
    hook_text, human_fill = hooks.render(tmpl, arms["topic"])
    title = TITLES.get(lang, TITLES["en"])[arms["title_style"]].replace("{topic}", arms["topic"])
    hyp = []
    for d in ("hook", "topic", "length", "post_hour", "title_style"):
        s = post[d][arms[d]]
        hyp.append(f'{d}={arms[d]} (est {bandit.mean(s):.2f}, n={s[2]})')
    brief = {
        "id": store.next_brief_id(), "arms": arms, "template_id": tid, "wildcard": wildcard,
        "scheduled": _slot(store, cfg, int(arms["post_hour"]), now),
        "hook_text": hook_text, "title": title,
        "beats": BEATS.get(lang, BEATS["en"])[arms["length"]],
        "human_fill": human_fill,
        "human_must_add": HUMAN_MUST_ADD.get(lang, HUMAN_MUST_ADD["en"]),
        "hypothesis": ("WILDCARD (pure exploration): " if wildcard else "Thompson pick: ") + "; ".join(hyp),
    }
    if cfg.get("writer_cmd"):
        brief.update(_call_writer(cfg["writer_cmd"], brief))
    return brief


def plan_batch(store, cfg, n: int, rng: random.Random, now: dt.datetime | None = None) -> list[dict]:
    now = now or dt.datetime.now()
    obs = observations(store, cfg)
    post = bandit.build(obs, cfg["dimensions"], cfg["half_life"])
    tstats = _template_stats(obs, cfg)
    wild = min(cfg["explore_slots"], n - 1) if n > 1 else 0
    out = []
    for i in range(n):
        wildcard = i >= n - wild
        for attempt in range(12):
            b = make_brief(store, cfg, post, tstats, rng, now, wildcard, attempt)
            recent = store.recent_texts() 
            problems = guard.novelty_problems(f'{b["hook_text"]} {b["title"]}', recent, cfg["novelty_threshold"])
            if not problems:
                break
        else:
            b.setdefault("warnings", []).extend(problems)
            b["rejected_by_guard"] = True
        if b.get("rejected_by_guard"):
            continue  # never emit near-duplicates
        store.add_brief(b, now.isoformat(timespec="seconds"))
        out.append(b)
    return out


def observations(store, cfg) -> list[dict]:
    rows = store.latest_metrics()
    med = scoring.median_views(rows)
    obs = []
    for r in rows:
        rw = scoring.reward(r, med, cfg["weights"])
        if rw is not None:
            obs.append({"arms": r["arms"], "reward": rw, "template_id": r["template_id"], "row": r})
    return obs


def to_markdown(briefs: list[dict]) -> str:
    lines = ["# Next batch\n"]
    for b in briefs:
        lines += [f'## {b["id"]} · {b["scheduled"]}' + ("  ·  WILDCARD" if b["wildcard"] else ""),
                  f'**Hook:** {b["hook_text"]}', f'**Title:** {b["title"]}',
                  f'**Hypothesis:** {b["hypothesis"]}', "**Beats:**"]
        lines += [f"- {x}" for x in b["beats"]]
        if b["human_fill"]:
            lines.append("**You must fill:** " + ", ".join("{" + x + "}" for x in b["human_fill"]))
        lines.append("**You must add:**")
        lines += [f"- {x}" for x in b["human_must_add"]]
        lines.append("")
    return "\n".join(lines)
