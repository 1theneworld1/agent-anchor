import datetime as dt
import json
import random
import statistics
import tempfile
import unittest
from pathlib import Path

from yt_growth import bandit, cli, config, db, forecast, guard, hooks, ingest, planner, scoring, sim


def make_ws(topics="a,b,c", lang="en"):
    tmp = tempfile.TemporaryDirectory()
    root = Path(tmp.name) / "ws"
    assert cli.main(["--dir", str(root), "init", "--topics", topics, "--lang", lang]) == 0
    return tmp, root


class ScoringTests(unittest.TestCase):
    W = config.DEFAULTS["weights"]

    def test_better_metrics_score_higher(self):
        good = {"views": 5000, "stayed_pct": 85, "avg_view_pct": 95, "shares": 80, "subs": 20}
        bad = {"views": 100, "stayed_pct": 40, "avg_view_pct": 30, "shares": 0, "subs": 0}
        self.assertGreater(scoring.reward(good, 1000, self.W), scoring.reward(bad, 1000, self.W))

    def test_reward_in_unit_interval_and_missing_fields(self):
        r = scoring.reward({"views": 10**9, "stayed_pct": 500, "avg_view_pct": 900}, 1000, self.W)
        self.assertTrue(0 <= r <= 1)
        self.assertIsNone(scoring.reward({}, 1000, self.W))

    def test_diagnose_flags_weak_hook(self):
        tips = scoring.diagnose({"views": 100, "stayed_pct": 40, "avg_view_pct": 30}, 1000)
        self.assertTrue(any(t.startswith("HOOK") for t in tips))


class BanditTests(unittest.TestCase):
    def test_posterior_prefers_winner_and_decays(self):
        obs = [{"arms": {"d": "good"}, "reward": 0.9}] * 10 + [{"arms": {"d": "bad"}, "reward": 0.1}] * 10
        post = bandit.build(obs, {"d": ["good", "bad", "new"]}, half_life=1000)
        self.assertGreater(bandit.mean(post["d"]["good"]), bandit.mean(post["d"]["bad"]))
        self.assertEqual(post["d"]["new"][2], 0)  # untested arm keeps its prior
        picks = [bandit.pick(post["d"], random.Random(i)) for i in range(200)]
        self.assertGreater(picks.count("good"), 150)

    def test_old_data_is_discounted(self):
        old = [{"arms": {"d": "x"}, "reward": 1.0}] * 20
        new = [{"arms": {"d": "x"}, "reward": 0.0}] * 20
        fast = bandit.build(old + new, {"d": ["x"]}, half_life=3)
        slow = bandit.build(old + new, {"d": ["x"]}, half_life=1000)
        self.assertLess(bandit.mean(fast["d"]["x"]), bandit.mean(slow["d"]["x"]))


class IngestTests(unittest.TestCase):
    def test_number_parsing(self):
        for raw, want in [("45,3%", 45.3), ("1.234", 1234.0), ("1,234", 1234.0), ("1.234,5", 1234.5),
                          ("1,234.5", 1234.5), ("12", 12.0), ("-", None), ("", None)]:
            self.assertEqual(ingest.num(raw), want, raw)

    def test_turkish_csv_semicolon(self):
        tmp, root = make_ws()
        self.addCleanup(tmp.cleanup)
        store = db.Store(root)
        self.addCleanup(store.close)   # registered after tmp.cleanup, so it runs first (Windows keeps the file locked)
        cfg = config.load(root)
        b = planner.plan_batch(store, cfg, 1, random.Random(1))[0]
        store.publish(b["id"], "VID123", "2026-01-02T10:00:00")
        csv_path = root / "m.csv"
        csv_path.write_text(
            "İçerik;Görüntüleme;Ortalama izlenme yüzdesi (%);Paylaşımlar;Abone\n"
            "VID123;1.500;78,5;12;4\nOTHER;10;1;0;0\n", encoding="utf-8-sig")
        res = ingest.ingest(store, csv_path, "2026-01-05T00:00:00")
        self.assertEqual(res["matched"], 1)
        self.assertEqual(res["unmatched"], ["OTHER"])
        row = store.latest_metrics()[0]
        self.assertEqual((row["views"], row["avg_view_pct"], row["shares"]), (1500.0, 78.5, 12.0))


class GuardTests(unittest.TestCase):
    def test_duplicates_rejected(self):
        self.assertTrue(guard.novelty_problems("why does everyone get cooking wrong", ["why does everyone get cooking wrong"], 0.6))
        self.assertFalse(guard.novelty_problems("totally different sentence here", ["why does everyone get cooking wrong"], 0.6))

    def test_planner_never_emits_duplicates_or_exceeds_cadence(self):
        tmp, root = make_ws(topics="solo")
        self.addCleanup(tmp.cleanup)
        store = db.Store(root)
        self.addCleanup(store.close)   # registered after tmp.cleanup, so it runs first (Windows keeps the file locked)
        cfg = config.load(root)
        now = dt.datetime(2026, 1, 1, 6, 0)
        briefs = planner.plan_batch(store, cfg, 12, random.Random(3), now)
        texts = [f'{b["hook_text"]} {b["title"]}' for b in briefs]
        for i, t in enumerate(texts):
            for u in texts[:i]:
                self.assertLess(guard.similarity(t, u), cfg["novelty_threshold"])
        per_day = {}
        for b in briefs:
            per_day[b["scheduled"][:10]] = per_day.get(b["scheduled"][:10], 0) + 1
        self.assertLessEqual(max(per_day.values()), cfg["max_posts_per_day"])


class PlannerTests(unittest.TestCase):
    def test_unfilled_slots_are_flagged_for_human_never_invented(self):
        tmp, root = make_ws()
        self.addCleanup(tmp.cleanup)
        store, cfg = db.Store(root), config.load(root)
        self.addCleanup(store.close)   # registered after tmp.cleanup, so it runs first (Windows keeps the file locked)
        for b in planner.plan_batch(store, cfg, 6, random.Random(5)):
            for slot in b["human_fill"]:
                self.assertIn("{" + slot + "}", b["hook_text"])
            self.assertTrue(b["human_must_add"])

    def test_wildcard_slot_present_in_batches(self):
        tmp, root = make_ws()
        self.addCleanup(tmp.cleanup)
        store, cfg = db.Store(root), config.load(root)
        self.addCleanup(store.close)   # registered after tmp.cleanup, so it runs first (Windows keeps the file locked)
        briefs = planner.plan_batch(store, cfg, 3, random.Random(5))
        self.assertEqual(sum(b["wildcard"] for b in briefs), 1)

    def test_writer_cmd_failure_falls_back(self):
        tmp, root = make_ws()
        self.addCleanup(tmp.cleanup)
        store, cfg = db.Store(root), config.load(root)
        self.addCleanup(store.close)   # registered after tmp.cleanup, so it runs first (Windows keeps the file locked)
        cfg["writer_cmd"] = ["definitely-not-a-real-binary"]
        b = planner.plan_batch(store, cfg, 1, random.Random(5))[0]
        self.assertTrue(b["hook_text"])
        self.assertTrue(b["warnings"])


class HooksTests(unittest.TestCase):
    def test_evolve_prunes_loser_and_crosses_winners(self):
        tmp, root = make_ws()
        self.addCleanup(tmp.cleanup)
        store = db.Store(root)
        self.addCleanup(store.close)   # registered after tmp.cleanup, so it runs first (Windows keeps the file locked)
        q = store.templates("question")
        stats = {q[0]["id"]: [9.0, 2.0, 5], q[1]["id"]: [8.0, 3.0, 5], q[2]["id"]: [2.0, 9.0, 5]}
        before = len(store.templates("question"))
        log = hooks.evolve(store, stats)
        self.assertTrue(any("new #" in l for l in log))
        origins = [t["origin"] for t in store.templates("question")]
        self.assertTrue(any(o.startswith("cross:") for o in origins))
        self.assertGreater(len(store.templates("question")), 0)
        self.assertNotEqual(len(store.templates("question")), before - 5)


class ForecastTests(unittest.TestCase):
    def test_required_views_reality_check(self):
        need = forecast.required_views(10_000_000, 0.04, 40.0)
        self.assertAlmostEqual(need, 6.25e9)

    def test_days_to_goal(self):
        self.assertEqual(forecast.days_to_goal(100, 1.0, 1000), 10)
        self.assertIsNone(forecast.days_to_goal(0, 1.0, 1000))
        self.assertLess(forecast.days_to_goal(100, 1.1, 1000), 10)


class EndToEndCliTests(unittest.TestCase):
    def test_full_loop(self):
        tmp, root = make_ws()
        self.addCleanup(tmp.cleanup)
        d = ["--dir", str(root)]
        self.assertEqual(cli.main(d + ["plan", "-n", "3", "--seed", "1"]), 0)
        self.assertTrue((root / "next_batch.md").exists())
        for i in (1, 2, 3):
            self.assertEqual(cli.main(d + ["publish", f"b-000{i}", f"V{i}", "--at", "2026-01-03T10:00:00"]), 0)
            self.assertEqual(cli.main(d + ["log", f"b-000{i}", "--views", str(1000 * i), "--stayed-pct", str(50 + 10 * i),
                                           "--avg-view-pct", str(40 + 15 * i)]), 0)
        self.assertEqual(cli.main(d + ["report"]), 0)
        self.assertEqual(cli.main(d + ["cycle", "-n", "2", "--seed", "2"]), 0)
        self.assertEqual(cli.main(d + ["forecast"]), 0)
        self.assertEqual(cli.main(d + ["publish", "b-9999", "X"]), 1)

    def test_missing_workspace_is_clean_error(self):
        with tempfile.TemporaryDirectory() as t:
            self.assertEqual(cli.main(["--dir", str(Path(t) / "none"), "report"]), 2)


class LearningLoopTests(unittest.TestCase):
    def test_adaptive_beats_random_on_synthetic_channel(self):
        cfg = json.loads(json.dumps(config.DEFAULTS))
        cfg["topics"] = [f"t{i}" for i in range(8)]
        cfg["dimensions"]["topic"] = list(cfg["topics"])
        gains = []
        for seed in range(1, 6):
            a = statistics.mean(sim.run(cfg, 160, seed, adaptive=True)[-40:])
            r = statistics.mean(sim.run(cfg, 160, seed, adaptive=False)[-40:])
            gains.append(a / r - 1)
        self.assertGreater(statistics.mean(gains), 0.15, gains)
        self.assertGreater(sum(g > 0 for g in gains), 3)


if __name__ == "__main__":
    unittest.main()
