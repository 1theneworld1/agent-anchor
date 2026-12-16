"""Subject verification, title/content coherence gate, script.json and Wikipedia article images."""
import json
import os
import tempfile
import unittest
import urllib.parse
from pathlib import Path
from unittest import mock

from yt_growth import assets, autopilot, metadata, research, script
from tests.test_yt_pipeline import REAL, SOURCE, AutopilotTests, good_script, make_root

TEXT = "Twitter was renamed X in 2023. " * 30


def wiki_get(pages: dict, search: list[str]):
    """Fake Wikipedia: `pages` maps exact title -> page dict (anything else is a missing page)."""
    def get(url, headers=None, timeout=30):
        q = urllib.parse.parse_qs(urllib.parse.urlparse(url).query)
        if "list=search" in url:
            return json.dumps({"query": {"search": [{"title": t} for t in search]}}).encode()
        t = q.get("titles", [""])[0]
        p = pages.get(t)
        if p is None:
            return json.dumps({"query": {"pages": {"-1": {"title": t, "missing": ""}}}}).encode()
        return json.dumps({"query": {"pages": {"1": {"title": t, **p}}}}).encode()
    return get


class SubjectVerificationTests(unittest.TestCase):
    def test_title_matches(self):
        self.assertTrue(research.title_matches("Rebranding of Twitter to X", "Rebranding of Twitter"))
        self.assertFalse(research.title_matches("Rebranding of Twitter to X", "X Corp. v. Operation Bluebird"))
        self.assertFalse(research.title_matches("Rebranding of Twitter to X", "Twitter"))
        self.assertTrue(research.title_matches("New Coke", "New Coke"))

    def test_wrong_search_hit_is_rejected(self):
        get = wiki_get({"X Corp. v. Operation Bluebird": {"extract": TEXT}}, ["X Corp. v. Operation Bluebird"])
        self.assertIsNone(research.wikipedia("Rebranding of Twitter to X", "en", get))

    def test_exact_title_is_trusted(self):
        g = research.wikipedia("New Coke", "en", wiki_get({"New Coke": {"extract": TEXT}}, []))
        self.assertEqual((g["title"], g["verified"]), ("New Coke", "exact"))

    def test_matching_search_hit_is_accepted_after_a_wrong_one(self):
        get = wiki_get({"Rebranding of Twitter": {"extract": TEXT}}, ["X Corp. v. Operation Bluebird", "Rebranding of Twitter"])
        g = research.wikipedia("Rebranding of Twitter to X", "en", get)
        self.assertEqual((g["title"], g["verified"]), ("Rebranding of Twitter", "search"))

    def test_disambiguation_page_is_refused(self):
        get = wiki_get({"Mercury": {"extract": TEXT, "pageprops": {"disambiguation": ""}}}, [])
        self.assertIsNone(research.wikipedia("Mercury", "en", get))

    def test_subject_fits_only_rejects_on_explicit_false(self):
        ch = {"niche": "brand failures", "llm": {"provider": "ollama", "model": "m"}}
        g = {"title": "T", "text": "x" * 500}
        self.assertEqual(script.subject_fits(ch, "rebrands", "T", g, lambda *a, **k: {"response": '{"fits": false, "reason": "lawsuit"}'}),
                         (False, "lawsuit"))
        self.assertTrue(script.subject_fits(ch, "rebrands", "T", g, lambda *a, **k: {"response": '{"fits": true}'})[0])
        self.assertTrue(script.subject_fits(ch, "rebrands", "T", g, lambda *a, **k: {"response": "not json at all"})[0])

        def boom(*a, **k):
            raise OSError("down")
        self.assertTrue(script.subject_fits(ch, "rebrands", "T", g, boom)[0])


class CoherenceTests(unittest.TestCase):
    SC = {"scenes": [{"narration": t} for t in REAL]}

    def test_consistent_title_passes_turkish_suffixes_and_diacritics(self):
        self.assertEqual(metadata.coherence_problems("Acme Corp neden battı? Fiyat hatası", self.SC, "Acme Corp", "Acme Corp"), [])
        self.assertEqual(metadata.coherence_problems("Acme Corp: 2004 kararı", self.SC, "Acme Corp", "Acme Corp"), [])

    def test_title_about_another_subject_fails(self):
        p = metadata.coherence_problems("Nokia neden battı?", self.SC, "Acme Corp", "Acme Corp")
        self.assertTrue(any("does not name the subject" in x for x in p), p)

    def test_title_without_script_support_fails(self):
        p = metadata.coherence_problems("Acme Corp uzay yolculuğu gizemi sırrı", self.SC, "Acme Corp", "Acme Corp")
        self.assertTrue(any("appear in the script" in x for x in p), p)

    def test_unpaid_promise_fails(self):
        sc = {"scenes": [{"narration": "Acme Corp 1998 yılında kuruldu ve büyüdü."}] * 3 +
              [{"narration": "Marka sonunda kapandı."}] * 3}
        p = metadata.coherence_problems("Acme Corp patronu kaçtı mı?", sc, "Acme Corp", "Acme Corp")
        self.assertTrue(any("never mention" in x or "appear in the script" in x for x in p), p)

    def test_unrelated_hook_fails(self):
        p = metadata.coherence_problems("Acme Corp: 2004 kararı", self.SC, "Acme Corp", "Acme Corp", hook="Dünyanın en pahalı kedisi")
        self.assertTrue(any(x.startswith("hook overlay") for x in p), p)

    def test_choose_title_skips_incoherent_candidates(self):
        sc = {**self.SC, "titles": ["Nokia neden battı? Büyük sır", "Acme Corp: 2004 kararı"]}
        self.assertEqual(metadata.choose_title(sc, "Acme Corp", "tr", SOURCE, "Acme Corp"), "Acme Corp: 2004 kararı")
        with self.assertRaises(ValueError):
            metadata.choose_title({**self.SC, "titles": ["Nokia neden battı?"]}, "Acme Corp", "tr", SOURCE, "Acme Corp")

    def test_validate_feeds_back_incoherent_titles(self):
        s = good_script()
        s["titles"] = ["Nokia neden battı? Büyük sır"]
        p = script.validate(s, SOURCE, script.target_words("25-40", "tr"), "Acme Corp", "Acme Corp")
        self.assertTrue(any("no title matches the script" in x for x in p), p)


class ArticleImageTests(unittest.TestCase):
    def info(self, name, lic, width=1600, mime="image/jpeg"):
        return {"title": f"File:{name}", "index": 1, "imageinfo": [{
            "width": width, "height": 900, "mime": mime, "thumburl": f"http://x/{name}", "descriptionurl": "http://d/" + name,
            "extmetadata": {"LicenseShortName": {"value": lic}, "Artist": {"value": "<a>Jane</a>"}}}]}

    def test_license_type_and_size_filter_and_credit(self):
        pages = {"1": self.info("Good.jpg", "CC BY-SA 4.0"), "2": self.info("Fair.jpg", "Fair use"),
                 "3": self.info("Logo.svg", "CC0", mime="image/svg+xml"), "4": self.info("Tiny.jpg", "CC0", width=200),
                 "5": self.info("Flag_of_X.png", "CC0", mime="image/png"), "6": self.info("PD.png", "Public domain", mime="image/png")}

        def get(url, headers=None, timeout=30):
            return json.dumps({"query": {"pages": pages}}).encode() if "generator=images" in url else b"img"
        with tempfile.TemporaryDirectory() as t:
            out = research.article_images("T", "en", Path(t), get)
        self.assertEqual([o["credit"] for o in out],
                         ["Good.jpg by Jane (CC BY-SA 4.0), via Wikipedia", "PD.png by Jane (Public domain), via Wikipedia"])

    def test_pick_many_takes_one_article_photo_per_scene_and_consumes_it(self):
        art = [{"path": Path("a.jpg"), "kind": "image", "source": "Wikipedia", "credit": "A", "url": ""},
               {"path": Path("b.jpg"), "kind": "image", "source": "Wikipedia", "credit": "B", "url": ""}]
        off = {"use_wikimedia": False, "use_openverse": False, "use_nasa": False}
        one = assets.pick_many("q", {}, off, Path("."), 1, 2, lambda *a, **k: b"", art)
        two = assets.pick_many("q", {}, off, Path("."), 2, 2, lambda *a, **k: b"", art)
        self.assertEqual((one[0]["credit"], two[0]["credit"], art), ("A", "B", []))


class ScriptJsonTests(unittest.TestCase):
    def test_script_json_has_everything_needed_to_review(self):
        tmp, root = make_root(subjects={"pricing mistakes": ["Acme Corp"], "rebrands": ["Acme Corp"]})
        self.addCleanup(tmp.cleanup)
        autopilot.tick(root, AutopilotTests.NOW, AutopilotTests().deps([]), live=False, seed=1)
        rec = json.loads(next(root.glob("*/videos/b-0001/script.json")).read_text(encoding="utf-8"))
        self.assertEqual((rec["status"], rec["subject"], rec["source"]["verified"]), ("produced", "Acme Corp", "exact"))
        self.assertEqual(len(rec["scenes"]), 6)
        self.assertIn("Acme Corp", rec["title"])
        self.assertTrue(rec["hook_overlay"] and rec["description"] and isinstance(rec["credits"], list))

    def test_incoherent_title_is_rejected_with_feedback(self):
        def bad_post(url, payload, headers=None, timeout=300):
            if "Propose" in payload.get("prompt", ""):
                return {"response": '{"subjects": []}'}
            s = good_script()
            s["titles"] = ["Nokia neden battı? Büyük sır"]
            return {"response": json.dumps(s)}
        tmp, root = make_root(subjects={"pricing mistakes": ["Acme Corp"], "rebrands": ["Acme Corp"]})
        self.addCleanup(tmp.cleanup)
        deps = AutopilotTests().deps([])
        deps.llm_post = bad_post
        log = autopilot.tick(root, AutopilotTests.NOW, deps, live=False, seed=1)
        self.assertTrue(any("FAILED" in l and "no title matches" in l for l in log), log)


if __name__ == "__main__":
    unittest.main()
