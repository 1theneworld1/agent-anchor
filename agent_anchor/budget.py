"""Quota / context budget guard for Claude Code.

Zero dependencies, no network, no LLM calls. Four small pieces:

* ``read-guard``  (PreToolUse:Read)   - blocks re-reads of unchanged files already in context.
* ``prompt-guard`` (UserPromptSubmit) - warns the model (and so the user) when the context is
  large or the 5-hour / weekly quota is nearly spent, and says what to do.
* ``session-start`` (SessionStart)    - resets the read cache after /clear or /compact and
  re-injects the pinned rules brief so a fresh session keeps the important constraints.
* ``statusline``                      - shows ctx / 5h / 7d usage and records it for the hooks.

Everything is advisory except the read guard, which always lets a repeated request through
on the second attempt, so it can never trap the agent.
"""

from __future__ import annotations

import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import time
from pathlib import Path

from . import core
from .core import AnchorError

PACKAGE_PARENT = Path(__file__).resolve().parent.parent
HOOK_CODE = (
    "import sys; sys.path.insert(0, sys.argv[1]); "
    "from agent_anchor.budget import main; raise SystemExit(main(sys.argv[2:]))"
)

# Thresholds (override with env vars, e.g. ANCHOR_CTX_WARN_TOKENS=100000).
CTX_WARN_TOKENS = int(os.environ.get("ANCHOR_CTX_WARN_TOKENS", "120000"))
CTX_CRITICAL_TOKENS = int(os.environ.get("ANCHOR_CTX_CRITICAL_TOKENS", "200000"))
CTX_WARN_PCT = int(os.environ.get("ANCHOR_CTX_WARN_PCT", "60"))
CTX_CRITICAL_PCT = int(os.environ.get("ANCHOR_CTX_CRITICAL_PCT", "80"))
QUOTA_WARN_PCT = int(os.environ.get("ANCHOR_QUOTA_WARN_PCT", "75"))
QUOTA_CRITICAL_PCT = int(os.environ.get("ANCHOR_QUOTA_CRITICAL_PCT", "90"))
USAGE_MAX_AGE_SECONDS = 15 * 60
MAX_TRACKED_SESSIONS = 20
TAIL_BYTES = 512 * 1024


# --------------------------------------------------------------------------- helpers

def usage_file() -> Path:
    base = os.environ.get("ANCHOR_HOME")
    return (Path(base) if base else Path.home() / ".anchor") / "usage.json"


def _read_json(path: Path, default):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return default


def _write_json(path: Path, data) -> None:
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(path.suffix + ".tmp")
        tmp.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
        os.replace(tmp, path)
    except OSError:
        pass  # a guard must never break the session


def _load_payload(raw: str) -> dict | None:
    try:
        data = json.loads(raw)
    except (ValueError, TypeError):
        return None
    return data if isinstance(data, dict) else None


def _hook_json(event: str, **fields) -> str:
    return json.dumps({"hookSpecificOutput": {"hookEventName": event, **fields}}, ensure_ascii=False)


def _fmt_tokens(n: int) -> str:
    return f"{n / 1000:.0f}k" if n >= 10_000 else str(n)


# --------------------------------------------------------------------------- transcript parsing

def _tail_lines(path: Path, max_bytes: int = TAIL_BYTES) -> list[str]:
    with path.open("rb") as fh:
        fh.seek(0, os.SEEK_END)
        size = fh.tell()
        fh.seek(max(0, size - max_bytes))
        data = fh.read()
    lines = data.decode("utf-8", errors="replace").splitlines()
    return lines[1:] if size > max_bytes and lines else lines


def context_tokens_from_usage(usage: dict) -> int:
    return (
        int(usage.get("input_tokens") or 0)
        + int(usage.get("cache_creation_input_tokens") or 0)
        + int(usage.get("cache_read_input_tokens") or 0)
    )


def last_context_tokens(transcript: Path) -> int | None:
    """Context size of the newest main-thread assistant response (what the next call resends)."""
    try:
        lines = _tail_lines(transcript)
    except OSError:
        return None
    for line in reversed(lines):
        try:
            entry = json.loads(line)
        except ValueError:
            continue
        if entry.get("type") != "assistant" or entry.get("isSidechain"):
            continue
        usage = (entry.get("message") or {}).get("usage")
        if isinstance(usage, dict):
            total = context_tokens_from_usage(usage)
            if total:
                return total
    return None


def session_report(transcript: Path) -> dict:
    """Aggregate a whole transcript: tokens, cache efficiency, repeated Reads."""
    seen_ids: set[str] = set()
    totals = {"input": 0, "cache_write": 0, "cache_read": 0, "output": 0, "responses": 0}
    peak_ctx = 0
    reads: dict[str, int] = {}
    with transcript.open(encoding="utf-8", errors="replace") as fh:
        for line in fh:
            try:
                entry = json.loads(line)
            except ValueError:
                continue
            if entry.get("type") != "assistant":
                continue
            msg = entry.get("message") or {}
            for block in msg.get("content") or []:
                if isinstance(block, dict) and block.get("type") == "tool_use" and block.get("name") == "Read":
                    fp = (block.get("input") or {}).get("file_path")
                    if fp:
                        reads[fp] = reads.get(fp, 0) + 1
            usage = msg.get("usage")
            msg_id = msg.get("id")
            if not isinstance(usage, dict) or (msg_id and msg_id in seen_ids):
                continue
            if msg_id:
                seen_ids.add(msg_id)
            totals["input"] += int(usage.get("input_tokens") or 0)
            totals["cache_write"] += int(usage.get("cache_creation_input_tokens") or 0)
            totals["cache_read"] += int(usage.get("cache_read_input_tokens") or 0)
            totals["output"] += int(usage.get("output_tokens") or 0)
            totals["responses"] += 1
            if not entry.get("isSidechain"):
                peak_ctx = max(peak_ctx, context_tokens_from_usage(usage))
    repeated = {p: n for p, n in reads.items() if n > 1}
    return {**totals, "peak_context": peak_ctx, "repeated_reads": repeated, "total_reads": sum(reads.values())}


# --------------------------------------------------------------------------- savings ledger

def savings_file(root: Path) -> Path:
    return core.anchor_dir(core.find_root(root)) / "budget" / "savings.jsonl"


def record_saving(root: Path, kind: str, tokens: int) -> None:
    """Append an ESTIMATED token saving (negative when a block was overridden). Never raises."""
    if not tokens:
        return
    try:
        path = savings_file(root)
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps({"ts": round(time.time()), "kind": kind, "tokens": int(tokens)}) + "\n")
    except OSError:
        pass


def savings_summary(root: Path, days: int = 7) -> dict:
    since = time.time() - days * 86400
    by_kind: dict[str, int] = {}
    try:
        lines = savings_file(root).read_text(encoding="utf-8").splitlines()
    except OSError:
        lines = []
    for line in lines:
        try:
            row = json.loads(line)
        except ValueError:
            continue
        if row.get("ts", 0) >= since:
            by_kind[row["kind"]] = by_kind.get(row["kind"], 0) + int(row.get("tokens", 0))
    return {"days": days, "total": sum(by_kind.values()), "by_kind": by_kind}


def format_savings(summary: dict) -> list[str]:
    names = {"read": "repeated reads blocked", "bigfile": "big-file reads avoided", "trim": "command output trimmed"}
    out = [f"estimated tokens saved, last {summary['days']} days: {_fmt_tokens(summary['total'])}"]
    out += [f"  {names.get(k, k)}: {_fmt_tokens(v)}" for k, v in sorted(summary["by_kind"].items())]
    out.append("  (estimates: ~4 characters per token; each saved token would also have been re-sent on every later turn)")
    return out


def _est_read_tokens(size: int, limit: int) -> int:
    return max(1, min(size // 4, limit * 12))


# --------------------------------------------------------------------------- read guard

def _state_dir(root: Path) -> Path:
    return core.anchor_dir(root) / "budget"


def _session_file(root: Path, session_id: str) -> Path:
    safe = re.sub(r"[^A-Za-z0-9_.-]", "_", session_id or "unknown")[:80]
    return _state_dir(root) / f"reads-{safe}.json"


def _prune_sessions(root: Path) -> None:
    files = sorted(_state_dir(root).glob("reads-*.json"), key=lambda p: p.stat().st_mtime, reverse=True)
    for old in files[MAX_TRACKED_SESSIONS:]:
        try:
            old.unlink()
        except OSError:
            pass


DEFAULT_READ_LINES = 2000  # Read returns at most this many lines when no limit is given


def _covers(prev: dict, offset: int, limit: int) -> bool:
    """Does an earlier read (offset/limit) already contain the requested line range?"""
    return prev["offset"] <= offset and offset + limit <= prev["offset"] + prev["limit"]


def read_guard(raw: str) -> int:
    payload = _load_payload(raw)
    if not payload or payload.get("tool_name") != "Read":
        return 0
    tool_input = payload.get("tool_input") or {}
    file_path = tool_input.get("file_path")
    if not file_path:
        return 0
    try:
        stat = os.stat(file_path)
    except OSError:
        return 0
    root = Path(payload.get("cwd") or Path.cwd()).resolve()
    state_path = _session_file(root, str(payload.get("session_id") or ""))
    state = _read_json(state_path, {})
    offset = max(1, int(tool_input.get("offset") or 1))
    limit = int(tool_input.get("limit") or DEFAULT_READ_LINES)
    key = str(Path(file_path))
    entry = state.get(key) if key != "__big_warned__" else None
    if stat.st_size > BIG_FILE_BYTES and not tool_input.get("limit") and not tool_input.get("offset"):
        warned = state.setdefault("__big_warned__", {})
        est = _est_read_tokens(stat.st_size, DEFAULT_READ_LINES)
        if warned.get(key) == "pending":
            warned[key] = "done"  # agent insisted: the saving did not happen
            _write_json(state_path, state)
            record_saving(root, "bigfile", -est)
        elif not warned.get(key):
            warned[key] = "pending"
            _write_json(state_path, state)
            record_saving(root, "bigfile", est)
            reason = (
                f"anchor: {Path(file_path).name} is large ({stat.st_size // 1024} KB) and a full read would fill your context. "
                "Use Grep to find the part you need, or Read with offset and limit. "
                "If you really need the whole file, repeat the same Read once more."
            )
            print(_hook_json("PreToolUse", permissionDecision="deny", permissionDecisionReason=reason))
            return 0
    fingerprint = {"mtime_ns": stat.st_mtime_ns, "size": stat.st_size}

    if (
        entry
        and entry["mtime_ns"] == fingerprint["mtime_ns"]
        and entry["size"] == fingerprint["size"]
        and any(_covers(r, offset, limit) for r in entry["ranges"])
    ):
        if entry.get("denied_last"):
            # The agent asked again right after a block: it really needs the content. Let it through.
            entry["denied_last"] = False
            _write_json(state_path, state)
            record_saving(root, "read", -_est_read_tokens(stat.st_size, limit))
            return 0
        entry["denied_last"] = True
        record_saving(root, "read", _est_read_tokens(stat.st_size, limit))
        entry["saved_reads"] = entry.get("saved_reads", 0) + 1
        _write_json(state_path, state)
        reason = (
            f"anchor: {Path(file_path).name} is unchanged since you already read it in this session "
            "and is still in your context. Use the earlier content. "
            "If you really need it again, repeat the same Read once more."
        )
        print(_hook_json("PreToolUse", permissionDecision="deny", permissionDecisionReason=reason))
        return 0

    if entry and (entry["mtime_ns"] != fingerprint["mtime_ns"] or entry["size"] != fingerprint["size"]):
        entry = None  # file changed: previous ranges are stale
    if entry is None:
        entry = {**fingerprint, "ranges": [], "denied_last": False}
    entry["ranges"].append({"offset": offset, "limit": limit})
    entry["ranges"] = entry["ranges"][-8:]
    entry["denied_last"] = False
    state[key] = entry
    _write_json(state_path, state)
    _prune_sessions(root)
    return 0


def reset_reads(root: Path, session_id: str) -> None:
    path = _session_file(root, session_id)
    try:
        path.unlink()
    except OSError:
        pass


def pre_compact(raw: str) -> int:
    payload = _load_payload(raw)
    if payload:
        root = Path(payload.get("cwd") or Path.cwd()).resolve()
        reset_reads(root, str(payload.get("session_id") or ""))
        transcript = payload.get("transcript_path")
        try:
            write_handoff(root, Path(transcript) if transcript else None)
        except OSError:
            pass
    return 0


# --------------------------------------------------------------------------- noisy command guard

NOISY = re.compile(
    r"^(?:python3?\s+-m\s+)?(?:pytest|unittest|tox|nox)\b"
    r"|^(?:npm|pnpm|yarn|bun)\s+(?:run\s+)?(?:test|build|install|ci|i|lint|add)\b"
    r"|^(?:npx\s+)?(?:jest|vitest|tsc|eslint|webpack|vite\s+build|next\s+build)\b"
    r"|^(?:pip3?|uv)\s+(?:pip\s+)?install\b"
    r"|^cargo\s+(?:build|test|check|clippy)\b"
    r"|^go\s+(?:build|test|vet)\b"
    r"|^(?:mvn|gradle|\./gradlew|dotnet\s+(?:build|test)|make|cmake)\b"
    r"|^(?:docker|docker-compose)\s+(?:build|compose\s+(?:build|up))\b"
    r"|^terraform\s+(?:plan|apply)\b"
)
SHELL_META = re.compile(r"[|&;<>`$()\n\\]")
BIG_FILE_BYTES = 150_000


def anchor_cmd() -> str:
    exe = shutil.which("anchor")
    if exe:
        return "anchor"
    return f'PYTHONPATH="{PACKAGE_PARENT}" "{sys.executable}" -m agent_anchor'


def is_noisy(command: str) -> bool:
    cmd = command.strip()
    if not cmd or SHELL_META.search(cmd) or "agent_anchor" in cmd or cmd.startswith("anchor "):
        return False
    return bool(NOISY.search(cmd))


def bash_guard(raw: str) -> int:
    """Deny a noisy build/test command ONCE, telling the agent to use `anchor run --` (full log on disk, short output in context)."""
    payload = _load_payload(raw)
    if not payload or payload.get("tool_name") != "Bash" or os.environ.get("ANCHOR_NO_TRIM"):
        return 0
    tool_input = payload.get("tool_input") or {}
    command = str(tool_input.get("command") or "")
    if tool_input.get("run_in_background") or not is_noisy(command):
        return 0
    root = Path(payload.get("cwd") or Path.cwd()).resolve()
    path = _state_dir(root) / "bash-denied.json"
    denied = _read_json(path, {})
    key = f"{payload.get('session_id')}:{command.strip()}"
    if denied.get(key):
        denied.pop(key)  # same command asked again: the agent insists, allow it
        _write_json(path, denied)
        return 0
    if len(denied) > 50:
        denied.clear()
    denied[key] = time.time()
    _write_json(path, denied)
    reason = (
        "anchor: this command prints a lot and all of it would stay in your context. "
        f"Run it as `{anchor_cmd()} run -- {command.strip()}` instead: it shows only the head, tail and error lines "
        "and keeps the full log in .anchor/logs/ (read the log file only if you need more). "
        "If you really need the raw output, repeat the original command once more."
    )
    print(_hook_json("PreToolUse", permissionDecision="deny", permissionDecisionReason=reason))
    return 0


# --------------------------------------------------------------------------- handoff (cheap new-session continuation)

def _message_text(entry: dict) -> str:
    content = (entry.get("message") or {}).get("content")
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return " ".join(b.get("text", "") for b in content if isinstance(b, dict) and b.get("type") == "text")
    return ""


def transcript_tail_summary(transcript: Path, users: int = 3) -> dict:
    prompts: list[str] = []
    last_assistant = ""
    try:
        lines = _tail_lines(transcript, 1024 * 1024)
    except OSError:
        return {"prompts": [], "assistant": ""}
    for line in reversed(lines):
        try:
            entry = json.loads(line)
        except ValueError:
            continue
        kind = entry.get("type")
        if entry.get("isSidechain"):
            continue
        text = _message_text(entry).strip()
        if kind == "assistant" and not last_assistant and text:
            last_assistant = text
        elif kind == "user" and text and not text.startswith("<") and len(prompts) < users:
            prompts.append(text)
        if last_assistant and len(prompts) >= users:
            break
    return {"prompts": list(reversed(prompts)), "assistant": last_assistant}


def _git(root: Path, *args: str) -> str:
    try:
        out = subprocess.run(["git", *args], cwd=root, capture_output=True, text=True, timeout=5)
        return out.stdout.strip() if out.returncode == 0 else ""
    except (OSError, subprocess.SubprocessError):
        return ""


def write_handoff(root: Path, transcript: Path | None = None) -> Path:
    """Write .anchor/handoff.md: what was being done, repo state, pinned rules. Cheap to read in a new session."""
    root = core.find_root(root)
    parts = ["# Handoff (written by anchor budget)", "", f"Written: {time.strftime('%Y-%m-%d %H:%M')}"]
    if transcript:
        tail = transcript_tail_summary(transcript)
        if tail["prompts"]:
            parts += ["", "## Recent user requests"] + [f"- {p[:300]}" for p in tail["prompts"]]
        if tail["assistant"]:
            parts += ["", "## Last assistant message", tail["assistant"][:800]]
    branch = _git(root, "rev-parse", "--abbrev-ref", "HEAD")
    changes = _git(root, "status", "--short")
    if branch or changes:
        parts += ["", "## Repo state", f"branch: {branch or '?'}"]
        parts += [f"    {line}" for line in changes.splitlines()[:40]]
    try:
        state = core.load_state(root)
        if state.get("rules"):
            parts += ["", "## Pinned rules"] + [f"{i}. {r}" for i, r in enumerate(state["rules"], 1)]
    except (OSError, ValueError):
        pass
    out = core.anchor_dir(root) / "handoff.md"
    core.ensure_layout(root)
    out.write_text("\n".join(parts) + "\n", encoding="utf-8")
    return out


def handoff_pointer(root: Path) -> str | None:
    path = core.anchor_dir(root) / "handoff.md"
    try:
        age = time.time() - path.stat().st_mtime
    except OSError:
        return None
    if age > 12 * 3600:
        return None
    return f"A handoff note from {int(age // 60)} min ago exists at .anchor/handoff.md. Read it ONLY if the user is continuing that work."


# --------------------------------------------------------------------------- quota snapshot (written by statusline)

def record_usage(data: dict) -> dict:
    ctx = data.get("context_window") or {}
    limits = data.get("rate_limits") or {}
    snap = {
        "ts": time.time(),
        "session_id": data.get("session_id"),
        "context_pct": ctx.get("used_percentage"),
        "five_hour_pct": (limits.get("five_hour") or {}).get("used_percentage"),
        "five_hour_resets_at": (limits.get("five_hour") or {}).get("resets_at"),
        "seven_day_pct": (limits.get("seven_day") or {}).get("used_percentage"),
        "seven_day_resets_at": (limits.get("seven_day") or {}).get("resets_at"),
        "cache_hit_ratio": (data.get("prompt_cache") or {}).get("hit_ratio"),
        "cost_usd": (data.get("cost") or {}).get("total_cost_usd"),
    }
    _write_json(usage_file(), snap)
    return snap


def _fmt_reset(epoch) -> str:
    if not isinstance(epoch, (int, float)):
        return ""
    secs = int(epoch - time.time())
    if secs <= 0:
        return " (reset)"
    h, m = divmod(secs // 60, 60)
    return f" (resets in {h}h{m:02d}m)" if h else f" (resets in {m}m)"


def render_statusline(data: dict) -> str:
    snap = record_usage(data)
    model = (data.get("model") or {}).get("display_name") or ""
    parts = [model] if model else []
    ctx = snap["context_pct"]
    if isinstance(ctx, (int, float)):
        mark = "!!" if ctx >= CTX_CRITICAL_PCT else "!" if ctx >= CTX_WARN_PCT else ""
        parts.append(f"ctx {ctx:.0f}%{mark}")
    for label, key, reset in (("5h", "five_hour_pct", "five_hour_resets_at"), ("7d", "seven_day_pct", "seven_day_resets_at")):
        val = snap[key]
        if isinstance(val, (int, float)):
            mark = "!!" if val >= QUOTA_CRITICAL_PCT else "!" if val >= QUOTA_WARN_PCT else ""
            parts.append(f"{label} {val:.0f}%{mark}{_fmt_reset(snap[reset]) if val >= QUOTA_WARN_PCT else ''}")
    hit = snap["cache_hit_ratio"]
    if isinstance(hit, (int, float)):
        parts.append(f"cache {hit * 100 if hit <= 1 else hit:.0f}%")
    if isinstance(snap["cost_usd"], (int, float)):
        parts.append(f"${snap['cost_usd']:.2f}")
    return " | ".join(parts) or "anchor"


def statusline(raw: str) -> int:
    data = _load_payload(raw) or {}
    print(render_statusline(data))
    return 0


# --------------------------------------------------------------------------- prompt guard

def advice(context_tokens: int | None, snap: dict | None) -> list[str]:
    """Pure function: turn measurements into human-readable guidance (empty list = all fine)."""
    out: list[str] = []
    ctx_pct = (snap or {}).get("context_pct")
    critical = (context_tokens or 0) >= CTX_CRITICAL_TOKENS or (isinstance(ctx_pct, (int, float)) and ctx_pct >= CTX_CRITICAL_PCT)
    warn = (context_tokens or 0) >= CTX_WARN_TOKENS or (isinstance(ctx_pct, (int, float)) and ctx_pct >= CTX_WARN_PCT)
    size = f" (~{_fmt_tokens(context_tokens)} tokens)" if context_tokens else ""
    if critical:
        out.append(
            f"Context is very large{size}. Every message now re-processes all of it and drains the user's quota fast. "
            "Finish the current step, then tell the user to run `/compact` or start a NEW session "
            "(a fresh one keeps pinned rules automatically via the anchor brief). Avoid new large reads."
        )
    elif warn:
        out.append(
            f"Context is growing{size}. Keep answers short, avoid re-reading files, "
            "and suggest `/compact` or a new session at the next natural stopping point."
        )
    for label, key, reset in (("5-hour", "five_hour_pct", "five_hour_resets_at"), ("weekly", "seven_day_pct", "seven_day_resets_at")):
        val = (snap or {}).get(key)
        if not isinstance(val, (int, float)):
            continue
        if val >= QUOTA_CRITICAL_PCT:
            out.append(
                f"The user's {label} usage limit is {val:.0f}% used{_fmt_reset((snap or {}).get(reset))}. "
                "Be extremely economical: no subagents, no broad searches, minimal output. "
                "Warn the user and suggest switching to a lighter model (/model) or pausing until reset."
            )
        elif val >= QUOTA_WARN_PCT:
            out.append(
                f"The user's {label} usage limit is {val:.0f}% used{_fmt_reset((snap or {}).get(reset))}. "
                "Prefer targeted reads/greps, fewer subagents, and concise output."
            )
    return out


def prompt_guard(raw: str) -> int:
    payload = _load_payload(raw)
    if not payload:
        return 0
    ctx_tokens = None
    transcript = payload.get("transcript_path")
    if transcript:
        ctx_tokens = last_context_tokens(Path(transcript))
    snap = _read_json(usage_file(), None)
    if isinstance(snap, dict) and time.time() - float(snap.get("ts") or 0) > USAGE_MAX_AGE_SECONDS:
        snap = None  # stale numbers are worse than none
    notes = advice(ctx_tokens, snap)
    if notes and ctx_tokens and ctx_tokens >= CTX_CRITICAL_TOKENS and transcript:
        try:
            path = write_handoff(Path(payload.get("cwd") or Path.cwd()).resolve(), Path(transcript))
            notes.append(f"A handoff note was saved to {path.name} in .anchor/. Tell the user: open a new session and say 'continue from .anchor/handoff.md'.")
        except OSError:
            pass
    if notes:
        text = "[anchor budget] " + " ".join(notes)
        print(_hook_json("UserPromptSubmit", additionalContext=text))
    return 0


# --------------------------------------------------------------------------- session start

def session_start(raw: str) -> int:
    payload = _load_payload(raw)
    if not payload:
        return 0
    root = Path(payload.get("cwd") or Path.cwd()).resolve()
    source = payload.get("source")
    if source in ("clear", "compact"):
        reset_reads(root, str(payload.get("session_id") or ""))
    root = core.find_root(root)
    chunks: list[str] = []
    try:
        state = core.load_state(root) if (core.anchor_dir(root) / "state.json").is_file() else {}
    except (OSError, ValueError):
        state = {}
    if state.get("rules"):
        chunks.append(
            "Pinned project rules (survive compaction/new sessions):\n"
            + "\n".join(f"{i}. {r}" for i, r in enumerate(state["rules"], 1))
        )
    if not os.environ.get("ANCHOR_NO_TRIM"):
        chunks.append(
            f"Token saving: run builds/tests/installs as `{anchor_cmd()} run -- <command>` "
            "(short output in context, full log on disk). Do not re-read unchanged files; use Grep or offset/limit on large files."
        )
    if source == "startup":
        pointer = handoff_pointer(root)
        if pointer:
            chunks.append(pointer)
    from . import shift  # local import: shift imports this module

    note = shift.pending_note(root)
    if note:
        chunks.append(note)
    if chunks:
        print(_hook_json("SessionStart", additionalContext="\n\n".join(chunks)))
    return 0


# --------------------------------------------------------------------------- reporting (CLI)

def claude_projects_dir() -> Path:
    base = os.environ.get("CLAUDE_CONFIG_DIR")
    return (Path(base) if base else Path.home() / ".claude") / "projects"


def project_transcripts(root: Path) -> list[Path]:
    slug = re.sub(r"[^A-Za-z0-9]", "-", str(root))
    folder = claude_projects_dir() / slug
    if not folder.is_dir():
        return []
    return sorted(folder.glob("*.jsonl"), key=lambda p: p.stat().st_mtime, reverse=True)


def format_report(report: dict, name: str) -> list[str]:
    inp = report["input"] + report["cache_write"] + report["cache_read"]
    hit = report["cache_read"] / inp * 100 if inp else 0.0
    lines = [
        f"session {name}",
        f"  responses: {report['responses']}, peak context: {_fmt_tokens(report['peak_context'])} tokens",
        f"  input tokens (incl. cache): {_fmt_tokens(inp)}, output: {_fmt_tokens(report['output'])}, cache hit: {hit:.0f}%",
        f"  file reads: {report['total_reads']}, files read more than once: {len(report['repeated_reads'])}",
    ]
    for path, n in sorted(report["repeated_reads"].items(), key=lambda kv: -kv[1])[:5]:
        lines.append(f"    {n}x {path}")
    return lines


def status_lines(root: Path) -> list[str]:
    out: list[str] = []
    snap = _read_json(usage_file(), None)
    if isinstance(snap, dict):
        age = int(time.time() - float(snap.get("ts") or 0))
        out.append(f"last statusline snapshot: {age}s ago")
        for label, key, reset in (("context", "context_pct", None), ("5-hour limit", "five_hour_pct", "five_hour_resets_at"), ("weekly limit", "seven_day_pct", "seven_day_resets_at")):
            if isinstance(snap.get(key), (int, float)):
                out.append(f"  {label}: {snap[key]:.0f}%{_fmt_reset(snap.get(reset)) if reset else ''}")
        for note in advice(None, snap):
            out.append(f"  ! {note}")
    else:
        out.append("no statusline snapshot yet (run `anchor budget install`, then use Claude Code once)")
    out.append("")
    out += format_savings(savings_summary(root))
    transcripts = project_transcripts(root)
    if transcripts:
        out.append("")
        out += format_report(session_report(transcripts[0]), transcripts[0].stem[:8])
    return out


# --------------------------------------------------------------------------- install / uninstall

HOOK_SPECS = (
    ("PreToolUse", "Read", "read-guard"),
    ("PreToolUse", "Bash", "bash-guard"),
    ("PreCompact", None, "pre-compact"),
    ("UserPromptSubmit", None, "prompt-guard"),
    ("SessionStart", None, "session-start"),
)


PORTABLE_PREFIX = "anchor hook "


def _is_ours(handler: dict) -> bool:
    return "agent_anchor.budget" in " ".join(str(a) for a in handler.get("args", [])) or str(handler.get("command", "")).startswith(PORTABLE_PREFIX)


def _sub_of(handler: dict) -> str:
    args = handler.get("args") or []
    if args:
        return str(args[-1])
    return str(handler.get("command", "")).rsplit(" ", 1)[-1]


def _handler(sub: str, portable: bool) -> dict:
    if portable:  # relies on the `anchor` command being on PATH (pip install), works on any machine / cloud session
        return {"type": "command", "command": f"{PORTABLE_PREFIX}{sub}", "timeout": 10}
    return {"type": "command", "command": sys.executable, "args": ["-c", HOOK_CODE, str(PACKAGE_PARENT), sub], "timeout": 10}


def _statusline_command(portable: bool) -> dict:
    if portable:
        return {"type": "command", "command": f"{PORTABLE_PREFIX}statusline", "refreshInterval": 30}
    quoted = " ".join(json.dumps(a) for a in (sys.executable, "-c", HOOK_CODE, str(PACKAGE_PARENT), "statusline"))
    return {"type": "command", "command": quoted, "refreshInterval": 30}


def _is_our_statusline(current) -> bool:
    cmd = str((current or {}).get("command", ""))
    return "agent_anchor.budget" in cmd or cmd.startswith(PORTABLE_PREFIX)


def global_settings_path() -> Path:
    base = os.environ.get("CLAUDE_CONFIG_DIR")
    return (Path(base) if base else Path.home() / ".claude") / "settings.json"


def install(root: Path, with_statusline: bool = True, portable: bool = False, global_scope: bool = False) -> dict:
    from .claude import _read_settings, _write_settings, settings_path

    portable = portable or global_scope
    path = global_settings_path() if global_scope else settings_path(root)
    data = _read_settings(path)
    hooks = data.setdefault("hooks", {})
    added = []
    for event, matcher, sub in HOOK_SPECS:
        groups = hooks.setdefault(event, [])
        if any(_is_ours(h) and _sub_of(h) == sub for g in groups for h in g.get("hooks", [])):
            continue
        group: dict = {"hooks": [_handler(sub, portable)]}
        if matcher:
            group["matcher"] = matcher
        groups.append(group)
        added.append(event)
    statusline_set = False
    if with_statusline:
        current = data.get("statusLine")
        if current is None or _is_our_statusline(current):
            if current is None:
                data["statusLine"] = _statusline_command(portable)
                added.append("statusLine")
            statusline_set = True
    if added:
        if not global_scope:
            core.ensure_layout(root)
        _write_settings(path, data)
    return {"added": added, "statusline_set": statusline_set, "statusline_kept_foreign": with_statusline and not statusline_set, "path": str(path)}


def uninstall(root: Path, global_scope: bool = False) -> bool:
    from .claude import _read_settings, _write_settings, settings_path

    path = global_settings_path() if global_scope else settings_path(root)
    if not path.exists():
        return False
    data = _read_settings(path)
    changed = False
    hooks = data.get("hooks", {})
    for event in list(hooks):
        kept_groups = []
        for group in hooks[event]:
            inner = group.get("hooks", [])
            kept = [h for h in inner if not _is_ours(h)]
            if len(kept) != len(inner):
                changed = True
            if kept:
                group["hooks"] = kept
                kept_groups.append(group)
        if kept_groups:
            hooks[event] = kept_groups
        else:
            del hooks[event]
    if not hooks:
        data.pop("hooks", None)
    if _is_our_statusline(data.get("statusLine")):
        data.pop("statusLine")
        changed = True
    if changed:
        _write_settings(path, data)
    return changed


# --------------------------------------------------------------------------- entry point

COMMANDS = {
    "read-guard": read_guard,
    "bash-guard": bash_guard,
    "pre-compact": pre_compact,
    "prompt-guard": prompt_guard,
    "session-start": session_start,
    "statusline": statusline,
}


def main(argv: list[str]) -> int:
    if len(argv) == 1 and argv[0] in COMMANDS:
        try:
            return COMMANDS[argv[0]](sys.stdin.read())
        except Exception as exc:  # a guard must never break the user's session
            print(f"anchor budget: {argv[0]} skipped: {exc}", file=sys.stderr)
            return 0
    print(f"usage: {' | '.join(COMMANDS)} (stdin: Claude Code hook JSON)", file=sys.stderr)
    return 2


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
