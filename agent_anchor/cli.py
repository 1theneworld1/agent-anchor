from __future__ import annotations

import argparse
import sys
from pathlib import Path

from . import __version__, core
from . import budget
from . import claude
from . import codex
from .core import AnchorError


def _print_run(summary: dict) -> None:
    print(f"$ {summary['command']}")
    print(f"exit code: {summary['exit_code']} | total lines: {summary['lines']} | full log: {summary['log']}")
    for line in summary["head"]:
        print(line)
    if summary["hidden"]:
        print(f"... ({summary['hidden']} lines hidden, full log is in the file above)")
        for line in summary["tail"]:
            print(line)
        if summary["error_lines"]:
            print("Error-like lines:")
            for line in summary["error_lines"]:
                print(f"  {line}")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="anchor", description="Deterministic snapshots, rules brief and log trimming for coding agents.")
    parser.add_argument("--root", type=Path, default=None, help="project folder (default: current folder or the nearest parent with .anchor)")
    parser.add_argument("--version", action="version", version=__version__)
    sub = parser.add_subparsers(dest="command", required=True)

    sub.add_parser("init", help="create the .anchor folder")

    p_snap = sub.add_parser("snapshot", help="take a snapshot of the working folder")
    p_snap.add_argument("-m", "--label", default="", help="snapshot label")
    p_snap.add_argument("--no-cache", action="store_true", help="skip the hash cache and recompute every file's sha256")

    sub.add_parser("snapshots", help="list snapshots")

    p_prune = sub.add_parser("prune", help="delete old snapshots and remove unused blobs")
    p_prune.add_argument("--keep", type=int, default=50, help="number of newest snapshots to keep (default 50)")

    p_restore = sub.add_parser("restore", help="restore a snapshot (takes a safety snapshot first)")
    p_restore.add_argument("snapshot_id")
    p_restore.add_argument("--clean", action="store_true", help="also delete files added after the snapshot")
    p_restore.add_argument("--dry-run", action="store_true", help="show what would change without writing anything")

    p_stat = sub.add_parser("status", help="changes since the last snapshot")
    p_stat.add_argument("--no-cache", action="store_true", help="skip the hash cache and recompute every file's sha256")

    p_rule = sub.add_parser("rule", help="persistent rules (survive context compaction)")
    rule_sub = p_rule.add_subparsers(dest="rule_command", required=True)
    p_add = rule_sub.add_parser("add")
    p_add.add_argument("text")
    rule_sub.add_parser("list")
    p_rm = rule_sub.add_parser("rm")
    p_rm.add_argument("number", type=int)

    sub.add_parser("brief", help="short summary to paste after context compaction")

    p_run = sub.add_parser("run", help="run a command, keep the full log, show a trimmed summary")
    p_run.add_argument("argv", nargs=argparse.REMAINDER, help="command after --")

    p_wrap = sub.add_parser("wrap", help="wrap any agent or command with a safety snapshot (instant rollback on failure)")
    p_wrap.add_argument("--auto-rollback", action="store_true", help="restore automatically if the command fails (exit != 0)")
    p_wrap.add_argument("--clean", action="store_true", help="during auto-rollback, also delete files added after the snapshot")
    p_wrap.add_argument("argv", nargs=argparse.REMAINDER, help="command to run after --")

    p_claude = sub.add_parser("claude", help="Claude Code integration (.claude/settings.json)")
    claude_sub = p_claude.add_subparsers(dest="claude_command", required=True)
    claude_sub.add_parser("install", help="add a hook that snapshots before Bash/PowerShell commands")
    claude_sub.add_parser("uninstall", help="remove only the hook added by agent-anchor")

    p_budget = sub.add_parser("budget", help="quota/context guard for Claude Code (read dedupe, context + limit warnings, statusline)")
    budget_sub = p_budget.add_subparsers(dest="budget_command", required=True)
    p_binst = budget_sub.add_parser("install", help="add read-guard, prompt-guard, session-start hooks and the statusline")
    p_binst.add_argument("--portable", action="store_true", help="write `anchor hook <name>` commands (no absolute paths): safe to commit, works on any PC and in Claude Code on the web/phone; needs `anchor` on PATH")
    p_binst.add_argument("--global", dest="global_scope", action="store_true", help="install for ALL projects in ~/.claude/settings.json (implies --portable)")
    p_binst.add_argument("--no-statusline", action="store_true", help="do not touch the statusLine setting")
    p_buninst = budget_sub.add_parser("uninstall", help="remove only what agent-anchor budget added")
    p_buninst.add_argument("--global", dest="global_scope", action="store_true", help="remove from ~/.claude/settings.json")
    budget_sub.add_parser("status", help="latest quota/context numbers and this project's latest session report")
    p_bstats = budget_sub.add_parser("stats", help="estimated tokens saved by the guards")
    p_bstats.add_argument("--days", type=int, default=7)
    p_brep = budget_sub.add_parser("report", help="token report for this project's recent Claude Code sessions")
    p_brep.add_argument("--sessions", type=int, default=5)

    p_hook = sub.add_parser("hook", help="run a budget hook (used by --portable settings; reads Claude Code JSON on stdin)")
    p_hook.add_argument("name", choices=sorted(budget.COMMANDS))

    p_codex = sub.add_parser("codex", help="OpenAI Codex CLI integration (.codex/hooks.json)")
    codex_sub = p_codex.add_subparsers(dest="codex_command", required=True)
    codex_sub.add_parser("install", help="add a hook that snapshots before Bash/PowerShell commands")
    codex_sub.add_parser("uninstall", help="remove only the hook added by agent-anchor")
    return parser


def main(argv: list[str] | None = None) -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(errors="replace")
    parser = build_parser()
    args = parser.parse_args(argv)
    if args.command == "hook":
        return budget.main([args.name])
    root = args.root.resolve() if args.root else core.find_root(Path.cwd())
    try:
        if args.command == "init":
            core.ensure_layout(root)
            print(f"ready: {core.anchor_dir(root)}")
        elif args.command == "snapshot":
            rec = core.take_snapshot(root, args.label, use_cache=not args.no_cache)
            print(f"snapshot {rec['id']}: {len(rec['files'])} files")
        elif args.command == "snapshots":
            snaps = core.list_snapshots(root)
            if not snaps:
                print("no snapshots")
            for rec in snaps:
                print(f"{rec['id']}  {len(rec['files']):>5} files  {rec['label']}")
        elif args.command == "prune":
            res = core.prune_snapshots(root, args.keep)
            print(f"kept: {res['kept']}, removed snapshots: {res['removed_snapshots']}, removed blobs: {res['removed_blobs']}")
        elif args.command == "restore":
            if args.dry_run:
                pv = core.preview_restore(root, args.snapshot_id)
                print(f"files to restore: {len(pv['would_write'])}")
                for rel in pv["would_write"]:
                    print(f"  [restore] {rel}")
                print(f"new files --clean would delete: {len(pv['would_delete_with_clean'])}")
                for rel in pv["would_delete_with_clean"]:
                    print(f"  [delete] {rel}")
                print("(dry-run: no files were changed)")
                return 0
            res = core.restore_snapshot(root, args.snapshot_id, clean=args.clean)
            print(f"restored: {len(res['restored'])} files, unchanged: {res['unchanged']}")
            print(f"safety snapshot before restore: {res['safety_snapshot']}")
            if res.get("cleaned"):
                print(f"deleted new files: {len(res['cleaned'])}")
                for rel in res["cleaned"]:
                    print(f"  [deleted] {rel}")
            if res["new_since_snapshot"]:
                print("files added after the snapshot (not deleted, check manually):")
                for rel in res["new_since_snapshot"]:
                    print(f"  {rel}")
        elif args.command == "status":
            st = core.status(root, use_cache=not args.no_cache)
            print(f"compared against: {st['snapshot']}")
            for label in ("modified", "added", "deleted"):
                for rel in st[label]:
                    print(f"  [{label}] {rel}")
            if not any(st[k] for k in ("modified", "added", "deleted")):
                print("no changes")
        elif args.command == "rule":
            if args.rule_command == "add":
                print(f"rule {core.add_rule(root, args.text)} added")
            elif args.rule_command == "list":
                rules = core.load_state(root)["rules"]
                for i, rule in enumerate(rules, 1):
                    print(f"{i}. {rule}")
                if not rules:
                    print("no rules")
            elif args.rule_command == "rm":
                print(f"removed: {core.remove_rule(root, args.number)}")
        elif args.command == "brief":
            print(core.brief(root))
        elif args.command == "run":
            cmd = args.argv[1:] if args.argv[:1] == ["--"] else args.argv
            summary = core.run_command(root, cmd)
            _print_run(summary)
            if summary.get("hidden"):
                budget.record_saving(root, "trim", summary["hidden_chars"] // 4)
            return summary["exit_code"]
        elif args.command == "wrap":
            cmd = args.argv[1:] if args.argv[:1] == ["--"] else args.argv
            res = core.wrap_command(root, cmd, auto_rollback=args.auto_rollback, clean=args.clean)
            if res["rolled_back"]:
                print(f"[Anchor] Command failed (exit {res['exit_code']}). Automatically rolled back -> {res['snapshot_id']}")
            elif res["exit_code"] != 0:
                st = res["status"]
                changed = len(st["modified"]) + len(st["added"]) + len(st["deleted"])
                print(f"[Anchor] Command failed (exit {res['exit_code']}). {changed} files changed. To roll back: anchor restore {res['snapshot_id']} --clean")
            else:
                st = res["status"]
                changed = len(st["modified"]) + len(st["added"]) + len(st["deleted"])
                if changed:
                    print(f"[Anchor] Success (exit 0). {changed} files changed. Safety snapshot: {res['snapshot_id']}")
            return res["exit_code"]
        elif args.command == "claude":
            if args.claude_command == "install":
                added = claude.install(root)
                print("hook added" if added else "hook already installed")
                print(f"settings file: {claude.settings_path(root)}")
            elif args.claude_command == "uninstall":
                removed = claude.uninstall(root)
                print("hook removed" if removed else "agent-anchor hook not found")
        elif args.command == "budget":
            if args.budget_command == "install":
                res = budget.install(root, with_statusline=not args.no_statusline, portable=args.portable, global_scope=args.global_scope)
                print("added: " + ", ".join(res["added"]) if res["added"] else "already installed")
                if res["statusline_kept_foreign"]:
                    print("note: you already have a statusLine; it was left untouched (quota numbers will not be recorded)")
                print(f"settings file: {res['path']}")
            elif args.budget_command == "uninstall":
                print("removed" if budget.uninstall(root, global_scope=args.global_scope) else "agent-anchor budget not found")
            elif args.budget_command == "status":
                print("\n".join(budget.status_lines(root)))
            elif args.budget_command == "stats":
                print("\n".join(budget.format_savings(budget.savings_summary(root, args.days))))
            elif args.budget_command == "report":
                files = budget.project_transcripts(root)[: args.sessions]
                if not files:
                    print("no Claude Code transcripts found for this project")
                for f in files:
                    print("\n".join(budget.format_report(budget.session_report(f), f.stem[:8])))
        elif args.command == "codex":
            if args.codex_command == "install":
                added = codex.install(root)
                print("hook added" if added else "hook already installed")
                print(f"settings file: {codex.hooks_path(root)}")
            elif args.codex_command == "uninstall":
                removed = codex.uninstall(root)
                print("hook removed" if removed else "agent-anchor hook not found")
    except AnchorError as exc:
        print(f"hata: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
