import datetime as dt
import json
import random
import shutil
import subprocess
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from unittest import mock

from yt_growth import (analytics, assets, autopilot, captions, channels, config, db, llm, research, script,
                       tts, upload)

SOURCE = ("Acme Corp was founded in 1998 and became a household name. " * 4 +
          "In 2004 the company doubled its prices, and by 2006 half of its customers had left. " * 3 +
          "Analysts later blamed the pricing decision for the decline of the brand. " * 3)


REAL = [
    "1998'de kurulan bu marka tek bir kararla battı. Peki o karar neydi?",
    "Marka büyüyordu, müşteriler sadıktı ve kimse tehlikeyi görmüyordu bile.",
    "Ama 2004'te yönetim fiyatları ikiye katlamaya karar verdi, sen olsan ne yapardın?",
    "Müşterilerin yarısı 2006'ya kadar sessizce gitti ve bir daha geri dönmedi, rakipler ise sessizce büyüdü.",
    "Asıl sorun fiyat değildi, markaya duyulan güvenin yavaşça erimesiydi ve bunu kimse zamanında fark etmedi.",
    "Cevap buydu: tek bir fiyat kararı, 1998'de kurulan markayı bitirdi.",
]


SCENE_TYPES = [
    {"scene_type": "kinetic", "graphic": {"type": "kinetic", "words": ["Tek karar", "Büyük hata"]}},
    {"scene_type": "photo"},
    {"scene_type": "chart", "graphic": {"type": "chart", "direction": "down", "title": "Müşteri", "start_label": "Önce", "end_label": "Sonra"}},
    {"scene_type": "photo"},
    {"scene_type": "versus", "graphic": {"type": "versus", "title": "Beklenti", "left": {"title": "Plan", "points": ["Büyüme"]},
                                          "right": {"title": "Gerçek", "points": ["Kayıp"]}}},
    {"scene_type": "illustration", "illustration_prompts": ["An empty shelf in a dim room"]},
]


def good_script(n_scenes=6, words=14):
    if words == 14:
        scenes = [{"narration": t, "visual_query": "empty store", **extra} for t, extra in zip(REAL, SCENE_TYPES)]
    else:
        body = " ".join(["kelime"] * (words - 4))
        scenes = [{"narration": f"Marka 1998 yılında kuruldu {body}.", "visual_query": "empty store"}] * n_scenes
    return {"titles": ["Acme Corp neden battı? Fiyat hatası", "Acme Corp: 2004 kararı"], "thumbnail_text": "Fiyat hatası",
            "hook_overlay": "MARKA NASIL BİTTİ", "scenes": scenes, "tags": ["marka"], "description": "Kısa bir vaka analizi.",
            "open_loops": [{"question": "Peki o karar neydi?", "opens": 1, "closes": 6}], "loop_line": REAL[-1]}


def fake_get(url, headers=None, timeout=30):
    if "list=search" in url:
        return json.dumps({"query": {"search": [{"title": "Acme Corp"}]}}).encode()
    if "prop=extracts" in url:
        import urllib.parse
        title = urllib.parse.parse_qs(urllib.parse.urlparse(url).query).get("titles", [""])[0]
        if title != "Acme Corp":          # exact-title lookup of an unknown page: missing, so research falls back to search
            return json.dumps({"query": {"pages": {"-1": {"title": title, "missing": ""}}}}).encode()
        return json.dumps({"query": {"pages": {"1": {"title": "Acme Corp", "extract": SOURCE}}}}).encode()
    if "generator=images" in url:
        return json.dumps({"query": {"pages": {}}}).encode()
    if "commons.wikimedia.org" in url:
        return json.dumps({"query": {"pages": {}}}).encode()
    raise OSError("offline")


def fake_post(url, payload, headers=None, timeout=300):
    prompt = payload.get("prompt", "")
    if "Propose" in prompt:
        return {"response": json.dumps({"subjects": ["Acme Corp"]})}
    return {"response": json.dumps(good_script())}


def make_root(**over):
    tmp = tempfile.TemporaryDirectory()
    root = Path(tmp.name)
    ch = {"name": "Brand Autopsy", "niche": "brand failures", "topics": ["pricing mistakes", "rebrands"],
          "tts": {"backend": "silent"}, "max_posts_per_day": 1, "length_buckets": ["25-40"],
          "theme": {"brand_tag": "Brand Autopsy"}}
    ch.update(over)
    (root / "channels.json").write_text(json.dumps([ch]))
    return tmp, root


class ScriptTests(unittest.TestCase):
    def test_valid_script_passes(self):
        self.assertEqual(script.validate(good_script(), SOURCE, 84), [])

    def test_invented_number_rejected(self):
        s = good_script()
        s["scenes"][1]["narration"] = "Satışlar 73 yüzde düştü " + "kelime " * 10
        self.assertTrue(any("73" in p for p in script.validate(s, SOURCE, 84)))

    def test_placeholder_and_length_rejected(self):
        s = good_script()
        s["scenes"][0]["narration"] = "{fact} " + "kelime " * 10
        self.assertTrue(any("placeholder" in p for p in script.validate(s, SOURCE, 84)))
        self.assertTrue(script.validate(good_script(words=3), SOURCE, 84))

    def test_generate_retries_with_feedback(self):
        calls = []
        def post(url, payload, headers=None, timeout=0):
            calls.append(payload["prompt"])
            bad = len(calls) == 1
            return {"response": json.dumps(good_script(words=2) if bad else good_script())}
        ch = dict(channels.CHANNEL_DEFAULTS, name="X", niche="n")
        brief = {"arms": {"topic": "t", "hook": "question", "length": "25-40"}, "hook_text": "h"}
        out = script.generate(ch, brief, "Acme Corp", {"title": "Acme", "text": SOURCE}, post)
        self.assertEqual(len(calls), 3)           # two script attempts + the ending check
        self.assertIn("rejected", calls[1])
        self.assertTrue(out["scenes"])

    def test_parse_json_tolerates_fences(self):
        self.assertEqual(llm.parse_json('```json\n{"a": 1}\n```'), {"a": 1})


class AssetsAndResearchTests(unittest.TestCase):
    def test_wikipedia_grounding(self):
        g = research.wikipedia("Acme", "en", fake_get)
        self.assertEqual(g["title"], "Acme Corp")
        self.assertIn("CC BY-SA", g["credit"])

    def test_wikimedia_license_filter_and_credit(self):
        def get(url, headers=None, timeout=30):
            if "commons.wikimedia.org" in url:
                return json.dumps({"query": {"pages": {
                    "1": {"title": "File:Bad.jpg", "imageinfo": [{"width": 2000, "thumburl": "http://x/bad.jpg",
                          "extmetadata": {"LicenseShortName": {"value": "All rights reserved"}}}]},
                    "2": {"title": "File:Good.jpg", "imageinfo": [{"width": 2000, "thumburl": "http://x/good.jpg",
                          "descriptionurl": "http://x/d", "extmetadata": {"LicenseShortName": {"value": "CC BY-SA 4.0"},
                          "Artist": {"value": "<a>Jane</a>"}}}]}}}}).encode()
            return b"JPEGDATA"
        with tempfile.TemporaryDirectory() as t:
            a = assets.wikimedia("factory", Path(t), get)
            self.assertIn("Good.jpg", a["credit"])
            self.assertIn("Jane", a["credit"])
            self.assertIn("CC BY-SA", a["credit"])

    def test_beats_cover_text_and_durations_sum(self):
        from yt_growth import render
        text = "Bu markanın batmasına sadece tek bir karar yetti, ve kimse fark etmedi. Sonra her şey değişti!"
        beats = render.split_beats(text)
        self.assertEqual(" ".join(beats), text)
        self.assertTrue(all(len(b.split()) <= 9 for b in beats))
        d = render.beat_durations(beats, 7.0)
        self.assertAlmostEqual(sum(d), 7.0, places=6)
        self.assertGreaterEqual(min(d), 1.0)

    def test_split_beats_short_tail_regression(self):
        from yt_growth import render
        for text in ["Bu marka battı. Neden?", "Tek bir cümle.", "Kısa. Çok kısa. Bitti.", "Bir iki üç dört beş altı yedi sekiz dokuz. Son."]:
            self.assertEqual(" ".join(render.split_beats(text)), text)

    def test_pexels_videos_distinct_and_portrait(self):
        def get(url, headers=None, timeout=30):
            if "videos/search" in url:
                return json.dumps({"videos": [{"duration": 9, "url": f"u{i}", "user": {"name": f"U{i}"},
                    "video_files": [{"width": 1080, "height": 1920, "link": f"http://x/{i}.mp4"},
                                    {"width": 1920, "height": 1080, "link": f"http://x/l{i}.mp4"}]} for i in range(5)]}).encode()
            return b"MP4"
        with tempfile.TemporaryDirectory() as t:
            vs = assets.pexels_videos("q", "key", Path(t), get, 3)
        self.assertEqual([v["kind"] for v in vs], ["video"] * 3)
        self.assertEqual(len({str(v["path"]) for v in vs}), 3)
        self.assertIn("Pexels", vs[0]["credit"])

    def test_pick_falls_back_to_procedural_on_network_failure(self):
        def boom(url, headers=None, timeout=30):
            raise OSError("down")
        with tempfile.TemporaryDirectory() as t:
            a = assets.pick("q", channels.THEME_DEFAULT, {"use_wikimedia": True}, Path(t) / "c", 1, Path(t), boom)
            self.assertEqual((a["source"], a["kind"]), ("generated", "motion"))
            many = assets.pick_many("q", channels.THEME_DEFAULT, {"use_wikimedia": True}, Path(t) / "c", 1, 4, boom)
            self.assertEqual(len(many), 4)
            self.assertEqual(len({m["seed"] for m in many}), 4)  # no repeated visual


class CaptionTests(unittest.TestCase):
    def test_ass_has_style_field_and_highlights(self):
        words = tts.word_timings("bu bir deneme cümlesi", 0.0, 2.0)
        ass = captions.build(words, channels.THEME_DEFAULT, hook="KANCA")
        self.assertIn("Format: Layer,Start,End,Style,Name", ass)
        self.assertIn(",Hook,,", ass)
        self.assertIn("\\fscx112", ass)
        self.assertAlmostEqual(words[-1][2], 2.0 - 0.08, places=2)


class UploadTests(unittest.TestCase):
    def serve(self, fail_first_put=False):
        state = {"got": bytearray(), "puts": 0, "meta": None}
        outer = self

        class H(BaseHTTPRequestHandler):
            def log_message(self, *a): pass
            def do_POST(self):
                state["meta"] = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                self.send_response(200)
                self.send_header("Location", f"http://127.0.0.1:{self.server.server_port}/session")
                self.send_header("Content-Length", "0"); self.end_headers()
            def do_PUT(self):
                n = int(self.headers["Content-Length"]); data = self.rfile.read(n)
                state["puts"] += 1
                cr = self.headers["Content-Range"]
                if cr.startswith("bytes */"):
                    self.send_response(308)
                    if state["got"]:
                        self.send_header("Range", f"bytes=0-{len(state['got']) - 1}")
                    self.send_header("Content-Length", "0"); self.end_headers(); return
                if fail_first_put and state["puts"] == 1:
                    self.send_response(503); self.send_header("Content-Length", "0"); self.end_headers(); return
                rng, total = cr.split(" ")[1].split("/")
                a, b = (int(x) for x in rng.split("-"))
                assert a == len(state["got"]), (a, len(state["got"]))
                state["got"] += data
                if b + 1 == int(total):
                    body = json.dumps({"id": "VID42"}).encode()
                    self.send_response(200); self.send_header("Content-Length", str(len(body))); self.end_headers()
                    self.wfile.write(body)
                else:
                    self.send_response(308); self.send_header("Range", f"bytes=0-{b}")
                    self.send_header("Content-Length", "0"); self.end_headers()

        srv = HTTPServer(("127.0.0.1", 0), H)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        self.addCleanup(srv.shutdown)
        return srv, state

    def _run(self, fail):
        srv, state = self.serve(fail)
        with tempfile.TemporaryDirectory() as t:
            f = Path(t) / "v.mp4"; payload = bytes(range(256)) * 10
            f.write_bytes(payload)
            meta = upload.metadata("T", "D", ["a"], "27", "2026-01-01T10:00:00.000Z", True)
            with mock.patch.object(upload, "CHUNK", 1000):
                vid = upload.upload(f, meta, "tok", f"http://127.0.0.1:{srv.server_port}", sleep=lambda s: None)
        self.assertEqual(vid, "VID42")
        self.assertEqual(bytes(state["got"]), payload)
        return state

    def test_chunked_upload_and_metadata(self):
        st = self._run(False)
        self.assertEqual(st["meta"]["status"]["privacyStatus"], "private")
        self.assertEqual(st["meta"]["status"]["publishAt"], "2026-01-01T10:00:00.000Z")
        self.assertTrue(st["meta"]["status"]["containsSyntheticMedia"])

    def test_resumes_after_server_error(self):
        self._run(True)

    def test_analytics_parsing(self):
        def get(url, token):
            self.assertIn("video%3D%3Dabc", url)
            return {"columnHeaders": [{"name": "video"}, {"name": "views"}, {"name": "averageViewPercentage"},
                                      {"name": "shares"}], "rows": [["abc", 1200, 81.5, 9]]}
        m = analytics.fetch("tok", "abc", "2026-01-01", "2026-01-08", get)
        self.assertEqual(m, {"views": 1200.0, "avg_view_pct": 81.5, "shares": 9.0})


class AutopilotTests(unittest.TestCase):
    def deps(self, uploads, render=None):
        def fake_render(scenes, theme, tts_cfg, workdir, out, hook=None, music=None, quality=None):
            out.parent.mkdir(parents=True, exist_ok=True); out.write_bytes(b"x" * 100)
            return {"path": out, "duration": 35.0, "words": []}
        def fake_upload(video, meta, token):
            uploads.append(meta); return f"V{len(uploads)}"
        return autopilot.Deps(http_get=fake_get, llm_post=fake_post, token=lambda s: "tok", upload=fake_upload,
                              fetch_metrics=lambda *a: {"views": 1000.0, "avg_view_pct": 70.0},
                              render=render or fake_render, media_checks=False, critic=None,
                              set_thumbnail=lambda *a: True)

    NOW = dt.datetime(2026, 3, 1, 6, 0)

    def test_dry_run_produces_but_never_uploads(self):
        tmp, root = make_root(subjects={"pricing mistakes": ["Acme Corp", "A2"], "rebrands": ["Acme Corp", "B2"]})
        self.addCleanup(tmp.cleanup)
        ups = []
        log = autopilot.tick(root, self.NOW, self.deps(ups), live=False, seed=1)
        self.assertEqual(ups, [])
        self.assertTrue(any("DRY-RUN" in l for l in log), log)

    def test_live_uploads_scheduled_with_credits_and_disclosure(self):
        tmp, root = make_root(subjects={"pricing mistakes": ["Acme Corp"], "rebrands": ["Acme Corp"]})
        self.addCleanup(tmp.cleanup)
        ups = []
        log = autopilot.tick(root, self.NOW, self.deps(ups), live=True, seed=1)
        self.assertTrue(ups, log)
        for m in ups:
            self.assertEqual(m["status"]["privacyStatus"], "private")
            self.assertIn("publishAt", m["status"])
            self.assertTrue(m["status"]["containsSyntheticMedia"])
            self.assertIn("Wikipedia", m["snippet"]["description"])
            self.assertIn("#Shorts", m["snippet"]["description"])
        # a second tick must not overfill the queue
        n = len(ups)
        autopilot.tick(root, self.NOW, self.deps(ups), live=True, seed=2)
        self.assertEqual(len(ups), n)

    def test_utc_conversion(self):
        self.assertEqual(autopilot._utc("2026-03-01T18:00:00", 3), "2026-03-01T15:00:00.000Z")

    def test_pause_file_stops_everything(self):
        tmp, root = make_root()
        self.addCleanup(tmp.cleanup)
        (root / "PAUSE").write_text("")
        ups = []
        self.assertIn("PAUSE", autopilot.tick(root, self.NOW, self.deps(ups), live=True)[0])
        self.assertEqual(ups, [])

    def test_one_failure_does_not_stop_the_batch_and_is_recorded(self):
        tmp, root = make_root(subjects={"pricing mistakes": ["Acme Corp"], "rebrands": ["Acme Corp"]})
        self.addCleanup(tmp.cleanup)
        ups, calls = [], []
        def flaky_render(scenes, theme, tts_cfg, workdir, out, hook=None, music=None, quality=None):
            calls.append(1)
            if len(calls) == 1:
                raise RuntimeError("ffmpeg exploded")
            out.parent.mkdir(parents=True, exist_ok=True); out.write_bytes(b"x")
            return {"path": out, "duration": 35.0, "words": []}
        log = autopilot.tick(root, self.NOW, self.deps(ups, flaky_render), live=True, seed=3)
        self.assertTrue(any("FAILED" in l for l in log), log)
        self.assertEqual(len(ups), 1)

    def test_daily_upload_cap(self):
        # distinct subjects that verifiably resolve to the one fake article (search hit "Acme Corp")
        tmp, root = make_root(subjects={"pricing mistakes": ["Acme Corp", "Acme Corp Inc", "Acme Corp Ltd", "Acme Corp Co"],
                                        "rebrands": ["Acme Corp", "Acme Corp Group", "Acme Corp Bank", "Acme Corp Oil"]},
                              max_posts_per_day=3, upload={"max_per_day": 1})
        self.addCleanup(tmp.cleanup)
        ups = []
        log = autopilot.tick(root, self.NOW, self.deps(ups), live=True, seed=1)
        self.assertEqual(len(ups), 1)
        self.assertTrue(any("cap reached" in l for l in log))

    def test_harvest_feeds_metrics_back(self):
        tmp, root = make_root(subjects={"pricing mistakes": ["Acme Corp"], "rebrands": ["Acme Corp"]})
        self.addCleanup(tmp.cleanup)
        ups = []
        autopilot.tick(root, self.NOW, self.deps(ups), live=True, seed=1)
        later = self.NOW + dt.timedelta(days=4)
        log = autopilot.tick(root, later, self.deps(ups), live=True, seed=1)
        self.assertTrue(any("metrics" in l for l in log), log)

    def test_gate_rejects_bad_duration(self):
        self.assertTrue(autopilot.gate(5.0, {}, {"credit": "c"}))
        self.assertFalse(autopilot.gate(35.0, {}, {"credit": "c"}))


@unittest.skipUnless(shutil.which("ffmpeg") is not None, "ffmpeg missing")
class RealRenderTests(unittest.TestCase):
    def test_renders_valid_vertical_mp4(self):
        from yt_growth import render
        with tempfile.TemporaryDirectory() as t:
            t = Path(t)
            theme = dict(channels.THEME_DEFAULT, brand_tag="Test")
            scenes = [{"text": f"Bu {i}. sahne için kısa bir deneme cümlesi.", "asset": assets.procedural(theme, i, t / f"b{i}.jpg")}
                      for i in range(2)]
            r = render.render(scenes, theme, {"backend": "silent"}, t / "w", t / "o.mp4", hook="KANCA")
            probe = subprocess.run(["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries",
                                    "stream=width,height,codec_name", "-of", "csv=p=0", str(r["path"])],
                                   capture_output=True, text=True).stdout.strip()
            self.assertEqual(probe, "h264,1080,1920")
            self.assertGreater(r["duration"], 2.0)


if __name__ == "__main__":
    unittest.main()


from yt_growth import metadata, thumbnail  # noqa: E402


class MetadataTests(unittest.TestCase):
    def test_title_scoring_prefers_honest_searchable(self):
        good = "Acme Corp neden battı? Fiyat hatası"
        bad = "ŞOK!! İNANILMAZ GERÇEK BUNU GÖRÜNCE"
        self.assertGreater(metadata.score_title(good, "Acme Corp", "tr", SOURCE), metadata.score_title(bad, "Acme Corp", "tr", SOURCE))

    def test_unsupported_number_in_title_is_rejected(self):
        t = "Acme Corp 87 milyon dolar kaybetti"
        self.assertLess(metadata.score_title(t, "Acme Corp", "tr", SOURCE), 0)
        pick = metadata.choose_title({"titles": [t, "Acme Corp neden battı? Fiyat hatası"]}, "Acme Corp", "tr", SOURCE)
        self.assertNotIn("87", pick)

    def test_description_leads_with_keyword_and_credits(self):
        d = metadata.build_description({"description": "Fiyat kararı markayı bitirdi."}, "tr", "Acme Corp",
                                       {"title": "Acme Corp", "url": "http://w", "credit": "Source: Wikipedia (CC BY-SA 4.0)"},
                                       ["Photo by X on Pexels"], ["marka batışı", "fiyat stratejisi", "x"])
        self.assertTrue(d.startswith("Acme Corp:"))
        self.assertIn("Wikipedia", d)
        self.assertIn("sentetik", d)
        self.assertTrue(d.rstrip().endswith("#Shorts"))
        self.assertEqual(d.count("#"), 3)

    def test_tags_respect_limit(self):
        tags = metadata.clean_tags(["a" * 200, "b" * 200, "c" * 200, "a" * 200])
        self.assertLessEqual(sum(len(t) + 1 for t in tags), 450)
        self.assertEqual(len(set(t.lower() for t in tags)), len(tags))

    def test_turkish_uppercase(self):
        self.assertEqual(captions.upper("ikiye ışık", "tr"), "İKİYE IŞIK")
        self.assertEqual(captions.upper("ikiye", "en"), "IKIYE")

    def test_numbers_pop_in_captions(self):
        words = [("2004", 1.0, 1.5), ("yılında", 1.5, 2.0), ("3", 2.0, 2.2)]
        ass = captions.build(words, dict(channels.THEME_DEFAULT, lang="tr"))
        self.assertEqual(ass.count(",Stat,,"), 2)      # 2004 = number + underline bar; single digit "3" gets none
        self.assertIn("\\t(0,170", ass)


@unittest.skipUnless(shutil.which("ffmpeg") is not None, "ffmpeg missing")
class FullPipelineRealMediaTests(unittest.TestCase):
    def test_tick_with_real_render_audio_checks_thumbnail(self):
        # no pictures offline: the animated background is allowed here (the plain-share gate has its own tests)
        tmp, root = make_root(subjects={"pricing mistakes": ["Acme Corp", "A2"], "rebrands": ["Acme Corp", "B2"]}, quality={"max_plain_pct": 100})
        self.addCleanup(tmp.cleanup)
        ups, thumbs = [], []
        d = autopilot.Deps(http_get=fake_get, llm_post=fake_post, token=lambda s: "t", critic=None,
                           upload=lambda v, m, t: (ups.append(m), "VID")[1],
                           set_thumbnail=lambda vid, img, tok: (thumbs.append(img), True)[1])
        log = autopilot.tick(root, dt.datetime(2026, 3, 1, 6, 0), d, live=True, seed=1)
        self.assertTrue(ups, log)
        self.assertEqual(len(thumbs), len(ups))
        from PIL import Image
        im = Image.open(thumbs[0])
        self.assertEqual(im.size, (1280, 720))
        self.assertLess(thumbs[0].stat().st_size, 2_000_000)
        self.assertEqual(ups[0]["snippet"]["defaultLanguage"], "tr")
        self.assertEqual(ups[0]["snippet"]["title"], "Acme Corp neden battı? Fiyat hatası")
        video = list((root / "brand-autopsy" / "videos").glob("*/final.mp4"))[0]
        self.assertEqual(autopilot.media_problems(video), [])


from yt_growth import retention  # noqa: E402


class RetentionTests(unittest.TestCase):
    def test_blueprint_script_scores_high(self):
        r = retention.score(good_script(), "tr")
        self.assertGreaterEqual(r["total"], 75, r)

    def test_greeting_opener_and_no_loop_score_low(self):
        weak = {"scenes": [{"narration": "Merhaba arkadaşlar bugün size bir markadan bahsedeceğim ve bu çok uzun bir cümle olacak."}] +
                [{"narration": "Bu marka kuruldu ve zamanla büyüdü ve sonra bir şeyler oldu ve bitti gitti."}] * 5}
        r = retention.score(weak, "tr")
        self.assertLess(r["total"], 40, r)
        self.assertTrue(any("greeting" in n for n in r["notes"]))
        self.assertTrue(retention.problems(weak, "tr"))

    def test_loop_must_close_after_it_opens(self):
        s = good_script()
        s["open_loops"] = [{"question": "?", "opens": 5, "closes": 2}]
        self.assertLess(retention.score(s, "tr")["components"]["loop"], 0.5)

    def test_calibration_finds_predictive_component(self):
        samples = [({"hook": h, "loop": 0.5, "pacing": 0.5, "density": 0.5, "address": 0.5, "rehook": 0.5}, h * 0.9)
                   for h in (0.1, 0.3, 0.5, 0.7, 0.9, 0.2, 0.8, 0.6)]
        cal = retention.calibrate(samples)
        self.assertGreater(cal["hook"], 0.95)
        self.assertNotIn("loop", cal)            # constant column has no signal
        self.assertEqual(retention.calibrate(samples[:3]), {})

    def test_drop_points_and_scene_mapping(self):
        curve = [[0.0, 1.0], [0.1, 0.9], [0.2, 0.55], [0.3, 0.5], [1.0, 0.4]]
        d = retention.drop_points(curve, 1)
        self.assertEqual(d[0][0], 0.2)
        self.assertEqual(retention.scene_at(0.2, [0.15, 0.4, 0.7, 1.0]), 2)

    def test_generate_rejects_weak_script_with_feedback(self):
        calls = []
        weak = good_script()
        weak["scenes"][0]["narration"] = "Merhaba arkadaşlar bugün size bir marka anlatacağım ve uzun uzun anlatacağım."
        def post(url, payload, headers=None, timeout=0):
            calls.append(payload["prompt"])
            return {"response": json.dumps(weak if len(calls) == 1 else good_script())}
        ch = dict(channels.CHANNEL_DEFAULTS, name="X", niche="n")
        brief = {"arms": {"topic": "t", "hook": "question", "length": "25-40"}, "hook_text": "h"}
        out = script.generate(ch, brief, "Acme Corp", {"title": "Acme", "text": SOURCE}, post)
        self.assertEqual(len(calls), 3)
        self.assertIn("retention", calls[1])
        self.assertIn("greeting", calls[1])
        self.assertIn("_retention", out)

    def test_new_hook_archetypes_seeded(self):
        tmp, root = make_root()
        self.addCleanup(tmp.cleanup)
        ch = channels.load_all(root)[0]
        ws = channels.workspace(root, ch)
        st = db.Store(ws)
        styles = {t["style"] for t in st.templates()}
        st.close()
        self.assertTrue({"cold_open", "stakes", "myth_bust"} <= styles)
