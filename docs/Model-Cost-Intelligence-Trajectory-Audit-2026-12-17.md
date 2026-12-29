# Model Selection, Token-Cost Mechanics & Cost-per-Intelligence Audit (2026-12-17)

## 1. Executive Findings

1. **Your Hypothesis Tested ("Output tokens cost the most") — True on Single-Turn Benchmarks, False in Multi-Turn Agent Loops**:
   - Across **1,427 local Agent Harness transcripts** (**112 root sessions + 1,315 subagent runs = 136,365 de-duplicated assistant calls**, **$5,128.72** API-equivalent spend):
     - **Overall**: **Cache Read = 74.0%** (`$3,795`), **Output = 13.3%** (`$682`), **Uncached Input = 12.7%** (`$652`).
     - **Root orchestrator sessions (`$2,832.27`)**: **Cache Read = 82.1%**, **Uncached Input = 10.0%**, **Output = 7.9%**.
     - **Subagent worker runs (`$2,296.46`)**: **Cache Read = 63.9%**, **Output = 20.0%**, **Uncached Input = 16.1%**.
   - **Why?** In a 20–35 turn REPL/tool loop, an agent emits ~500–1,000 output tokens per turn (`~12k–23k` total output tokens), while re-reading an accumulating `50k–150k` prompt prefix every single turn (`~1.0M–2.4M` cumulative input tokens per task).
   - **The 3 Distinct Cost Regimes by Model Family**:
     - **OpenAI GPT-6.x (`gpt-6.1-sol`, `gpt-6.2-sol`, `gpt-6.1-terra`) — Cache-Read Regime (62%–84% Cache Read, 7%–18% Output)**: 96%–99% prompt-cache hit rate + ultra-compact reasoning (`4.4%` thinking chars in your logs; `60.9M` total output tokens on Artificial Analysis vs `283M–335M` for Gemini/Claude).
     - **Google Gemini 4 (`gemini-4-neon`, `gemini-4-hydrogen`, `gemini-4-carbon`) — Uncached-Input + Reasoning Regime (48%–67% Uncached Input, 16%–32% Output)**: Lower observed prompt-cache hit rates via `github-copilot` (`83%–91.5%` vs `97%–100%` on GPT/Claude) mean the `10%–17%` cache-miss slice is billed at full `$1.50–$3.00/1M` input price, accounting for over half of total Gemini spend. Plus `~/.software-factory/models.json` currently caps `gemini-4-neon` and `gemini-4-carbon` at `contextWindow: 200000` (vs `1,048,576` in `models.bundled.json`), forcing earlier compaction.
     - **Anthropic Claude (`claude-opus-5.5` at `xhigh`/`max`) — Output-Dominated Regime (57%–68% Output)**: 100% cache hit rate eliminates uncached input cost, but reasoning verbosity explodes (`40.5%–72.0%` thinking chars), making `$20/1M` output tokens **57%–68%** of the bill.

2. **Artificial Analysis (`artificialanalysis.ai` v5.0.2) Cost-per-Intelligence Reality**:
   - List `$/1M` output price is misleading because **output verbosity varies 5.5x** across frontier families on the exact same eval suite:
     - `GPT-6.2 Sol (Max)` (`$2/$10`): **60.9M** output tokens -> **`$1.01/task`** at **II = 57.3** (`FrontierCode 2.0 = 44.4%`, `Terminal-Bench 4.1 = 60.1%`).
     - `GPT-6.2 Sol (High)` (`$2/$10`): **`$0.56/task`** at **II = 54.8** (`TB4.1 = 58.1%`).
     - `GPT-6.1 Terra (Max)` (`$1/$5`): **99.4M** output tokens -> **`$0.96/task`** at **II = 51.4** (`FC2 = 42.1%`, `TB4.1 = 56.6%`). (`High`: **`$0.26/task`**, `II = 42.5`).
     - `Gemini 4 Hydrogen (High)` (`$1.50/$7.50`): **`$1.87/task`** at **II = 51.0** (`FC2 = 36.3%`, `TB4.1 = 56.1%`), **194 tok/s** (3x faster than GPT-6.2 Sol). (`Xhigh`: **`$3.16/task`**, `II = 54.1`, `303.6M` output tokens, `R/A = 6.14x`).
     - `Gemini 4 Neon (High)` (`$3/$15`): **`$3.74/task`** at **II = 59.8** (`FC2 = 43.3%`, `TB4.1 = 63.6%`), **130 tok/s**. (`Xhigh`: **`$6.44/task`**, `II = 61.5`, `282.7M` output tokens, `R/A = 5.44x`).
     - `Gemini 4 Carbon (High)` (`$4/$20` live on AA & GitHub Docs; stale `$2/$10` in `models.bundled.json`): **`$7.76/task`** at **II = 60.1** (`FC2 = 40.6%`, `TB4.1 = 66.2%`), **84 tok/s**.
     - `Claude Opus 5.5 (High / Xhigh / Max)` (`$4/$20`): **`$3.47 / $6.05 / $10.04 per task`** (`II = 51.8 / 57.5 / 59.1`, `FC2 = 35.9% / 44.2% / 46.9%`).
     - `GPT-6 Luna` (`$0.10/$0.50`): Trap on agentic loops! Despite `$0.05–$0.20/task` on AA (`II = 18.5–27.9`, `TB4.1 = 2.5%–12.6%`), in your real trajectories `gpt-6-luna` spun **83.5–108.5 median turns** with a **32%–38% task failure rate** on routine CRUD/code.

---

## 2. Artificial Analysis v5.0.2 vs. Your `github-copilot` Catalog

| Selector (`github-copilot/*`) | Catalog In / Out / CacheR (`$/1M`) | AA Intelligence Index (`II`) | AA Coding (`FC2` / `TB4.1`) | AA Output Burn (`M` tok) | AA Cost / Task | Speed (`tok/s`) | Verdict |
|---|---:|---:|---:|---:|---:|---:|---|
| `gpt-6.1-terra` (`high` / `max`) | `$1.00 / $5.00 / $0.05` | `42.5` / `51.4` | `37.5%/42.9%` · `42.1%/56.6%` | `99.4M` (max) | **`$0.26` / `$0.96`** | `58` | **#1 Budget Pareto** for CRUD, scripts, docs |
| `gpt-6.2-sol` (`medium` / `high` / `max`) | `$2.00 / $10.00 / $0.10` | `52.4` / `54.8` / `57.3` | `41.4%/53.5%` · `44.4%/60.1%` | **`60.9M`** (max) | **`$0.41` / `$0.56` / `$1.01`** | `66` | **#1 Overall Cost-per-Intelligence** workhorse |
| `gemini-4-hydrogen` (`medium` / `high` / `xhigh`) | `$1.50 / $7.50 / $0.075` | `41.1` / `51.0` / `54.1` | `31.5%/28.3%` · `36.3%/56.1%` · `39.0%/55.1%` | `303.6M` (xh) | `$0.80` / `$1.87` / `$3.16` | **`194`** | **#1 Speed Frontier** (3x faster tok/s) |
| `gemini-4-neon` (`high` / `xhigh`) | `$3.00 / $15.00 / $0.15` | **`59.8` / `61.5`** | **`43.3%/63.6%` · `44.4%/65.2%`** | `282.7M` (xh) | `$3.74` / `$6.44` | **`130`** | **#1 Fast Frontier Coding & Review** (`II > 60`) |
| `gemini-4-carbon` (`high`) | `$2/$10` local (`$4/$20` live!) | `60.1` | `40.6% / 66.2%` | `204.8M` | `$7.76` (at `$4/$20`) | `84` | Deep architecture/synthesis only; Neon `xhigh` beats it on `II` & `FC2` |
| `claude-sonnet-5.5` (`high` / `max`) | `$2.00 / $10.00 / $0.10` | `41.5` / `54.7` | `25.5%/43.9%` · `41.9%/65.2%` | `335.2M` (max) | `$1.64` / `$10.02` | `150` | Dominated by `gpt-6.2-sol` & `gemini-4-hydrogen` |
| `claude-opus-5.5` (`high` / `xhigh`) | `$4.00 / $20.00 / $0.20` | `51.8` / `57.5` | `35.9%/56.1%` · `44.2%/59.6%` | `218.2M` (max) | `$3.47` / `$6.05` | `112` | Strictly UI/UX design & visual critique |
| `gpt-6.2-astra` (`max`) | `$8.00 / $40.00 / $0.40` | `62.2` | — | `65.8M` | `$4.00` | `~59` | Expensive; Neon `xhigh` reaches `II=61.5` at `$3/$15` |
| `claude-haiku-5.5` (`high` / `max`) | `$0.10 / $0.50 / $0.01` | `30.0` / `36.5` | `23.2%/22.7%` · `34.9%/33.3%` | `297.7M` (max) | `$0.66` / `$1.87` | **`262`** | Too weak for code (`TB4.1=33%`), burns 298M reasoning tokens |
| `gpt-6-luna` (`medium` / `high` / `max`) | `$0.10 / $0.50 / $0.01` | `18.5` / `21.5` / `27.9` | `12.8%/2.5%` · `25.2%/12.6%` | — | `$0.05`–`$0.20` | `136` | **Avoid for agentic code** (`32%–38%` fail rate in your logs) |
| `grok-4.7` (`high` / `xhigh`) | `$2.00 / $6.00 / $0.50` | `35.2` / `35.4` | `27.5%/24.7%` · `28.9%/24.2%` | — | `$9.39` / `$12.43` | `99` | Strictly dominated on both intelligence and cost |

---

## 3. Empirical Local Trajectory Breakdown (1,315 Child Tasks + 112 Root Sessions)

### A. Cost Composition by Model Family in Your Actual Sessions

| Model (`thinking`) | Calls | Child Runs | Med Turns | Cache Hit % | Thinking Share of Output Chars | Total Spend (`$`) | Cache Read % | Uncached Input % | Output % |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| `gpt-6-astra (high)` | 5,330 | 59 | 31.0 | 98.6% | 4.5% | `$1,659.77` | **80.3%** | 11.4% | 8.3% |
| `claude-opus-5.5 (high)` | 13,864 | 90 | 31.0 | 100.0% | 27.3% | `$1,079.36` | **83.4%** | 0.0% | 16.6% |
| `gpt-6.1-sol (high)` | 16,319 | 257 | 28.0 | 97.4% | 4.4% | `$715.76` | **67.1%** | 18.1% | 14.9% |
| `gpt-6.1-sol (xhigh)` | 5,864 | 19 | 22.0 | 99.0% | 4.5% | `$464.47` | **84.1%** | 8.6% | 7.3% |
| `gpt-6.1-sol (medium)` | 6,441 | 167 | 19.0 | 96.1% | 4.8% | `$208.25` | **61.9%** | 24.9% | 13.3% |
| `gpt-6-luna (max)` | 39,090 | 222 | **83.5** | 99.2% | 26.6% | `$133.65` | **77.0%** | 6.4% | 16.6% |
| `gemini-4-neon (high)` | 2,475 | 52 | 22.5 | 90.0% | 3.5% | `$93.87` | 23.1% | **51.2%** | 25.6% |
| `claude-opus-5.5 (max)` | 654 | 12 | 58.0 | 100.0% | **72.0%** | `$50.05` | 42.7% | 0.0% | **57.2%** |
| `gemini-4-neon (xhigh)` | 1,050 | 29 | **16.0** | 88.4% | 8.9% | `$43.10` | 21.4% | **56.2%** | 22.4% |
| `gemini-4-carbon (high)` | 874 | 48 | 7.0 | 83.4% | 2.8% | `$29.53` | 16.6% | **66.5%** | 16.8% |
| `gemini-4-hydrogen (high)` | 822 | 31 | 24.0 | 88.9% | 5.9% | `$13.99` | 20.9% | **52.0%** | 27.1% |
| `gemini-4-hydrogen (medium)` | 657 | 32 | 18.0 | 86.5% | 10.2% | `$11.34` | 17.8% | **55.6%** | 26.6% |
| `claude-opus-5.5 (xhigh)` | 165 | 7 | 25.0 | 100.0% | **40.5%** | `$6.31` | 31.7% | 0.0% | **68.2%** |

### B. Median Cost per Completed Task & Failure Rate Across 6 Engineering Task Buckets

| Task Bucket | Best Measured Current Policy (`Neon` / `Hydrogen`) | Best Measured Unrestricted Catalog Alternative (`GPT-6.x`) | Models to Avoid (Measured Failure / Cost Trap) |
|---|---|---|---|
| **1. CRUD, Routine Code, Configs & Tests** (`N=300`) | `gemini-4-hydrogen (medium)`: **`$0.221`/task**, 17.5 turns, **0% fail** (`high` for trickier wiring) | `gpt-6.1-sol (medium)`: **`$0.316`/task** (20.5 turns, 2% fail) · **New catalog upgrade**: `gpt-6.1-terra (high)` (`$1/$5`, `$0.26` AA/task) or `gpt-6.2-sol (medium)` (`$2/$10`, `II=52.4`) | `gpt-6-luna (high/max)`: **100–108 turns, 32%–38% fail!** · `gpt-6-astra`: `$4.17–$8.33/task` |
| **2. Complex Code, State Machines, SQL/Async** (`N=159`) | `gemini-4-neon (high)`: **`$0.959`/task**, **29 turns**, **0% fail** (130 tok/s, `II=59.8`) | `gpt-6.1-sol (high)`: **`$0.858`/task**, 36 turns, **0% fail** · **New catalog upgrade**: `gpt-6.2-sol (high/xhigh)` (`$0.56–$0.65` AA/task, `II=54.8–55.6`, `cacheRead=$0.10` = half of `6.1-sol`'s `$0.20` override!) | `gpt-6-luna (max)`: 81 turns, 12.2% fail · `gpt-6-astra (high)`: `$6.23/task` |
| **3. Independent Read-Only Code Review** (`N=229`) | Routine wave: `gemini-4-hydrogen (high)` (`~$0.32`) or `gemini-4-neon (high)` (**`$0.428`/task**, 18 turns, **0% fail**); Pre-merge PR gate: `gemini-4-neon (xhigh)` (**`$0.960`/task**, **16 turns**, **0% fail**, `II=61.5`) | `gpt-6.1-sol (medium/xhigh)`: **`$0.290–$0.337`/task**, 15–18 turns, **0% fail** (`gpt-6.2-sol (high)` is even stronger & cheaper on cacheRead) | `gpt-6-astra`: `$3.37–$7.82/task` |
| **4. Repo / MCP / Log / Snowflake Scouting & Audits** (`N=509`) | `gemini-4-hydrogen (medium/high)`: **`$0.309–$0.324`/task**, 18–25.5 turns, **0%–4.5% fail**, **188–194 tok/s** | `gpt-6.1-sol (medium)`: **`$0.280`/task**, 15.5 turns, **0% fail** · `gpt-6.1-terra (high)` for bulk parallel fan-out | `claude-opus-5.5 (high/max)`: **`$0.88–$4.96`/task, 42%–52% fail** |
| **5. Documentation, Runbooks, Feature Maps & Synthesis** (`N=75`) | Routine docs: `gemini-4-hydrogen (high)` (**`$0.330`/task**, 16 turns, **0% fail**, `40.8%` output cost share); Executive architecture synthesis: `gemini-4-neon (xhigh)` (**`$0.237`/task**, 10 turns, **0% fail**) | `gpt-6.1-sol (low/medium)`: **`$0.133–$0.322`/task** · `gpt-6.1-terra (high)` (`$5/1M` output = **3x cheaper output** than Neon `$15/1M`!) | `gpt-6-luna (max)`: 31.2% fail · `gemini-4-carbon`: `$4/$20` live rate makes prose synthesis overpriced |
| **6. UI/UX Specs & Visual Critique** (`N=43`) | `claude-opus-5.5 (high)` (**`$0.962`/task**, 24 turns, **0% fail**) or `(xhigh)` (**`$0.810`/task**, 23.5 turns, **0% fail**); avoid `max` (`$4.96`, 72% thinking bloat) | Same (`claude-opus-5.5 (high|xhigh)` strictly read-only, then implement UI code with `Hydrogen`/`Neon` or `GPT-6.2 Sol`) | `gpt-6-luna (max)`: 36.4% fail |

---

## 4. Two Concrete Config Bugs Found During This Audit

1. **`~/.software-factory/models.json` Artificially Shrinks `gemini-4-neon` & `gemini-4-carbon` Context Windows by 5x (`200,000` vs `1,048,576`)**:
   - `models.bundled.json` defines `github-copilot/gemini-4-neon` and `gemini-4-carbon` with `contextWindow: 1048576`, while `~/.software-factory/models.json` overrides both to `200000` (causing premature 68% auto-compaction at ~136k tokens!).
   - Also in `~/.software-factory/models.json`, `gpt-6.1-sol` overrides `cacheRead` to `$0.20/1M` whereas `models.bundled.json` sets both `gpt-6.1-sol` and `gpt-6.2-sol` `cacheRead` at `$0.10/1M`.
2. **Stale `gemini-4-carbon` Price in `models.bundled.json` (`$2/$10` vs Live `$4/$20`)**:
   - Both Artificial Analysis and GitHub Copilot's live docs price `Gemini 4 Carbon` in the `$4/$20` (`Powerful`) tier—making `gemini-4-neon (high|xhigh)` (`$3/$15`, higher `II=61.5`, higher `FrontierCode 2.0=44.4%`, 1.5x faster tok/s) strictly better value than `Carbon` for almost everything except adversarial second-family diversity.
