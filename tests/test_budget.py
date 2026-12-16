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
        self.assertEqual(len(data["hooks"]["PreToolUse"]), 3)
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


class BashGuardTests(BudgetTestCase):
    def bash(self, command, session="s1", **extra):
        raw = json.dumps({"tool_name": "Bash", "tool_input": {"command": command, **extra}, "cwd": str(self.root), "session_id": session})
        out = StringIO()
        with redirect_stdout(out):
            self.assertEqual(budget.bash_guard(raw), 0)
        return json.loads(out.getvalue()) if out.getvalue() else None

    def test_is_noisy(self):
        for cmd in ["pytest -q", "npm test", "npm run build", "python -m pytest tests", "cargo test", "pip install requests", "make", "go test ./..."]:
            self.assertTrue(budget.is_noisy(cmd), cmd)
        for cmd in ["ls", "git status", "pytest | head", "npm test && echo ok", "echo $(pytest)", "anchor run -- pytest", "cat a.py"]:
            self.assertFalse(budget.is_noisy(cmd), cmd)

    def test_denied_once_then_allowed_and_mentions_anchor_run(self):
        first = self.bash("pytest -q")
        self.assertEqual(first["hookSpecificOutput"]["permissionDecision"], "deny")
        self.assertIn("run -- pytest -q", first["hookSpecificOutput"]["permissionDecisionReason"])
        self.assertIsNone(self.bash("pytest -q"))
        self.assertIsNotNone(self.bash("pytest -q"))  # cycle restarts

    def test_background_quiet_and_opt_out(self):
        self.assertIsNone(self.bash("npm test", run_in_background=True))
        with mock.patch.dict(os.environ, {"ANCHOR_NO_TRIM": "1"}):
            self.assertIsNone(self.bash("npm test"))
        self.assertIsNone(self.bash("ls -la"))


class BigFileTests(BudgetTestCase):
    def test_big_file_denied_once_without_range(self):
        big = self.root / "big.txt"
        big.write_text("line\n" * 40000, encoding="utf-8")
        self.assertEqual(self.read(path=big)["hookSpecificOutput"]["permissionDecision"], "deny")
        self.assertIsNone(self.read(path=big))  # insisted
        small = self.root / "s.txt"
        small.write_text("x", encoding="utf-8")
        self.assertIsNone(self.read(path=small))

    def test_big_file_with_range_is_fine(self):
        big = self.root / "big.txt"
        big.write_text("line\n" * 40000, encoding="utf-8")
        self.assertIsNone(self.read(path=big, offset=100, limit=50))


class HandoffTests(BudgetTestCase):
    def make_transcript(self):
        t = self.root / "h.jsonl"
        rows = [
            {"type": "user", "message": {"content": "fix the login bug"}},
            {"type": "assistant", "message": {"id": "a", "content": [{"type": "text", "text": "Found it in auth.py"}], "usage": {"input_tokens": 1}}},
            {"type": "user", "message": {"content": [{"type": "tool_result", "content": "x"}]}},
            {"type": "user", "message": {"content": "now add tests"}},
            {"type": "assistant", "isSidechain": True, "message": {"content": [{"type": "text", "text": "SIDE"}]}},
        ]
        t.write_text("\n".join(json.dumps(r) for r in rows), encoding="utf-8")
        return t

    def test_pre_compact_writes_handoff_with_rules(self):
        from agent_anchor import core
        core.add_rule(self.root, "NEVER touch prod")
        budget.pre_compact(json.dumps({"cwd": str(self.root), "session_id": "s", "transcript_path": str(self.make_transcript())}))
        text = (self.root / ".anchor" / "handoff.md").read_text(encoding="utf-8")
        self.assertIn("now add tests", text)
        self.assertIn("Found it in auth.py", text)
        self.assertNotIn("SIDE", text)
        self.assertIn("NEVER touch prod", text)

    def test_startup_points_to_fresh_handoff_only(self):
        out = StringIO()
        budget.write_handoff(self.root)
        with redirect_stdout(out):
            budget.session_start(json.dumps({"cwd": str(self.root), "session_id": "n", "source": "startup"}))
        self.assertIn(".anchor/handoff.md", out.getvalue())
        old = time.time() - 13 * 3600
        os.utime(self.root / ".anchor" / "handoff.md", (old, old))
        out = StringIO()
        with redirect_stdout(out):
            budget.session_start(json.dumps({"cwd": str(self.root), "session_id": "n", "source": "startup"}))
        self.assertNotIn("handoff.md", out.getvalue())

    def test_critical_context_writes_handoff_and_tells_user(self):
        t = self.root / "c.jsonl"
        t.write_text(json.dumps({"type": "assistant", "message": {"id": "m", "usage": {"cache_read_input_tokens": 250000}}}), encoding="utf-8")
        out = StringIO()
        with redirect_stdout(out):
            budget.prompt_guard(json.dumps({"transcript_path": str(t), "cwd": str(self.root)}))
        self.assertIn("continue from .anchor/handoff.md", out.getvalue())
        self.assertTrue((self.root / ".anchor" / "handoff.md").is_file())


class PortableTests(BudgetTestCase):
    def test_portable_has_no_absolute_paths_and_is_idempotent(self):
        res = budget.install(self.root, portable=True)
        self.assertIn("statusLine", res["added"])
        text = claude.settings_path(self.root).read_text()
        self.assertNotIn(str(budget.PACKAGE_PARENT), text)
        self.assertNotIn("/usr", text)
        self.assertIn("anchor hook read-guard", text)
        self.assertEqual(budget.install(self.root, portable=True)["added"], [])
        self.assertEqual(budget.install(self.root)["added"], [])  # absolute mode sees portable hooks as installed
        self.assertTrue(budget.uninstall(self.root))
        self.assertNotIn("hooks", json.loads(claude.settings_path(self.root).read_text()))

    def test_global_scope_uses_claude_config_dir(self):
        cfg = self.root / "cfg"
        with mock.patch.dict(os.environ, {"CLAUDE_CONFIG_DIR": str(cfg)}):
            budget.install(self.root, global_scope=True)
            data = json.loads((cfg / "settings.json").read_text())
            self.assertEqual(data["hooks"]["UserPromptSubmit"][0]["hooks"][0]["command"], "anchor hook prompt-guard")
            self.assertFalse((self.root / ".anchor").exists())
            self.assertTrue(budget.uninstall(self.root, global_scope=True))

    def test_cli_hook_subcommand(self):
        import subprocess, sys
        env = {**os.environ, "ANCHOR_HOME": str(self.root / "home"), "PYTHONPATH": str(budget.PACKAGE_PARENT)}
        r = subprocess.run([sys.executable, "-m", "agent_anchor", "hook", "statusline"], input=json.dumps({"context_window": {"used_percentage": 12}}), capture_output=True, text=True, env=env)
        self.assertEqual(r.returncode, 0)
        self.assertIn("ctx 12%", r.stdout)


class SavingsTests(BudgetTestCase):
    def total(self):
        return budget.savings_summary(self.root)

    def test_read_dedupe_counts_and_override_reverses(self):
        self.read()
        self.assertEqual(self.total()["total"], 0)
        self.read()  # denied
        self.assertGreater(self.total()["by_kind"]["read"], 0)
        self.read()  # insisted: reversed
        self.assertEqual(self.total()["total"], 0)

    def test_big_file_counts_once_and_reverses(self):
        big = self.root / "big.txt"
        big.write_text("line\n" * 40000, encoding="utf-8")
        self.read(path=big)
        self.assertGreater(self.total()["by_kind"]["bigfile"], 0)
        self.read(path=big)
        self.assertEqual(self.total()["total"], 0)
        self.read(path=big)  # already overridden once: big-file guard never counts again
        self.assertEqual(self.total()["by_kind"].get("bigfile", 0), 0)

    def test_run_trim_is_counted(self):
        from agent_anchor import cli
        import sys
        code = "print('\\n'.join('x'*80 for _ in range(500)))"
        with redirect_stdout(StringIO()):
            cli.main(["--root", str(self.root), "run", "--", sys.executable, "-c", code])
        saved = self.total()["by_kind"]["trim"]
        self.assertGreater(saved, 5000)  # ~455 hidden lines * 81 chars / 4

    def test_window_and_stats_output(self):
        budget.record_saving(self.root, "read", 1000)
        path = budget.savings_file(self.root)
        with path.open("a") as fh:
            fh.write(json.dumps({"ts": 1, "kind": "read", "tokens": 99999}) + "\n")  # ancient
        self.assertEqual(self.total()["total"], 1000)
        text = "\n".join(budget.format_savings(self.total()))
        self.assertIn("repeated reads blocked", text)
        self.assertIn("estimates", text)


if __name__ == "__main__":
    unittest.main()
