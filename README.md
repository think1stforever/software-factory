# Software Factory v3.3

A **harness-agnostic local engineering framework** for AI coding agents that replaces prompt bloat and fragile markdown rules with **structural constraints**, **disk-backed stateful context**, **deterministic verification gates**, and a **local zero-output-token decision model**.

Works with **zero MCP server bloat** across **VS Code (GitHub Copilot)**, **Cursor**, **Claude Code**, **Windsurf**, **Cline / Roo Code**, and **OpenAI Codex CLI** on **Windows 11**, **macOS**, and **Linux**.

> **Clean-room public edition:** This repository contains the portable Software Factory v3.3 core (`sf-gates`, `glide-decide`, `local-decision-runner`, state-machine workflows, harness adapters, templates, and architecture docs). Employer-specific wikis, private session trajectories, and 6 GiB model weights are excluded.

---

## How It Works

```mermaid
flowchart TD
    P[User Prompt] --> G["sf-gates gauge-effort / route-intake<br/>(Deterministic first)"]
    G -->|Clear ~80%| GSD["GSD Fast Execution<br/>(Zero planning-file overhead)"]
    G -->|Ambiguous ~20%| BMAD["BMAD Spec + Locked DoD<br/>(Sharded non-overlapping lanes)"]
    G -->|Grey-zone intent / tier| D["Local GLiDE-9B (/v1/systemone)<br/>output_tokens: 0, loopback-only"]
    D --> GSD
    D --> BMAD
    GSD --> RLM["RLM Stateful Python Loop<br/>(sf-gates rlm-exec, disk-backed slices)"]
    BMAD --> RLM
    RLM --> V["Deterministic Gates (<2s)<br/>fast-check · dune-check · arch-boundaries<br/>state-laws · zero-comments · pii-phi"]
    V --> R["Cross-Family Blind Review<br/>(Independent verifier + PR comment triage)"]
    R -->|Repeat mistake n >= 2| L["Dune Impossibility Loop<br/>(Encode lint/type check -> delete prose rule)"]
    R -->|Pass| M["Verified Merge<br/>(patch-id proof)"]
```

### Five Core Pillars

1. **Dune Structural Impossibility ("Only 1 Way to Do Something")** — `dune-check`, `arch-boundaries`, `zero-comments`, and `smell-ledger` enforce single-writer state, anti-god-file boundaries, ticketed allowlists, and zero inline lint suppressions. When an agent repeats a mistake (`n >= 2`), it gets promoted into a deterministic check (proven to fail on the bad sample), and the redundant markdown rule is deleted so Turn-0 prompts *shrink* over time.
2. **BMAD + GSD Hybrid** — Uses `BMAD` (clarify → lock Definition of Done → shard lanes) for the ~20% of ambiguous/architectural epics, and `GSD` (immediate execution, fresh worker context) for the ~80% of clear surgical tasks.
3. **RLM Stateful Python Loop (Zero MCP Bloat)** — Instead of loading dozens of MCP tool schemas on every turn or dumping huge files into chat, agents slice/grep files inside a persistent JSON-backed Python session (`sf-gates rlm-exec`) wired directly into native editor/CLI turn hooks.
4. **Deterministic-First + Local Zero-Output-Token Decision Model (`GLiDE-9B`)** — AST/math gates always run deterministically at `0` tokens (`<50ms`). Only genuinely ambiguous natural-language cases escalate to a local loopback-only **Fastino GLiDE-9B** server (`/v1/systemone`, `output_tokens: 0`) across 4 calibrated modes (`ambiguous_intent`, `deviation_cluster`, `review_comment_triage`, `model_tier_routing`), achieving **40/40** on the bundled golden eval (`eval_glide_golden.jsonl`). The `glide-decide` skill pre-filters noisy logs, threads, and feeds before they hit cloud LLM context.
5. **Cross-Family Review & Formal State Laws** — Pairs cheap fast models with deep reasoning models, enforces independent cross-family review (`forbid_self_review`), verifies workflow state machines exhaustively via `state-laws`, and checks squash-merge equivalence via `git patch-id --stable`.

---

## Quick Start

```powershell
# Windows 11 (PowerShell)
powershell -ExecutionPolicy Bypass -File .\install_windows.ps1

# Stamp workspace rules + hooks + opt into local GLiDE-9B escalation
powershell -ExecutionPolicy Bypass -File .\install_windows.ps1 --harness all --workspace C:\src\my-repo --enable-local-glide --force
```

```sh
# macOS / Linux
sh ./install_macos_linux.sh --harness all --workspace ~/src/my-repo --prune-bloat

# Enable local GLiDE-9B escalation once model weights are placed locally
sh ./install_macos_linux.sh --harness all --enable-local-glide --force
```

### Optional Local GLiDE-9B Setup

To keep this repo lean, the 6.0 GiB `fastino_GLiDE-9B-Q5_K_S.gguf` weights and `llama-server` binary are not included. Fresh installs work out of the box with zero daemon dependency (`fallback_to_deterministic = true`).

1. Install a SystemOne (`/v1/systemone`)-enabled `llama-server` binary.
2. Place `fastino_GLiDE-9B-Q5_K_S.gguf` in `~/.software-factory/models/` (or set `GLIDE_MODEL`).
3. Start the loopback-only 4-slot server:
   - macOS / Linux: `~/.software-factory/local-decision-runner/glide-decision-server.sh start`
   - Windows 11: `powershell -File $HOME\.software-factory\local-decision-runner\glide-decision-server.ps1 -Action start`
4. Run the 40-case golden evaluation:
   - `python ~/.software-factory/local-decision-runner/run_glide_eval.py`

### Everyday CLI Commands

```sh
sf-gates gauge-effort --prompt "look into auth latency and maybe patch it" --decision-tiebreaker
sf-gates decision-triage model_tier_routing --prompt "refactor distributed lock manager across 4 services"
sf-gates rlm-exec --session-id task1 --cwd . --code "hits = grep_text('def ', 'README.md'); save_var('n', len(hits)); n"
sf-gates dune-check --repo .
sf-gates arch-boundaries --repo .
sf-gates zero-comments --repo .
sf-gates deviation-audit
sf-gates smell-ledger status
sf-gates state-laws
sf-gates worktree-audit
sf-gates needs-you --repo owner/repo
```

---

## Repository Layout

| Path | Contents |
| :--- | :--- |
| `01-blueprint/agent-harness-core/sf-gates/` | Deterministic gate CLI, Dune linter, RLM executor, formal `state-laws`, ontology/graph validators, continual learning, and pytest suite |
| `01-blueprint/agent-harness-core/local-decision-runner/` | Loopback `GLiDE-9B` triage CLI, cross-platform server launchers, 40-case golden eval, and benchmark reports |
| `01-blueprint/agent-harness-core/skills/` | Agent skills: `glide-decide`, `rlm-repl`, `swarm`, `root-cause-investigation`, `computer-use`, `harness-promotion-council`, `software-factory` |
| `01-blueprint/agent-harness-core/machines/` | Executable `bmad-gsd-wave` and `pr-converge` state-machine workflows |
| `01-blueprint/agent-harness-core/templates/` | BMAD, GSD, and code-review verdict templates |
| `01-blueprint/harness-adapters/` | Native turn hooks & instruction templates for VS Code/Copilot, Cursor, and Claude Code |
| `reference-integrations/teams-glide-triage/` | Example Node/MJS pre-context message filter with redaction and fail-closed tests |
| `docs/` | Architecture rationale, v3.0/v3.3 design docs, RLM guide, and video/schema synthesis |
| `SOURCES.md` | Full bibliography of videos, papers, blogs, repos, and standards |

---

## Sources & YouTube Videos

This architecture synthesizes ideas from talks, research papers, engineering blogs, and open standards — see [`SOURCES.md`](./SOURCES.md) for the complete annotated list. Key videos that shaped the design:

- [**All Code Is Slop (Except Mine) — Lauren Tan (`@poteto`)**](https://www.youtube.com/watch?v=O_zcc6Xl12g) — *AI Engineer* (17:31) · Scaling agents with restrictive constraints, feedback loops, and low revert rates.
- [**BMAD vs. GSD: Which Is Better for Agentic Coding?**](https://www.youtube.com/watch?v=-Mip_TAht3M) — *IBM Technology* (09:08) · Comparing spec-heavy vs. fast execution workflows.
- [**Software factories, the future of engineering, and mindset with Lauren Tan**](https://www.youtube.com/watch?v=7_kbBlaCQ9k) — *Matt Palmer* (1:32:41) · Deep dive on software factories, the Poteto pyramid, and agent trust ladders.
- [**7 agent orchestration patterns backed by research**](https://www.youtube.com/watch?v=IA6tr2Vq-3s) — *CS Dojo* (14:26) · Builder/verifier, parallel lanes, Best-of-N, model councils, specialist reviewers, verbatim dispatch.
- [**Ontologies 101: RDF, OWL, SHACL and the semantic layer**](https://www.youtube.com/watch?v=lbFjTa9NO3A) — *Martin Ristov* (39:10) · Why agents need explicit, validated meaning (OWL inference + SHACL validation + `schema.org`).
- [**Poteto's Secret to Quality AI Code — Syntax #1064**](https://www.youtube.com/watch?v=oUxt3qG3QvE) — *Syntax Podcast* (28:46) · *Stop writing markdown for your AI*; enforce quality with architecture, lints, and types.
- [**Poteto (creator of pstack) on shipping 1,000s of PRs a month**](https://www.youtube.com/watch?v=MN9dGgmLyso) — *Original video* ([EN/TW transcripted mirror](https://www.youtube.com/watch?v=J69sqk8K5ek), 1:05:36) · Restrictive lints and "only one way to do something."
- [**Dynamic subagents and reliable parallel-agent workflows**](https://www.youtube.com/watch?v=5AkdMangfNk) — *LangChain* (25:54) · Keeping orchestration and aggregation in code while subagents isolate context.
