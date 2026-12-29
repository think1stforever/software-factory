---
name: swarm
description: Coordinate multi-agent swarms on Agent Harness using native rlm.spawn_many, rlm.board, rlm.collect, agent_message, rlm_heartbeat, and optional git worktree isolation. Use when fanning out parallel implementation, research, or verification workers that coordinate via the shared board.
---

# Swarm

> **Why Disjoint Wave Streams Exist**: Unbounded agent swarms cause git merge conflicts, duplicate reviewer spawns, and laptop swap-thrashing. `swarm` pairs `gauge-effort` (task-complexity spawn caps) with `memory-governor` (live RAM stream ceilings `GREEN=12`..`RED=2`) across strictly disjoint file lanes.

Lean multi-agent swarm orchestration on Agent Harness's native primitives (`rlm.spawn`, `rlm.spawn_many`, `rlm.board`, `rlm.collect`, `agent_message`, `rlm_heartbeat`) with zero duplicated messaging or board state.

## Model Roster Policy

Swarm workers use the v2.6 efficiency-tiered roster (`sf-config.toml` `[model_routing]`):

- `github-copilot/gemini-4-hydrogen` with `thinking` in `{"medium", "high", "xhigh"}`
- `github-copilot/gemini-4-neon` with `thinking` in `{"high", "xhigh"}`
- `github-copilot/gpt-6.2-sol` with `thinking` in `{"medium", "high", "xhigh"}`
- `github-copilot/gpt-6.1-terra` with `thinking="high"`

Verifiers must use `gemini-4-hydrogen`, `gemini-4-neon`, or `gpt-6.2-sol` at `high` or `xhigh` (never `medium` or `gpt-6.1-terra`). Never use `gemini-4-carbon`, `gpt-6-luna`, `gpt-6.1-sol`, or `low`. `swarm.plan_swarm(...)` enforces this roster and resolves per-task `tier=` presets (`crud_fast`, `crud_alt`, `complex_code`, `complex_alt`, `docs_routine`, `docs_architecture`, `scouting_fast`, `scouting_deep_cache`).

## Sizing Rules

| Task Shape | Workers | Workspace | Verifier | Watchdog |
|---|---|---|---|---|
| Coupled or single-file task | `1` | `inherit` (`cwd=repo_root`) | Omit | Omit |
| Same-repo parallel writers (`>=2` workers) | `2-12+` | `branch` (`swarm.create_worktrees` under `/tmp`) | Include for `3+` (`gemini-4-hydrogen`, `high`) | Recommended for `3+` |
| Cross-repo or read-only fan-out (`8-12+` streams) | `8-12+` | `inherit` | Include for `3+` (`gemini-4-hydrogen`, `high`) | Optional |

- High-throughput waves default to `DEFAULT_MAX_CONCURRENCY = 12` (`MIN_HIGH_THROUGHPUT_STREAMS = 8`) via `plan = swarm.plan_wave_streams(tasks)` and `await rlm.spawn_many(plan["specs"], max_concurrency=plan["max_concurrency"])`.
- `swarm.resolve_stream_budget(...)` queries `sf-gates memory-governor` (with pure-stdlib RAM fallback) to size streams by pressure band (`GREEN=12`, `YELLOW=8`, `ORANGE=4`, `RED=2`; scales up to `max_streams=16` in `GREEN`/`YELLOW` when `requested_max` is set) and pairs with `sf-gates verify-diff` for fast diff-scoped verification.

- Reserve shared entrypoints, manifests, and lockfiles for a single owner or coordinator.
- When `len(tasks) >= 3`, `plan_swarm(...)` automatically adds a dedicated read-only `verifier` (`github-copilot/gemini-4-hydrogen`, `thinking="high"`) unless `include_verifier=False`. The verifier inspects changes, runs checks, reports defects directly to authors via `rlm.board` + `agent_message`, and never edits product files.

## Board & Channel Conventions (`rlm.board`)

- Use `topic="main"` for global contracts, `[checkpoint]` updates, and `[done]` milestones. Add a topic per area when channels need separation.
- Use `rlm.board.claim(key=...)` and `rlm.board.release(key=...)` for shard or work-stealing pools so workers never collide on the same item.
- **Anti-black-hole rule**:
  - Land compiling stubs for shared entrypoints early so downstream workers are not blocked.
  - Post concise `[checkpoint]` and `[done]` notes citing board `seq` numbers; never paste full diffs onto the board.
  - Use `agent_message.send(...)` only as a targeted wakeup doorbell for the intended recipient, never as a broadcast CC.

## Waiting, Monitoring & Shutdown

1. **Fan out**: Build specs with `swarm.plan_swarm(...)` and launch in parallel with `handles = await rlm.spawn_many(specs)`.
2. **Park & wait**: End the turn to wait for incoming messages/notices, or wait selectively with `await rlm.collect(handles, timeout_ms=60000, wait_any=True)`.
3. **Optional stall watchdog** (for `3+` workers or long runs):
   ```python
   hb = await rlm_heartbeat.create(
       swarm.watchdog_instruction(topic="main", max_alerts=3),
       interval="*/3 * * * *",
       label="swarm-watchdog",
       delivery_mode="follow_up",
   )
   ```
   Delete the heartbeat (`await rlm_heartbeat.delete(hb["id"])`) as soon as the swarm finishes.
4. **Inspect progress**:
   ```python
   board_state = await rlm.board.read(topic="main", since_seq=0, limit=100)
   subagents = await rlm.list_subagents()
   print(swarm.format_board_status(board_state, subagents))
   ```
5. **Shutdown order (mandatory for `workspace="branch"`)**:
   - Merge or cherry-pick and verify every isolated worktree branch **before** deleting subagents or worktrees.
   - Delete subagents with `await rlm.delete_subagent(handle)`.
   - Clean up worktrees with `swarm.cleanup_worktrees(repo_root, worktrees, delete_branches=True)`.
   - Delete any active watchdog heartbeat.
   - Post `[done] <summary>` to `rlm.board.post("main", "[done] ...")`.

## Python API (`swarm`)

- `swarm.resolve_stream_budget(*, requested_max=None, config_path=None, run_cleanup=True, dry_run=False) -> dict`
  Queries `sf-gates memory-governor` (or OS RAM fallback) and `[resource_governor]`/`[execution]` in `sf-config.toml`, returning `band`, `recommended_streams`, `effective_max_concurrency`, `verify_mode`, `active_projects`, `banner`, and `cleanup`.
- `swarm.plan_wave_streams(tasks, *, board_topic="swarm", requested_max_concurrency=None, config_path=None, run_cleanup=True, dry_run=False, ...) -> dict`
  Resolves the stream budget, injects `resource_context=budget["banner"]` into worker prompts, and returns `{"specs", "max_concurrency", "resource_budget"}` ready for `await rlm.spawn_many(plan["specs"], max_concurrency=plan["max_concurrency"])`.
- `swarm.build_worker_prompt(name, brief, *, owned_paths=(), off_limits=(), checks=(), topic="main", role="worker", resource_context=None) -> str`
  Formats a self-contained worker or read-only verifier brief embedding board `[checkpoint]`/`[done]`, `agent_message` doorbell, zero-comments rules, and optional `Resource Context:`.
- `swarm.plan_swarm(tasks, *, repo_root=None, workspace="inherit", include_verifier=None, worker_model="github-copilot/gemini-4-neon", worker_thinking="high", verifier_model="github-copilot/gemini-4-hydrogen", verifier_thinking="high", resource_context=None) -> list[dict]`
  Validates the allowed model/thinking roster, applies sizing rules (`include_verifier` defaults to `True` when `len(tasks) >= 3`), and returns specs ready for `await rlm.spawn_many(specs, max_concurrency=12)`.
  Each task dict accepts: `name` (required), `brief` (required), optional `owned_paths`, `off_limits`, `checks`, `topic`, `cwd`, `tier`, `model`, `thinking`, `role`.
- `swarm.create_worktrees(repo_root, names, *, base_ref="HEAD", root_dir=None) -> dict[str, dict[str, str]]`
  Creates isolated `git worktree` checkouts (`branch` mode) and returns `{name: {"path": ..., "branch": ...}}`.
- `swarm.cleanup_worktrees(repo_root, worktrees, *, delete_branches=False) -> list[str]`
  Removes worktrees cleanly via `git worktree remove --force` and optionally deletes their branches.
- `swarm.format_board_status(board_read_result, subagents) -> str`
  Formats a compact status table combining `rlm.board.read(...)` and `rlm.list_subagents()` or `rlm.collect(...)`.
- `swarm.watchdog_instruction(topic="main", max_alerts=3) -> str`
  Returns the exact instruction string for `rlm_heartbeat.create(...)`.

## Quick Example

```python
worktrees = swarm.create_worktrees("/path/to/repo", ["api", "cli", "docs"])
specs = swarm.plan_swarm(
    [
        {"name": "api", "brief": "Implement endpoint", "cwd": worktrees["api"]["path"], "tier": "complex_code", "owned_paths": ["src/api.py"], "checks": ["uv run pytest tests/test_api.py"]},
        {"name": "cli", "brief": "Wire CLI flag", "cwd": worktrees["cli"]["path"], "tier": "crud_fast", "owned_paths": ["src/cli.py"], "checks": ["uv run pytest tests/test_cli.py"]},
        {"name": "docs", "brief": "Update usage docs", "cwd": worktrees["docs"]["path"], "tier": "docs_routine", "owned_paths": ["README.md"]},
    ],
    repo_root="/path/to/repo",
    workspace="branch",
)
handles = await rlm.spawn_many(specs)
```
