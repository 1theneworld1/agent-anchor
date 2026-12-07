import json
import subprocess
import sys
import tempfile
import unittest
from io import StringIO
from pathlib import Path
from unittest import mock

from agent_anchor import claude, core
from agent_anchor.core import AnchorError


class ClaudeTestCase(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name).resolve()
        (self.root / "app.py").write_text("print(1)\n", encoding="utf-8")

    def tearDown(self):
        self._tmp.cleanup()

    def snapshots(self):
        return core.list_snapshots(self.root)

    def payload(self, command, tool="Bash"):
        return json.dumps({"tool_name": tool, "tool_input": {"command": command}, "cwd": str(self.root)})


class DestructiveDetectionTests(unittest.TestCase):
    def test_destructive_commands_detected(self):
        for cmd in [
            "rm -rf build",
            "git reset --hard HEAD",
            "git clean -fd",
            "sed -i 's/a/b/' app.py",
            "echo hi > app.py",
            "npm test && rm old.txt",
            "Remove-Item -Recurse dist",
            "del /q file.txt",
        ]:
            with self.subTest(cmd=cmd):
                self.assertTrue(claude.is_destructive(cmd))

    def test_safe_commands_not_detected(self):
        for cmd in ["ls -la", "git status", "npm test", "python -m pytest", "cat app.py", "echo ok 2>&1"]:
            with self.subTest(cmd=cmd):
                self.assertFalse(claude.is_destructive(cmd))


class PreBashTests(ClaudeTestCase):
    def test_destructive_bash_creates_snapshot(self):
        self.assertEqual(claude.pre_bash(self.payload("rm -rf build")), 0)
        self.assertEqual(len(self.snapshots()), 1)
        self.assertIn("auto pre-shell", self.snapshots()[0]["label"])

    def test_safe_bash_creates_no_snapshot(self):
        self.assertEqual(claude.pre_bash(self.payload("npm test")), 0)
        self.assertEqual(self.snapshots(), [])

    def test_non_shell_tool_ignored(self):
        self.assertEqual(claude.pre_bash(self.payload("rm -rf x", tool="Edit")), 0)
        self.assertEqual(self.snapshots(), [])

    def test_invalid_stdin_never_blocks(self):
        with mock.patch("sys.stderr", new_callable=StringIO):
            self.assertEqual(claude.pre_bash("bu json degil"), 0)

    def test_snapshot_failure_never_blocks(self):
        with mock.patch.object(core, "take_snapshot", side_effect=OSError("disk dolu")):
            with mock.patch("sys.stderr", new_callable=StringIO):
                self.assertEqual(claude.pre_bash(self.payload("rm -rf build")), 0)

    def test_hook_does_not_print_to_stdout(self):
        out = StringIO()
        with mock.patch("sys.stdout", out), mock.patch("sys.stderr", new_callable=StringIO):
            claude.pre_bash(self.payload("rm -rf build"))
        self.assertEqual(out.getvalue(), "")


class InstallTests(ClaudeTestCase):
    def test_install_creates_settings_and_is_idempotent(self):
        self.assertTrue(claude.install(self.root))
        self.assertFalse(claude.install(self.root))
        data = json.loads(claude.settings_path(self.root).read_text(encoding="utf-8"))
        groups = data["hooks"]["PreToolUse"]
        ours = [h for g in groups for h in g["hooks"] if claude._is_ours(h)]
        self.assertEqual(len(ours), 1)
        self.assertEqual(ours[0]["type"], "command")
        self.assertEqual(ours[0]["command"], sys.executable)

    def test_install_preserves_existing_settings_and_hooks(self):
        path = claude.settings_path(self.root)
        path.parent.mkdir(parents=True)
        original = {
            "permissions": {"allow": ["Bash(npm test)"]},
            "hooks": {"PreToolUse": [{"matcher": "Edit", "hooks": [{"type": "command", "command": "echo baska"}]}]},
        }
        path.write_text(json.dumps(original), encoding="utf-8")
        claude.install(self.root)
        data = json.loads(path.read_text(encoding="utf-8"))
        self.assertEqual(data["permissions"], original["permissions"])
        self.assertEqual(data["hooks"]["PreToolUse"][0], original["hooks"]["PreToolUse"][0])
        self.assertEqual(len(data["hooks"]["PreToolUse"]), 2)

    def test_invalid_settings_json_is_not_overwritten(self):
        path = claude.settings_path(self.root)
        path.parent.mkdir(parents=True)
        path.write_text("{bozuk", encoding="utf-8")
        with self.assertRaises(AnchorError):
            claude.install(self.root)
        self.assertEqual(path.read_text(encoding="utf-8"), "{bozuk")

    def test_uninstall_removes_only_our_hook(self):
        path = claude.settings_path(self.root)
        path.parent.mkdir(parents=True)
        other = {"matcher": "Edit", "hooks": [{"type": "command", "command": "echo baska"}]}
        path.write_text(json.dumps({"hooks": {"PreToolUse": [other]}}), encoding="utf-8")
        claude.install(self.root)
        self.assertTrue(claude.uninstall(self.root))
        data = json.loads(path.read_text(encoding="utf-8"))
        self.assertEqual(data, {"hooks": {"PreToolUse": [other]}})
        self.assertFalse(claude.uninstall(self.root))

    def test_uninstall_removes_empty_hooks_section(self):
        claude.install(self.root)
        claude.uninstall(self.root)
        self.assertEqual(json.loads(claude.settings_path(self.root).read_text(encoding="utf-8")), {})

    def test_uninstall_without_settings_is_noop(self):
        self.assertFalse(claude.uninstall(self.root))


class EndToEndHookTests(ClaudeTestCase):
    def test_installed_hook_command_runs_and_snapshots(self):
        claude.install(self.root)
        data = json.loads(claude.settings_path(self.root).read_text(encoding="utf-8"))
        handler = [h for g in data["hooks"]["PreToolUse"] for h in g["hooks"] if claude._is_ours(h)][0]
        proc = subprocess.run(
            [handler["command"], *handler["args"]],
            input=self.payload("git reset --hard"),
            text=True,
            capture_output=True,
            cwd=str(self.root),
            timeout=60,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(proc.stdout, "")
        self.assertEqual(len(self.snapshots()), 1)


if __name__ == "__main__":
    unittest.main()
