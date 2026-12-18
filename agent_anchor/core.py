from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import subprocess
import time
from pathlib import Path

IGNORED_DIRS = {".git", ".anchor", "node_modules", "__pycache__", ".venv", "venv", "dist", "build"}
MAX_FILE_BYTES = 10 * 1024 * 1024
ERROR_PATTERN = re.compile(r"error|fail|exception|traceback|assert", re.IGNORECASE)


class AnchorError(Exception):
    pass


def find_root(start: Path) -> Path:
    start = start.resolve()
    for candidate in [start, *start.parents]:
        if (candidate / ".anchor").is_dir():
            return candidate
    return start


def anchor_dir(root: Path) -> Path:
    return root / ".anchor"


def ensure_layout(root: Path) -> Path:
    base = anchor_dir(root)
    for sub in ("blobs", "snapshots", "logs"):
        (base / sub).mkdir(parents=True, exist_ok=True)
    return base


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _load_hash_cache(root: Path) -> dict:
    path = anchor_dir(root) / "hashes.json"
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def scan(root: Path, use_cache: bool = True) -> dict[str, str]:
    cache = _load_hash_cache(root) if use_cache else {}
    fresh: dict[str, list] = {}
    result: dict[str, str] = {}
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = [name for name in dirnames if name not in IGNORED_DIRS]
        for name in filenames:
            full = Path(dirpath) / name
            try:
                if full.is_symlink():
                    continue
                st = full.stat()
                if st.st_size > MAX_FILE_BYTES:
                    continue
                rel = full.relative_to(root).as_posix()
                hit = cache.get(rel) if use_cache else None
                if hit and hit[0] == st.st_size and hit[1] == st.st_mtime_ns:
                    sha = hit[2]
                else:
                    sha = sha256_file(full)
                result[rel] = sha
                fresh[rel] = [st.st_size, st.st_mtime_ns, sha]
            except OSError:
                continue
    if anchor_dir(root).is_dir():
        (anchor_dir(root) / "hashes.json").write_text(json.dumps(fresh), encoding="utf-8")
    return result


def _timestamp() -> str:
    return time.strftime("%Y%m%d-%H%M%S")


def take_snapshot(root: Path, label: str = "", use_cache: bool = True) -> dict:
    base = ensure_layout(root)
    files = scan(root, use_cache=use_cache)
    for rel, sha in files.items():
        blob = base / "blobs" / sha
        if not blob.exists():
            shutil.copyfile(root / rel, blob)
    stamp = _timestamp()
    snap_id, counter = stamp, 1
    while (base / "snapshots" / f"{snap_id}.json").exists():
        counter += 1
        snap_id = f"{stamp}-{counter}"
    record = {"id": snap_id, "created": time.time(), "label": label, "files": files}
    (base / "snapshots" / f"{snap_id}.json").write_text(json.dumps(record, indent=2), encoding="utf-8")
    return record


def list_snapshots(root: Path) -> list[dict]:
    folder = anchor_dir(root) / "snapshots"
    if not folder.is_dir():
        return []
    records = [json.loads(p.read_text(encoding="utf-8")) for p in folder.glob("*.json")]
    return sorted(records, key=lambda r: (r["created"], r["id"]))


def latest_snapshot(root: Path) -> dict | None:
    snaps = list_snapshots(root)
    return snaps[-1] if snaps else None


def _load_snapshot(root: Path, snap_id: str) -> dict:
    path = anchor_dir(root) / "snapshots" / f"{snap_id}.json"
    if not path.is_file():
        raise AnchorError(f"snapshot not found: {snap_id}")
    return json.loads(path.read_text(encoding="utf-8"))


def _safe_target(root: Path, rel: str) -> Path:
    target = (root / rel).resolve()
    if root.resolve() not in target.parents:
        raise AnchorError(f"path in snapshot is outside the project: {rel}")
    return target


def restore_snapshot(root: Path, snap_id: str, clean: bool = False) -> dict:
    base = ensure_layout(root)
    record = _load_snapshot(root, snap_id)
    missing = [rel for rel, sha in record["files"].items() if not (base / "blobs" / sha).exists()]
    if missing:
        raise AnchorError(f"missing blobs, restore cancelled: {', '.join(missing[:5])}")
    for rel in record["files"]:
        _safe_target(root, rel)
    safety = take_snapshot(root, label=f"before-restore {snap_id}")
    restored, unchanged = [], []
    for rel, sha in record["files"].items():
        target = _safe_target(root, rel)
        if target.is_file() and sha256_file(target) == sha:
            unchanged.append(rel)
            continue
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(base / "blobs" / sha, target)
        restored.append(rel)
    current = scan(root)
    new_files = sorted(rel for rel in current if rel not in record["files"])
    cleaned = []
    if clean and new_files:
        for rel in new_files:
            target = _safe_target(root, rel)
            if target.is_file():
                target.unlink()
                cleaned.append(rel)
                parent = target.parent
                while parent != root.resolve() and parent != root:
                    try:
                        if not any(parent.iterdir()):
                            parent.rmdir()
                            parent = parent.parent
                        else:
                            break
                    except OSError:
                        break
        new_files = []
    return {
        "restored": sorted(restored),
        "unchanged": len(unchanged),
        "new_since_snapshot": new_files,
        "cleaned": sorted(cleaned),
        "safety_snapshot": safety["id"],
    }


def preview_restore(root: Path, snap_id: str) -> dict:
    record = _load_snapshot(root, snap_id)
    current = scan(root, use_cache=False)
    would_write = []
    for rel, sha in record["files"].items():
        if current.get(rel) != sha:
            would_write.append(rel)
    would_delete = sorted(rel for rel in current if rel not in record["files"])
    return {"would_write": sorted(would_write), "would_delete_with_clean": would_delete}


def status(root: Path, use_cache: bool = True) -> dict:
    snap = latest_snapshot(root)
    if snap is None:
        raise AnchorError("no snapshot yet; run 'anchor snapshot' first")
    current = scan(root, use_cache=use_cache)
    old = snap["files"]
    return {
        "snapshot": snap["id"],
        "modified": sorted(r for r in current if r in old and current[r] != old[r]),
        "added": sorted(r for r in current if r not in old),
        "deleted": sorted(r for r in old if r not in current),
    }


def diff_files(old: dict[str, str], new: dict[str, str]) -> dict[str, dict]:
    """Compare two {path: sha} maps. Returns {path: {"before": sha|None, "after": sha|None}} for every difference."""
    changes: dict[str, dict] = {}
    for rel in sorted(set(old) | set(new)):
        before, after = old.get(rel), new.get(rel)
        if before != after:
            changes[rel] = {"before": before, "after": after}
    return changes


def revert_changes(root: Path, changes: dict[str, dict], only: list[str] | None = None) -> dict:
    """Undo recorded changes without touching anything else.

    A file is reverted only while it still has the recorded "after" content. If somebody edited it since,
    it is left alone and reported as a conflict, so a rollback can never overwrite newer human work.
    """
    base = ensure_layout(root)
    wanted = sorted(changes if only is None else (rel for rel in only if rel in changes))
    for rel in wanted:
        _safe_target(root, rel)
        before = changes[rel]["before"]
        if before is not None and not (base / "blobs" / before).exists():
            raise AnchorError(f"missing blob for {rel} (snapshot pruned?), rollback cancelled")
    reverted, conflicts = [], []
    for rel in wanted:
        target = _safe_target(root, rel)
        before, after = changes[rel]["before"], changes[rel]["after"]
        current = sha256_file(target) if target.is_file() else None
        if current == before:
            continue  # already in the "before" state
        if current != after:
            conflicts.append(rel)
            continue
        if before is None:
            target.unlink()
            parent = target.parent
            while parent != root.resolve() and parent != root:
                try:
                    if any(parent.iterdir()):
                        break
                    parent.rmdir()
                    parent = parent.parent
                except OSError:
                    break
        else:
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(base / "blobs" / before, target)
        reverted.append(rel)
    return {"reverted": reverted, "conflicts": conflicts}


def load_state(root: Path) -> dict:
    path = anchor_dir(root) / "state.json"
    if not path.is_file():
        return {"rules": [], "last_run": None}
    return json.loads(path.read_text(encoding="utf-8"))


def save_state(root: Path, state: dict) -> None:
    ensure_layout(root)
    (anchor_dir(root) / "state.json").write_text(json.dumps(state, indent=2, ensure_ascii=False), encoding="utf-8")


def add_rule(root: Path, text: str) -> int:
    text = text.strip()
    if not text:
        raise AnchorError("rule cannot be empty")
    state = load_state(root)
    state["rules"].append(text)
    save_state(root, state)
    return len(state["rules"])


def remove_rule(root: Path, number: int) -> str:
    state = load_state(root)
    if not 1 <= number <= len(state["rules"]):
        raise AnchorError(f"invalid rule number: {number}")
    removed = state["rules"].pop(number - 1)
    save_state(root, state)
    return removed


def run_command(root: Path, argv: list[str], head: int = 15, tail: int = 30) -> dict:
    if not argv:
        raise AnchorError("no command given")
    base = ensure_layout(root)
    exe = shutil.which(argv[0]) or argv[0]
    try:
        proc = subprocess.run(
            [exe, *argv[1:]],
            cwd=root,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            encoding="utf-8",
            errors="replace",
        )
    except FileNotFoundError as exc:
        raise AnchorError(f"command not found: {argv[0]}") from exc
    output = proc.stdout or ""
    log_path = base / "logs" / f"{_timestamp()}-{int(time.time() * 1000) % 1000:03d}.log"
    log_path.write_text(output, encoding="utf-8")
    lines = output.splitlines()
    truncated = len(lines) > head + tail
    if truncated:
        shown_head = lines[:head]
        shown_tail = lines[-tail:]
        hidden = len(lines) - head - tail
        errors = [f"{i + 1}: {line}" for i, line in enumerate(lines) if ERROR_PATTERN.search(line)][:20]
    else:
        shown_head, shown_tail, hidden, errors = lines, [], 0, []
    summary = {
        "command": " ".join(argv),
        "exit_code": proc.returncode,
        "lines": len(lines),
        "log": str(log_path),
        "head": shown_head,
        "hidden": hidden,
        "hidden_chars": sum(len(line) + 1 for line in lines[head:len(lines) - tail]) if truncated else 0,
        "tail": shown_tail,
        "error_lines": errors,
        "time": time.time(),
    }
    state = load_state(root)
    state["last_run"] = {k: summary[k] for k in ("command", "exit_code", "lines", "log", "time")}
    save_state(root, state)
    return summary


def brief(root: Path) -> str:
    state = load_state(root)
    out = ["ANCHOR BRIEF", "", "Rules (apply without changing):"]
    out += [f"  {i}. {rule}" for i, rule in enumerate(state["rules"], 1)] or ["  (no rules)"]
    snap = latest_snapshot(root)
    out.append("")
    if snap is None:
        out.append("Last snapshot: none")
    else:
        st = status(root)
        out.append(f"Last snapshot: {snap['id']} ({snap['label'] or 'no label'}), {len(snap['files'])} files")
        out.append(f"Since snapshot: {len(st['modified'])} modified, {len(st['added'])} added, {len(st['deleted'])} deleted")
        for label, items in (("modified", st["modified"]), ("added", st["added"]), ("deleted", st["deleted"])):
            for rel in items[:30]:
                out.append(f"  [{label}] {rel}")
    last = state.get("last_run")
    if last:
        out.append("")
        out.append(f"Last command: {last['command']} -> exit {last['exit_code']}, {last['lines']} lines, log: {last['log']}")
    return "\n".join(out)


def prune_snapshots(root: Path, keep: int, protect: set[str] | frozenset[str] = frozenset()) -> dict:
    if keep < 1:
        raise AnchorError("--keep must be at least 1")
    base = ensure_layout(root)
    snaps = list_snapshots(root)
    doomed = [rec for rec in (snaps[:-keep] if len(snaps) > keep else []) if rec["id"] not in protect]
    for rec in doomed:
        (base / "snapshots" / f"{rec['id']}.json").unlink()
    referenced = {sha for rec in list_snapshots(root) for sha in rec["files"].values()}
    removed_blobs = 0
    for blob in (base / "blobs").iterdir():
        if blob.name not in referenced:
            blob.unlink()
            removed_blobs += 1
    return {"removed_snapshots": len(doomed), "removed_blobs": removed_blobs, "kept": len(snaps) - len(doomed)}


def wrap_command(root: Path, argv: list[str], auto_rollback: bool = False, clean: bool = False) -> dict:
    if not argv:
        raise AnchorError("no command given")
    cmd_str = " ".join(argv)
    snap = take_snapshot(root, label=f"pre-wrap: {cmd_str[:80]}")
    exe = shutil.which(argv[0]) or argv[0]
    try:
        proc = subprocess.run([exe, *argv[1:]], cwd=root)
        exit_code = proc.returncode
    except FileNotFoundError as exc:
        raise AnchorError(f"command not found: {argv[0]}") from exc
    st = status(root)
    rolled_back = False
    if exit_code != 0 and auto_rollback:
        restore_snapshot(root, snap["id"], clean=clean)
        rolled_back = True
        st = status(root)
    return {
        "command": cmd_str,
        "exit_code": exit_code,
        "snapshot_id": snap["id"],
        "rolled_back": rolled_back,
        "status": st,
    }
