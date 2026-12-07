import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from agent_anchor import claude, codex, core


class CodexTestCase(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name).resolve()
        (self.root / "app.py").write_text("print('codex')\n", encoding="utf-8")

    def tearDown(self):
        self._tmp.cleanup()

    def test_install_and_uninstall_lifecycle(self):
        self.assertTrue(codex.install(self.root))
        self.assertFalse(codex.install(self.root))  # idempotent
        path = codex.hooks_path(self.root)
        self.assertTrue(path.is_file())
        data = json.loads(path.read_text(encoding="utf-8"))
        self.assertIn("PreToolUse", data["hooks"])
        self.assertEqual(data["hooks"]["PreToolUse"][0]["matcher"], "Bash|PowerShell")
        # Uninstall
        self.assertTrue(codex.uninstall(self.root))
        self.assertFalse(codex.uninstall(self.root))
        data_after = json.loads(path.read_text(encoding="utf-8"))
        self.assertEqual(data_after, {})

    def test_preserves_other_codex_hooks(self):
        path = codex.hooks_path(self.root)
        path.parent.mkdir(parents=True)
        custom_hook = {"matcher": "git", "hooks": [{"type": "command", "command": "echo git-check"}]}
        path.write_text(json.dumps({"hooks": {"PreToolUse": [custom_hook]}}), encoding="utf-8")
        codex.install(self.root)
        data = json.loads(path.read_text(encoding="utf-8"))
        self.assertEqual(len(data["hooks"]["PreToolUse"]), 2)
        codex.uninstall(self.root)
        data_after = json.loads(path.read_text(encoding="utf-8"))
        self.assertEqual(data_after["hooks"]["PreToolUse"], [custom_hook])

    def test_installed_hook_triggers_snapshot_on_destructive_call(self):
        codex.install(self.root)
        data = json.loads(codex.hooks_path(self.root).read_text(encoding="utf-8"))
        handler = data["hooks"]["PreToolUse"][0]["hooks"][0]
        payload = json.dumps({"tool_name": "Bash", "tool_input": {"command": "rm -rf old_build"}, "cwd": str(self.root)})
        proc = subprocess.run(
            [handler["command"], *handler["args"]],
            input=payload,
            text=True,
            capture_output=True,
            cwd=str(self.root),
            timeout=60,
        )
        self.assertEqual(proc.returncode, 0)
        snaps = core.list_snapshots(self.root)
        self.assertEqual(len(snaps), 1)
        self.assertIn("auto pre-shell", snaps[0]["label"])


if __name__ == "__main__":
    unittest.main()
