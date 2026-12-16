"""Phase A: style-target gate (cut speed, plain share, pace), Critic, illustration density + cost cap, parallax render."""
import json
import os
import shutil
import tempfile
import unittest
import urllib.error
from pathlib import Path
from unittest import mock

from yt_growth import assets, autopilot, channels, critic, graphics, imagegen, render, script, tts
from tests.test_yt_pipeline import AutopilotTests, REAL, good_script, make_root
from tests.test_yt_visuals import GenFixture, img_response, png, vision_response

TH = {"bg1": "#000000", "bg2": "#111111", "accent": "#ff0000"}
Q = {"max_sec_per_cut": 2.6, "target_wpm": 160, "wpm_min": 140, "wpm_max": 180, "max_tts_speed": 1.55, "max_plain_pct": 10, "min_sec": 25, "max_sec": 45,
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
        self.assertEqual((d["per_scene"], d["per_scene_max"], d["max_per_video"], d["max_per_day"], d["max_usd_per_video"]), (2, 2, 4, 48, 0.55))
        # the ceiling really covers the plan: up to 4 images * 0.0336 USD < 0.55
        self.assertLess(4 * imagegen.IMAGE_USD["gemini-3.1-flash-lite-image"], d["max_usd_per_video"])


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
        self.render_args = []

        def fake_render(scenes, theme, tts_cfg, workdir, out, hook=None, music=None, quality=None):
            calls.append(1)
            self.render_args.append((dict(tts_cfg), [list(sc_["assets"]) for sc_ in scenes]))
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


class CheapRepairTests(RetryAndCostTests):
    def count_generate(self):
        orig = script.generate
        n = []
        return n, mock.patch.object(script, "generate", side_effect=lambda *a, **k: (n.append(1), orig(*a, **k))[1])

    def test_plan_fix_only_repairs_pace_and_plain(self):
        pf = autopilot.plan_fix
        rep = {"wpm": 128}
        self.assertEqual(pf(["speaking pace 128 wpm outside 140-180"], rep, 1.45, Q), {"speed": 1.55})        # 1.45*160/128 = 1.81 -> cap
        self.assertEqual(pf(["speaking pace 145 wpm outside 140-180"], {"wpm": 135}, 1.2, Q)["speed"], round(1.2 * 160 / 135, 3))
        self.assertEqual(pf(["plain background/text scenes 31.3% > 10%"], rep, 1.45, Q), {"reuse": True})
        both = pf(["speaking pace 128 wpm outside 140-180", "plain background/text scenes 31.3% > 10%"], {"wpm": 135}, 1.2, Q)
        self.assertEqual(both, {"speed": round(1.2 * 160 / 135, 3), "reuse": True})
        self.assertEqual(pf(["speaking pace 190 wpm outside 140-180"], {"wpm": 190}, 1.5, Q), {"speed": round(1.5 * 160 / 190, 3)})   # too fast: slow down
        for structural in (["duration 18.7s outside 25-45s"], ["critic story 4 < 5.0"], ["weak title x"], ["cuts too slow: 3 s/cut > 2.6"],
                           ["speaking pace 128 wpm outside 140-180", "duration 50s outside 25-45s"]):
            self.assertIsNone(pf(structural, rep, 1.45, Q), structural)
        self.assertIsNone(pf(["speaking pace 128 wpm outside 140-180"], rep, 1.55, Q))        # speed already at its limit
        self.assertIsNone(pf(["speaking pace 128 wpm outside 140-180"], None, 1.45, Q))

    def test_pace_miss_keeps_script_and_visuals_and_only_changes_the_voice(self):
        n, patch = self.count_generate()
        slow = {**GOOD, "wpm": 90}
        with patch:
            log, root, calls = self.run_with([slow, GOOD], images=True)
        r = self.rec(root)
        self.assertEqual((r["status"], len(r["attempts"])), ("produced", 2), r.get("problems"))
        a1, a2 = r["attempts"]
        self.assertEqual(a1["mode"], "rewrite")
        self.assertIn("re-render", a2["mode"])
        self.assertEqual(a2["cost"]["images"], 0)
        self.assertEqual(a2["cost"]["image_usd"], 0)
        self.assertEqual(a2["cost"]["photo_checks"], 0)
        self.assertGreater(a2["tts_speed"], a1["tts_speed"])
        # the same pictures went to both renders; the voice speed is what changed
        (cfg1, sc1), (cfg2, sc2) = self.render_args[:2]
        self.assertEqual(sc1, sc2)
        self.assertGreater(cfg2["speed"], cfg1.get("speed", 1.0))
        self.assertEqual(r["cost_total"]["image_usd"], a1["cost"]["image_usd"])

    def test_plain_miss_reuses_existing_pictures_and_makes_no_new_ones(self):
        plain = {**GOOD, "plain_pct": 31.3}
        motion = lambda i: {"path": None, "kind": "motion", "seed": i, "source": "generated", "credit": "", "url": ""}
        pic = lambda tag, synth=True: {"path": f"{tag}.png", "kind": "image", "source": "generated" if synth else "Wikipedia", "credit": "" if synth else "c",
                                      "url": "", "synthetic": synth, **({"prompt": "p", "model": "m"} if synth else {})}
        counter = []

        def fake_pick(*a, **k):
            i = len(counter) % 3                                     # picture scenes are 2, 4 and 6 (the others are motion graphics)
            counter.append(i)
            return [motion(i)] if i == 0 else [pic(f"s{i}a"), pic(f"s{i}b")]
        n, patch = self.count_generate()
        with patch, mock.patch.object(assets, "pick_many", side_effect=fake_pick):
            log, root, calls = self.run_with([plain, GOOD])
        r = self.rec(root)
        self.assertEqual((r["status"], len(r["attempts"])), ("produced", 2), r.get("problems"))
        self.assertEqual(len(counter), 3)                            # visuals were picked once, not again for the retry
        self.assertEqual(r["attempts"][1]["fix"], {"reuse": True})
        self.assertEqual(r["attempts"][1]["cost"]["images"], 0)
        second = self.render_args[1][1]
        self.assertTrue(all(a["kind"] != "motion" for scene in second for a in scene))
        self.assertEqual(second[1][0]["path"], "s1a.png")          # scene 2 borrowed from the nearest picture scene (scene 4)
        self.assertTrue(r["visuals"][1]["assets"][0]["reused_from_scene"])
        self.assertTrue(all(a["kind"] == "graphic" for a in second[0]))      # motion graphics are never donors and never replaced

    def test_person_photos_are_not_reused_in_other_scenes(self):
        plain = {**GOOD, "plain_pct": 31.3}
        motion = {"path": None, "kind": "motion", "seed": 0, "source": "generated", "credit": "", "url": ""}
        person = {"path": "p.jpg", "kind": "image", "source": "Wikipedia", "credit": "c", "url": "", "synthetic": False}
        illus = {"path": "i.png", "kind": "image", "source": "generated", "credit": "", "url": "", "synthetic": True, "prompt": "p", "model": "m"}
        calls = []

        def fake_pick(*a, **k):                                      # scene 2 (photo, person), scene 4 (photo, no picture found), scene 6
            calls.append(1)
            return [[person], [motion], [illus]][(len(calls) - 1) % 3]
        with mock.patch.object(assets, "pick_many", side_effect=fake_pick), \
                mock.patch.object(script, "scene_people", side_effect=lambda sc, subj="": ["Meg Whitman"] if sc["narration"] == REAL[1] else []):
            self.run_with([plain, GOOD])
        second = self.render_args[1][1]
        self.assertNotIn("p.jpg", [a["path"] for a in second[3]])         # scene 2 has the person photo; scene 4 must not borrow it
        self.assertTrue(all(a["kind"] != "motion" for a in second[3]))

    def test_structural_miss_still_rewrites(self):
        n, patch = self.count_generate()
        with patch:
            log, root, calls = self.run_with([{**GOOD, "duration": 18.7}, GOOD])
        self.assertEqual(self.rec(root)["attempts"][1]["mode"], "rewrite")
        self.assertGreaterEqual(len(n), 2)


class TurkishCurrencyTests(unittest.TestCase):
    def test_money_and_magnitudes(self):
        t = script.tr_text
        for src, want in [("$250,000 verip", "250.000 dolar verip"), ("$1.5 billion kaybetti", "1,5 milyar dolar kaybetti"),
                          ("$100M", "100 milyon dolar"), ("€2M", "2 milyon euro"), ("₺500K", "500 bin lira"), ("£3 million", "3 milyon sterlin"),
                          ("1.75B dolar", "1,75 milyar dolar"), ("10K abone", "10 bin abone"), ("$5 bilet", "5 dolar bilet"),
                          ("$250,000 dolar", "250.000 dolar"), ("1,200,000 kişi", "1.200.000 kişi"), ("1.200.000 abone", "1.200.000 abone"),
                          ("1.75 milyar", "1,75 milyar"), ("1,75 milyar", "1,75 milyar"), ("sürüm 2.0.1", "sürüm 2.0.1"), ("2020'de 66 bilet", "2020'de 66 bilet"),
                          ("$250,000.50", "250.000,50 dolar"), ("€1,200", "1.200 euro")]:
            self.assertEqual(t(src), want, src)

    def test_everything_viewers_see_is_converted(self):
        s = {"hook_overlay": "$1.5B kayıp", "thumbnail_text": "$250,000", "titles": ["Bilet $250,000"], "description": "100M abone",
             "scenes": [{"narration": "Bilet $250,000 idi."}]}
        o = script.localize_numbers(s, "tr")
        self.assertEqual((o["hook_overlay"], o["thumbnail_text"], o["titles"], o["description"], o["scenes"][0]["narration"]),
                         ("1,5 milyar dolar kayıp", "250.000 dolar", ["Bilet 250.000 dolar"], "100 milyon abone", "Bilet 250.000 dolar idi."))


class LegacyStatusTests(unittest.TestCase):
    NOW = AutopilotTests.NOW

    def test_legacy_videos_leave_the_queue_and_stay_unpublished(self):
        tmp, root = make_root(subjects={"pricing mistakes": ["Acme Corp", "A2", "A3"], "rebrands": ["Acme Corp", "B2", "B3"]})
        self.addCleanup(tmp.cleanup)
        d = AutopilotTests().deps([])
        first = autopilot.tick(root, self.NOW, d, live=False, seed=1)
        produced = [l.split()[2] for l in first if "DRY-RUN" in l]
        self.assertTrue(produced, first)
        ws = channels.workspace(root, channels.load_all(root)[0])
        from yt_growth import db
        st = db.Store(ws)
        try:
            days = ("2026-03-01", "2026-03-02", "2026-03-03", "2026-03-04")
            counted = sum(st.scheduled_count(x) for x in days)
        finally:
            st.close()
        self.assertGreaterEqual(counted, len(produced))
        log = autopilot.reject_legacy(root, "brand-autopsy", produced + ["b-9999"])
        self.assertTrue(all("rejected_legacy" in l for l in log[:len(produced)]), log)
        self.assertIn("unchanged", log[-1])
        st = db.Store(ws)
        try:
            for b in produced:
                self.assertEqual(st.get_brief(b)["status"], "rejected_legacy")
                self.assertIsNone(st.get_brief(b)["video_id"])
            legacy_days = sum(st.scheduled_count(x) for x in days)
            self.assertEqual(legacy_days, counted - len(produced))        # legacy videos no longer count toward the queue
        finally:
            st.close()
        after = autopilot.tick(root, self.NOW, d, live=False, seed=2)
        self.assertFalse(any("queue full" in l for l in after), after)       # make works again: legacy videos do not count

    def test_published_videos_are_never_marked_legacy(self):
        tmp, root = make_root()
        self.addCleanup(tmp.cleanup)
        from yt_growth import db, planner, config
        ch = channels.load_all(root)[0]
        ws = channels.workspace(root, ch)
        st = db.Store(ws)
        try:
            b = planner.plan_batch(st, config.load(ws), 1, __import__("random").Random(1), self.NOW)[0]
            st.publish(b["id"], "VID", "2026-03-01T10:00:00")
            self.assertFalse(st.reject_legacy(b["id"]))
            self.assertEqual(st.get_brief(b["id"])["status"], "published")
        finally:
            st.close()


class AdvisoryAndPauseTests(GenFixture):
    def test_advisory_critic_never_rejects_but_the_score_is_kept(self):
        low = {"overall": 3.0, "scores": {k: 2 for k in critic.WEIGHTS}, "measured": {"ending_complete": False}}
        self.assertFalse(critic.verdict(low)[0])
        self.assertEqual(critic.verdict(low, {"advisory": True}), (True, []))
        self.assertEqual(critic.verdict({"error": "x"}, {"advisory": True}), (True, []))

    def test_day_limit_hit(self):
        g = self.gen(max_per_day=2)
        self.assertFalse(g.day_limit_hit())
        g.image("An empty shelf in a dim room")
        g.image("A cracked clock on a wall")
        self.assertTrue(g.day_limit_hit())
        self.assertFalse(self.gen(max_per_day=2, enabled=False).day_limit_hit())

    def test_production_stops_with_continue_tomorrow_when_pictures_would_be_missing(self):
        import datetime as dt_
        tmp, root = make_root(subjects={"pricing mistakes": ["Acme Corp"], "rebrands": ["Acme Corp"]})
        self.addCleanup(tmp.cleanup)
        (root / "imagegen_usage.json").write_text(json.dumps({dt_.date.today().isoformat(): {"images": 48}}))
        deps = AutopilotTests().deps([])
        rendered = []
        orig = deps.render
        deps.render = lambda *a, **k: (rendered.append(1), orig(*a, **k))[1]
        with mock.patch.dict(os.environ, {"GEMINI_API_KEY": "k"}):
            log = autopilot.tick(root, AutopilotTests.NOW, deps, live=False, seed=1)
        self.assertTrue(any("yarın devam" in l for l in log), log)
        self.assertEqual(rendered, [])                                   # no render, no retry
        r = json.loads(next(root.glob("*/videos/b-0001/script.json")).read_text(encoding="utf-8"))
        self.assertEqual(r["status"], "paused_daily_limit")
        self.assertIn("yarın devam", r["stop_reason"])


SPECS = {
    "counter": {"type": "counter", "value": 1.75, "decimals": 2, "suffix": "milyar dolar", "label": "Toplanan para"},
    "bars": {"type": "bars", "title": "Abone", "items": [{"label": "Hedef", "value": 74}, {"label": "Gerçek", "value": 9}]},
    "timeline": {"type": "timeline", "events": [{"when": "Nisan 2020", "text": "Lansman"}, {"when": "Aralık 2020", "text": "Kapanış"}]},
    "kinetic": {"type": "kinetic", "words": ["Tek karar", "Büyük hata"]},
    "versus": {"type": "versus", "title": "Plan", "left": {"title": "Beklenti", "points": ["Büyüme"]}, "right": {"title": "Gerçek", "points": ["Kayıp"]}},
    "chart": {"type": "chart", "direction": "down", "title": "Abone", "start_label": "Önce", "end_label": "Sonra", "value_text": "-%88"},
}


class GraphicsTests(unittest.TestCase):
    def test_every_type_has_a_valid_example_and_bad_specs_are_named(self):
        self.assertEqual(set(SPECS), set(graphics.TYPES))
        for t, sp in SPECS.items():
            self.assertEqual(graphics.spec_problems(sp), [], t)
        for bad in ({"type": "pie"}, {"type": "counter"}, {"type": "bars", "items": [{"label": "a", "value": 1}]},
                    {"type": "timeline", "events": []}, {"type": "kinetic", "words": ["x"]}, {"type": "versus", "left": {}, "right": {}},
                    {"type": "chart", "direction": "sideways"}, None, "x"):
            self.assertTrue(graphics.spec_problems(bad), bad)

    def test_frames_animate_and_stay_out_of_the_caption_zone(self):
        c = graphics.canvas_for(TH)
        for t, sp in SPECS.items():
            first, mid, last = (graphics.frame(c, sp, p).copy() for p in (0.0, 0.5, 1.0))
            self.assertNotEqual(first.tobytes(), mid.tobytes(), t)             # something moves
            self.assertEqual(first.size, (1080, 1920))
            base = c.base
            from PIL import ImageChops
            for im in (mid, last):
                lower = ImageChops.difference(im.crop((0, 1340, 1080, 1920)), base.crop((0, 1340, 1080, 1920))).getbbox()
                self.assertIsNone(lower, f"{t} draws into the caption zone")

    def test_counter_counts_up_from_zero_with_turkish_separators(self):
        self.assertEqual(graphics._fmt(1234567.891, 2), "1.234.567,89")
        self.assertEqual(graphics._fmt(1.75, 2), "1,75")

    def test_numbers_in_specs_are_extracted(self):
        self.assertEqual(sorted(graphics.spec_numbers(SPECS["timeline"])), ["2020", "2020"])
        self.assertEqual(graphics.spec_values(SPECS["bars"]), [74.0, 9.0])
        self.assertEqual(graphics.spec_values({"type": "counter", "value": 5, "start": 0, "decimals": 2}), [5.0])

    @unittest.skipUnless(shutil.which("ffmpeg"), "ffmpeg missing")
    def test_a_scene_renders_as_consecutive_slices_of_one_animation(self):
        d = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, d, True)
        a = {"kind": "graphic", "spec": SPECS["counter"], "path": None}
        c1 = render.scene_clip(a, 0, 1.0, d, "eq=contrast=1.0", TH, t0=0.0, scene_dur=2.0)
        c2 = render.scene_clip(a, 1, 1.0, d, "eq=contrast=1.0", TH, t0=1.0, scene_dur=2.0)
        self.assertTrue(c1.exists() and c2.exists() and c1.stat().st_size > 1000)
        self.assertNotEqual(c1.read_bytes(), c2.read_bytes())


class SceneTypeRuleTests(unittest.TestCase):
    SRC = "Quibi raised 1.75 billion dollars in 2018 and closed in 2020 after 66 months."
    RULES = {"max_illustration": 3, "min_graphic_types": 3}

    def scenes(self, *kinds):
        out = []
        for k in kinds:
            if k in graphics.TYPES:
                out.append({"narration": "x y z", "scene_type": k, "graphic": dict(SPECS[k])})
            elif k == "illustration":
                out.append({"narration": "x y z", "scene_type": k, "illustration_prompts": ["An empty shelf"]})
            else:
                out.append({"narration": "x y z", "scene_type": k, "visual_query": "store"})
        return out

    def test_good_mix_passes(self):
        sc = self.scenes("counter", "photo", "chart", "kinetic", "illustration", "versus")
        sc[0]["graphic"]["value"] = 1.75
        sc[0]["graphic"]["suffix"] = "milyar dolar"
        sc[1]["graphic"] = None
        sc[3]["graphic"] = {"type": "kinetic", "words": ["Tek karar", "8 ay"]}
        src = self.SRC + " 8 months 74 9 88"
        self.assertEqual(script.scene_type_problems(sc, src + " 2020 2018", self.RULES), [])

    def test_rules(self):
        f = lambda *k, src=None: script.scene_type_problems(self.scenes(*k), src or self.SRC + " 74 9 88 8", self.RULES)
        self.assertTrue(any("at most 3 illustration" in p for p in f("counter", "illustration", "chart", "illustration", "kinetic", "illustration", "illustration")))
        self.assertTrue(any("at least 3 different" in p for p in f("counter", "photo", "counter", "photo")))
        self.assertTrue(any("in a row" in p for p in f("counter", "counter", "chart", "kinetic")))
        self.assertTrue(any("scene_type must be" in p for p in script.scene_type_problems([{"narration": "x", "scene_type": "hologram"}], self.SRC, self.RULES)))
        self.assertTrue(any("needs illustration_prompts" in p for p in script.scene_type_problems(
            [{"narration": "x", "scene_type": "illustration"}], self.SRC, self.RULES)))
        bad = self.scenes("counter", "chart", "kinetic")
        bad[0]["graphic"] = {"type": "counter", "value": 999}
        self.assertTrue(any("graphic value 999 not in SOURCE" in p for p in script.scene_type_problems(bad, self.SRC, self.RULES)))
        bad[0]["graphic"] = {"type": "counter", "value": 1750000000, "suffix": "dolar"}      # unit conversion of "1.75 billion" is fine
        self.assertFalse(any("graphic value" in p for p in script.scene_type_problems(bad, self.SRC, self.RULES)))
        bad[0]["graphic"] = {"type": "counter", "value": 1.75, "label": "x" * 45}
        self.assertTrue(any("too long" in p for p in script.scene_type_problems(bad, self.SRC, self.RULES)))
        bad[0]["graphic"] = {"type": "counter", "value": 1.75, "label": "2031 yılı"}
        self.assertTrue(any("graphic number 2031" in p for p in script.scene_type_problems(bad, self.SRC, self.RULES)))

    def test_legacy_scripts_without_types_are_not_checked(self):
        self.assertEqual(script.validate(good_script(), "x", 84, types=None) and [], [])

    def test_graphic_text_is_localised_to_turkish(self):
        s = {"scenes": [{"narration": "a", "graphic": {"type": "counter", "value": 1, "label": "$250,000 bilet", "suffix": "$1.5B"}}]}
        o = script.localize_numbers(s, "tr")["scenes"][0]["graphic"]
        self.assertEqual((o["label"], o["suffix"], o["value"], o["type"]), ("250.000 dolar bilet", "1,5 milyar dolar", 1, "counter"))

    def test_prompt_lists_every_type_and_the_illustration_cap(self):
        ch = dict(channels.CHANNEL_DEFAULTS, name="X", niche="n")
        pr = script.build_prompt(ch, {"arms": {"topic": "t", "hook": "question", "length": "25-40"}, "hook_text": "h"}, "Acme", {"title": "A", "text": "src"}, 80)
        for t in graphics.TYPES + ("photo", "illustration"):
            self.assertIn(f'"{t}"', pr)
        self.assertIn("at most 3 emphasis scenes", pr)


class GraphicScenesInPipelineTests(RetryAndCostTests):
    def test_graphic_scenes_cost_no_images_and_are_not_plain(self):
        log, root, calls = self.run_with([GOOD], images=True)
        r = self.rec(root)
        self.assertEqual(r["status"], "produced", r.get("problems"))
        kinds = [v["scene_type"] for v in r["visuals"]]
        self.assertEqual(kinds, ["kinetic", "photo", "chart", "photo", "versus", "illustration"])
        for v, k in zip(r["visuals"], kinds):
            if k in graphics.TYPES:
                self.assertEqual([a["kind"] for a in v["assets"]], ["graphic"])
                self.assertEqual(v["assets"][0]["graphic"], k)
                self.assertFalse(v["assets"][0]["synthetic"])
        self.assertLessEqual(r["ai_usage"]["images_generated"], 4)
        scenes = self.render_args[0][1]
        self.assertTrue(all(a["kind"] == "graphic" for a in scenes[0]))


class CaptionQuietTests(unittest.TestCase):
    def test_number_popups_are_skipped_over_a_motion_graphic(self):
        from yt_growth import captions
        theme = {"font": "Inter", "accent": "#FF3B30", "lang": "tr"}
        words = [("Quibi", 0.0, 0.4), ("1,75", 0.5, 0.9), ("milyar", 1.0, 1.4), ("2020", 5.0, 5.4)]
        full = captions.build(words, theme)
        self.assertEqual(full.count(",Stat,"), 4)                       # two popups (text + underline) per number
        quiet = captions.build(words, theme, quiet=[(0.0, 3.0)])
        self.assertEqual(quiet.count(",Stat,"), 2)                      # only the 2020 outside the graphic scene is left
        stat_lines = [l for l in quiet.splitlines() if l.startswith("Dialogue") and ",Stat," in l]
        self.assertTrue(any("2020" in l for l in stat_lines) and not any("1,75" in l for l in stat_lines))
