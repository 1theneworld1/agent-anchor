"""anchor shift: a local, quota-aware "night shift" for coding agents.

Queue tasks, let an unattended agent work through them (default: headless Claude Code), and come back to a
deterministic morning brief. Every run is wrapped by before/after snapshots, confined to an allowed scope,
held for your review, and can be rejected (= precise rollback) with one command.
anchor itself makes no LLM calls: the agent is just a configurable command.
"""
from __future__ import annotations

import fnmatch
import json
import os
import re
import shlex
import shutil
import signal
import subprocess
import time
from contextlib import contextmanager
from datetime import datetime, timedelta
from pathlib import Path

from . import budget, core
from .core import AnchorError

DEFAULT_AGENT = "claude -p --permission-mode acceptEdits {prompt}"
DEFAULT_DENY = (".env", ".env.*", "*.pem", "*.key", "id_rsa*", "id_ed25519*")
DEFAULT_DENY_EXCEPT = (".env.example", ".env.sample", ".env.template")
LOCK_STALE_SECONDS = 12 * 3600


# --------------------------------------------------------------------------- state

def shift_dir(root: Path) -> Path:
    return core.anchor_dir(root) / "shift"


def _state_path(root: Path) -> Path:
    return shift_dir(root) / "shift.json"


def _load(root: Path) -> dict:
    try:
        data = json.loads(_state_path(root).read_text(encoding="utf-8"))
    except FileNotFoundError:
        data = {}
    except (OSError, ValueError) as exc:
        raise AnchorError(f"{_state_path(root)} is unreadable ({exc}); fix or remove it") from exc
    data.setdefault("next_job", 1)
    data.setdefault("next_run", 1)
    data.setdefault("jobs", [])
    data.setdefault("runs", [])
    data.setdefault("last_brief", None)
    return data


def _save(root: Path, data: dict) -> None:
    folder = shift_dir(root)
    folder.mkdir(parents=True, exist_ok=True)
    tmp = folder / "shift.json.tmp"
    tmp.write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")
    os.replace(tmp, _state_path(root))


def _update(root: Path, fn):
    data = _load(root)
    result = fn(data)
    _save(root, data)
    return result


def _get(items: list[dict], item_id: int, what: str) -> dict:
    for item in items:
        if item["id"] == item_id:
            return item
    raise AnchorError(f"{what} not found: {item_id}")


# --------------------------------------------------------------------------- parsing helpers

_DURATION = re.compile(r"^(\d+)\s*([mhd])$", re.IGNORECASE)
_CLOCK = re.compile(r"^([01]?\d|2[0-3]):([0-5]\d)$")


def parse_duration(text: str) -> int:
    m = _DURATION.match(text.strip())
    if not m:
        raise AnchorError(f"invalid duration {text!r}; use e.g. 30m, 6h, 1d")
    seconds = int(m.group(1)) * {"m": 60, "h": 3600, "d": 86400}[m.group(2).lower()]
    if seconds < 60:
        raise AnchorError("duration must be at least 1m")
    return seconds


def parse_clock(text: str) -> tuple[int, int]:
    m = _CLOCK.match(text.strip())
    if not m:
        raise AnchorError(f"invalid time {text!r}; use HH:MM (24h, local time)")
    return int(m.group(1)), int(m.group(2))


def next_occurrence(hour: int, minute: int, now: float) -> float:
    candidate = datetime.fromtimestamp(now).replace(hour=hour, minute=minute, second=0, microsecond=0)
    if candidate.timestamp() <= now:
        candidate += timedelta(days=1)
    return candidate.timestamp()


def _fmt_time(ts: float | None) -> str:
    return time.strftime("%Y-%m-%d %H:%M", time.localtime(ts)) if ts else "-"


def _fmt_dur(seconds: float) -> str:
    seconds = int(seconds)
    if seconds < 60:
        return f"{seconds}s"
    m, s = divmod(seconds, 60)
    if m < 60:
        return f"{m}m{s:02d}s"
    h, m = divmod(m, 60)
    return f"{h}h{m:02d}m"


def _short(text: str, limit: int = 60) -> str:
    text = " ".join(text.split())
    return text if len(text) <= limit else text[: limit - 1] + "…"


# --------------------------------------------------------------------------- scope rules

def matches(rel: str, pattern: str, loose: bool = False) -> bool:
    """Glob match on a project-relative posix path. `*` also crosses `/`. `loose` also matches at any depth."""
    pat = pattern.replace("\\", "/")
    while pat.startswith("./"):
        pat = pat[2:]
    if not pat:
        return False
    if pat.endswith("/"):
        return rel.startswith(pat) or (loose and ("/" + pat) in ("/" + rel))
    if fnmatch.fnmatchcase(rel, pat) or rel.startswith(pat + "/"):
        return True
    return loose and fnmatch.fnmatchcase(rel.rsplit("/", 1)[-1], pat)


def is_allowed(rel: str, scope: list[str], deny: list[str]) -> bool:
    base = rel.rsplit("/", 1)[-1]
    if base not in DEFAULT_DENY_EXCEPT and any(matches(rel, p, loose=True) for p in DEFAULT_DENY):
        return False
    if any(matches(rel, p, loose=True) for p in deny):
        return False
    return not scope or any(matches(rel, p) for p in scope)


# --------------------------------------------------------------------------- jobs

def add_job(
    root: Path,
    task: str,
    scope: list[str] | None = None,
    deny: list[str] | None = None,
    agent: str | list[str] | None = None,
    at: str | None = None,
    daily: str | None = None,
    every: str | None = None,
    max_minutes: float = 30.0,
    keep_on_fail: bool = False,
    now: float | None = None,
) -> dict:
    task = (task or "").strip()
    if not task:
        raise AnchorError("task cannot be empty")
    if sum(x is not None for x in (at, daily, every)) > 1:
        raise AnchorError("use only one of --at, --daily, --every")
    if max_minutes <= 0:
        raise AnchorError("--max-minutes must be positive")
    now = time.time() if now is None else now
    kind, clock, every_seconds, next_run = "once", None, None, now
    if at is not None:
        kind, clock = "at", at.strip()
        next_run = next_occurrence(*parse_clock(clock), now)
    elif daily is not None:
        kind, clock = "daily", daily.strip()
        next_run = next_occurrence(*parse_clock(clock), now)
    elif every is not None:
        kind, every_seconds = "every", parse_duration(every)

    def fn(data: dict) -> dict:
        job = {
            "id": data["next_job"], "task": task, "scope": list(scope or []), "deny": list(deny or []),
            "agent": agent, "kind": kind, "clock": clock, "every_seconds": every_seconds,
            "next_run": next_run, "enabled": True, "max_minutes": max_minutes, "keep_on_fail": keep_on_fail,
            "created": now, "deferred": None, "last_run": None,
        }
        data["next_job"] += 1
        data["jobs"].append(job)
        return job

    return _update(root, fn)


def list_jobs(root: Path) -> list[dict]:
    return _load(root)["jobs"]


def remove_job(root: Path, job_id: int) -> dict:
    def fn(data: dict) -> dict:
        job = _get(data["jobs"], job_id, "job")
        data["jobs"] = [j for j in data["jobs"] if j["id"] != job_id]
        return job

    return _update(root, fn)


def _advance(job: dict, finished: float) -> None:
    if job["kind"] == "every":
        job["next_run"] = finished + job["every_seconds"]
    elif job["kind"] == "daily":
        job["next_run"] = next_occurrence(*parse_clock(job["clock"]), finished)
    else:
        job["enabled"] = False
        job["next_run"] = None


def describe_job(job: dict) -> str:
    sched = {"once": "once, at the next run", "at": f"once at {job['clock']}", "daily": f"daily {job['clock']}",
             "every": f"every {_fmt_dur(job['every_seconds'] or 0)}"}[job["kind"]]
    state = "active" if job["enabled"] else "done"
    extra = f" | scope: {', '.join(job['scope'])}" if job["scope"] else ""
    extra += f" | deny: {', '.join(job['deny'])}" if job["deny"] else ""
    nxt = f" | next: {_fmt_time(job['next_run'])}" if job["enabled"] else ""
    deferred = f" | deferred: {job['deferred']}" if job.get("deferred") else ""
    return f"#{job['id']} [{state}] {sched}{nxt}{extra}{deferred}\n      {_short(job['task'], 100)}"


# --------------------------------------------------------------------------- quota gate

def _env_float(name: str, default: float) -> float:
    try:
        return float(os.environ.get(name, default))
    except ValueError:
        return default


def quota_block(now: float | None = None) -> str | None:
    """Why the plan limits forbid a background run right now, or None. Unknown numbers never block.

    A usage window only grows until it resets, so even an old reading is a valid lower bound while its
    reset time is still in the future.
    """
    now = time.time() if now is None else now
    snap = budget._read_json(budget.usage_file(), None)
    if not isinstance(snap, dict):
        return None
    try:
        stale = now - float(snap.get("ts") or 0) > budget.USAGE_MAX_AGE_SECONDS
    except (TypeError, ValueError):
        stale = True
    windows = (
        ("5-hour", "five_hour_pct", "five_hour_resets_at", _env_float("ANCHOR_SHIFT_5H_MAX", 60)),
        ("weekly", "seven_day_pct", "seven_day_resets_at", _env_float("ANCHOR_SHIFT_7D_MAX", 80)),
    )
    for label, key, reset_key, limit in windows:
        pct, reset = snap.get(key), snap.get(reset_key)
        if not isinstance(pct, (int, float)):
            continue
        if isinstance(reset, (int, float)):
            if reset <= now:
                continue  # that window has already reset
        elif stale:
            continue  # no reset time and an old reading: cannot tell
        if pct >= limit:
            return f"{label} quota {pct:.0f}% used{budget._fmt_reset(reset)}, above the {limit:.0f}% limit for background runs"
    return None


def quota_summary(now: float | None = None) -> str:
    now = time.time() if now is None else now
    snap = budget._read_json(budget.usage_file(), None)
    if not isinstance(snap, dict):
        return "unknown (run `anchor budget install` so the statusline can record it)"
    parts = []
    for label, key, reset_key in (("5h", "five_hour_pct", "five_hour_resets_at"), ("7d", "seven_day_pct", "seven_day_resets_at")):
        pct, reset = snap.get(key), snap.get(reset_key)
        if not isinstance(pct, (int, float)):
            continue
        if isinstance(reset, (int, float)) and reset <= now:
            parts.append(f"{label} reset")
        else:
            parts.append(f"{label} {pct:.0f}%{budget._fmt_reset(reset)}")
    if not parts:
        return "unknown"
    try:
        age = now - float(snap.get("ts") or 0)
    except (TypeError, ValueError):
        age = 0
    note = f" (reading is {_fmt_dur(age)} old)" if age > budget.USAGE_MAX_AGE_SECONDS else ""
    return " | ".join(parts) + note


# --------------------------------------------------------------------------- running the agent

def build_prompt(root: Path, job: dict) -> str:
    lines = [
        "You are running UNATTENDED as a background job started by `anchor shift`. No human can answer questions "
        "right now: never wait for confirmation; if you are blocked, stop and explain why in your final message.",
        "Work only inside this project folder. Never push, publish, send messages, make payments, or delete data outside it.",
        "",
        "TASK:",
        job["task"].strip(),
    ]
    try:
        rules = core.load_state(root).get("rules", [])
    except (OSError, ValueError):
        rules = []
    if rules:
        lines += ["", "PINNED RULES (never violate):"] + [f"{i}. {r}" for i, r in enumerate(rules, 1)]
    if job["scope"]:
        lines += ["", "You may ONLY modify files matching: " + ", ".join(job["scope"])]
    lines += ["", "Never modify: " + ", ".join([*DEFAULT_DENY, *job["deny"]]) + ". Changes outside the allowed scope are reverted automatically."]
    lines += ["", "The user reviews every change afterwards. Finish with a short plain-language summary of what you changed and why."]
    return "\n".join(lines)


def split_agent(agent: str | list[str] | None, prompt: str) -> list[str]:
    spec = agent or os.environ.get("ANCHOR_SHIFT_AGENT") or DEFAULT_AGENT
    if isinstance(spec, list):
        tokens = [str(t) for t in spec]
    else:
        try:
            tokens = shlex.split(spec, posix=os.name != "nt")
        except ValueError as exc:
            raise AnchorError(f"cannot parse agent command: {exc}") from exc
        if os.name == "nt":
            tokens = [t[1:-1] if len(t) >= 2 and t[0] == t[-1] and t[0] in "\"'" else t for t in tokens]
    if not tokens:
        raise AnchorError("agent command is empty")
    if any("{prompt}" in t for t in tokens):
        return [t.replace("{prompt}", prompt) for t in tokens]
    return [*tokens, prompt]


def _kill_tree(proc: subprocess.Popen) -> None:
    try:
        if os.name == "nt":
            subprocess.run(["taskkill", "/F", "/T", "/PID", str(proc.pid)], capture_output=True, timeout=15)
        else:
            os.killpg(proc.pid, signal.SIGKILL)
    except (OSError, subprocess.SubprocessError):
        try:
            proc.kill()
        except OSError:
            pass


def _run_agent(argv: list[str], root: Path, timeout: float) -> tuple[int | None, str, bool, bool]:
    """Returns (exit_code, output, timed_out, interrupted). The whole process tree is killed on timeout/Ctrl-C."""
    exe = shutil.which(argv[0]) or argv[0]
    kwargs: dict = {"start_new_session": True} if os.name != "nt" else {"creationflags": subprocess.CREATE_NEW_PROCESS_GROUP}
    env = {**os.environ, "ANCHOR_SHIFT": "1"}
    try:
        proc = subprocess.Popen(
            [exe, *argv[1:]], cwd=root, stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT, env=env, **kwargs,
        )
    except OSError as exc:
        raise AnchorError(f"agent could not be started: {argv[0]} ({exc})") from exc
    timed_out = interrupted = False
    try:
        out, _ = proc.communicate(timeout=timeout)
    except subprocess.TimeoutExpired:
        timed_out = True
    except KeyboardInterrupt:
        interrupted = True
    if timed_out or interrupted:
        _kill_tree(proc)
        try:
            out, _ = proc.communicate(timeout=10)
        except (subprocess.TimeoutExpired, KeyboardInterrupt):
            out = b""
    return proc.returncode, (out or b"").decode("utf-8", errors="replace"), timed_out, interrupted


def _counts(changes: dict[str, dict]) -> dict[str, int]:
    return {
        "modified": sum(1 for c in changes.values() if c["before"] is not None and c["after"] is not None),
        "added": sum(1 for c in changes.values() if c["before"] is None),
        "deleted": sum(1 for c in changes.values() if c["after"] is None),
    }


def _execute(root: Path, job: dict, run: dict) -> None:
    prompt = build_prompt(root, job)
    argv = split_agent(job.get("agent"), prompt)
    pre = core.take_snapshot(root, label=f"shift job {job['id']} run {run['id']} (before)")
    run["pre_snapshot"] = pre["id"]
    started = time.time()
    code, output, timed_out, interrupted = _run_agent(argv, root, job["max_minutes"] * 60)
    run["exit_code"] = code
    log = core.ensure_layout(root) / "logs" / f"shift-run-{run['id']}.log"
    log.write_text(output, encoding="utf-8")
    run["log"] = str(log)
    post = core.take_snapshot(root, label=f"shift job {job['id']} run {run['id']} (after)")
    run["post_snapshot"] = post["id"]
    changes = core.diff_files(pre["files"], post["files"])
    failed = timed_out or interrupted or code != 0
    run["violations"] = [rel for rel in changes if not is_allowed(rel, job["scope"], job["deny"])]
    to_revert = list(changes) if failed and not job["keep_on_fail"] else run["violations"]
    outcome = core.revert_changes(root, changes, only=to_revert) if to_revert else {"reverted": [], "conflicts": []}
    run["reverted"] = outcome["reverted"]
    run["conflicts"] = outcome["conflicts"]
    run["changes"] = {rel: c for rel, c in changes.items() if rel not in set(outcome["reverted"])}
    if timed_out:
        run["status"], run["reason"] = "timeout", f"timed out after {_fmt_dur(job['max_minutes'] * 60)}"
    elif interrupted:
        run["status"], run["reason"] = "interrupted", "interrupted by the user"
    elif code != 0:
        run["status"], run["reason"] = "failed", f"agent exited with code {code}"
    else:
        run["status"] = "review" if run["changes"] else "ok"
    run["review"] = "pending" if run["changes"] else None
    run["duration"] = time.time() - started


def run_job(root: Path, job_id: int) -> dict:
    root = Path(root)
    data = _load(root)
    job = dict(_get(data["jobs"], job_id, "job"))

    def begin(d: dict) -> dict:
        run = {
            "id": d["next_run"], "job_id": job_id, "task": job["task"], "started": time.time(), "finished": None,
            "status": "running", "exit_code": None, "reason": "", "pre_snapshot": None, "post_snapshot": None,
            "changes": {}, "violations": [], "reverted": [], "conflicts": [], "review": None, "log": None, "duration": 0,
        }
        d["next_run"] += 1
        d["runs"].append(run)
        return dict(run)

    run = _update(root, begin)
    try:
        _execute(root, job, run)
    except (AnchorError, OSError) as exc:
        run["status"], run["reason"] = "failed", str(exc)
    finally:
        if run["status"] == "running":
            run["status"], run["reason"] = "failed", run["reason"] or "runner crashed"
        run["finished"] = time.time()

        def finish(d: dict) -> None:
            d["runs"] = [run if r["id"] == run["id"] else r for r in d["runs"]]
            current = next((j for j in d["jobs"] if j["id"] == job_id), None)
            if current:
                current["last_run"] = run["id"]
                current["deferred"] = None
                _advance(current, run["finished"])

        _update(root, finish)
    return run


# --------------------------------------------------------------------------- scheduler

@contextmanager
def _lock(root: Path):
    folder = shift_dir(root)
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / "run.lock"
    fd = None
    for _ in range(2):
        try:
            fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
            break
        except FileExistsError:
            try:
                age = time.time() - path.stat().st_mtime
            except OSError:
                continue
            if age > LOCK_STALE_SECONDS:
                try:
                    path.unlink()
                except OSError:
                    pass
                continue
            raise AnchorError(f"another `anchor shift run` is active (lock file: {path}); delete it if that is stale")
    if fd is None:
        raise AnchorError(f"could not acquire the shift lock: {path}")
    try:
        os.write(fd, json.dumps({"pid": os.getpid(), "ts": time.time()}).encode())
        os.close(fd)
        yield
    finally:
        try:
            path.unlink()
        except OSError:
            pass


def _reap_orphans(root: Path) -> None:
    """Runs still marked "running" while we hold the lock belong to a runner that died."""
    def fn(data: dict) -> None:
        for run in data["runs"]:
            if run["status"] == "running":
                run["status"], run["finished"] = "interrupted", time.time()
                run["reason"] = "the runner died mid-run; changes were NOT rolled back (see `anchor status`)"
    _update(root, fn)


def run_due(root: Path, now: float | None = None, ignore_quota: bool = False, dry_run: bool = False, only: int | None = None) -> list[dict]:
    """Run every due job once. Returns one result per considered job: {"job", "action", "reason"?, "run"?}."""
    root = Path(root)
    now = time.time() if now is None else now
    if only is not None:
        _get(_load(root)["jobs"], only, "job")

    def considered() -> list[dict]:
        jobs = _load(root)["jobs"]
        if only is not None:
            return [j for j in jobs if j["id"] == only]
        due = [j for j in jobs if j["enabled"] and j["next_run"] is not None and j["next_run"] <= now]
        return sorted(due, key=lambda j: (j["next_run"], j["id"]))

    def block_reason(job: dict) -> str | None:
        for run in _load(root)["runs"]:
            if run["job_id"] == job["id"] and run["review"] == "pending":
                return f"run #{run['id']} of this job still awaits review"
        return None if ignore_quota else quota_block(now)

    def work() -> list[dict]:
        results: list[dict] = []
        for job in considered():
            reason = block_reason(job)
            if reason:
                if not dry_run:
                    _update(root, lambda d, j=job, r=reason: _get(d["jobs"], j["id"], "job").update(deferred=r))
                results.append({"job": job["id"], "action": "skipped", "reason": reason})
                continue
            if dry_run:
                results.append({"job": job["id"], "action": "would-run"})
                continue
            run = run_job(root, job["id"])
            results.append({"job": job["id"], "action": "ran", "run": run})
            if run["status"] == "interrupted":
                break
        return results

    if dry_run:
        return work()
    with _lock(root):
        _reap_orphans(root)
        return work()


def watch(root: Path, interval: float = 60.0, max_cycles: int | None = None, sleep=time.sleep, **kwargs):
    """Generator: run due jobs every `interval` seconds, yielding each cycle's results."""
    cycles = 0
    while max_cycles is None or cycles < max_cycles:
        results = run_due(root, **kwargs)
        yield results
        if any(r.get("run", {}).get("status") == "interrupted" for r in results):
            return
        cycles += 1
        if max_cycles is None or cycles < max_cycles:
            sleep(interval)


# --------------------------------------------------------------------------- review

def approve_run(root: Path, run_id: int) -> dict:
    def fn(data: dict) -> dict:
        run = _get(data["runs"], run_id, "run")
        if run["review"] != "pending":
            raise AnchorError(f"run #{run_id} has nothing awaiting review")
        run["review"], run["reviewed"] = "approved", time.time()
        return dict(run)

    return _update(root, fn)


def reject_run(root: Path, run_id: int) -> dict:
    """Undo what a run changed. Files edited by someone else since are left alone and reported as conflicts."""
    data = _load(root)
    run = _get(data["runs"], run_id, "run")
    if run["review"] not in ("pending", "approved") or not run["changes"]:
        raise AnchorError(f"run #{run_id} has no changes to roll back")
    outcome = core.revert_changes(Path(root), run["changes"])

    def fn(d: dict) -> None:
        target = _get(d["runs"], run_id, "run")
        target["review"], target["reviewed"] = "rejected", time.time()
        target["conflicts"] = outcome["conflicts"]

    _update(root, fn)
    return outcome


# --------------------------------------------------------------------------- reporting

def _run_line(run: dict) -> str:
    counts = _counts(run["changes"])
    head = f"#{run['id']} job {run['job_id']} [{run['status']}] {_short(run['task'], 50)}"
    if run["changes"]:
        total = sum(counts.values())
        head += f" -> {total} files changed ({counts['modified']} modified, {counts['added']} added, {counts['deleted']} deleted)"
    elif run["reason"]:
        head += f" -> {run['reason']}"
    if run["reverted"] and run["status"] in ("failed", "timeout", "interrupted"):
        head += f"; {len(run['reverted'])} files rolled back (work kept in snapshot {run['post_snapshot']})"
    if run.get("duration"):
        head += f" ({_fmt_dur(run['duration'])})"
    return head


def show_run(root: Path, run_id: int) -> str:
    run = _get(_load(root)["runs"], run_id, "run")
    out = [_run_line(run), f"  started: {_fmt_time(run['started'])}   review: {run['review'] or '-'}"]
    out.append(f"  snapshots: before {run['pre_snapshot']}, after {run['post_snapshot']}")
    if run["log"]:
        out.append(f"  agent log: {run['log']}")
    for rel, ch in sorted(run["changes"].items()):
        tag = "added" if ch["before"] is None else "deleted" if ch["after"] is None else "modified"
        out.append(f"  [{tag}] {rel}")
    if run["violations"]:
        out.append(f"  out-of-scope changes ({len(run['violations'])}), reverted automatically:" if run["reverted"] else "  out-of-scope changes:")
        out += [f"  [blocked] {rel}" for rel in run["violations"][:30]]
    if run["conflicts"]:
        out.append("  could not roll back (edited since the run):")
        out += [f"  [conflict] {rel}" for rel in run["conflicts"]]
    return "\n".join(out)


def brief(root: Path, peek: bool = False, now: float | None = None) -> str:
    root = Path(root)
    now = time.time() if now is None else now
    data = _load(root)
    since = data["last_brief"] or now - 24 * 3600
    out = [f"ANCHOR SHIFT BRIEF  {_fmt_time(now)}", "", f"Quota: {quota_summary(now)}"]
    pending = [r for r in data["runs"] if r["review"] == "pending"]
    out += ["", f"Awaiting your review ({len(pending)}):"]
    for run in pending:
        out.append("  " + _run_line(run))
        if run["violations"]:
            out.append(f"      ! {len(run['violations'])} out-of-scope change(s) were blocked")
        out.append(f"      keep: anchor shift approve {run['id']}   undo: anchor shift reject {run['id']}   details: anchor shift show {run['id']}")
    if not pending:
        out.append("  nothing")
    recent = [r for r in data["runs"] if r["review"] != "pending" and (r["finished"] or 0) >= since and r["status"] != "running"]
    out += ["", f"Since the last brief ({len(recent)} run(s)):"]
    for run in recent:
        out.append("  " + _run_line(run))
        if run["violations"]:
            out.append(f"      ! {len(run['violations'])} out-of-scope change(s) were blocked")
        if run["log"] and run["status"] in ("failed", "timeout", "interrupted"):
            out.append(f"      log: {run['log']}")
    if not recent:
        out.append("  nothing new")
    active = [j for j in data["jobs"] if j["enabled"]]
    out += ["", f"Jobs ({len(active)} active):"]
    for job in sorted(active, key=lambda j: (j["next_run"] or 0, j["id"])):
        note = f"deferred: {job['deferred']}" if job.get("deferred") else f"next {_fmt_time(job['next_run'])}"
        out.append(f"  #{job['id']} {note} - {_short(job['task'], 60)}")
    if not active:
        out.append("  none")
    branch = budget._git(root, "rev-parse", "--abbrev-ref", "HEAD")
    if branch:
        dirty = len(budget._git(root, "status", "--short").splitlines())
        out += ["", f"Repo: branch {branch}, {dirty} uncommitted change(s)"]
    text = "\n".join(out)
    if not peek:
        try:
            (shift_dir(root) / "brief.md").write_text(text + "\n", encoding="utf-8")
        except OSError:
            pass
        _update(root, lambda d: d.update(last_brief=now))
    return text


def protected_snapshots(root: Path) -> set[str]:
    """Snapshot ids that `anchor prune` must keep: a run awaiting review needs them to be rolled back."""
    try:
        runs = _load(root)["runs"] if _state_path(root).is_file() else []
    except AnchorError:
        return set()
    return {sid for r in runs if r["review"] == "pending" for sid in (r["pre_snapshot"], r["post_snapshot"]) if sid}


def pending_note(root: Path) -> str | None:
    """One line for the session-start hook when runs wait for review; None otherwise. Never raises."""
    try:
        if not _state_path(root).is_file():
            return None
        count = sum(1 for r in _load(root)["runs"] if r["review"] == "pending")
    except (OSError, ValueError, KeyError, AnchorError):
        return None
    if not count:
        return None
    return (f"[anchor shift] {count} unattended background run(s) are waiting for the user's review. "
            "Mention it once, briefly, and suggest `anchor shift brief`.")
