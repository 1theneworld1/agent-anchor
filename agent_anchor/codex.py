"""OpenAI Codex CLI PreToolUse hook: snapshot before destructive shell commands."""

from __future__ import annotations

import json
import sys
from pathlib import Path

from . import claude, core
from .core import AnchorError


def hooks_path(root: Path) -> Path:
    return root / ".codex" / "hooks.json"


def install(root: Path) -> bool:
    path = hooks_path(root)
    data = claude._read_settings(path)
    hooks = data.setdefault("hooks", {})
    groups = hooks.setdefault("PreToolUse", [])
    for group in groups:
        if any(claude._is_ours(h) for h in group.get("hooks", [])):
            return False
    groups.append(
        {
            "matcher": "Bash|PowerShell",
            "hooks": [
                {
                    "type": "command",
                    "command": sys.executable,
                    "args": ["-c", claude.HOOK_CODE, str(claude.PACKAGE_PARENT), "pre-bash"],
                    "timeout": 30,
                }
            ],
        }
    )
    core.ensure_layout(root)
    claude._write_settings(path, data)
    return True


def uninstall(root: Path) -> bool:
    path = hooks_path(root)
    if not path.exists():
        return False
    data = claude._read_settings(path)
    groups = data.get("hooks", {}).get("PreToolUse", [])
    changed = False
    kept_groups = []
    for group in groups:
        inner = group.get("hooks", [])
        kept = [h for h in inner if not claude._is_ours(h)]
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
    claude._write_settings(path, data)
    return True
