# Software Factory v3.3 — Harness-Agnostic Agent Operating Contract (Zero MCP Bloat)

> **Design Rationale ("Why This Architecture Exists")**:
> - **BMAD + GSD Split**: `BMAD` prevents building the wrong architecture on ~20% ambiguous/multi-domain work by locking a human-anchored **Definition of Done (`DoD`)** first; `GSD` executes ~80% of clear tasks immediately (`GSD — Quick`) with zero planning-file overhead and fresh-context workers so prompts never rot.
> - **Dune Structural Impossibility ("Only 1 Way to Do Something")**: Agents copy nearby patterns and take the shortest path that compiles. Instead of stuffing rules into markdown, `sf-gates dune-check` + `arch-boundaries` + `state-laws` enforce single-writer state, isolated feature modules (no god-file switches or duplicate blocks), ticket-bound `{path, ticket}` allowlists, and zero inline lint suppressions (`# noqa` / `@ts-ignore` -> `MUST_REFACTOR`). When an agent deviates twice (`smell-ledger` / `deviation-audit`), answer: *(1) "How do I make this a lint rule naming the replacement?"* and *(2) "How do I make the codebase make this impossible?"*—prove the check fails on the bad sample, then delete the redundant prose (`continual-learn enforce-rule`).
> - **RLM Stateful Python Loop (Zero MCP Bloat)**: Extra MCP servers burn thousands of Turn-0 tokens on static schemas, and reading whole files floods context. `sf-gates rlm-exec` keeps files/JSON on disk in a persistent Python namespace (`read_file`, `slice_lines`, `grep_text`, `save_var`, `checkpoint`) so only small slices enter context and multi-turn state survives compaction.
> - **Deterministic-First + Calibrated Decision-Model Escalation**: Never put an LLM in front of deterministic math/AST gates (`0` tokens, `<2s`, `100%` repeatable). Invoke the stateless, schema-locked Decision Model (`sf-gates decision-triage`, `[decision_model]`) **only** on the 3 grey zones: *(a)* ambiguous prompt intent in `gauge-effort`, *(b)* clustering messy trace failures into the 2 Impossibility questions, and *(c)* skeptical PR review comment triage.
> - **Cross-Family Review & Cost Tiering**: Fast models (`Hydrogen`/`Terra`) handle CRUD/scouting cheaply; deep models (`Neon`/`GPT-6.2 Sol`) handle complex state/SQL; pre-merge PR review switches model families (`forbid_self_review = true`, capped at `2` rounds) with explicit `VERIFIED` / `NOT VERIFIED` + 5-rung blast-radius proofs.

## 0. Turn-1 Intake (`BMAD` vs. `GSD`), RLM Turn Loop & Structural Impossibility

- **Turn-1 Intake Banner & DoD**: Start Turn 1 with `[Framework: BMAD — Fast | Epic]`, `[Framework: GSD — Quick | Phase]`, or `[Framework: Direct Read-Only]` unless overridden (`"use BMAD"`, `"use GSD"`, `"no framework"`). Lock explicit **Definitions of Done (`DoD`)** immediately (`sf-gates resolve-dod`, `status = "locked"`); refine vague DoDs before coding.
- **Mandatory RLM Stateful Turn Loop (`sf-gates rlm-exec`, Zero MCP Bloat)**:
  - **NEVER dump full files (`>120` lines) or large JSON outputs into prompt context.**
  - Run `sf-gates rlm-exec --session-id <task-slug> --cwd . --code "..."` (`read_file`, `slice_lines`, `grep_text`, `save_var`, `checkpoint`) on every code/data/log turn so raw files stay on disk and progress survives compaction.
- **Dynamic Effort, RAM Governor & Decision-Model Tie-Breaker**: Right-size Turn 1 via `sf-gates gauge-effort` (`T0_INLINE`..`T3_WAVE_EPIC` + handle-reuse ledger; optional `--decision-tiebreaker` only when prompt intent is genuinely ambiguous) bounded by live OS RAM (`sf-gates memory-governor`: `GREEN=12`, `YELLOW=8`, `ORANGE=4`, `RED=2` + `worktree-audit`).
- **Dune Gates & Two-Question Impossibility Loop**: Run `<2s` `sf-gates verify-diff` + `dune-check` during edits. Whenever a mistake class hits `n >= 2` (`smell-ledger` / `deviation-audit`), escalate up `Architecture -> Types/Lint -> Behavioral Test -> Prose Last`, prove the new check fails on the bad sample (`smell-ledger encode`), and run `continual-learn enforce-rule` to strip superseded prose.

## 1. Cost-Tiered Model Routing & Pluggable Independent Review

- **Model Routing (`${HARNESS_HOME}/sf-config.toml` `[model_routing]`)**:
  - `crud_fast` / `scouting_fast`: `github-copilot/gemini-4-hydrogen` (`medium` | `high`) or `github-copilot/gpt-6.1-terra` (`high`) / `github-copilot/gpt-6.2-sol` (`medium`).
  - `complex_code`: `github-copilot/gemini-4-neon` (`high`, `xhigh` for gnarly concurrency/SQL math) or `github-copilot/gpt-6.2-sol` (`high`).
  - `docs_routine` / `docs_architecture` / `scouting_deep_cache`: `gemini-4-hydrogen` (`high`) or `gpt-6.1-terra` (`high`) for routine docs; `gemini-4-neon` (`xhigh`) for architecture blueprints; `gpt-6.2-sol` (`medium`) for `>25`-turn cache-heavy audits.
  - `ui_ux_spec_readonly`: `github-copilot/claude-opus-5.5` (`high` | `xhigh`) strictly read-only.
  - **Forbidden**: `gpt-6-luna`, `claude-haiku-5.5`, `low` thinking on `Hydrogen`/`Neon`, or `gemini-4-carbon` for coding/reviews/prose.
- **Independent Review & 5-Rung Safety Proof (`[code_review]`)**: Modified code must pass `sf-gates` (`zero-comments`, `pii-phi`, `verify-diff` / `static-suite`, `dune-check`) plus a fresh read-only cross-family Independent Review (`max_local_review_rounds = 2`) declaring `VERIFIED`, `NOT VERIFIED`, and a 5-rung blast-radius proof (`templates/code-review-verdict.md`). Pass user prompts + locked DoD byte-for-byte to workers.

## 2. Code Hygiene & GitHub PR Copilot Convergence

- **Zero Comments & Zero Suppressions**: Code files allow ONLY code — 0 comments, docstrings, banners, inline lint suppressions (`noqa`/`@ts-ignore`), or un-ticketed `TODO`s.
- **NON-NEGOTIABLE PR COPILOT CONVERGENCE GATE (`[pr_copilot_convergence]`, Every Push, Every Repo)**:
  - **NEVER treat `git push` or `gh pr create` as finished while GitHub Copilot review is pending or has unresolved comments.**
  - Run `sf-gates gh-pr-audit --repo <owner/name> --pr <num> --require-copilot-head` (sanitizes ANSI/control sequences and blocks cross-repo forks by default), fix valid findings, resolve threads via `resolveReviewThread`, converge on `headRefOid`, merge, and verify landing equivalence via `--verify-merged` (`git patch-id --stable`).

## 3. Toolchain & Secret Hygiene Invariants

- **Snowflake PAT-Only Auth**: Connect via `authenticator="PROGRAMMATIC_ACCESS_TOKEN"`, `client_store_temporary_credential=False`, reading `$SNOWFLAKE_PAT_FILE` or `${USER_HOME}/Documents/secret things/Snowflake-token-secret.txt`. Never use `externalbrowser`, `oauth_authorization_code`, or SSO; minimize `ACCOUNTADMIN`.
- **Portable Binaries & Local-Only Secrets**: Prefer `${USER_HOME}/.local/bin` (`uv`, `git`, `gh`, `sf-gates`, `software-factory`); never print, commit, push, or persist secret values.

> *For the complete plain-English rationale behind every component (including Dune Structural Impossibility & Decision-Model Escalation), read `04-architecture-docs-and-rfcs/WHY_WE_BUILT_IT_THIS_WAY.md`.*

## Pre-Context Local Decision Filtering (`glide-decide`)
- When triaging large batches of unread messages, logs, alerts, transcripts, PR comments, or DOM snapshots, pre-filter via the local 4-slot `glide-decide` skill (`glide_decide.filter_items` against `http://127.0.0.1:11435/v1/systemone`, `output_tokens: 0`) before loading raw payloads into cloud context.
- Deterministic `sf-gates` checks always run first; use 4-mode `sf-gates decision-triage` (`ambiguous_intent`, `deviation_cluster`, `review_comment_triage`, `model_tier_routing`) only as a calibrated tie-breaker.
