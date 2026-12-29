# Harness-Agnostic RLM Turn Loop, Trajectory Analytics & Continual Learning Guide (v3.1)

Software Factory v3.1 runs natively inside **VS Code (GitHub Copilot Agent Mode)**, **GitHub Copilot Desktop / CLI**, **Cursor**, **Claude Code / Desktop**, **Windsurf**, **Cline / Roo Code**, and **OpenAI Codex CLI** across **Windows 11 (`nt`)**, **macOS (`darwin`)**, and **Linux (`posix`)** with **zero MCP server bloat**.

---

## 1. Why Zero MCP Servers? Native Turn Integration + RLM Stateful REPL

Every extra MCP server injects dozens of JSON tool schemas into Turn-0 context on every single prompt—burning thousands of tokens before the agent even reads your question.

Instead of adding MCP bloat, Software Factory v3.1 integrates directly into each harness's **native shell tool + native turn lifecycle hooks**:

| Agent / App | Auto-Loaded Turn Contract | Native Turn Hook / Automation | How RLM Runs Inside Every Turn |
| :--- | :--- | :--- | :--- |
| **VS Code (Copilot Agent Mode)** | `.github/copilot-instructions.md` + `AGENTS.md` | `.vscode/settings.json` + `.vscode/tasks.json` | Copilot Agent invokes `sf-gates rlm-exec` directly in its built-in terminal tool |
| **GitHub Copilot Desktop / CLI** | `~/.copilot/copilot-instructions.md` + `AGENTS.md` | `sf-gates` CLI on `PATH` | Executes `sf-gates rlm-exec` + `gauge-effort` natively per turn |
| **Cursor** | `.cursor/rules/software-factory.mdc` (`alwaysApply: true`) | `.cursor/hooks.json` (`beforeSubmitPrompt`, `afterFileEdit`) | Auto-runs `gauge-effort` on prompt submit + `verify-diff` after edits + `rlm-exec` in shell turns |
| **Claude Code** | `~/.claude/CLAUDE.md` + repo `CLAUDE.md` | `.claude/settings.json` (`UserPromptSubmit`, `PostToolUse`) | Injects live effort tier + RLM turn reminder on prompt submit and runs `<2s` `verify-diff` post-edit |
| **Windsurf / Cline / Codex / Aider** | `AGENTS.md` + `skills/rlm-repl/SKILL.md` | `sf-gates` & `software-factory` CLI | Uses `sf-gates rlm-exec` for stateful code slicing & compaction-proof checkpoints |

---

## 2. How Agents Use RLM in Actual Turns (`sf-gates rlm-exec`)

The RLM pattern solves two problems simultaneously: **token bloat** (never dumping 2,000-line files into chat history) and **long-running task drift** (persisting structured variables and step checkpoints on disk across context compactions).

```sh
# Turn 1: Search & store matches in persistent session state (stdout stays tiny)
sf-gates rlm-exec --session-id auth-refactor --cwd . --code "hits = grep_text('def verify_', 'src/auth.py'); save_var('hits', hits); len(hits)"

# Turn 2: Inspect only the exact 25-line slice around match #0
sf-gates rlm-exec --session-id auth-refactor --cwd . --code "print(slice_lines('src/auth.py', hits[0]['line'] - 2, hits[0]['line'] + 22))"

# Turn N: Save a durable milestone checkpoint that survives context compaction
sf-gates rlm-exec --session-id auth-refactor --code "checkpoint('wave-1-verified', done=['updated auth.py', 'verify-diff green'], next_actions=['open PR'])"

# After Compaction: Recover exact state in 1 call without re-reading the repo
sf-gates rlm-exec --session-id auth-refactor --code "STATE['_checkpoint']"
```

State is stored as `0o600` JSON (`~/.software-factory/telemetry/rlm-sessions/<session-id>.json`) and automatically drops any variable containing tokens, secrets, or PII/PHI.

---

## 3. Trajectory & Code-Review Analytics (`sf-gates analyze-trajectories`)

Indexes and analyzes session & review traces across `~/.software-factory`, `~/.claude/projects`, `~/.cursor/projects`, and `~/.copilot`:
```sh
sf-gates index-trajectories
sf-gates analyze-trajectories
```
Outputs:
- **Review Verdicts**: `APPROVED` vs. `REWORK_REQUIRED` vs. `REJECTED`, first-pass approval share, and reviewer model distribution.
- **Token & Cache Efficiency**: Total token usage, cache-read hit ratio, and cost rollups.
- **Skill Usage Telemetry**: Per-skill invocation counts + `unused_skill_candidates`.
- **Poteto 4-Tier Failure Promotion**: Routes recurring exceptions into `api_or_type_refactor` -> `deterministic_sf_gate` -> `on_demand_skill_reference` -> `turn0_memory_last_resort`.

---

## 4. One-Time First-Run Bloat Cleanup (`sf-gates bootstrap-prune`)

Cleans up legacy instruction bloat (`AGENTS.md`, `CLAUDE.md`, `.cursorrules`, `.github/copilot-instructions.md`), `.bak` leftovers, disabled/retired-model skills, and overfitted memory scars once on adoption:
```sh
# Dry-run report (runs automatically during install)
sf-gates bootstrap-prune --repo .

# Execute one-time archival into ~/.software-factory/backups/first-time-prune-<timestamp>/
sf-gates bootstrap-prune --repo . --apply
```

---

## 5. Cross-Harness Continual Learning (`sf-gates continual-learn`)

Provides durable continual learning across every editor/CLI without growing Turn-0 prompts:
- Rejects overfitted incident scars (`file.py:line`, commit SHAs, `/tmp` paths) and PII/PHI on write.
- Stores tactical domain notes on demand (`~/.software-factory/skills/software-factory/learned-tactics.md` -> `0` Turn-0 tokens).
- Syncs repeated cross-session preferences as a compact (`<= 2.4 KB`) pointer digest across `.github/copilot-instructions.md`, `.cursor/rules/software-factory-learned.mdc`, `CLAUDE.md`, and `AGENTS.md`:
```sh
sf-gates continual-learn record --title "Cross-session SQL grain policy" --content "Always verify pre/post join row counts before opening Snowflake PRs." --occurrences 3 --distinct-sessions 3
sf-gates continual-learn sync --workspace .
sf-gates continual-learn search --query "Snowflake"
```

---

## 6. Headless Batch & Quota Hygiene Guardrails

Scheduled or unattended CLI batch runners can silently multiply weekly quota burn when interactive lifecycle hooks fire on every non-interactive invocation:

- **Opt headless batch jobs out of interactive hooks:** Set `SF_DISABLE_HOOKS=1` (or `PRIME_RLM_DISABLE_HOOKS=1` / `PRIME_RLM_HEADLESS=1`) in headless CLI runners. `rlm_turn_hook.py` keeps hard security blocks active (secret-paste and destructive-shell guards) while skipping interactive `gauge-effort`, `verify-diff`, and `stop` follow-ups so batch runs do not spawn recursive stop-hook refiners or retry loops.
- **Pin background refiners & unattended batch jobs to lightweight models:** Never omit `--model` in background stop-hook refiners or scheduled batch scripts; inheriting an interactive frontier default model turns routine no-op checks into significant weekly quota drain.
- **Compact or retire stale high-context threads before resuming:** Waking multi-day `>=100k`-token coordinator/worker threads after KV-cache TTL expiry triggers 0%-cache-hit cold input bills across every resumed worker. Checkpoint state to disk, archive completed workers, and start fresh or `/compact` before resuming.

