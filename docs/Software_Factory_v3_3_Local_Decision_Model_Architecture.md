# Software Factory v3.3 — Local Decision Model Architecture & Benchmark Dossier

## 1. Executive Summary

Software Factory v3.3 introduces a **100% local, zero-output-token (`output_tokens: 0`) Decision Model architecture** powered by Fastino `GLiDE-9B` (`fastino_GLiDE-9B-Q5_K_S.gguf`) served over a loopback-only `llama-server` (`/v1/systemone`) endpoint. It augments—never replaces—deterministic Python gates (`sf-gates`), solving two persistent agentic bottlenecks:
1. **Grey-zone routing & triage ambiguity** across 4 calibrated modes (`ambiguous_intent`, `deviation_cluster`, `review_comment_triage`, `model_tier_routing`), achieving **40/40 (100%)** on the bundled golden evaluation suite (`eval_glide_golden.jsonl`) at **0 cloud tokens**.
2. **Pre-context noise elimination** via the `glide-decide` Python skill (`ask`, `batch`, `filter_items`) and optional Teams/M365 reference integration (`glide_ops.mjs`), cutting cloud LLM context consumption by **60–90%** on noisy feeds while failing closed on server outages or malformed `HTTP 200` responses.

---

## 2. Core Architectural Invariants

| Invariant | Implementation | Verification |
| :--- | :--- | :--- |
| **Deterministic-First** | AST/math gates (`zero-comments`, `pii-phi`, `dune-check`, `arch-boundaries`, `state-laws`) run in `<50ms` at `0` tokens and are hard-blocked from model escalation in `sf_gates/decision_model.py`. | `sf-gates/tests/test_v32_pr_formal_worktree.py` |
| **Loopback-Only Transport** | Both `glide_decision_triage.py` and `glide_decide` strictly allow `http://127.0.0.1`, `localhost`, or `::1`; non-loopback hosts, `https://`, and `3xx` redirects raise errors, and `HTTP_PROXY` is ignored via direct `http.client.HTTPConnection`. | `skills/glide-decide/tests/test_glide_decide.py` |
| **Fail-Closed Empty-Answer Guard** | `HTTP 200` responses missing any requested question key, valid non-empty `choice`, or finite probability in `[0.0, 1.0]` raise an error—routing items to `unclassified` (`failed_count += 1`, `dropped_count = 0`) in `glide-decide` and triggering deterministic keyword fallback in `glide_ops.mjs`. | `test_http_200_empty_answers_fails_closed_to_unclassified` + `test_glide_ops.mjs` |
| **Zero-Comment & Zero-PII Code** | All `.py`, `.sh`, `.ps1`, `.toml`, and `.mjs` files ship with `0` comments/docstrings and scrub secrets/NaN/Inf before local scoring. | `sf-gates zero-comments` + `sf-gates pii-phi` |
| **Zero-MCP-Bloat & Lean ZIP** | Zero `*mcp*.json` files in `01-blueprint`; 6.0 GiB `.gguf` weights and platform-specific `llama-server` binaries are excluded from the ZIP and configured via `--enable-local-glide`. | Leak & archive audit |

---

## 3. The 4 Calibrated Decision Modes

Configured under `[decision_model]` and `[decision_model.mode_thresholds]` in `sf-config.template.toml`:

| Mode | Calibrated Threshold | Purpose | Downstream Action |
| :--- | :---: | :--- | :--- |
| `ambiguous_intent` | `0.85` | Breaks ties when `gauge-effort` detects mixed read-only and mutation language. | Selects `intent_mode` (`answer_only`, `hotfix_live_and_explain`, `explicit_swarm_audit`, etc.) without accidental PR/swarm launches. |
| `deviation_cluster` | `0.66` | Clusters messy trace/chat corrections for `deviation-audit`. | Emits `{mistake_class, lint_rule_idea, structural_impossibility_idea}` for Dune rule promotion. |
| `review_comment_triage` | `0.83` | Classifies nested GraphQL PR review threads in `pr_ops.py` + `workflow.py`. | Routes trivial nits/typos to `fast_fixer` (`Hydrogen`) and security/logic/schema/concurrency issues to `fixer` (`Neon`); fails closed on truncated/blank/redacted comments. |
| `model_tier_routing` | `0.85` | Breaks ties on grey-zone `GSD — Quick` prompts in `intake.py` + `workflow.py`. | Routes to `crud_fast`, `complex_code`, `docs_routine`, or `docs_architecture`. |

---

## 4. Golden Benchmark & Server Tuning Evidence

Bundled in `01-blueprint/agent-harness-core/local-decision-runner/`:
- **`eval_glide_golden.jsonl`**: 40-case golden evaluation suite (10 cases per mode across all 4 modes).
- **`run_glide_eval.py`**: Portable harness-agnostic runner resolving paths via `SF_HARNESS_HOME` / `SF_CONFIG_PATH`.
- **`glide9b-golden-eval-report.json`**: Verified **40/40 (100%)** accuracy across all 4 modes at `0` cloud tokens and `0` local output tokens via `local_command_stdio`.
- **`glide9b-hillclimb-results.json`**: Server optimization evidence showing why `-ngl 99 -fa on -c 4096 -np 4 -kvu --cache-ram 0 --no-webui --no-reasoning-preserve` (with `GGML_METAL_SHARED_BUFFERS_ENABLE=1` on Apple Silicon) maximizes 4-slot concurrent throughput without KV-cache thrashing.

---

## 5. Pre-Context Token Savings (`glide-decide` Skill & Reference Integrations)

Installed editable alongside `sf-gates` in `~/.software-factory/sf-gates/.venv`:
- `glide_decide.status()` — loopback `/health` probe.
- `await glide_decide.ask(state, questions)` — single-item zero-output-token decision with automatic JSON scrubbing and `max_state_chars` capping.
- `await glide_decide.batch(items, questions, max_concurrency=4)` — 4-slot parallel scoring clamped to server capacity.
- `await glide_decide.filter_items(items, ...)` — returns `kept`, `unclassified`, `dropped_count`, `failed_count`, and `context_tokens_saved_est` so agents only load high-signal items into cloud context.
- Optional Teams/M365 reference implementation: `04-architecture-docs-and-rfcs/reference-integrations/teams-glide-triage/` (`glide_ops.mjs` + `test_glide_ops.mjs`).
