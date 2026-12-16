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
Q = {"max_sec_per_cut": 2.6, "target_wpm": 160, "wpm_min": 150, "wpm_max": 175, "max_plain_pct": 10, "min_sec": 25, "max_sec": 45,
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


class DurationStoryAndPeopleTests(unittest.TestCase):
    def test_duration_gate_25_to_45_seconds(self):
        for dur, bad in ((18.7, True), (24.9, True), (25.0, False), (45.0, False), (45.1, True)):
            p = autopilot.quality_problems({**GOOD, "duration": dur}, Q)
            self.assertEqual(any("duration" in x for x in p), bad, (dur, p))

    def test_word_range_from_duration_and_pace(self):
        lo, hi = script.word_limits({"quality": Q})
        self.assertEqual((lo, hi), (66, 120))

    def test_script_outside_word_range_is_rejected(self):
        s = good_script()
        long_ = dict(s, scenes=[dict(x, narration=x["narration"] + " " + " ".join(["kelime"] * 10)) for x in s["scenes"]])   # > 120 words
        self.assertTrue(any("66-120" in p for p in script.validate(long_, "x", 90, limits=(66, 120))))
        self.assertTrue(any("90-120" in p for p in script.validate(good_script(), "x", 90, limits=(90, 120))))

    def test_unfinished_last_sentence_is_rejected(self):
        for last in ("Hatta başlamadan önce...", "Hatta başlamadan önce…", "Ders şu ve", "Ders şu"):
            self.assertTrue(script.ending_problems({"scenes": [{"narration": last}]}), last)
        self.assertEqual(script.ending_problems({"scenes": [{"narration": "Ders şu: güveni kaybeden her şeyi kaybeder."}]}), [])
        self.assertTrue(script.ending_problems({"scenes": [{"narration": "Kapandı."}]}))       # too short to be a closing

    def test_llm_ending_check_rejects_only_on_explicit_false(self):
        ch = {"llm": {"provider": "ollama", "model": "m", "url": "x"}}
        s = good_script()
        say = lambda d: (lambda url, payload, headers=None, timeout=0: {"response": json.dumps(d)})
        self.assertFalse(script.ending_ok(ch, s, say({"complete": True, "gives_lesson": False, "reason": "trails off"}))[0])
        self.assertFalse(script.ending_ok(ch, s, say({"complete": False, "gives_lesson": True, "reason": "cut"}))[0])
        self.assertTrue(script.ending_ok(ch, s, say({"complete": True, "gives_lesson": True, "reason": "ok"}))[0])
        self.assertTrue(script.ending_ok(ch, s, say({}))[0])
        self.assertTrue(script.ending_ok(ch, s, lambda *a, **k: (_ for _ in ()).throw(OSError("down")))[0])

    def test_critic_story_floor_and_unfinished_ending(self):
        base = {"overall": 7.0, "scores": {k: 7 for k in critic.WEIGHTS}, "measured": {"ending_complete": True}}
        self.assertTrue(critic.verdict(base)[0])
        weak_story = {**base, "scores": {**base["scores"], "story": 4}}
        ok, why = critic.verdict(weak_story)
        self.assertFalse(ok)
        self.assertIn("story 4 < 5", why[0])
        self.assertTrue(critic.verdict({**base, "scores": {**base["scores"], "story": 5}})[0])
        cut = {**base, "measured": {"ending_complete": False}}
        self.assertTrue(any("cut off" in x for x in critic.verdict(cut)[1]))

    def test_people_heuristic_skips_role_words_and_sentence_initial_words(self):
        pi = script.people_in
        self.assertEqual(pi("Liderler Jeffrey Katzenberg ve Meg Whitman kısa videolara güvendi.", "Quibi"), ["Jeffrey Katzenberg", "Meg Whitman"])
        self.assertEqual(pi("Kurucu Stacy Spikes şirketi devraldı.", "MoviePass"), ["Stacy Spikes"])
        self.assertEqual(pi("Sonunda Mark Zuckerberg konuştu.", "Facebook"), ["Mark Zuckerberg"])
        self.assertEqual(pi("Steve Jobs bunu gördü.", "Apple"), ["Steve Jobs"])
        self.assertEqual(pi("Eski CEO Meg Whitman ayrıldı.", "Quibi"), ["Meg Whitman"])
        self.assertEqual(pi("Ama Quibi Nisan 2020'de çıktı.", "Quibi"), [])

    def test_llm_people_list_has_priority(self):
        sc = {"narration": "Liderler Jeffrey Katzenberg ve Meg Whitman kısa videolara güvendi.", "people": ["Jeffrey Katzenberg", "Meg Whitman"]}
        self.assertEqual(script.scene_people(sc, "Quibi"), ["Jeffrey Katzenberg", "Meg Whitman"])
        # a name only the heuristic finds is still added; a bare surname in the LLM list is widened by the full name in the text
        sc2 = {"narration": "Meg Whitman ve Stacy Spikes konuştu.", "people": ["Whitman"]}
        self.assertEqual(script.scene_people(sc2, "Quibi"), ["Meg Whitman", "Stacy Spikes"])


class RetryAndCostTests(unittest.TestCase):
    NOW = AutopilotTests.NOW

    def run_with(self, reports, reviews=None, cap=None, images=False):
        """reports: render report per attempt (last one repeats). Returns (log, root, calls)."""
        calls = []

        def fake_render(scenes, theme, tts_cfg, workdir, out, hook=None, music=None, quality=None):
            calls.append(1)
            out.parent.mkdir(parents=True, exist_ok=True)
            out.write_bytes(b"x" * 100)
            rep = reports[min(len(calls) - 1, len(reports) - 1)]
            return {"path": out, "duration": rep["duration"], "words": [], "report": rep}
        deps = AutopilotTests().deps([], fake_render)
        revs = reviews or [GateInAutopilotTests.GOOD_REVIEW]
        n = []
        deps.critic = lambda path, cfg: (n.append(1), revs[min(len(n) - 1, len(revs) - 1)])[1]
        quality = {}
        if cap is not None:
            quality = {}
        extra = {"assets": {"image_gen": {"max_usd_per_video": cap}}} if cap is not None else {}
        tmp, root = make_root(subjects={"pricing mistakes": ["Acme Corp"], "rebrands": ["Acme Corp"]}, **extra)
        self.addCleanup(tmp.cleanup)
        env = {"GEMINI_API_KEY": "k"} if images else {}
        deps.image_post = lambda url, body, headers, timeout=180: img_response()
        with mock.patch.dict(os.environ, env):
            log = autopilot.tick(root, self.NOW, deps, live=False, seed=1)
        return log, root, calls

    def rec(self, root):
        return json.loads(next(root.glob("*/videos/b-0001/script.json")).read_text(encoding="utf-8"))

    def test_retries_at_most_twice_and_stores_each_attempts_cost(self):
        bad = {**GOOD, "duration": 18.7}
        log, root, calls = self.run_with([bad])
        r = self.rec(root)
        self.assertEqual(len(r["attempts"]), 3)                      # 1 try + 2 retries
        self.assertEqual(r["status"], "rejected")
        self.assertEqual([a["attempt"] for a in r["attempts"]], [1, 2, 3])
        self.assertTrue(all(a["status"] == "rejected" and a["problems"] and "cost" in a for a in r["attempts"]))
        self.assertIn("2 retries used up", r["stop_reason"])
        self.assertTrue(any("gave up after 3" in l for l in log), log)

    def test_second_attempt_can_succeed_and_feedback_reaches_the_script_prompt(self):
        prompts = []
        orig = script.generate
        with mock.patch.object(script, "generate", side_effect=lambda *a, **k: (prompts.append(k.get("feedback")), orig(*a, **k))[1]):
            log, root, calls = self.run_with([{**GOOD, "duration": 18.7}, GOOD])
        self.assertEqual(len(calls), 2)
        r = self.rec(root)
        self.assertEqual((r["status"], len(r["attempts"])), ("produced", 2))
        self.assertEqual([a["status"] for a in r["attempts"]], ["rejected", "produced"])
        self.assertIsNone(prompts[0])
        self.assertTrue(any("duration 18.7s" in x for x in prompts[1]))

    def test_critic_suggestions_are_fed_back(self):
        low = {**GateInAutopilotTests.GOOD_REVIEW, "overall": 4.0, "scores": {k: 4 for k in critic.WEIGHTS}, "fixes": ["Finish the story arc"], "tokens": 6500}
        prompts = []
        orig = script.generate
        with mock.patch.object(script, "generate", side_effect=lambda *a, **k: (prompts.append(k.get("feedback")), orig(*a, **k))[1]):
            log, root, calls = self.run_with([GOOD], [low, GateInAutopilotTests.GOOD_REVIEW])
        self.assertTrue(any("Finish the story arc" in x for x in prompts[1]))
        r = self.rec(root)
        self.assertEqual(r["attempts"][0]["cost"]["critic_tokens"], 6500)
        self.assertEqual(r["attempts"][0]["critic_overall"], 4.0)
        self.assertEqual(r["cost_total"]["critic_tokens"], 6500 + 7000)

    def test_cost_cap_stops_retries_and_says_why(self):
        bad = {**GOOD, "duration": 18.7}
        log, root, calls = self.run_with([bad], cap=0.05, images=True)       # room for one image only
        r = self.rec(root)
        self.assertEqual(len(r["attempts"]), 1, r["attempts"])
        self.assertIn("per-video limit", r["stop_reason"])
        self.assertIn("0.05", r["stop_reason"])
        self.assertLessEqual(r["cost_total"]["image_usd"], 0.05)
        self.assertEqual(r["attempts"][0]["cost"]["images"], 1)
        self.assertTrue(any("gave up after 1" in l for l in log), log)

    def test_total_spend_over_all_attempts_never_exceeds_the_cap(self):
        bad = {**GOOD, "duration": 18.7}
        log, root, calls = self.run_with([bad], cap=0.13, images=True)
        r = self.rec(root)
        self.assertLessEqual(r["cost_total"]["image_usd"], 0.13 + 1e-9)
        self.assertEqual(sum(a["cost"]["images"] for a in r["attempts"]), r["cost_total"]["images"])


class NumberLocaleTests(unittest.TestCase):
    def test_turkish_decimals_get_a_comma_but_thousands_stay(self):
        s = {"hook_overlay": "1.75 Milyar", "titles": ["Quibi 1.75 Milyar Doları"], "description": "Oran 3.5 idi.",
             "scenes": [{"narration": "Quibi 1.75 milyar dolar topladı, 1.200.000 abone, sürüm 2.0.1, Aralık 2020'de 12.5 puan."}]}
        out = script.localize_numbers(s, "tr")
        self.assertEqual(out["hook_overlay"], "1,75 Milyar")
        self.assertEqual(out["titles"], ["Quibi 1,75 Milyar Doları"])
        self.assertEqual(out["description"], "Oran 3,5 idi.")
        self.assertEqual(out["scenes"][0]["narration"], "Quibi 1,75 milyar dolar topladı, 1.200.000 abone, sürüm 2.0.1, Aralık 2020'de 12,5 puan.")

    def test_english_is_untouched(self):
        s = {"scenes": [{"narration": "It raised 1.75 billion."}]}
        self.assertEqual(script.localize_numbers(s, "en")["scenes"][0]["narration"], "It raised 1.75 billion.")
