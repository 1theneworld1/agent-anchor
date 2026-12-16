"""Photo safety: people policy, relevance filter, Gemini vision check (fail-closed, counted), remake."""
import base64
import io
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from PIL import Image

from yt_growth import assets, autopilot, imagegen, script
from tests.test_yt_pipeline import AutopilotTests, good_script, make_root
from tests.test_yt_visuals import GenFixture, http_error, img_response, png, vision_response

TH = {"bg1": "#000000", "bg2": "#111111", "accent": "#ff0000"}


class RelevanceTests(unittest.TestCase):
    def test_subject_or_query_keywords_must_appear(self):
        r = assets.relevant
        self.assertTrue(r("Quibi launch event.jpg", "streaming device", "Quibi"))
        self.assertTrue(r("Free movie theater seats photo", "movie theater seats", ""))
        self.assertFalse(r("Cedar Fire California", "Roku streaming device", "Quibi"))
        self.assertFalse(r("Amazon Fire TV with remote", "Roku streaming device", "Quibi"))
        self.assertFalse(r("Air Force gavel", "bankruptcy court", "MoviePass"))
        self.assertFalse(r("anything", "", ""))

    def test_wikimedia_filters_by_title_description_and_categories(self):
        def page(name, desc="", cats=""):
            return {"title": f"File:{name}", "imageinfo": [{"width": 1600, "height": 900, "thumburl": f"http://x/{name}", "descriptionurl": "d",
                    "extmetadata": {"LicenseShortName": {"value": "CC0"}, "Artist": {"value": "A"},
                                    "ImageDescription": {"value": desc}, "Categories": {"value": cats}}}]}
        pages = {"1": page("Conference 2013.jpg", "Spanish CEO at a business meeting"),
                 "2": page("IMG_0042.jpg", "<b>Quibi</b> headquarters", "Quibi|Streaming"),
                 "3": page("Cedar Fire.jpg", "wildfire")}

        def get(url, headers=None, timeout=30):
            return json.dumps({"query": {"pages": pages}}).encode() if "commons" in url else png()
        with tempfile.TemporaryDirectory() as t:
            out = assets.wikimedia_many("streaming founders", Path(t), get, 5, subject="Quibi")
            unfiltered = assets.wikimedia_many("streaming founders", Path(t), get, 5)
        self.assertEqual([o["credit"].split(" by ")[0] for o in out], ["IMG_0042.jpg"])
        self.assertEqual(len(unfiltered), 3)

    def test_openverse_uses_title_and_tags(self):
        res = [{"license": "cc0", "url": "http://i/a.jpg", "title": "Untitled", "tags": [{"name": "quibi"}], "width": 1200, "height": 1200},
               {"license": "cc0", "url": "http://i/b.jpg", "title": "Beach", "tags": [{"name": "sea"}], "width": 1200, "height": 1200}]

        def get(url, headers=None, timeout=30):
            return json.dumps({"results": res}).encode() if "openverse" in url else png()
        with tempfile.TemporaryDirectory() as t:
            out = assets.openverse("founders", Path(t), get, 5, subject="Quibi")
        self.assertEqual(len(out), 1)


class PeopleDetectionTests(unittest.TestCase):
    def test_heuristic(self):
        self.assertEqual(script.people_in("Oysa Steve Jobs, Xerox teknolojisinden ilham almıştı.", "Apple Lisa"), ["Steve Jobs"])
        self.assertEqual(script.people_in("Ama Apple Lisa Ocak 1983'te çıktı.", "Apple Lisa"), [])
        self.assertEqual(script.people_in("Kovulan kurucu Stacy Spikes şirketi devraldı.", "MoviePass"), ["Stacy Spikes"])
        self.assertEqual(script.people_in("Sen vitrindeki posterleri düşün.", "Ratner"), [])

    def test_llm_list_is_merged_and_short_names_collapse_into_full_names(self):
        sc = {"narration": "Katzenberg ve Whitman topladı. Meg Whitman bunu biliyordu.", "people": ["Jeffrey Katzenberg", "Whitman"]}
        self.assertEqual(script.scene_people(sc, "Quibi"), ["Jeffrey Katzenberg", "Meg Whitman"])
        self.assertEqual(script.scene_people({"narration": "Sessiz sahne.", "people": "bad"}, "X"), [])


class VisionCheckTests(GenFixture):
    def photo(self, name="p.jpg", w=1600, h=900):
        b = io.BytesIO()
        Image.new("RGB", (w, h), (10, 120, 200)).save(b, "PNG")
        (self.dir / name).write_bytes(b.getvalue())
        return {"path": self.dir / name, "kind": "image", "source": "Wikimedia Commons", "credit": "p.jpg by A (CC0)", "url": ""}

    def test_approval_sends_small_jpeg_subject_and_allowed_names_and_is_counted(self):
        g = self.gen()
        a = self.photo()
        self.assertTrue(g.check(a, "Quibi", "Quibi raised money", ("Jeffrey Katzenberg",)))
        url, body, headers = self.vision[0]
        self.assertTrue(url.endswith("/models/gemini-flash-latest:generateContent"))
        self.assertEqual(headers["x-goog-api-key"], "k")
        text, img = body["contents"][0]["parts"]
        self.assertIn('VIDEO SUBJECT: "Quibi"', text["text"])
        self.assertIn("ALLOWED REAL PEOPLE (may appear): Jeffrey Katzenberg", text["text"])
        self.assertEqual(img["inline_data"]["mime_type"], "image/jpeg")
        self.assertLessEqual(max(Image.open(io.BytesIO(base64.b64decode(img["inline_data"]["data"]))).size), 768)
        self.assertEqual(g._read()["2026-12-16"], {"checks": 1, "check_tokens": 500})
        s = g.summary()
        self.assertEqual((s["photo_checks"], s["check_tokens"], s["images_generated"]), (1, 500, 0))
        self.assertTrue(a["ai_check"].startswith("approved"))

    def test_irrelevant_and_unallowed_person_are_rejected_allowed_person_passes(self):
        g = self.gen()
        self.verdict = vision_response(relevant=False, reason="a wildfire")
        a = self.photo("a.jpg")
        self.assertFalse(g.check(a, "Quibi", "s"))
        self.assertIn("not relevant", a["ai_check"])
        self.verdict = vision_response(person=True, allowed=False, name="Stranger")
        b = self.photo("b.jpg")
        self.assertFalse(g.check(b, "Quibi", "s"))
        self.assertIn("recognisable person", b["ai_check"])
        self.verdict = vision_response(person=True, allowed=True, name="Jeffrey Katzenberg")
        c = self.photo("c.jpg")
        self.assertTrue(g.check(c, "Quibi", "s", ("Jeffrey Katzenberg",)))

    def test_same_photo_same_context_is_checked_once(self):
        g = self.gen()
        a = self.photo()
        g.check(a, "Quibi", "s")
        g.check(a, "Quibi", "s")
        self.assertEqual(len(self.vision), 1)

    def test_fail_closed_on_error_unreadable_answer_missing_key_or_missing_file(self):
        def bad(url, body, headers, timeout=180):
            raise http_error(400)
        g = self.gen(bad)
        self.assertFalse(g.check(self.photo("a.jpg"), "Quibi", "s"))
        self.assertEqual(g.blocked, "")                                   # a bad request must not switch off illustrations
        self.verdict = {"candidates": [{"content": {"parts": [{"text": "not json"}]}}]}
        self.assertFalse(self.gen().check(self.photo("b.jpg"), "Quibi", "s"))
        self.assertFalse(self.gen().check({"path": self.dir / "missing.jpg", "kind": "image", "credit": ""}, "Quibi", "s"))
        with mock.patch.dict(os.environ, {"GEMINI_API_KEY": ""}):
            n = len(self.vision)
            self.assertFalse(self.gen().check(self.photo("c.jpg"), "Quibi", "s"))
            self.assertEqual(len(self.vision), n)

    def test_credit_error_waits_then_blocks_and_stays_closed(self):
        n = []

        def post(url, body, headers, timeout=180):
            n.append(1)
            raise http_error(402)
        g = self.gen(post, max_wait_sec=10)
        self.assertFalse(g.check(self.photo("a.jpg"), "Quibi", "s"))
        tries = len(n)
        self.assertFalse(g.check(self.photo("b.jpg"), "Quibi", "s"))
        self.assertEqual(len(n), tries)
        self.assertLessEqual(sum(self.sleeps), 10)
        self.assertIsNone(g.image("A symbolic scene of empty wallets"))     # shared block: no pointless illustration requests

    def test_check_budgets_per_video_and_per_day(self):
        g = self.gen(max_checks_per_video=1)
        self.assertTrue(g.check(self.photo("a.jpg"), "Quibi", "s"))
        b = self.photo("b.jpg")
        self.assertFalse(g.check(b, "Quibi", "s"))
        self.assertIn("budget", b["ai_check"])
        self.assertEqual(len(self.vision), 1)
        (self.dir / "usage.json").write_text(json.dumps({"2026-12-16": {"checks": 5}}))
        g2 = self.gen(max_checks_per_day=5)
        self.assertFalse(g2.check(self.photo("c.jpg"), "Quibi", "s"))
        self.assertEqual(len(self.vision), 1)

    def test_disabled_check_accepts_without_calls(self):
        g = self.gen(check_images=False)
        self.assertTrue(g.check(self.photo(), "Quibi", "s"))
        self.assertEqual(self.vision, [])

    def test_legacy_ledger_is_read_and_kept(self):
        (self.dir / "usage.json").write_text(json.dumps({"2026-12-16": 5}))
        g = self.gen()
        self.assertEqual(g.used_today(), 5)
        g.check(self.photo(), "Quibi", "s")
        self.assertEqual(g._read()["2026-12-16"], {"images": 5, "checks": 1, "check_tokens": 500})
        self.assertIsNotNone(g.image("A symbolic scene of falling arrows"))
        self.assertEqual(g._read()["2026-12-16"]["images"], 6)


class PersonPolicyTests(GenFixture):
    def setUp(self):
        super().setUp()
        self.urls = []

    def get(self, url, headers=None, timeout=30):
        self.urls.append(url)
        if "commons.wikimedia.org" in url:
            def pg(name, desc):
                return {"title": f"File:{name}", "imageinfo": [{"width": 1600, "height": 900, "thumburl": f"http://x/{name}", "descriptionurl": "d",
                        "extmetadata": {"LicenseShortName": {"value": "CC0"}, "Artist": {"value": "A"}, "ImageDescription": {"value": desc}}}]}
            return json.dumps({"query": {"pages": {"1": pg("Cedar.jpg", "wildfire"), "2": pg("Quibi one.jpg", "Quibi"),
                                                   "3": pg("Quibi two.jpg", "Quibi")}}}).encode()
        if "api.openverse.org" in url:
            return json.dumps({"results": []}).encode()
        return png()

    def asset(self, name, source="Wikipedia"):
        (self.dir / name).write_bytes(png())
        return {"path": self.dir / name, "kind": "image", "source": source, "credit": name, "url": ""}

    def test_people_scene_never_searches_and_uses_only_the_persons_own_article(self):
        g = self.gen()
        art = [self.asset("subject_article.jpg")]
        pool = [self.asset("katzenberg.jpg")]
        self.verdict = vision_response(person=True, allowed=True, name="Jeffrey Katzenberg")
        out = assets.pick_many("founders raising money", TH, {}, self.dir / "c", 1, 3, self.get, art, subject="Quibi", gen=g,
                               people=("Jeffrey Katzenberg",), person_pool=pool, scene_text="Katzenberg raised money",
                               gen_prompt="A golden hourglass leaking glowing sand into a dark void")
        self.assertEqual([u for u in self.urls if any(k in u for k in ("commons", "openverse", "nasa", "pexels"))], [])
        self.assertEqual(len(art), 1)                                             # the subject's article photos are not used here
        real = [a for a in out if a["kind"] == "image" and not a.get("synthetic")]
        self.assertEqual([a["credit"] for a in real], ["katzenberg.jpg"])
        self.assertTrue(any(a.get("synthetic") for a in out))
        self.assertIn("ALLOWED REAL PEOPLE (may appear): Jeffrey Katzenberg", self.vision[0][1]["contents"][0]["parts"][0]["text"])

    def test_wrong_person_photo_is_dropped_and_scene_falls_back_to_illustration(self):
        g = self.gen()
        self.verdict = vision_response(person=True, allowed=False, name="Somebody Else")
        out = assets.pick_many("founders", TH, {}, self.dir / "c", 1, 2, self.get, subject="Quibi", gen=g, people=("Jeffrey Katzenberg",),
                               person_pool=[self.asset("x.jpg")], gen_prompt="A cracked stone pedestal under a spotlight")
        self.assertEqual([a["source"] for a in out if a["kind"] == "image"], ["Gemini"])

    def test_illustration_naming_the_person_is_refused_then_motion(self):
        g = self.gen()
        out = assets.pick_many("founders", TH, {}, self.dir / "c", 1, 2, self.get, subject="Quibi", gen=g, people=("Jeffrey Katzenberg",),
                               gen_prompt="Katzenberg counting stacks of money")
        self.assertEqual([a["kind"] for a in out], ["motion", "motion"])
        self.assertEqual(self.calls, [])

    def test_irrelevant_search_results_are_dropped_before_any_check_is_paid_for(self):
        g = self.gen()
        out = assets.pick_many("streaming founders", TH, {"use_openverse": False}, self.dir / "c", 1, 1, self.get, subject="Quibi", gen=g,
                               scene_text="Quibi was founded")
        self.assertEqual(len(self.vision), 1)                                     # "Cedar.jpg" (wildfire) never reached Gemini
        self.assertEqual(out[0]["source"], "Wikimedia Commons")
        self.assertIn("Quibi one", out[0]["credit"])

    def test_rejected_candidate_moves_on_to_the_next(self):
        g = self.gen()
        self.verdict_queue = [vision_response(relevant=False, reason="wrong"), vision_response()]
        out = assets.pick_many("streaming founders", TH, {"use_openverse": False}, self.dir / "c", 1, 1, self.get, subject="Quibi", gen=g,
                               scene_text="Quibi was founded")
        self.assertEqual(len(self.vision), 2)
        self.assertIn("Quibi two", out[0]["credit"])

    def test_everything_rejected_ends_in_motion_graphics(self):
        g = self.gen()
        self.verdict = vision_response(relevant=False)
        out = assets.pick_many("streaming founders", TH, {"use_openverse": False}, self.dir / "c", 1, 2, self.get, subject="Quibi", gen=g)
        self.assertEqual([a["kind"] for a in out], ["motion", "motion"])


class AutopilotSafetyTests(unittest.TestCase):
    def run_tick(self, urls):
        s = good_script()
        s["scenes"][1].update(people=["Steve Jobs"], visual_query="jobs xerox visit", scene_type="illustration",
                              illustration_prompts=["A glowing computer mouse trapped inside a golden cage"])
        base = AutopilotTests().deps([])
        orig_get = base.http_get

        def llm(url, payload, headers=None, timeout=300):
            if "Propose" in payload.get("prompt", ""):
                return {"response": '{"subjects": []}'}
            return {"response": json.dumps(s)}

        def get(url, headers=None, timeout=30):
            urls.append(url)
            return orig_get(url, headers, timeout)
        base.llm_post, base.http_get = llm, get
        base.image_post = lambda url, body, headers, timeout=180: img_response()
        tmp, root = make_root(subjects={"pricing mistakes": ["Acme Corp"], "rebrands": ["Acme Corp"]})
        self.addCleanup(tmp.cleanup)
        with mock.patch.dict(os.environ, {"GEMINI_API_KEY": "k"}):
            autopilot.tick(root, AutopilotTests.NOW, base, live=False, seed=1)
        return root, base

    def test_person_scene_is_recorded_and_never_searched(self):
        urls = []
        root, _ = self.run_tick(urls)
        rec = json.loads(next(root.glob("*/videos/b-0001/script.json")).read_text(encoding="utf-8"))
        scene = rec["visuals"][1]
        self.assertEqual(scene["people"], ["Steve Jobs"])
        self.assertTrue(any(a["synthetic"] for a in scene["assets"]))
        self.assertFalse(any("jobs+xerox" in u for u in urls))                   # its visual_query was never used for a search
        self.assertIn("ai_usage", rec)
        self.assertEqual(rec["ai_usage"]["images_generated"], rec["synthetic_visuals"])

    def test_remake_keeps_subject_and_overwrites_the_video(self):
        root, deps = self.run_tick([])
        log = autopilot.remake(root, "brand-autopsy", "b-0001", deps)
        self.assertTrue(log[0].startswith("brand-autopsy: REMADE b-0001"), log)
        rec = json.loads(next(root.glob("*/videos/b-0001/script.json")).read_text(encoding="utf-8"))
        self.assertEqual((rec["subject"], rec["status"]), ("Acme Corp", "produced"))
        self.assertIn("no brief", autopilot.remake(root, "brand-autopsy", "b-0099", deps)[0])
        self.assertIn("unknown channel", autopilot.remake(root, "nope", "b-0001", deps)[0])


if __name__ == "__main__":
    unittest.main()
