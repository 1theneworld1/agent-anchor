"""Openverse, NASA, Gemini image generation (budgets, waiting, safety, synthetic marking) and source ordering."""
import base64
import io
import json
import os
import tempfile
import unittest
import urllib.error
from pathlib import Path
from unittest import mock

from PIL import Image

from yt_growth import assets, autopilot, imagegen, upload
from tests.test_yt_pipeline import AutopilotTests, good_script, make_root


def png(w=900, h=1200) -> bytes:
    b = io.BytesIO()
    Image.new("RGB", (w, h), (30, 60, 90)).save(b, "PNG")
    return b.getvalue()


def img_response():
    return {"id": "i", "steps": [{"type": "model_output", "content": [{"type": "image", "data": base64.b64encode(png()).decode(),
                                                                       "mime_type": "image/jpeg"}]}]}


def vision_response(relevant=True, person=False, allowed=False, name=None, tokens=500, reason="ok"):
    ans = {"relevant": relevant, "recognizable_person": person, "person_name": name, "person_is_allowed": allowed, "reason": reason}
    return {"candidates": [{"content": {"parts": [{"text": json.dumps(ans)}]}}], "usageMetadata": {"totalTokenCount": tokens}}


def http_error(code, retry_after=None):
    return urllib.error.HTTPError("u", code, "x", {"Retry-After": str(retry_after)} if retry_after else {}, None)


class GenFixture(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.dir = Path(self.tmp.name)
        env = mock.patch.dict(os.environ, {"GEMINI_API_KEY": "k"})
        env.start()
        self.addCleanup(env.stop)
        self.calls, self.sleeps, self.vision = [], [], []
        self.verdict = vision_response()
        self.verdict_queue = []

    def gen(self, post=None, **cfg):
        def default(url, body, headers, timeout=180):
            if "generateContent" in url:
                self.vision.append((url, body, headers))
                return self.verdict_queue.pop(0) if self.verdict_queue else self.verdict
            self.calls.append((url, body, headers))
            return img_response()
        return imagegen.Generator(cfg, self.dir / "cache", self.dir / "usage.json", "navy and red", post or default,
                                  sleep=self.sleeps.append, today="2026-12-16")


class SafePromptTests(unittest.TestCase):
    def test_accepts_symbolic_scenes(self):
        self.assertEqual(imagegen.safe_prompt("An empty shelf in a dim room", "Acme Corp"), "An empty shelf in a dim room")

    def test_rejects_people_logos_documents_photos_and_the_subjects_name(self):
        for bad in ["A logo of a falling company", "Photo of a crowded store", "Newspaper headline about the crash",
                    "Acme Corp building at night", "The CEO signing a contract", "short"]:
            self.assertIsNone(imagegen.safe_prompt(bad, "Acme Corp"), bad)


class ImageGenTests(GenFixture):
    def test_generates_flags_synthetic_and_sends_safety_rules(self):
        g = self.gen()
        a = g.image("A cracked mirror reflecting an empty street", "Acme")
        url, body, headers = self.calls[0]
        self.assertTrue(url.endswith("/v1beta/interactions"))
        self.assertEqual(body["model"], "gemini-3.1-flash-lite-image")
        self.assertEqual(body["response_format"], {"type": "image", "aspect_ratio": "9:16", "image_size": "1K"})
        text = body["input"][0]["text"]
        self.assertIn("no brand logos", text)
        self.assertIn("do not depict any real or recognisable person", text)
        self.assertIn("not a photograph", text)
        self.assertEqual(headers["x-goog-api-key"], "k")
        self.assertTrue(a["synthetic"] and a["source"] == "Gemini" and "AI-generated" in a["credit"])
        with Image.open(a["path"]) as im:
            self.assertEqual(im.size, (900, 1200))
        self.assertEqual(g.used_today(), 1)

    def test_limits_per_video_and_per_day(self):
        g = self.gen(max_per_video=2, max_per_day=10)
        out = [g.image(f"A symbolic scene number {c} of shapes") for c in "abcd"]
        self.assertEqual([o is not None for o in out], [True, True, False, False])
        self.assertEqual(len(self.calls), 2)
        (self.dir / "usage.json").write_text(json.dumps({"2026-12-16": 5}))
        g2 = self.gen(max_per_day=5)
        self.assertIsNone(g2.image("Another symbolic scene of shapes"))
        self.assertEqual(len(self.calls), 2)

    def test_cache_hit_costs_no_daily_budget(self):
        self.gen().image("A symbolic scene of falling arrows")
        g2 = self.gen()
        self.assertIsNotNone(g2.image("A symbolic scene of falling arrows"))
        self.assertEqual((len(self.calls), g2.used_today()), (1, 1))

    def test_waits_on_429_then_succeeds(self):
        seq = [http_error(429, 2), http_error(429, 3), None]

        def post(url, body, headers, timeout=180):
            e = seq.pop(0)
            if e:
                raise e
            return img_response()
        g = self.gen(post)
        self.assertIsNotNone(g.image("A symbolic scene of waiting clocks"))
        self.assertEqual(self.sleeps, [2.0, 3.0])

    def test_402_waits_a_bounded_time_then_gives_up_and_stays_off(self):
        n = []

        def post(url, body, headers, timeout=180):
            n.append(1)
            raise http_error(402)
        g = self.gen(post, max_wait_sec=20)
        self.assertIsNone(g.image("A symbolic scene of empty wallets"))
        self.assertLessEqual(sum(self.sleeps), 20)
        tries = len(n)
        self.assertIsNone(g.image("A symbolic scene of other shapes"))     # blocked: no more waiting or requests
        self.assertEqual(len(n), tries)
        self.assertIn("402", g.blocked)

    def test_other_errors_and_missing_key_or_disabled_fall_back(self):
        def post(url, body, headers, timeout=180):
            raise http_error(400)
        self.assertIsNone(self.gen(post).image("A symbolic scene of broken glass"))
        self.assertIsNone(self.gen(enabled=False).image("A symbolic scene of broken glass"))
        with mock.patch.dict(os.environ, {"GEMINI_API_KEY": ""}):
            self.assertIsNone(self.gen().image("A symbolic scene of broken glass"))
        self.assertEqual(self.calls, [])

    def test_unsafe_prompt_never_reaches_the_api(self):
        self.assertIsNone(self.gen().image("The logo of Acme Corp", "Acme Corp"))
        self.assertEqual(self.calls, [])


class OpenverseNasaTests(unittest.TestCase):
    def get(self, url, headers=None, timeout=30):
        self.urls.append(url)
        if "api.openverse.org" in url:
            def r(lic, name, w=1200, h=1600, mature=False):
                return {"license": lic, "license_version": "4.0", "url": f"http://img/{name}.jpg", "title": name, "creator": "Kim",
                        "attribution": f'"{name}" by Kim is licensed under CC {lic.upper()} 4.0.', "width": w, "height": h,
                        "foreign_landing_url": f"http://l/{name}", "mature": mature}
            return json.dumps({"results": [r("by-nc", "nc"), r("by-nd", "nd"), r("by", "good"), r("cc0", "small", 300, 300),
                                           r("by-sa", "adult", mature=True), r("cc0", "fine")]}).encode()
        if "images-api.nasa.gov/search" in url:
            return json.dumps({"collection": {"items": [{"data": [{"title": "Saturn V", "nasa_id": "KSC-1", "center": "KSC"}],
                                                         "href": "http://nasa/manifest.json",
                                                         "links": [{"href": "http://nasa/thumb.jpg", "render": "image"}]}]}}).encode()
        if url == "http://nasa/manifest.json":
            return json.dumps(["http://nasa/a~orig.jpg", "http://nasa/a~large.jpg", "http://nasa/a~thumb.jpg"]).encode()
        if url.endswith(".jpg"):
            return png() if "html" not in url else b"<html>not an image</html>"
        raise OSError("offline")

    def setUp(self):
        self.urls = []

    def test_openverse_licence_size_and_mature_filter_and_credit(self):
        with tempfile.TemporaryDirectory() as t:
            out = assets.openverse("shelf", Path(t), self.get, 5)
        self.assertEqual([o["credit"].split('"')[1] for o in out], ["good", "fine"])
        self.assertTrue(all(o["credit"].endswith("via Openverse") for o in out))
        q = self.urls[0]
        self.assertIn("license=cc0%2Cpdm%2Cby%2Cby-sa", q)
        self.assertIn("mature=false", q)

    def test_openverse_rejects_download_that_is_not_an_image(self):
        def get(url, headers=None, timeout=30):
            if "api.openverse.org" in url:
                return json.dumps({"results": [{"license": "cc0", "url": "http://img/html.jpg", "width": 1200, "height": 1200}]}).encode()
            return b"<html>blocked</html>"
        with tempfile.TemporaryDirectory() as t:
            self.assertEqual(assets.openverse("x", Path(t), get), [])
            self.assertEqual(list(Path(t).iterdir()), [])

    def test_nasa_uses_large_rendition_and_credits(self):
        with tempfile.TemporaryDirectory() as t:
            out = assets.nasa("saturn v launch", Path(t), self.get, 1)
        self.assertEqual(out[0]["source"], "NASA")
        self.assertIn("public domain", out[0]["credit"])
        self.assertIn("NASA / KSC", out[0]["credit"])
        self.assertIn("https://nasa/a~large.jpg", self.urls)     # forced to https, large rendition chosen

    def test_nasa_only_for_space_topics(self):
        for q, subj, hit in [("empty store", "Blockbuster", False), ("rocket launch", "Apollo 11", True), ("crowd", "Moon landing", True)]:
            self.urls.clear()
            with tempfile.TemporaryDirectory() as t:
                assets.pick_many(q, {"bg1": "#000000", "bg2": "#111111", "accent": "#ff0000"},
                                 {"use_wikimedia": False, "use_openverse": False}, Path(t), 1, 2, self.get, subject=subj)
            self.assertEqual(any("images-api.nasa.gov" in u for u in self.urls), hit, (q, subj))


class OrderingTests(GenFixture):
    def get(self, url, headers=None, timeout=30):
        if "api.openverse.org" in url:
            return json.dumps({"results": [{"license": "cc0", "url": "http://img/o.jpg", "title": "empty shelf photo", "width": 1200, "height": 1600}]}).encode()
        return png()

    def asset(self, name):
        (self.dir / name).write_bytes(png())
        return {"path": self.dir / name, "kind": "image", "source": "Wikipedia", "credit": name, "url": ""}

    def test_concrete_scene_real_first_abstract_scene_illustration_first(self):
        th = {"bg1": "#000000", "bg2": "#111111", "accent": "#ff0000"}
        g = self.gen()
        art = [self.asset("art.jpg")]
        concrete = assets.pick_many("shelf", th, {"use_wikimedia": False}, self.dir / "c", 1, 3, self.get, art, gen=g, subject="Acme")
        self.assertEqual([a["source"] for a in concrete if a["kind"] != "motion"], ["Wikipedia", "Openverse"])
        self.assertEqual(self.calls, [])                                     # concrete scenes never spend image credits
        abstract = assets.pick_many("shelf", th, {"use_wikimedia": False}, self.dir / "c", 2, 3, self.get,
                                    [self.asset("a2.jpg")], abstract=True, gen_prompt="An empty shelf in a dim room", gen=g, subject="Acme")
        self.assertEqual([a["source"] for a in abstract if a["kind"] != "motion"][:2], ["Gemini", "Wikipedia"])
        self.assertEqual(len(self.calls), 1)

    def test_generation_failure_falls_back_to_motion(self):
        def post(url, body, headers, timeout=180):
            raise http_error(402)
        g = self.gen(post, max_wait_sec=1)
        pool = assets.pick_many("x", {"bg1": "#000000", "bg2": "#111111", "accent": "#ff0000"}, {"use_wikimedia": False, "use_openverse": False},
                                self.dir / "c", 1, 2, self.get, abstract=True, gen_prompt="A symbolic scene of empty wallets", gen=g)
        self.assertEqual([p["kind"] for p in pool], ["motion", "motion"])

    def test_no_asset_repeats_across_scenes(self):
        seen = set()
        th = {"bg1": "#000000", "bg2": "#111111", "accent": "#ff0000"}
        a = assets.pick_many("shelf", th, {"use_wikimedia": False}, self.dir / "c", 1, 1, self.get, seen=seen)
        b = assets.pick_many("shelf", th, {"use_wikimedia": False}, self.dir / "c", 2, 1, self.get, seen=seen)
        self.assertEqual(a[0]["source"], "Openverse")
        self.assertEqual(b[0]["kind"], "motion")


class SyntheticMarkingTests(unittest.TestCase):
    def run_tick(self, post_image):
        s = good_script()
        s["scenes"][1].update(abstract=True, illustration_prompt="An empty shelf in a dim room")
        s["scenes"][3].update(abstract=True, illustration_prompt="A falling arrow over a cracked floor")

        def post(url, payload, headers=None, timeout=300):
            if "Propose" in payload.get("prompt", ""):
                return {"response": '{"subjects": []}'}
            return {"response": json.dumps(s)}
        tmp, root = make_root(subjects={"pricing mistakes": ["Acme Corp"], "rebrands": ["Acme Corp"]})
        self.addCleanup(tmp.cleanup)
        ups = []
        deps = AutopilotTests().deps(ups)
        deps.llm_post, deps.image_post = post, post_image
        with mock.patch.dict(os.environ, {"GEMINI_API_KEY": "k"}):
            autopilot.tick(root, AutopilotTests.NOW, deps, live=True, seed=1)
        rec = json.loads(next(root.glob("*/videos/b-0001/script.json")).read_text(encoding="utf-8"))
        return rec, ups, root

    def test_generated_images_are_marked_synthetic_in_script_json_and_credits(self):
        rec, ups, root = self.run_tick(lambda url, body, headers, timeout=180: img_response())
        flat = [v for sc in rec["visuals"] for v in sc["assets"]]
        syn = [v for v in flat if v["synthetic"]]
        self.assertEqual(len(syn), rec["synthetic_visuals"])
        self.assertTrue(1 <= len(syn) <= 16)               # per-scene illustrations, bounded by max_per_video
        self.assertTrue(all(v["source"] == "Gemini" and v["prompt"] and v["model"] for v in syn))
        self.assertTrue(rec["contains_synthetic_media"])
        self.assertIn(imagegen.CREDIT, rec["credits"])
        self.assertIn(imagegen.CREDIT, ups[0]["description"] if "description" in ups[0] else json.dumps(ups[0]))
        self.assertTrue(ups[0]["status"]["containsSyntheticMedia"])
        self.assertEqual(json.loads((root / "imagegen_usage.json").read_text()).popitem()[1]["images"], len(syn))

    def test_credit_failure_still_produces_the_video_without_synthetic_images(self):
        def boom(url, body, headers, timeout=180):
            raise http_error(402)
        with mock.patch.object(imagegen.time, "sleep", lambda s: None):
            rec, ups, _ = self.run_tick(boom)
        self.assertEqual(rec["status"], "produced")
        self.assertEqual(rec["synthetic_visuals"], 0)
        self.assertTrue(rec["image_generation_log"])
        self.assertTrue(ups[0]["status"]["containsSyntheticMedia"])         # voice is synthetic regardless


if __name__ == "__main__":
    unittest.main()
