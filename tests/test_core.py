import json
import tempfile
import unittest
from pathlib import Path

from agent_anchor import core
from agent_anchor.cli import main
from agent_anchor.core import AnchorError

import sys


class AnchorTestCase(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name).resolve()

    def tearDown(self):
        self._tmp.cleanup()

    def write(self, rel, text):
        path = self.root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")

    def read(self, rel):
        return (self.root / rel).read_text(encoding="utf-8")


class SnapshotTests(AnchorTestCase):
    def test_restore_brings_back_overwritten_and_deleted_files(self):
        self.write("src/app.py", "print('ok')\n")
        self.write("notes.txt", "onemli\n")
        snap = core.take_snapshot(self.root, "baseline")
        self.write("src/app.py", "rm -rf everything\n")
        (self.root / "notes.txt").unlink()
        core.restore_snapshot(self.root, snap["id"])
        self.assertEqual(self.read("src/app.py"), "print('ok')\n")
        self.assertEqual(self.read("notes.txt"), "onemli\n")

    def test_restore_takes_safety_snapshot_first(self):
        self.write("a.txt", "1")
        snap = core.take_snapshot(self.root)
        self.write("a.txt", "2")
        res = core.restore_snapshot(self.root, snap["id"])
        self.assertEqual(self.read("a.txt"), "1")
        safety = [s for s in core.list_snapshots(self.root) if s["id"] == res["safety_snapshot"]][0]
        self.assertIn("before-restore", safety["label"])
        import hashlib
        self.assertEqual(safety["files"]["a.txt"], hashlib.sha256(b"2").hexdigest())

    def test_safety_snapshot_allows_undoing_the_restore(self):
        self.write("a.txt", "keep-me")
        snap = core.take_snapshot(self.root)
        self.write("a.txt", "changed")
        res = core.restore_snapshot(self.root, snap["id"])
        self.assertEqual(self.read("a.txt"), "keep-me")
        core.restore_snapshot(self.root, res["safety_snapshot"])
        self.assertEqual(self.read("a.txt"), "changed")

    def test_new_files_are_reported_not_deleted(self):
        self.write("a.txt", "1")
        snap = core.take_snapshot(self.root)
        self.write("later.txt", "new")
        res = core.restore_snapshot(self.root, snap["id"])
        self.assertIn("later.txt", res["new_since_snapshot"])
        self.assertEqual(self.read("later.txt"), "new")

    def test_restore_with_clean_removes_new_files(self):
        self.write("a.txt", "1")
        snap = core.take_snapshot(self.root)
        self.write("rogue.txt", "bad")
        self.write("nested/deep/trash.txt", "trash")
        res = core.restore_snapshot(self.root, snap["id"], clean=True)
        self.assertIn("rogue.txt", res["cleaned"])
        self.assertIn("nested/deep/trash.txt", res["cleaned"])
        self.assertFalse((self.root / "rogue.txt").exists())
        self.assertFalse((self.root / "nested" / "deep" / "trash.txt").exists())
        self.assertFalse((self.root / "nested").exists())
        # Güvenlik yedeğinden silinen dosya bile kurtarılabilir
        safety_id = res["safety_snapshot"]
        core.restore_snapshot(self.root, safety_id)
        self.assertTrue((self.root / "rogue.txt").exists())

    def test_scan_and_status_no_cache(self):
        self.write("a.txt", "1")
        snap = core.take_snapshot(self.root, use_cache=False)
        st = core.status(self.root, use_cache=False)
        self.assertEqual(st["modified"], [])

    def test_ignored_directories_are_skipped(self):
        self.write("node_modules/pkg/index.js", "x")
        self.write(".git/HEAD", "ref")
        self.write("src/main.py", "y")
        files = core.scan(self.root)
        self.assertIn("src/main.py", files)
        self.assertFalse(any(k.startswith("node_modules") or k.startswith(".git") for k in files))

    def test_identical_content_is_stored_once(self):
        self.write("a.txt", "same")
        self.write("b.txt", "same")
        core.take_snapshot(self.root)
        blobs = list((self.root / ".anchor" / "blobs").iterdir())
        self.assertEqual(len(blobs), 1)

    def test_status_reports_changes(self):
        self.write("a.txt", "1")
        self.write("b.txt", "1")
        core.take_snapshot(self.root)
        self.write("a.txt", "2")
        self.write("c.txt", "new")
        (self.root / "b.txt").unlink()
        st = core.status(self.root)
        self.assertEqual(st["modified"], ["a.txt"])
        self.assertEqual(st["added"], ["c.txt"])
        self.assertEqual(st["deleted"], ["b.txt"])

    def test_status_without_snapshot_fails_clearly(self):
        with self.assertRaises(AnchorError):
            core.status(self.root)

    def test_restore_rejects_unknown_snapshot(self):
        with self.assertRaises(AnchorError):
            core.restore_snapshot(self.root, "yok")

    def test_restore_rejects_path_escape_in_manifest(self):
        self.write("a.txt", "1")
        snap = core.take_snapshot(self.root)
        path = self.root / ".anchor" / "snapshots" / f"{snap['id']}.json"
        data = json.loads(path.read_text(encoding="utf-8"))
        data["files"]["../evil.txt"] = data["files"].pop("a.txt")
        path.write_text(json.dumps(data), encoding="utf-8")
        with self.assertRaises(AnchorError):
            core.restore_snapshot(self.root, snap["id"])
        self.assertFalse((self.root.parent / "evil.txt").exists())

    def test_restore_aborts_when_blob_missing_without_writing(self):
        self.write("a.txt", "1")
        snap = core.take_snapshot(self.root)
        self.write("a.txt", "2")
        sha = snap["files"]["a.txt"]
        (self.root / ".anchor" / "blobs" / sha).unlink()
        with self.assertRaises(AnchorError):
            core.restore_snapshot(self.root, snap["id"])
        self.assertEqual(self.read("a.txt"), "2")


class RulesAndBriefTests(AnchorTestCase):
    def test_rules_add_list_remove(self):
        core.add_rule(self.root, "Veritabanina dokunma")
        core.add_rule(self.root, "  Test silme  ")
        rules = core.load_state(self.root)["rules"]
        self.assertEqual(rules, ["Veritabanina dokunma", "Test silme"])
        removed = core.remove_rule(self.root, 1)
        self.assertEqual(removed, "Veritabanina dokunma")
        self.assertEqual(core.load_state(self.root)["rules"], ["Test silme"])

    def test_empty_rule_rejected(self):
        with self.assertRaises(AnchorError):
            core.add_rule(self.root, "   ")

    def test_brief_contains_rules_verbatim_and_changes(self):
        core.add_rule(self.root, "ASLA config.json degistirme")
        self.write("a.txt", "1")
        core.take_snapshot(self.root, "baslangic")
        self.write("a.txt", "2")
        text = core.brief(self.root)
        self.assertIn("1. ASLA config.json degistirme", text)
        self.assertIn("[modified] a.txt", text)
        self.assertIn("baslangic", text)


class RunTests(AnchorTestCase):
    def test_run_returns_exit_code_and_keeps_full_log(self):
        script = self.root / "gen.py"
        script.write_text(
            "import sys\nfor i in range(200):\n    print('line', i)\nprint('ERROR boom')\nsys.exit(3)\n",
            encoding="utf-8",
        )
        summary = core.run_command(self.root, [sys.executable, str(script)])
        self.assertEqual(summary["exit_code"], 3)
        self.assertEqual(summary["lines"], 201)
        self.assertGreater(summary["hidden"], 0)
        self.assertTrue(any("ERROR boom" in e for e in summary["error_lines"]))
        log_text = Path(summary["log"]).read_text(encoding="utf-8")
        self.assertIn("line 199", log_text)

    def test_short_output_is_not_truncated(self):
        summary = core.run_command(self.root, [sys.executable, "-c", "print('merhaba')"])
        self.assertEqual(summary["hidden"], 0)
        self.assertEqual(summary["head"], ["merhaba"])

    def test_missing_command_raises(self):
        with self.assertRaises(AnchorError):
            core.run_command(self.root, ["bu-komut-yok-xyz"])


class CliTests(AnchorTestCase):
    def test_cli_snapshot_and_restore_roundtrip(self):
        self.write("a.txt", "ilk")
        self.assertEqual(main(["--root", str(self.root), "snapshot", "-m", "cli"]), 0)
        self.write("a.txt", "bozuk")
        snap_id = core.list_snapshots(self.root)[0]["id"]
        self.assertEqual(main(["--root", str(self.root), "restore", snap_id]), 0)
        self.assertEqual(self.read("a.txt"), "ilk")

    def test_cli_returns_error_code_on_failure(self):
        self.assertEqual(main(["--root", str(self.root), "restore", "yok"]), 1)

    def test_cli_run_propagates_exit_code(self):
        code = main(["--root", str(self.root), "run", "--", sys.executable, "-c", "import sys; sys.exit(5)"])
        self.assertEqual(code, 5)


class HashCacheTests(AnchorTestCase):
    def test_content_change_with_same_size_is_detected_when_mtime_differs(self):
        import os
        self.write("a.txt", "AAAA")
        core.take_snapshot(self.root)
        self.write("a.txt", "BBBB")
        os.utime(self.root / "a.txt", ns=(1_000_000_000, 2_000_000_000))
        self.assertEqual(core.scan(self.root)["a.txt"], core.sha256_file(self.root / "a.txt"))

    def test_cache_is_written_and_scan_works_without_it(self):
        self.write("a.txt", "x")
        core.take_snapshot(self.root)
        self.assertTrue((self.root / ".anchor" / "hashes.json").exists())
        (self.root / ".anchor" / "hashes.json").unlink()
        self.assertEqual(core.scan(self.root)["a.txt"], core.sha256_file(self.root / "a.txt"))

    def test_corrupt_cache_is_ignored(self):
        self.write("a.txt", "x")
        core.take_snapshot(self.root)
        (self.root / ".anchor" / "hashes.json").write_text("{bozuk", encoding="utf-8")
        self.assertEqual(core.scan(self.root)["a.txt"], core.sha256_file(self.root / "a.txt"))


class WrapTests(AnchorTestCase):
    def test_wrap_successful_command_leaves_changes_and_records_snapshot(self):
        self.write("a.txt", "v1")
        res = core.wrap_command(self.root, [sys.executable, "-c", "open('a.txt', 'w').write('v2')"])
        self.assertEqual(res["exit_code"], 0)
        self.assertFalse(res["rolled_back"])
        self.assertEqual(self.read("a.txt"), "v2")
        self.assertIn("pre-wrap", [s["label"] for s in core.list_snapshots(self.root)][0])

    def test_wrap_failure_with_auto_rollback_restores_state(self):
        self.write("a.txt", "safe")
        res = core.wrap_command(
            self.root,
            [sys.executable, "-c", "open('a.txt', 'w').write('broken'); open('rogue.tmp', 'w').write('x'); import sys; sys.exit(1)"],
            auto_rollback=True,
            clean=True,
        )
        self.assertEqual(res["exit_code"], 1)
        self.assertTrue(res["rolled_back"])
        self.assertEqual(self.read("a.txt"), "safe")
        self.assertFalse((self.root / "rogue.tmp").exists())

    def test_wrap_failure_without_auto_rollback_preserves_changes_and_reports_snapshot(self):
        self.write("a.txt", "safe")
        res = core.wrap_command(
            self.root,
            [sys.executable, "-c", "open('a.txt', 'w').write('broken'); import sys; sys.exit(2)"],
            auto_rollback=False,
        )
        self.assertEqual(res["exit_code"], 2)
        self.assertFalse(res["rolled_back"])
        self.assertEqual(self.read("a.txt"), "broken")
        # Kullanıcı elle snapshot'a dönebilir
        core.restore_snapshot(self.root, res["snapshot_id"])
        self.assertEqual(self.read("a.txt"), "safe")


class PreviewRestoreTests(AnchorTestCase):
    def test_preview_restore_writes_nothing(self):
        self.write("a.txt", "1")
        snap = core.take_snapshot(self.root)
        self.write("a.txt", "2")
        self.write("new.txt", "x")
        pv = core.preview_restore(self.root, snap["id"])
        self.assertIn("a.txt", pv["would_write"])
        self.assertIn("new.txt", pv["would_delete_with_clean"])
        self.assertEqual(self.read("a.txt"), "2")
        self.assertTrue((self.root / "new.txt").exists())


class PruneTests(AnchorTestCase):
    def test_prune_keeps_newest_and_removes_orphan_blobs(self):
        self.write("a.txt", "v1")
        first = core.take_snapshot(self.root, "eski")
        self.write("a.txt", "v2")
        second = core.take_snapshot(self.root, "yeni")
        self.write("a.txt", "v3")
        third = core.take_snapshot(self.root, "en-yeni")
        res = core.prune_snapshots(self.root, keep=2)
        ids = [s["id"] for s in core.list_snapshots(self.root)]
        self.assertEqual(res["removed_snapshots"], 1)
        self.assertNotIn(first["id"], ids)
        self.assertIn(second["id"], ids)
        self.assertIn(third["id"], ids)
        blobs = {p.name for p in (self.root / ".anchor" / "blobs").iterdir()}
        self.assertNotIn(first["files"]["a.txt"], blobs)
        self.assertIn(second["files"]["a.txt"], blobs)
        self.assertEqual(res["removed_blobs"], 1)

    def test_prune_keeps_everything_when_under_limit(self):
        self.write("a.txt", "1")
        core.take_snapshot(self.root)
        res = core.prune_snapshots(self.root, keep=50)
        self.assertEqual(res["removed_snapshots"], 0)
        self.assertEqual(res["kept"], 1)

    def test_prune_rejects_zero_keep(self):
        with self.assertRaises(AnchorError):
            core.prune_snapshots(self.root, keep=0)

    def test_restore_still_works_after_prune(self):
        self.write("a.txt", "1")
        keep = core.take_snapshot(self.root)
        self.write("a.txt", "2")
        core.take_snapshot(self.root)
        core.prune_snapshots(self.root, keep=2)
        self.write("a.txt", "3")
        core.restore_snapshot(self.root, keep["id"])
        self.assertEqual(self.read("a.txt"), "1")


if __name__ == "__main__":
    unittest.main()
