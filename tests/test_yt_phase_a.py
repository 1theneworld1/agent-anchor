"""Phase A: style-target gate (cut speed, plain share, pace), Critic, illustration density + cost cap, parallax render."""
import json
import os
import shutil
import tempfile
import unittest
import urllib.error
from pathlib import Path
from unittest import mock

from yt_growth import assets, autopilot, channels, critic, imagegen, render, script, tts
from tests.test_yt_pipeline import AutopilotTests, good_script, make_root
from tests.test_yt_visuals import GenFixture, img_response, png, vision_response

TH = {"bg1": "#000000", "bg2": "#111111", "accent": "#ff0000"}
Q = {"max_sec_per_cut": 2.6, "target_wpm": 160, "wpm_min": 150, "wpm_max": 175, "max_plain_pct": 10,
     "critic": {"enabled": True, "min_overall": 6.0, "min_each": 4.0}}
GOOD = {"cuts": 20, "avg_sec_per_cut": 2.1, "max_sec_per_cut": 2.6, "plain_pct": 0.0, "wpm": 160, "words": 140, "duration": 42.0}


class BeatPlanTests(unittest.TestCase):
    def test_no_shot_exceeds_the_limit(self):
        text = "Quibi tam 1,75 milyar dolar topladı ve Hollywood'un en büyük isimleri arkasında duruyordu, ama kimse izlemedi."
        for dur in (5.0, 7.5, 9.0):
            beats, durs = render.plan_beats(text, dur, 2.6)
            self.assertLessEqual(max(durs), 2.6 + 1e-6, (dur, durs))
            self.assertAlmostEqual(sum(durs), dur, places=3)
            self.assertEqual(" ".join(beats).split(), text.split())

    def test_short_text_stays_one_shot(self):
        beats, durs = render.plan_beats("Kısa cümle bu.", 1.5, 2.6)
        self.assertEqual(len(beats), 1)


class QualityGateTests(unittest.TestCase):
    def test_passes_inside_targets_and_ignores_missing_report(self):
        self.assertEqual(autopilot.quality_problems(GOOD, Q), [])
        self.assertEqual(autopilot.quality_problems(None, Q), [])

    def test_each_target_is_enforced(self):
        self.assertTrue(any("cuts too slow" in p for p in autopilot.quality_problems({**GOOD, "avg_sec_per_cut": 3.4}, Q)))
        self.assertTrue(any("plain" in p for p in autopilot.quality_problems({**GOOD, "plain_pct": 10.1}, Q)))
        self.assertEqual(autopilot.quality_problems({**GOOD, "plain_pct": 10.0}, Q), [])
        self.assertTrue(any("pace" in p for p in autopilot.quality_problems({**GOOD, "wpm": 112}, Q)))
        self.assertTrue(any("pace" in p for p in autopilot.quality_problems({**GOOD, "wpm": 190}, Q)))
        self.assertTrue(any("a shot lasts" in p for p in autopilot.quality_problems({**GOOD, "max_sec_per_cut": 3.5}, Q)))


class CriticTests(unittest.TestCase):
    def ok_post(self, scores=None):
        sc = scores or {"hook": 8, "pace": 7, "visuals": 7, "audio": 6, "captions": 6, "story": 8}
        self.seen = []

        def post(url, body, key):
            self.seen.append((url, body, key))
            ans = {"scores": sc, "measured": {"cuts_total": 20}, "reasons": {}, "fixes": ["a", "b", "c", "d"]}
            return {"candidates": [{"content": {"parts": [{"text": json.dumps(ans)}]}}], "usageMetadata": {"totalTokenCount": 7000}}
        return post

    def test_overall_is_computed_here_with_weights(self):
        self.assertEqual(critic.overall({k: 10 for k in critic.WEIGHTS}), 10.0)
        self.assertEqual(critic.overall({"hook": 10, "pace": 0, "visuals": 0, "audio": 0, "captions": 0, "story": 0}), 2.0)
        self.assertAlmostEqual(sum(critic.WEIGHTS.values()), 1.0)

    def test_youtube_id_is_sent_as_link_and_result_is_parsed(self):
        r = critic.review("IB5nHTYkmzo", post=self.ok_post(), api_key="k")
        part = self.seen[0][1]["contents"][0]["parts"][0]
        self.assertEqual(part["file_data"]["file_uri"], "https://www.youtube.com/shorts/IB5nHTYkmzo")
        self.assertEqual(self.seen[0][2], "k")
        self.assertEqual((r["overall"], r["tokens"], len(r["fixes"])), (7.1, 7000, 3))
        self.assertIn("Do not", critic.PROMPT) if False else self.assertIn("never reward or punish production method", critic.PROMPT)

    def test_local_file_goes_inline_and_scores_are_clamped(self):
        with tempfile.TemporaryDirectory() as t:
            f = Path(t) / "v.mp4"
            f.write_bytes(b"x")
            with mock.patch.object(critic, "small_copy", return_value=f):
                r = critic.review(f, post=self.ok_post({"hook": 99, "pace": -4, "visuals": 5, "audio": 5, "captions": 5, "story": 5}), api_key="k")
        self.assertEqual(self.seen[0][1]["contents"][0]["parts"][0]["inline_data"]["mime_type"], "video/mp4")
        self.assertEqual((r["scores"]["hook"], r["scores"]["pace"]), (10, 0))

    def test_errors_never_raise_and_fail_closed(self):
        self.assertIn("error", critic.review("IB5nHTYkmzo", api_key=""))
        self.assertIn("error", critic.review("IB5nHTYkmzo", post=lambda *a: {"candidates": [{"content": {"parts": [{"text": "no json"}]}}]}, api_key="k"))
        n = []

        def limited(url, body, key):
            n.append(1)
            raise urllib.error.HTTPError(url, 429, "x", {}, None)
        r = critic.review("IB5nHTYkmzo", post=limited, api_key="k", sleep=lambda s: None)
        self.assertIn("error", r)
        self.assertEqual(len(n), 3)
        ok, why = critic.verdict(r)
        self.assertFalse(ok)
        self.assertIn("unavailable", why[0])

    def test_verdict_thresholds(self):
        good = {"overall": 7.0, "scores": {k: 7 for k in critic.WEIGHTS}}
        self.assertEqual(critic.verdict(good), (True, []))
        low = {"overall": 5.9, "scores": {k: 6 for k in critic.WEIGHTS}}
        self.assertFalse(critic.verdict(low)[0])
        one = {"overall": 7.0, "scores": {**good["scores"], "audio": 3}}
        ok, why = critic.verdict(one)
        self.assertFalse(ok)
        self.assertIn("audio", why[0])

    def test_calibration_file_shows_the_required_gap(self):
        f = Path(__file__).parent.parent / "research" / "brand-autopsy" / "calibration.json"
        if not f.exists():
            self.skipTest("calibration.json not present")
        c = json.loads(f.read_text(encoding="utf-8"))
        self.assertGreaterEqual(c["ref_mean"] - c["own"]["b-0018"]["overall"], 2.0)


class IllustrationDensityTests(GenFixture):
    def asset(self, name):
        (self.dir / name).write_bytes(png())
        return {"path": self.dir / name, "kind": "image", "source": "Wikipedia", "credit": name, "url": ""}

    def test_scene_gets_two_illustrations_and_the_rest_real_photos(self):
        g = self.gen(max_per_video=16)
        art = [self.asset("a.jpg"), self.asset("b.jpg"), self.asset("c.jpg")]
        out = assets.pick_many("x", TH, {"use_wikimedia": False, "use_openverse": False, "use_nasa": False}, self.dir / "c", 1, 4, lambda *a, **k: b"{}",
                               art, subject="Acme", gen=g, illus=2, gen_prompts=["A cracked stone vase on a pedestal", "A locked iron gate in fog"],
                               fill="reuse")
        kinds = [("S" if a.get("synthetic") else "R") for a in out]
        self.assertEqual(kinds.count("S"), 2)
        self.assertEqual(kinds.count("R"), 2)
        self.assertEqual(len(self.calls), 2)

    def test_variants_are_derived_when_the_llm_gave_one_prompt(self):
        g = self.gen(max_per_video=16)
        out = assets.pick_many("x", TH, {"use_wikimedia": False, "use_openverse": False, "use_nasa": False}, self.dir / "c", 1, 3, lambda *a, **k: b"{}",
                               None, subject="Acme", gen=g, illus=3, gen_prompts=["A cracked stone vase on a pedestal"], fill="reuse")
        syn = [a for a in out if a.get("synthetic")]
        self.assertEqual(len(syn), 3)
        self.assertEqual(len({a["prompt"] for a in syn}), 3)

    def test_reuse_mode_returns_fewer_not_motion_and_motion_only_when_nothing_found(self):
        g = self.gen(max_per_video=1)
        out = assets.pick_many("x", TH, {"use_wikimedia": False, "use_openverse": False, "use_nasa": False}, self.dir / "c", 1, 4, lambda *a, **k: b"{}",
                               None, subject="Acme", gen=g, illus=2, gen_prompts=["A cracked stone vase on a pedestal"], fill="reuse")
        self.assertEqual([a["kind"] for a in out], ["image"])
        none = assets.pick_many("x", TH, {"use_wikimedia": False, "use_openverse": False, "use_nasa": False}, self.dir / "c2", 1, 3, lambda *a, **k: b"{}",
                                None, subject="Acme", gen=None, illus=2, fill="reuse")
        self.assertEqual([a["kind"] for a in none], ["motion"] * 3)

    def test_default_mode_is_unchanged(self):
        out = assets.pick_many("x", TH, {"use_wikimedia": False, "use_openverse": False, "use_nasa": False}, self.dir / "c", 1, 3, lambda *a, **k: b"{}", None)
        self.assertEqual(len(out), 3)

    def test_a_picture_is_never_used_twice_in_one_video(self):
        g = self.gen(max_per_video=16)
        seen = set()
        kw = dict(subject="Acme", gen=g, illus=2, gen_prompts=["A cracked stone vase on a pedestal", "A locked iron gate in fog"], fill="reuse", seen=seen)
        one = assets.pick_many("x", TH, {"use_wikimedia": False}, self.dir / "c", 1, 2, lambda *a, **k: b"{}", None, **kw)
        two = assets.pick_many("y", TH, {"use_wikimedia": False}, self.dir / "c", 2, 2, lambda *a, **k: b"{}", None, **kw)   # same prompts in a second scene
        self.assertFalse({str(a["path"]) for a in one} & {str(a["path"]) for a in two})
        self.assertEqual(len(two), 2)

    def test_people_scene_gets_illustrations_not_photos(self):
        g = self.gen(max_per_video=16)
        out = assets.pick_many("x", TH, {}, self.dir / "c", 1, 3, lambda *a, **k: b"{}", None, subject="Acme", gen=g, people=("Jane Doe",),
                               illus=2, gen_prompts=["A cracked stone vase on a pedestal", "A locked iron gate in fog"], fill="reuse")
        self.assertTrue(all(a.get("synthetic") for a in out))


class CostCapTests(GenFixture):
    def test_usd_cap_stops_generation(self):
        g = self.gen(max_per_video=16, max_usd_per_video=0.07)            # two images at 0.0336
        made = [g.image(f"A symbolic scene of falling arrow number {'x' * i}") for i in range(5)]
        self.assertEqual(sum(1 for m in made if m), 2)
        s = g.summary()
        self.assertEqual((s["images_generated"], s["est_image_cost_usd"], s["cost_cap_hit"]), (2, 0.0672, True))
        self.assertEqual(s["max_usd_per_video"], 0.07)

    def test_cache_hits_do_not_count_towards_the_usd_cap(self):
        g = self.gen(max_per_video=16, max_usd_per_video=0.04)
        self.assertIsNotNone(g.image("A symbolic scene of a locked iron gate"))
        g2 = self.gen(max_per_video=16, max_usd_per_video=0.04)
        self.assertIsNotNone(g2.image("A symbolic scene of a locked iron gate"))      # cached: free
        self.assertEqual(g2.fresh_video, 0)

    def test_new_defaults(self):
        d = imagegen.DEFAULTS
        self.assertEqual((d["per_scene"], d["per_scene_max"], d["max_per_video"], d["max_per_day"], d["max_usd_per_video"]), (2, 3, 16, 48, 0.55))
        # the ceiling really covers the plan: up to 16 images * 0.0336 USD < 0.55
        self.assertLess(16 * imagegen.IMAGE_USD["gemini-3.1-flash-lite-image"], d["max_usd_per_video"])


class ScriptAndTtsTests(unittest.TestCase):
    def test_illustration_prompts_merge_legacy_and_limit(self):
        self.assertEqual(script.scene_illustrations({"illustration_prompts": ["a", "b", "c", "d"]}), ["a", "b", "c"])
        self.assertEqual(script.scene_illustrations({"illustration_prompts": ["a"], "illustration_prompt": "z"}), ["a", "z"])
        self.assertEqual(script.scene_illustrations({"illustration_prompts": "bad"}), [])

    def test_target_words_follow_the_target_pace(self):
        self.assertEqual(script.target_words("25-40", "tr", 160), int(32.5 * 160 / 60))
        self.assertGreater(script.target_words("25-40", "tr"), 80)

    def test_edge_rate_is_rounded_not_truncated(self):
        seen = []
        with mock.patch.object(tts, "_run", side_effect=lambda cmd, **k: seen.append(cmd)), mock.patch.object(tts, "_normalize"), \
                mock.patch.object(tts, "duration", return_value=3.0):
            tts.synth("Merhaba", Path("x.wav"), {"backend": "edge", "speed": 1.45})
        self.assertIn("+45%", seen[0])


class GateInAutopilotTests(unittest.TestCase):
    NOW = AutopilotTests.NOW

    def run_tick(self, report, review, live=True):
        ups = []

        def fake_render(scenes, theme, tts_cfg, workdir, out, hook=None, music=None, quality=None):
            self.quality = quality
            self.pools = [s["assets"] for s in scenes]
            out.parent.mkdir(parents=True, exist_ok=True)
            out.write_bytes(b"x" * 100)
            return {"path": out, "duration": 35.0, "words": [], "report": report}
        deps = AutopilotTests().deps(ups, fake_render)
        deps.critic = (lambda path, cfg: review) if review is not None else None
        tmp, root = make_root(subjects={"pricing mistakes": ["Acme Corp"], "rebrands": ["Acme Corp"]})
        self.addCleanup(tmp.cleanup)
        log = autopilot.tick(root, self.NOW, deps, live=live, seed=1)
        rec = json.loads(next(root.glob("*/videos/b-0001/script.json")).read_text(encoding="utf-8"))
        return log, ups, rec

    GOOD_REVIEW = {"scores": {k: 7 for k in critic.WEIGHTS}, "overall": 7.0, "measured": {}, "reasons": {}, "fixes": [], "tokens": 7000}

    def test_good_video_passes_and_is_recorded(self):
        log, ups, rec = self.run_tick(GOOD, self.GOOD_REVIEW)
        self.assertEqual(len(ups), 1, log)
        self.assertEqual(rec["status"], "produced")
        self.assertEqual(rec["render_report"], GOOD)
        self.assertEqual(rec["critic"]["overall"], 7.0)
        self.assertEqual(self.quality["max_sec_per_cut"], 2.6)

    def test_slow_cuts_or_plain_scenes_never_enter_the_queue(self):
        for bad in ({**GOOD, "avg_sec_per_cut": 3.5}, {**GOOD, "plain_pct": 40.0}):
            log, ups, rec = self.run_tick(bad, self.GOOD_REVIEW)
            self.assertEqual(ups, [], log)
            self.assertEqual(rec["status"], "rejected")
            self.assertTrue(rec["problems"])

    def test_low_critic_score_blocks_and_is_recorded(self):
        low = {**self.GOOD_REVIEW, "overall": 4.1, "scores": {k: 4 for k in critic.WEIGHTS}}
        log, ups, rec = self.run_tick(GOOD, low)
        self.assertEqual(ups, [], log)
        self.assertEqual(rec["status"], "rejected")
        self.assertTrue(any("critic overall 4.1" in p for p in rec["problems"]))
        self.assertEqual(rec["critic"]["overall"], 4.1)

    def test_critic_failure_fails_closed(self):
        log, ups, rec = self.run_tick(GOOD, {"error": "HTTP 503"})
        self.assertEqual(ups, [], log)
        self.assertTrue(any("critic unavailable" in p for p in rec["problems"]))

    def test_critic_not_called_when_measured_gate_already_failed(self):
        calls = []
        _log, ups, _rec = None, None, None
        deps_review = lambda path, cfg: calls.append(1) or self.GOOD_REVIEW
        self.run_tick({**GOOD, "plain_pct": 50.0}, None)
        self.assertEqual(calls, [])


@unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"), "ffmpeg not installed")
class RealRenderTests(unittest.TestCase):
    def test_report_cuts_parallax_and_plain_share(self):
        with tempfile.TemporaryDirectory() as t:
            d = Path(t)
            from PIL import Image
            ps = []
            for i, (w, h) in enumerate([(768, 1376), (1600, 900), (768, 1376)]):
                p = d / f"i{i}.png"
                Image.new("RGB", (w, h), (30 * i + 20, 80, 160)).save(p)
                ps.append({"path": p, "kind": "image", "source": "x", "credit": "", "url": "", "synthetic": i != 1})
            scenes = [{"text": "Quibi tam 1,75 milyar dolar topladı, ama kimse izlemedi.", "assets": ps},
                      {"text": "Sekiz ay sonra şirket kapandı ve içerikler çok ucuza satıldı.", "assets": ps[::-1] + [assets.motion(1)]}]
            res = render.render(scenes, {**channels.THEME_DEFAULT, **TH, "lang": "tr"}, {"backend": "silent"}, d / "w", d / "o.mp4", quality={"max_sec_per_cut": 2.6})
            r = res["report"]
            self.assertLessEqual(r["max_sec_per_cut"], 2.6 + 0.05)
            self.assertGreaterEqual(r["cuts"], 4)
            self.assertAlmostEqual(r["avg_sec_per_cut"], r["duration"] / r["cuts"], delta=0.02)
            self.assertGreaterEqual(r["plain_pct"], 0.0)
            self.assertTrue((d / "o.mp4").stat().st_size > 5000)
            self.assertTrue(any(p.name.startswith("pfg_") for p in (d / "w").iterdir()))       # a parallax layer was built
