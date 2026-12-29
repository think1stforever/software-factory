---
name: root-cause-investigation
description: Domain-agnostic, evidence-first root-cause investigation and end-to-end diagnostic workflow across any technical stack (infrastructure, cloud, networks, databases, microservices, Kubernetes, data/ML pipelines, CI/CD, and frontends). Covers control groups, causal-chain tracing, active probing, alternate-telemetry triangulation, skeptical falsification, production-safe remediation, and real-load post-fix validation. Use when diagnosing why something broke, recurring outages, telemetry or data drops, latency/error spikes, flaky jobs, silent failures, or independently verifying a root cause and its fix.
---

# Root-Cause Investigation

Run disciplined, evidence-first investigations that move from symptom to verified causal mechanism, survive independent skeptical falsification, and carry through to production-safe remediation and real-load validation.

Load the bundled references on demand:
- Phases 1–4 & 6–7 playbooks, question bank, inverse signatures, triangulation fallbacks, and remediation/validation checklists: [references/diagnostic-playbook.md](references/diagnostic-playbook.md)
- Phase 5 independent skeptical verifier contract (pass directly to a fresh read-only verifier): [references/falsification-protocol.md](references/falsification-protocol.md)

## Core Principles & Anti-Patterns

- **Read-only until the mechanism is proven:** Never mutate production resources, configs, policies, or data during diagnosis unless the user explicitly authorizes remediation.
- **Follow the causal chain past the first plausible layer:** Treat the first visible error (metric stall, HTTP 4xx/5xx, timeout, alert) as a *symptom*, not the cause. Trace across process, network, queue, storage, and upstream-scheduler boundaries until you reach the physical mechanism.
- **Decompose distinct failure modes sharing one symptom:** Never lump unrelated failures under one root cause. Actively separate acute burst/load failures, chronic 24/7 dead entities, ingestion/quota drops, auth/credential mismatches, and tenant/ownership migrations.
- **Never stop at missing or broken logs:** If primary logs are empty, disabled, or misconfigured, record the observability gap as a remediation item and immediately triangulate via adjacent-hop counters, host/OS/NIC telemetry, packet/flow records, directionality elimination, or direct active probing.
- **Prefer direct active probing over passive inference when safe:** Passive telemetry often collapses distinct errors into one status code (e.g., "unreachable" or `0` rows). A single targeted read-only probe can immediately separate silent ingestion drops, auth mismatches, fast rejects, and true blackholes.
- **Watch for inverse signatures and quantized cliffs:** A *drop* in compute/CPU paired with a *jump* in latency proves I/O, network, or lock waiting — not compute saturation. Clustered latencies at exact multiples prove a retry/timeout cliff rather than smooth queuing.
- **Trust deployed runtime and git diffs over templates or verbal summaries:** Always compare live runtime configs, routes, and deployed artifacts against IaC/generator templates, and verify verbal/meeting summaries against exact code/git diffs before sharing with stakeholders.
- **Verify blast radius and downstream contracts before remediating:** Before changing any knob, prove whether it shifts or increases load on downstream targets or dependencies. Before adding a gate, filter, or flag, trace the entire write-to-read data pipeline to confirm the field is actually persisted and consumed downstream.
- **Validate under real trigger load, not just unit tests or quiet hours:** A fix for a burst, peak-load, or scheduled-job failure is unverified until it survives the actual trigger window and is compared against multi-week historical baselines (avg/p95/max) to separate resolved systemic issues from residual entity-specific faults.
- **Evidence hygiene:** Explicitly separate **Verified Facts** (directly observed), **Inferences**, and **Unverified Hypotheses**. Cite exact UTC windows, resource/entity IDs, `N`, numerator/denominator, and reproducible commands/queries. Never log or expose secrets.

## 7-Phase Investigation & Validation Loop

Execute Phases 1–3 in parallel across independent data planes whenever possible. Run Phase 5 *before* declaring root cause confirmed. Run Phases 6–7 whenever the task extends into remediation and verification.

| Phase | Objective | Proactive Questions to Ask Without Being Prompted |
|---|---|---|
| **1. Scope, Controls & Decomposition** | Rule out observer artifacts, fingerprint *who* fails, and split distinct failure modes. | Does an adjacent control group fail? Do raw source metrics match derived views? Same entities every window or rotating (Jaccard / recurrence)? Are shards, nodes, AZs, or partitions skewed? What continuous or categorical feature (`payload size`, `fan-out`, `tier`, `concurrency`) predicts failure? What is already failing 24/7 outside incident windows? |
| **2. Topology & Hop Telemetry** | Map the exact path and measure every hop under baseline vs. multiple incident windows. | What is every hop with exact resource IDs, regions, and addresses? Did compute *spike* or *drop* (I/O wait)? Are shared pools, neighbors, sockets/ports, queues, or gateways saturating? |
| **3. Triangulation, Probing & Drift** | Prove the exact driver and mechanism, even when primary logs are dark. | If primary logs have 0 rows, what adjacent counter, packet/flow log, host perf metric, or schedule triangulates the driver? What does a direct read-only probe return? Does live runtime config match its template/IaC? Do `timeout × retries` exceed outer deadlines? |
| **4. Impact Roster & Collateral** | Quantify 100% of affected entities and classify every sub-cohort cleanly. | How regularly does each affected entity fail across windows? For chronic 24/7 collateral defects, what exact capability/data is missing vs. intact, what shared attribute clusters them, and did a recent migration or auth change cause a sub-cohort? |
| **5. Skeptical Falsification Gate** | Independently try to *disprove* the preliminary root cause before calling it confirmed. | Across a wider span (14–30 days), when the driver shifts earlier/later or stays quiet, does the symptom follow? Are there sub-threshold dips on "clean" days? Does aggregate volume alone trigger it, or only a specific flow/burst shape? Do raw histograms show the predicted cliff? |
| **6. Safe Remediation & Synthesis** | Deliver a plain-English explanation, airtight proof, and surgical, contract-verified fixes. | Can the root cause be stated in 2–3 jargon-free sentences? Does the fix increase downstream load? Is every new flag/field wired end-to-end across repos? Is the rollback path verified against the real CI/CD pipeline? Is the diff minimal and aligned with repo conventions and PR descriptions? |
| **7. Real-Load Post-Fix Validation** | Prove the fix works under real trigger conditions and surface residual issues. | Did the fix survive the actual peak/scheduled trigger window? How do post-fix metrics compare against multi-week historical baselines (avg/p95/max)? Which entities recovered 100% vs. remain broken for entity-specific reasons? What observability gaps remain? |

## Multi-Agent Orchestration Pattern

- **Single data plane / quick check:** Execute inline.
- **Multi-plane investigation (`>= 2` data sources):** Fan out parallel read-only workers via `rlm.spawn_many`:
  - **Worker A — Pattern & Cohort Analyst:** control groups, raw vs. derived checks, overlap/recurrence stats, continuous/categorical predictors, exhaustive entity roster, chronic vs. acute split.
  - **Worker B — Topology & Hop Telemetry Analyst:** hop-by-hop baseline vs. incident metrics, inverse signatures, alternate-telemetry triangulation, packet/flow verification.
  - **Worker C — Config, Routing & Code Auditor:** live runtime configs, policies/routes, IaC/template vs. runtime drift, timeout/retry/quota math, end-to-end cross-repo data contracts.
  - **Worker D — Independent Skeptical Verifier** (spawned *after* preliminary root cause): fresh context, strictly read-only, uses a high-reasoning model, loads `references/falsification-protocol.md`, and actively attempts to falsify every claim.
- **Fan-in hygiene:** Have workers write large rosters, CSVs, or detailed logs to `tempfile.gettempdir()` (`/tmp` on macOS/Linux, `%TEMP%` on Windows — clean up after synthesis) or the user's requested deliverable directory, and return concise structured summaries.

## Verdict Taxonomy

Tag every major claim and the overall root cause with one of four verdicts:

- **`CONFIRMED`**: Mechanism verified end-to-end across multiple windows; negative controls and drift windows pass; counter-examples are explained; raw distributions, active probes, and live configs match the mechanism.
- **`PARTIALLY CONFIRMED / NUANCED`**: Core driver is real, but boundary conditions, workload/flow shape, sub-threshold effects, or config drift qualify the claim (state exact qualifiers).
- **`REFUTED`**: Evidence contradicts the claim (cite the exact falsifying metric, window, probe, or control).
- **`INCONCLUSIVE — BLOCKED BY ACCESS/DATA`**: Permitted **only** after all read-only triangulation and probing paths are exhausted; list attempted fallback sources and the exact missing permission or telemetry needed.

## Output & Reporting Contract

Structure every completed investigation in this order:

1. **Plain-English Root Cause + Overall Verdict** — 2–3 jargon-free sentences stating the cause-and-effect chain first.
2. **Verified Causal Chain & Evidence Matrix** — `Hop / Component | Metric / Artifact | Baseline | Incident | Proves / Rules Out`.
3. **Skeptical Falsification Summary** — Results of the independent verification pass (drift windows, negative controls, counter-examples, nuances caught).
4. **Decomposed Failure Modes & Collateral Findings** — Explicitly separate acute incident cohorts from chronic 24/7 defects, quota/cap drops, auth mismatches, and migrations; list exact missing vs. intact capabilities.
5. **Ranked Remediation & Safety Plan** — Ordered by impact (`Immediate Mitigation`, `Structural Fix`, `Observability Fix`), each tied to an exact file/resource ID, measured mechanism, load/blast-radius assessment, and verified rollback path.
6. **Complete Affected-Entity Roster & Post-Fix Validation (when applicable)** — Tiered summary counts inline (`Regular (Every Window)`, `Regular (Frequent)`, `Irregular (Intermittent)`, `Irregular (Rare)`, `Unaffected`), exporting full rosters (`> 20` entities) to disk; after remediation, include real-load baseline vs. post-fix comparison and residual entity-specific faults.
