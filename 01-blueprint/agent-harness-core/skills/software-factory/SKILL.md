---
name: software-factory
description: Consult Software Factory v3.2 architecture rationale, BMAD/GSD routing, Dune structural impossibility gates, RLM stateful REPL, calibrated Decision-Model triage, continual learning, and wiki search across any harness.
---

# Software Factory v3.2 — Architecture Rationale & Operational Reference

## Why Everything Is Structured This Way

1. **Dune Structural Impossibility ("Only 1 Way to Do Something")**: Agents copy nearby code and take the shortest compiling path. `sf-gates dune-check` + `deviation-audit` + `smell-ledger` enforce single-writer state, isolated feature modules, ticketed `{path, ticket}` allowlists, and `0` lint suppressions—turning every `n >= 2` agent mistake into *(Q1) a lint rule naming the replacement* and *(Q2) a codebase/type refactor making the mistake impossible*, proven on the bad sample before deleting superseded prose (`continual-learn enforce-rule`).
2. **`BMAD` + `GSD` Hybrid**: `BMAD` locks a human **Definition of Done** + sharded plan on ~20% ambiguous epics; `GSD` executes ~80% of clear tasks immediately with `0` planning-file overhead.
3. **`RLM` Stateful Python (`rlm-exec`, Zero MCP Bloat)**: Keeps raw files/JSON on disk (`read_file`, `slice_lines`, `grep_text`, `save_var`, `checkpoint`) via native CLI/turn hooks instead of Turn-0 MCP schema bloat.
4. **Deterministic-First + Calibrated Decision-Model Escalation (`decision-triage`)**: `0` model tokens on deterministic checks; invokes stateless schema-locked `Hydrogen`/`Terra` JSON triage *only* on grey-zone prompt intent, noisy trace clustering, and PR comment triage.
5. **Cross-Family Review + Squash Patch-ID Verification**: Different model family reviews pre-merge PRs (`max_local_review_rounds = 2`) with `VERIFIED` / `NOT VERIFIED` + 5-rung blast-radius proofs, and `gh-pr-audit --verify-merged` proves `git patch-id --stable` landing equivalence.

*(Full human & agent walkthrough: `04-architecture-docs-and-rfcs/WHY_WE_BUILT_IT_THIS_WAY.md`.)*

## Core CLI Commands (`~/.local/bin/sf-gates` & `~/.local/bin/software-factory`)

- **Intake, Effort & Decision Triage**: `sf-gates route-intake` | `sf-gates gauge-effort [--decision-tiebreaker]` | `sf-gates decision-triage <ambiguous_intent|deviation_cluster|review_comment_triage>` | `sf-gates resolve-dod --lock`
- **RLM Stateful Turn Loop**: `sf-gates rlm-exec --session-id <slug> --cwd . --code "..."`
- **Dune, UI, Diff & Formal Gates**: `sf-gates verify-diff` | `sf-gates dune-check [--fix-mojibake] [--include-ui]` | `sf-gates ui-contract` | `sf-gates zero-comments` | `sf-gates pii-phi` | `sf-gates arch-boundaries` | `sf-gates state-laws [--verify-sync-manifest ...]`
- **Impossibility Loop & Continual Learning**: `sf-gates deviation-audit` | `sf-gates smell-ledger <status|record|encode>` | `sf-gates continual-learn <overview|search|record|delete|sync|enforce-rule|hygiene>` | `sf-gates bootstrap-prune`
- **PR, Worktree & Graph Ops**: `sf-gates gh-pr-audit [--require-copilot-head] [--verify-merged]` | `sf-gates needs-you` | `sf-gates worktree-audit` | `sf-gates graph-query <status|resolve|blast-radius|cross-links|epistemic>`
