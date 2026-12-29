# Why We Built Software Factory v3.3 This Way — Human & Agent Explainer

> **For Agents**: When a human asks *"Why is this factory structured like this?"*, *"Why BMAD and GSD?"*, *"Why RLM instead of MCP?"*, *"How does the Dune 'only 1 way' / lint-impossibility loop work?"*, or *"When do we use a Decision Model vs. deterministic code?"*, use this document to walk them through the architecture clearly.

---

## The Core Thesis in One Paragraph

Agents optimize for what fits in their local context: they copy the nearest working pattern, edit the file already open, take the shortest path that compiles, avoid deleting unseen callers, and follow prompts even when they break system invariants. Most AI setups try to fight those habits by stuffing more markdown rules and MCP servers into the prompt—which bloats Turn-0 context, wastes tokens, and gets forgotten after compaction. **Software Factory v3.3** flips that on its head: it combines **upfront work right-sizing (`BMAD` + `GSD` + `gauge-effort`)**, **disk-backed stateful code slicing (`RLM`, zero MCP bloat)**, **Dune Structural Impossibility (`dune-check` + `deviation-audit` so bad code won't compile/pass gates)**, **calibrated Decision-Model escalation only on genuine grey zones**, and **cross-family blind code review**—running 100% locally inside **VS Code**, **GitHub Copilot**, **Cursor**, **Claude Code**, **Windsurf**, **Cline**, or **Codex**.

---

## 1. Why "Only 1 Way to Do Something" (Dune Structural Impossibility & The Two Questions)

Just as TypeScript **type narrowing** constrains an arbitrary `string` down to the exact valid state so illegal states cannot be represented, a high-velocity agent codebase must constrain architectural choices so **"the locally obvious change is the globally correct change"**:

- **Why Codebase Shape + Restrictive Lints Beat Prompt Prose**:
  - Early agent repos quickly rot into 10,000-line "god files", copy-pasted 15-line helper clones, and `# noqa` / `@ts-ignore` suppressions because appending to an open file is the path of least resistance.
  - `sf-gates dune-check` enforces **single-writer state** (Rule 3: two feature modules cannot mutate the same durable env/storage key), **anti-god-file & anti-barrel isolation** (Rule 4: flags `export * from`, switch-sprawl registries, and 10-line cross-file duplicate blocks), **zero inline lint suppressions** (`MUST_REFACTOR` naming the guilty symbol), **ticket-bound allowlists** (`{path, ticket, reason}`—no silent permanent exemptions), and **cross-platform UTF-8 BOM / mojibake / `100755` `.sh` hygiene**.
- **The Closed-Loop Two-Question Trajectory Engine (`sf-gates deviation-audit` & `smell-ledger`)**:
  - Whenever an agent/subagent deviates, triggers `REWORK_REQUIRED`, or requires human correction **twice (`n >= 2`)**, we do not lecture that single chat—we step back and force two structured questions:
    1. ***"How do I turn this into a lint rule whose error message names the exact replacement?"***
    2. ***"How do I make it so the codebase makes this impossible?"***
  - Fixes escalate strictly up the `/correct` 4-rung hierarchy: **(1) Architecture / Directory Auto-Discovery** -> **(2) Narrowed Types / Restrictive `sf-gates` Lint** -> **(3) Behavioral Test** -> **(4) Prose Last**.
  - **Mutation Proof + Enforce-and-Delete**: `smell-ledger encode` requires proving the new check actually **fails** on the bad sample and passes on the clean sample; then `continual-learn enforce-rule` **deletes the superseded markdown rule** so Turn-0 token usage *shrinks* as the codebase gets stricter.

---

## 2. Why Combine `BMAD` and `GSD`?

- **`BMAD` (`Clarify -> Lock DoD -> Plan -> Shard Stories`) for ~20% Ambiguous / Architectural Work**: Prevents agents from building the wrong architecture by locking a concrete **Definition of Done (`DoD`)** (`sf-gates resolve-dod`) and sharding non-overlapping file lanes first.
- **`GSD` (`Quick` / `Phase` Fresh-Context Wave Execute) for ~80% Clear Work**: Skips planning-file bureaucracy and worktrees on surgical 1–3 file tasks (`GSD — Quick`) and uses fresh worker contexts on multi-file waves so long-chat "context rot" never degrades code quality.

---

## 3. Why the `RLM` Stateful Python Loop (and Zero MCP Servers)?

- **Why Zero Bundled MCP Servers**: Every extra MCP server injects dozens of static JSON tool schemas into Turn 0 on *every prompt*—burning thousands of tokens before the agent reads your question. Wiring two local CLIs (`sf-gates`, `software-factory`) into native turn hooks (`UserPromptSubmit`/`PreToolUse`/`PostToolUse`/`Stop` in Claude Code; `beforeSubmitPrompt`/`beforeShellExecution`/`afterFileEdit`/`stop` in Cursor; `.github/copilot-instructions.md` + `.vscode/tasks.json` in VS Code & Copilot) costs **0 idle tokens**.
- **Why `sf-gates rlm-exec`**: Instead of dumping 2,000-line files into chat history, agents inspect, grep, and slice files inside a persistent `0o600` JSON-backed Python session (`read_file`, `slice_lines`, `grep_text`, `save_var`, `checkpoint`), cutting context burn by 70–90% and surviving context compaction via `STATE['_checkpoint']`.

---

## 4. Why Deterministic-First + Local Zero-Output-Token Decision Model Architecture (`GLiDE-9B` + `glide-decide`)?

Putting an autoregressive LLM "decision model" in front of every check **hurts** if used carelessly, and **helps** dramatically when restricted to genuine natural-language ambiguity using a **single-forward-pass (`output_tokens: 0`) local decision head** (Fastino `GLiDE-9B` via loopback `/v1/systemone`):

| Layer / Task | Deterministic Python (`sf-gates`) or Decision Model? | Why |
| :--- | :--- | :--- |
| **`zero-comments`, `pii-phi`, `arch-boundaries`, `dune-check`, `state-laws`, clear diff counts** | **100% Deterministic Python (`0` tokens, `<50ms`)** | Calling any model here adds latency, cost, and non-determinism (`98% != 100%`) on rules AST/math solves perfectly. *(Hard-blocked in `decision_model.py`!)* |
| **1. Grey-Zone Prompt Intent (`ambiguous_intent`, threshold `0.85`)** | **Local GLiDE-9B Tie-Breaker (`0` output tokens)** | Phrased nuances (*"look into why auth is slow and maybe patch it, don't touch prod yet"*) mix read-only and mutation cues; a `<=2 KB` schema-locked call prevents accidental swarm/PR launches while clear prompts take `0` model calls. |
| **2. Messy Trace / Transcript Deviation Clustering (`deviation_cluster`, threshold `0.66`)** | **Local GLiDE-9B Tie-Breaker (`0` output tokens)** | Stack traces and human chat corrections are noisy natural language; a stateless call clusters repeats into `{mistake_class, lint_rule_idea, structural_impossibility_idea}` for your review buffer. |
| **3. Skeptical PR Review Comment Triage (`review_comment_triage`, threshold `0.83`)** | **Local GLiDE-9B Tie-Breaker (`0` output tokens)** | Pre-classifies incoming nested GraphQL PR review comments (`valid_bug` vs `false_positive` vs `needs_structural_lint`) so trivial nits route to `fast_fixer` (`Hydrogen`) and security/logic/schema/concurrency bugs route to `fixer` (`Neon`), failing closed on truncated, blank, or redacted comments. |
| **4. Grey-Zone Model-Tier Routing (`model_tier_routing`, threshold `0.85`)** | **Local GLiDE-9B Tie-Breaker (`0` output tokens)** | Escalates ambiguous GSD-Quick prompts between `crud_fast`, `complex_code`, `docs_routine`, and `docs_architecture` only when deterministic signal matching is inconclusive—preventing both over-spending frontier models on boilerplate and under-provisioning complex concurrency/SQL refactors. |
| **5. Pre-Context Item Filtering (`glide-decide` skill: `ask`, `batch`, `filter_items`)** | **Local GLiDE-9B 4-Slot Parallel Filter (`0` output tokens)** | Filters noisy unread messages, logs, alerts, transcripts, PR threads, and DOM/computer-use snapshots **before** they enter the cloud LLM context window—saving **60–90%** of cloud context tokens while failing closed to `unclassified` on offline or malformed `HTTP 200` responses. |

### Why Single-Forward-Pass (`output_tokens: 0`) Beats Autoregressive LLM Loops
- **Zero decode cost**: Autoregressive JSON classifiers spend dozens of decode steps generating formatting tokens (`{"choice": ...}`). A decision head (`GLiDE-9B` on `/v1/systemone`) reads the compact state + `criteria` in a single prefill pass and scores every candidate choice directly from calibrated probabilities (`output_tokens: 0`).
- **4-slot unified KV concurrency (`-np 4 -kvu --cache-ram 0`)**: On local Apple Silicon Metal or Windows GPUs, serving 4 concurrent loopback slots lets `glide_decide.batch` and `filter_items` score 4–25 items in parallel without serializing behind one giant context.
- **Why `criteria` calibration + golden evals beat premature LoRA fine-tuning**: Our 40-case 4-mode golden benchmark (`local-decision-runner/eval_glide_golden.jsonl`) reached **40/40 (100%)** accuracy solely through crisp `criteria` wording and per-mode probability threshold calibration (`[decision_model.mode_thresholds]`), with zero weight training, zero LoRA drift, and instant portability across machines.
- **100% Loopback-Only & Zero-Bundle-Bloat**: `decision-triage` and `glide-decide` permit only loopback `http://127.0.0.1` / `localhost` / `::1` (rejecting redirects and ignoring `HTTP_PROXY`), and the 6.0 GiB GGUF weights stay outside the ZIP (`~/.software-factory/models/fastino_GLiDE-9B-Q5_K_S.gguf`), opted in via `install_blueprint.py --enable-local-glide`.

---

## 5. Why Multi-Family Model Routing, Cross-Family Review & 5-Rung Safety Proofs?

- **Cost & Speed Tiering (`sf-gates resolve-model`)**: Fast models (`gemini-4-hydrogen`, `gpt-6.1-terra`) handle CRUD, tests, configs, and scouting cheaply; deep reasoning (`gemini-4-neon`, `gpt-6.2-sol` at `high`/`xhigh`) handles state machines, concurrency, OPAL, and multi-table SQL; `claude-opus-5.5` is strictly read-only for UI/UX specs.
- **Cross-Family Independent Review (`forbid_self_review = true`, `max_local_review_rounds = 2`)**: Same-family models share correlated blind spots and rubber-stamp their own bugs. Switching families on pre-merge PR review (`GPT-6.2 Sol` reviewing `Neon`, or vice versa), requiring explicit **`VERIFIED` / `NOT VERIFIED`** sections plus a **5-Rung Blast-Radius Safety Proof** (`1=claimed` -> `4=executed script` -> `5=live repro`), and verifying squash-merge equivalence via `gh-pr-audit --verify-merged` (`git patch-id --stable`) stops silent regressions before and after merge.
