# agent-anchor

Türkçe: [README.tr.md](README.tr.md)

Deterministic, zero-dependency, local safety and context compaction anchor for AI coding agents (**Claude Code**, **OpenAI Codex CLI**, and any CLI tool).

No cloud APIs, no external databases, zero LLM calls. Built with pure Python standard library.

## Features

- **Pre-Flight Snapshots & Instant Restore:** Automatically or manually snapshots project files before risky shell commands (`rm`, `sed -i`, `git reset`, `>` redirects). Restore byte-for-byte in milliseconds with `anchor restore <id> [--clean]`.
- **Lossless Rules Brief:** Pinned negative rules and constraints (`anchor rule add`) stay permanent. `anchor brief` produces an immutable, concise handoff that survives context compaction.
- **Output Log Trimming:** `anchor run -- <command>` writes 100% of the raw output to disk logs, but shows only trimmed head/tail with highlighted error lines to prevent context window bloat.
- **Universal Agent Wrapper:** `anchor wrap [--auto-rollback] [--clean] -- <command>` runs any autonomous agent or command with an ephemeral pre-execution snapshot.
- **Native PreToolUse Hooks:** 1-command installer for **Claude Code** (`anchor claude install`) and **OpenAI Codex CLI** (`anchor codex install`).

## Quickstart

```bash
# Manual snapshot & rollback
python -m agent_anchor init
python -m agent_anchor snapshot -m "v1.0"
python -m agent_anchor status
python -m agent_anchor restore <snapshot_id> --clean

# Pinned rules for context compaction
python -m agent_anchor rule add "NEVER modify prisma/schema.prisma"
python -m agent_anchor brief

# Truncate massive terminal outputs
python -m agent_anchor run -- pytest

# Safe execution wrapper with auto-rollback on failure
python -m agent_anchor wrap --auto-rollback --clean -- npm run build

# Install native PreToolUse hooks for Claude Code or OpenAI Codex
python -m agent_anchor claude install
python -m agent_anchor codex install
```

## Performance

- Cold snapshot on 5,000 files (~100MB): ~4.9s
- Hot snapshot (cache hit on size/mtime): ~0.36s
- Fast status check: ~0.30s

## Tested Python versions

3.10, 3.11, 3.12 and 3.14 on Windows (51/51 tests passing).

## Known limitations

- **OpenCode is not supported.** The attempted plugin loads but its hook never fires, so there is no install command for OpenCode.
- **Claude Code and Codex hooks are verified with synthetic tests only.** Live-session testing is still pending.
- **Codex** runs the hook only when the project is marked as "trusted".

## License

MIT License.
