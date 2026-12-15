import json
import os
import tempfile
import time
import unittest
from contextlib import redirect_stdout
from io import StringIO
from pathlib import Path
from unittest import mock

from agent_anchor import budget, claude


class BudgetTestCase(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name).resolve()
        self.file = self.root / "a.py"
        self.file.write_text("x = 1\n" * 10, encoding="utf-8")
        self._env = mock.patch.dict(os.environ, {"ANCHOR_HOME": str(self.root / "home")})
        self._env.start()

    def tearDown(self):
        self._env.stop()
        self._tmp.cleanup()

    def read(self, offset=None, limit=None, session="s1", path=None):
        ti = {"file_path": str(path or self.file)}
        if offset is not None:
            ti["offset"] = offset
        if limit is not None:
            ti["limit"] = limit
        raw = json.dumps({"tool_name": "Read", "tool_input": ti, "cwd": str(self.root), "session_id": session})
        out = StringIO()
        with redirect_stdout(out):
            rc = budget.read_guard(raw)
        self.assertEqual(rc, 0)
        return json.loads(out.getvalue()) if out.getvalue() else None


class ReadGuardTests(BudgetTestCase):
    def test_second_identical_read_is_denied_third_allowed(self):
        self.assertIsNone(self.read())
        denied = self.read()
        self.assertEqual(denied["hookSpecificOutput"]["permissionDecision"], "deny")
        self.assertIsNone(self.read())  # agent insisted: let it through
        self.assertIsNotNone(self.read())  # and the cycle restarts

    def test_changed_file_is_allowed(self):
        self.read()
        time.sleep(0.01)
        self.file.write_text("y = 2\n" * 20, encoding="utf-8")
        self.assertIsNone(self.read())

    def test_partial_range_not_covered_by_smaller_read(self):
        self.assertIsNone(self.read(offset=1, limit=5))
        self.assertIsNone(self.read(offset=1, limit=50))  # wider than before: allowed
        self.assertIsNotNone(self.read(offset=2, limit=3))  # inside the earlier ranges: denied

    def test_whole_read_beyond_2000_lines_not_covering_tail(self):
        self.assertIsNone(self.read())
        self.assertIsNone(self.read(offset=2500, limit=100))

    def test_sessions_are_independent_and_reset_works(self):
        self.read(session="a")
        self.assertIsNone(self.read(session="b"))
        budget.pre_compact(json.dumps({"cwd": str(self.root), "session_id": "a"}))
        self.assertIsNone(self.read(session="a"))

    def test_session_start_clear_resets(self):
        self.read()
        budget.session_start(json.dumps({"cwd": str(self.root), "session_id": "s1", "source": "compact"}))
        self.assertIsNone(self.read())

    def test_missing_file_and_bad_json_never_crash(self):
        self.assertIsNone(self.read(path=self.root / "nope.txt"))
        self.assertEqual(budget.read_guard("not json"), 0)
        self.assertEqual(budget.read_guard(json.dumps({"tool_name": "Bash"})), 0)


class AdviceTests(unittest.TestCase):
    def test_quiet_when_small(self):
        self.assertEqual(budget.advice(5_000, {"context_pct": 3, "five_hour_pct": 10}), [])

    def test_context_levels(self):
        self.assertIn("growing", budget.advice(budget.CTX_WARN_TOKENS, None)[0])
        self.assertIn("very large", budget.advice(budget.CTX_CRITICAL_TOKENS, None)[0])
        self.assertIn("very large", budget.advice(None, {"context_pct": 85})[0])

    def test_quota_levels(self):
        warn = budget.advice(None, {"five_hour_pct": 80})
        crit = budget.advice(None, {"seven_day_pct": 95})
        self.assertIn("5-hour", warn[0])
        self.assertIn("extremely economical", crit[0])


class TranscriptTests(BudgetTestCase):
    def make(self):
        def line(i, inp, cw, cr, out, side=False, tool=None):
            content = [{"type": "tool_use", "name": "Read", "input": {"file_path": tool}}] if tool else []
            return json.dumps({"type": "assistant", "isSidechain": side, "message": {"id": f"m{i}", "content": content, "usage": {"input_tokens": inp, "cache_creation_input_tokens": cw, "cache_read_input_tokens": cr, "output_tokens": out}}})
        t = self.root / "t.jsonl"
        t.write_text("\n".join([
            line(1, 1, 1000, 0, 50, tool="/x/a.py"),
            json.dumps({"type": "user"}),
            line(2, 1, 100, 1000, 60, tool="/x/a.py"),
            line(3, 1, 500, 90000, 70, side=True),  # subagent: must not count as main context
            line(4, 2, 100, 1100, 10),
        ]), encoding="utf-8")
        return t

    def test_last_context_ignores_sidechain_and_garbage(self):
        t = self.make()
        with t.open("a", encoding="utf-8") as fh:
            fh.write("\n{broken json\n")
        self.assertEqual(budget.last_context_tokens(t), 2 + 100 + 1100)
        self.assertIsNone(budget.last_context_tokens(self.root / "missing.jsonl"))

    def test_report(self):
        rep = budget.session_report(self.make())
        self.assertEqual(rep["responses"], 4)
        self.assertEqual(rep["peak_context"], 1202)
        self.assertEqual(rep["repeated_reads"], {"/x/a.py": 2})
        self.assertTrue(budget.format_report(rep, "t"))

    def test_prompt_guard_emits_context_when_large(self):
        t = self.root / "big.jsonl"
        t.write_text(json.dumps({"type": "assistant", "message": {"id": "m", "usage": {"input_tokens": 1, "cache_read_input_tokens": 250000}}}), encoding="utf-8")
        out = StringIO()
        with redirect_stdout(out):
            budget.prompt_guard(json.dumps({"transcript_path": str(t), "cwd": str(self.root)}))
        ctx = json.loads(out.getvalue())["hookSpecificOutput"]
        self.assertEqual(ctx["hookEventName"], "UserPromptSubmit")
        self.assertIn("NEW session", ctx["additionalContext"])

    def test_prompt_guard_silent_when_small_and_ignores_stale_usage(self):
        t = self.root / "s.jsonl"
        t.write_text(json.dumps({"type": "assistant", "message": {"id": "m", "usage": {"input_tokens": 100}}}), encoding="utf-8")
        budget._write_json(budget.usage_file(), {"ts": time.time() - 99999, "five_hour_pct": 99})
        out = StringIO()
        with redirect_stdout(out):
            budget.prompt_guard(json.dumps({"transcript_path": str(t)}))
        self.assertEqual(out.getvalue(), "")


class StatuslineTests(BudgetTestCase):
    def test_statusline_records_and_renders(self):
        data = {"model": {"display_name": "Sonnet"}, "context_window": {"used_percentage": 65}, "rate_limits": {"five_hour": {"used_percentage": 80, "resets_at": time.time() + 3700}, "seven_day": {"used_percentage": 10}}, "cost": {"total_cost_usd": 1.234}}
        line = budget.render_statusline(data)
        self.assertIn("ctx 65%!", line)
        self.assertIn("5h 80%!", line)
        self.assertIn("resets in 1h", line)
        self.assertIn("7d 10%", line)
        self.assertEqual(json.loads(budget.usage_file().read_text())["five_hour_pct"], 80)

    def test_statusline_handles_empty(self):
        self.assertEqual(budget.render_statusline({}), "anchor")


class InstallTests(BudgetTestCase):
    def test_install_idempotent_and_uninstall_keeps_others(self):
        claude.install(self.root)  # existing agent-anchor PreToolUse hook
        res = budget.install(self.root)
        self.assertIn("UserPromptSubmit", res["added"])
        self.assertEqual(budget.install(self.root)["added"], [])
        data = json.loads(claude.settings_path(self.root).read_text())
        self.assertEqual(len(data["hooks"]["PreToolUse"]), 2)
        self.assertIn("statusLine", data)
        self.assertTrue(budget.uninstall(self.root))
        data = json.loads(claude.settings_path(self.root).read_text())
        self.assertEqual(len(data["hooks"]["PreToolUse"]), 1)
        self.assertNotIn("statusLine", data)
        self.assertFalse(budget.uninstall(self.root))

    def test_foreign_statusline_untouched(self):
        path = claude.settings_path(self.root)
        path.parent.mkdir(parents=True)
        path.write_text(json.dumps({"statusLine": {"type": "command", "command": "mine.sh"}}), encoding="utf-8")
        res = budget.install(self.root)
        self.assertTrue(res["statusline_kept_foreign"])
        self.assertEqual(json.loads(path.read_text())["statusLine"]["command"], "mine.sh")
        budget.uninstall(self.root)
        self.assertEqual(json.loads(path.read_text())["statusLine"]["command"], "mine.sh")

    def test_hook_runs_as_subprocess(self):
        import subprocess, sys
        raw = json.dumps({"tool_name": "Read", "tool_input": {"file_path": str(self.file)}, "cwd": str(self.root), "session_id": "sp"})
        env = {**os.environ, "ANCHOR_HOME": str(self.root / "home")}
        cmd = [sys.executable, "-c", budget.HOOK_CODE, str(budget.PACKAGE_PARENT), "read-guard"]
        first = subprocess.run(cmd, input=raw, capture_output=True, text=True, env=env)
        second = subprocess.run(cmd, input=raw, capture_output=True, text=True, env=env)
        self.assertEqual((first.returncode, first.stdout), (0, ""))
        self.assertIn("deny", second.stdout)


if __name__ == "__main__":
    unittest.main()
