"""Claude Code PreToolUse hook: snapshot before destructive shell commands."""

from __future__ import annotations

import json
import re
import sys
from pathlib import Path

from . import core
from .core import AnchorError

PACKAGE_PARENT = Path(__file__).resolve().parent.parent
HOOK_CODE = (
    "import sys; sys.path.insert(0, sys.argv[1]); "
    "from agent_anchor.claude import main; raise SystemExit(main(sys.argv[2:]))"
)
DESTRUCTIVE = re.compile(
    r"(^|[;&|(\s])(rm|rmdir|del|erase|mv|move|truncate|shred|dd|format)\b"
    r"|\bsed\s+(-[a-zA-Z]*i|--in-place)"
    r"|\bgit\s+(reset|clean|checkout|restore|stash|rebase|merge|branch\s+-[dD])\b"
    r"|\b(Remove-Item|Move-Item|Clear-Content|Set-Content|Out-File|Rename-Item)\b"
    r"|(^|[^>])>\s*[^>&\s]",
    re.IGNORECASE,
)
SHELL_TOOLS = {"Bash", "PowerShell"}


def is_destructive(command: str) -> bool:
    return bool(DESTRUCTIVE.search(command))


def pre_bash(raw: str) -> int:
    try:
        payload = json.loads(raw)
    except (ValueError, TypeError):
        print("anchor: could not read hook input, skipped", file=sys.stderr)
        return 0
    if payload.get("tool_name") not in SHELL_TOOLS:
        return 0
    command = str((payload.get("tool_input") or {}).get("command", ""))
    if not is_destructive(command):
        return 0
    root = Path(payload.get("cwd") or Path.cwd()).resolve()
    try:
        record = core.take_snapshot(root, label=f"auto pre-shell: {command.strip()[:80]}")
        print(f"anchor: snapshot {record['id']} taken ({len(record['files'])} files)", file=sys.stderr)
    except (OSError, AnchorError) as exc:
        print(f"anchor: snapshot failed, command will still run: {exc}", file=sys.stderr)
    return 0


def _is_ours(handler: dict) -> bool:
    return "agent_anchor.claude" in " ".join(str(a) for a in handler.get("args", []))


def _read_settings(path: Path) -> dict:
    if not path.exists():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except ValueError as exc:
        raise AnchorError(f"{path} is not valid JSON, left untouched: {exc}") from exc
    if not isinstance(data, dict):
        raise AnchorError(f"{path} is not a JSON object, left untouched")
    return data


def _write_settings(path: Path, data: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")


def settings_path(root: Path) -> Path:
    return root / ".claude" / "settings.json"


def install(root: Path) -> bool:
    path = settings_path(root)
    data = _read_settings(path)
    hooks = data.setdefault("hooks", {})
    groups = hooks.setdefault("PreToolUse", [])
    for group in groups:
        if any(_is_ours(h) for h in group.get("hooks", [])):
            return False
    groups.append(
        {
            "matcher": "Bash|PowerShell",
            "hooks": [
                {
                    "type": "command",
                    "command": sys.executable,
                    "args": ["-c", HOOK_CODE, str(PACKAGE_PARENT), "pre-bash"],
                    "timeout": 30,
                }
            ],
        }
    )
    core.ensure_layout(root)
    _write_settings(path, data)
    return True


def uninstall(root: Path) -> bool:
    path = settings_path(root)
    if not path.exists():
        return False
    data = _read_settings(path)
    groups = data.get("hooks", {}).get("PreToolUse", [])
    changed = False
    kept_groups = []
    for group in groups:
        inner = group.get("hooks", [])
        kept = [h for h in inner if not _is_ours(h)]
        if len(kept) != len(inner):
            changed = True
        if kept:
            group["hooks"] = kept
            kept_groups.append(group)
    if not changed:
        return False
    if kept_groups:
        data["hooks"]["PreToolUse"] = kept_groups
    else:
        data["hooks"].pop("PreToolUse", None)
        if not data["hooks"]:
            data.pop("hooks", None)
    _write_settings(path, data)
    return True


def main(argv: list[str]) -> int:
    if argv == ["pre-bash"]:
        return pre_bash(sys.stdin.read())
    print("usage: pre-bash (stdin: Claude Code hook JSON)", file=sys.stderr)
    return 2


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
