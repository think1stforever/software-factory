# Software Factory v3.0 — Poteto Deterministic Gates, Same-Language Formal State-Machine Laws & Always-On 8-12+ Stream Memory Governor

- **Slug**: `software-factory-v30-poteto-formal-and-memory-governor`
- **Version**: `3.0.0`
- **Framework**: `[Framework: BMAD — Standard]` (`bmad-epic`, DoD = `locked`)

## 1. User-Locked v3.0 Architectural Decisions
1. **Version Bump to Software Factory v3.0**: Supersedes v2.8 draft; ships as `Software Factory v3.0` (`Software-Factory-v30-Windows-Bundle.zip`).
2. **High-Throughput Parallel Wave Streams (`8-12+`)**:
   - `GREEN` (`>= 35%` free RAM headroom): `12` parallel streams (configurable higher via `max_parallel_streams` for massive fan-out repos).
   - `YELLOW` (`20%–35%` free RAM): `8` parallel streams.
   - `ORANGE` (`12%–20%` free RAM): `4` parallel streams + mandatory `verify-diff` incremental mode inside worker worktrees.
   - `RED` (`< 12%` free RAM or swap `> 2 GiB`): `2` parallel streams + pause background indexing.
3. **Always-On Automatic Cleanup Across ALL Modes (`auto_cleanup_always = true`)**:
   - Automatic cleanup runs unconditionally in **every band (`GREEN`, `YELLOW`, `ORANGE`, `RED`)**—never waiting for memory pressure to spike.
   - **Sacred Active-Project Protection**: Any actively running Agent Harness session (`status == "running"` or `isStreaming == True` or `busy == True`), any session with an attached live client (`attachedClients > 0`) within grace window, any active child subagent tree of a running parent, and any git worktree with uncommitted changes or active PID cwd is strictly **untouchable**.
   - **Unconditional Reap Targets**: Detached idle (`busy == False`, `attachedClients == 0`, idle `>= idle_worker_ttl_minutes`, default `15m`) Agent Harness worker + `stdio` MCP process trees, dead orphan subprocesses from `.orphans.jsonl`, and clean stale temporary swarm git worktrees.
4. **All 5 Poteto (Syntax #1064) Upgrades + Same-Language Formal Methods**:
   - `sf-gates arch-boundaries`: Path/extension role contracts + AST/lexer import-layer boundary linter (Python, JS/TS, Go).
   - `sf-gates doc-sprawl`: Git-diff unsolicited `.md` blocker + CLI/config single-source-of-truth parity check (`AGENTS.md`/`SKILL.md` vs `sf-gates` & `sf-config.toml`).
   - `sf-gates state-laws` + `sql-contract`/`opal-contract` grain laws: TLA+/Elm-style immutable `Model + Event -> step()` exhaustive BFS & randomized trace verifier over `bmad-gsd-wave`, `pr-converge`, and `dod`, plus primary-key grain uniqueness & join fan-out ratio laws.
   - `harness-audit` + `trajectories.py` Poteto Promotion Hierarchy: 4-tier deterministic ladder (`API/Type refactor -> sf-gates rule -> skill reference -> Turn-0 memory last`) + anti-overfitting detector blocking single-SHA/line-number bug anecdotes from Turn-0 memories/skills.
   - `sf-gates verify-diff`: `< 2s` git-diff + AST reverse-importer blast-radius unified runner guarded by cross-platform (`fcntl`/`msvcrt`) `max_parallel_local_verifiers` semaphore.
