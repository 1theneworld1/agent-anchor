# yt_growth: self-improving YouTube Shorts engine

Every video is an experiment. The engine plans it, you publish it, metrics flow back, and the next batch is
re-weighted by what actually worked. Pure standard library, local SQLite, no API keys needed.

```
ytgrowth init --topics "topic a,topic b,topic c" --lang tr
ytgrowth plan -n 3                      # -> .ytgrowth/next_batch.md (briefs, hypotheses, beats)
ytgrowth publish b-0001 <youtube_video_id>
ytgrowth ingest studio_export.csv       # or: ytgrowth log b-0001 --views 4200 --stayed-pct 71 --avg-view-pct 83
ytgrowth cycle --metrics studio_export.csv -n 3   # ingest -> evolve hooks -> plan next batch (run it weekly)
ytgrowth report                         # leaderboard per dimension + per-video diagnosis
ytgrowth forecast                       # honest revenue projection vs your goal
ytgrowth simulate                       # proves the loop learns on a synthetic channel
```

## How it improves itself
1. **Factored Thompson sampling** over hook style, topic, length, post hour, title style. Untested arms keep a
   wide prior, so exploration is automatic; one **wildcard** slot per batch is pure random exploration.
2. **Time decay** (`half_life`, default 40 videos): old results fade, so it follows algorithm and audience drift.
3. **Hook evolution**: each template is scored per use; losers are retired, the top two are crossed
   (opener of A + payoff of B) into new candidates.
4. **Diagnosis** per video (hook / pacing / shareability / reach) so you know *what* to fix, not just the score.
5. Optional `writer_cmd` in `config.json` pipes each brief (JSON on stdin) to any LLM CLI, which may return
   `hook_text`, `title`, `script`, `description` as JSON. Failures fall back to templates.

Learning signal is engagement quality (hook hold, retention, shares, subs, relative reach), not revenue:
Shorts revenue is pooled and noisy. Revenue is stored for `forecast`.

## Guard rails (on purpose)
- **Originality guard** rejects near-duplicate briefs and **cadence cap** (`max_posts_per_day`). My recollection
  (not verified in this session) is that YouTube's monetisation rules target mass-produced/repetitive content.
- The engine **never invents** stats or results: `{fact}`, `{result}`, `{number}` are slots **you** fill, and each
  brief lists what original value you must add (own voice/footage, real data, commentary).

## Verified
`python -m unittest discover -s tests -t .` (69 tests). On the synthetic channel (5 seeds, 160 videos), the adaptive
loop averages roughly +30% true quality over random in the last 40 videos. Synthetic only: real gains depend on
your niche and sample size. Not yet tested against a live YouTube export (column aliases are best-effort; use
`ytgrowth log` if your headers do not map).

## Assumptions to replace
`rpm_usd` (0.04), `usd_try` (40.0), `goal_try`. They are placeholders. At that RPM, 10M TRY needs ~6.25B views,
so plan revenue beyond Shorts ad share (sponsors, affiliate, own product) and log it as `other_revenue_usd`.
