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

## Quota & context guard (`anchor budget`)

Makes your Claude plan last longer. It cannot raise or bypass limits; it only stops waste.

```bash
anchor budget install     # hooks + statusline in .claude/settings.json (use --no-statusline to keep yours)
anchor budget status      # latest ctx / 5h / weekly numbers + this project's last session
anchor budget report      # tokens, cache hit rate and repeated file reads per session
anchor budget uninstall
```

- **Read guard** (PreToolUse:Read): blocks re-reading an unchanged file that is still in context (per session, per line range). The cache is reset on `/clear` and `/compact`. If the agent repeats the same Read right away, it is let through, so it can never get stuck.
- **Prompt guard** (UserPromptSubmit): when the context is large (default 120k / 200k tokens, or 60% / 80%) or the 5-hour / weekly limit passes 75% / 90%, Claude is told to be economical and to suggest `/compact` or a new session. Thresholds: `ANCHOR_CTX_WARN_TOKENS`, `ANCHOR_CTX_CRITICAL_TOKENS`, `ANCHOR_CTX_WARN_PCT`, `ANCHOR_CTX_CRITICAL_PCT`, `ANCHOR_QUOTA_WARN_PCT`, `ANCHOR_QUOTA_CRITICAL_PCT`.
- **Statusline**: `Sonnet | ctx 65%! | 5h 80%! (resets in 1h23m) | 7d 10% | cache 94% | $1.23`. Quota numbers exist only for Pro/Max subscribers and are shared with the prompt guard through `~/.anchor/usage.json`.
- **Session start**: after `/clear`, `/compact` or a new session, your pinned `anchor rule` list is injected again.
- **Bash guard** (PreToolUse:Bash): the first time a noisy build/test/install command (pytest, npm test/build, cargo, make, pip install ...) is run, Claude is told to run it via `anchor run --` instead: short output in context, full log on disk. Repeating the command lets it through; `ANCHOR_NO_TRIM=1` turns this off.
- **Big-file guard**: a full read of a file over 150 KB is blocked once, with a hint to use Grep or offset/limit.
- **Handoff** (`.anchor/handoff.md`): written on `/compact` and when the context becomes critical: recent requests, last assistant message, branch and changed files, pinned rules. A new session gets a one-line pointer (only within 12 hours), so you can start fresh cheaply and say "continue from .anchor/handoff.md".

### Phone + PC (portable setup)

Hooks run wherever Claude Code runs: your PC (terminal/desktop app) **and Claude Code on the web / in the phone app**. They do **not** run in plain claude.ai chat on the phone (no hooks exist there; use the habits below).

```bash
pip install git+https://github.com/<you>/agent-anchor      # puts `anchor` on PATH
anchor budget install --global      # every project on this PC (~/.claude/settings.json)
anchor budget install --portable    # one repo: commit .claude/settings.json, no absolute paths
```

- **PC:** `--global` once, done.
- **Claude Code on the web / phone:** commit the `--portable` settings to the repo and add `pip install git+https://github.com/<you>/agent-anchor` to the environment's setup script. If `anchor` is missing, the hooks fail harmlessly (non-blocking) and nothing breaks.
- **Claude chat on the phone:** no hooks. Start a new chat per topic, avoid pasting big files/logs, pick a smaller model for simple questions.
- The quota numbers (`5h`, `7d`) come from the statusline, which only exists in the terminal app; cloud sessions still get the read, bash and big-file guards.

- **Savings counter:** `anchor budget stats [--days N]` shows estimated tokens saved by each guard (repeated reads blocked, big-file reads avoided, command output trimmed). Overridden blocks are subtracted. Estimates use ~4 characters per token.
