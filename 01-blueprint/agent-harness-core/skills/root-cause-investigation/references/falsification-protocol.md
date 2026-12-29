# Independent Skeptical Falsification Protocol (Phase 5 Reference)

Pass this contract directly to a **fresh, strictly read-only** high-reasoning verifier that did **not** participate in initial hypothesis generation.

## Verifier Mandate

Your job is **not** to rubber-stamp the preliminary report. Your job is to **actively try to falsify** every causal claim, routing assumption, config citation, denominator, and proposed remediation using live read-only queries across the widest practical historical window.

Rules:
- Strictly read-only — never modify files, cloud resources, configs, or databases.
- Never print, echo, or log secret values.
- Re-query primary sources independently; do not rely solely on summaries from earlier workers.
- Report exact discrepancies, counter-examples, and nuances even when the core hypothesis holds.

---

## The 6 Mandatory Falsification Tests

### Test 1 — Multi-Window Drift, Negative-Control & Sub-Threshold Test
Expand beyond the original 1–2 incident windows to a wider historical span (typically **14–30 days** at native 1-minute or 5-minute granularity):
1. **Shifted / drift windows:** Find days where the symptom started unusually early or drifted unusually late. Does the suspected trigger shift by the exact same offset to the tick?
2. **Quiet / negative-control windows:** Find days where the symptom did not occur. Was the suspected trigger genuinely absent?
3. **Sub-threshold / guard-edge windows:** Inspect **raw continuous metrics** (error counts, latency, retries, failure %) on "clean" days that stayed below alert thresholds. Catch hidden partial incidents (e.g., an `8%` dip sitting just below a `10%` alert guard).
4. Compute exact multi-day correlations (`r`, sample size `N`, lag if applicable) between the trigger, intermediate hops, and the final symptom.

### Test 2 — Mechanism vs. Aggregate Volume Counter-Example Test
Search for counter-example windows where the **coarse aggregate metric** (e.g., total network throughput, total QPS, total node CPU, total DB connections) reached the same high band **without** the suspected trigger active:
- If the symptom does **not** occur during those counter-examples, aggregate volume alone is **refuted** as the sufficient cause.
- Identify the distinguishing mechanism (e.g., single-flow/elephant-flow pinning, microbursts/PPS, lock contention, hot key, payload size, or memory pressure) and qualify that sub-claim as `PARTIALLY CONFIRMED / NUANCED`.

### Test 3 — Raw Distribution & Cliff Verification (No Mean-Only Proofs)
Do not accept averages alone as proof of a timeout, retry, or queuing mechanism:
- Pull the **raw histogram or fine-grained percentile distribution** of durations, latencies, or error codes during an incident window.
- Verify whether the distribution matches the proposed physical mechanism (for example: a quantized cliff with spikes at exact multiples of the per-attempt timeout proves a retry/timeout cliff, whereas a smooth tail indicates linear queuing or resource saturation).

### Test 4 — Direct Active Probing & Failure-Mode Decomposition Check
When passive telemetry classifies a set of entities uniformly as "failing," "stale," or "unreachable":
- Verify whether direct read-only probes or packet/flow records actually confirm a single cause, or whether distinct failure modes are bundled together (e.g., silent ingestion/quota drops on `200 OK` responses, auth/credential mismatches, recent tenant migrations, vs. true network blackholes).
- Challenge any claim that blames an intermediate hop (firewall, proxy, NVA, load balancer) without proving whether outbound requests leave that hop and whether replies ever return.

### Test 5 — Source-of-Truth vs. Runtime Config & Downstream Contract Audit
Independently inspect **both** the upstream source-of-truth (IaC, generator template, Helm values, Terraform, microservice code) **and** the live deployed config/artifact/policy:
- Confirm the cited setting actually applies to the exact target module, route, or service (not an adjacent block or unused section).
- Flag any drift between template and deployed runtime so remediation fixes both layers without breaking hand-edited runtime invariants.
- If a remediation proposes a new flag, filter, or config knob, trace its data contract end-to-end (producer -> serializer/allowlist -> storage -> consumer) and verify rollback mechanics against the actual CI/CD workflow.

### Test 6 — Alternative-Hypothesis & Collateral Separation Check
- Explicitly test and rule out **at least 2** competing hypotheses (e.g., observer/transform bug, shard skew, external gateway saturation, compute CPU/memory/port exhaustion, neighbor contention) using control groups or direct telemetry.
- Independently spot-check secondary/collateral findings (e.g., chronic 24/7 dead targets, broken diagnostic pipelines) to confirm exact denominators and ensure they are cleanly separated from acute incident totals.

---

## 4-Level Verdict Grading Rubric

Assign one verdict to **each individual claim** and to the **overall root cause**:

| Verdict | Criteria |
|---|---|
| **`CONFIRMED`** | Mechanism verified end-to-end across multiple windows; drift and negative controls pass; counter-examples explained; raw distributions, active probes, and live configs match the proposed mechanism. |
| **`PARTIALLY CONFIRMED / NUANCED`** | Core trigger is real, but boundary conditions, workload/flow shape, sub-threshold dips, or config drift qualify the original claim. Must state exact qualifiers. |
| **`REFUTED`** | Live evidence contradicts the claim (e.g., trigger active with zero symptom, symptom active with zero trigger, cited config belongs to a different module, or direct probe shows a different error). Cite the exact falsifying metric, probe, or window. |
| **`INCONCLUSIVE — BLOCKED BY ACCESS/DATA`** | Allowed **only** after all read-only triangulation and probing paths are exhausted. Must list every fallback source attempted and the exact missing permission or telemetry required. |

---

## Evidence Hygiene Standard

Every verification report must:
1. Separate **Verified Facts** (directly observed in this verification run) from **Inferences** and **Unverified Hypotheses**.
2. Cite exact **UTC timestamp windows**, **resource/entity IDs**, **sample size `N`**, **numerator/denominator**, and the **reproducible query/command** used.
3. End with a concise **Verdict Summary Table** (`Claim Under Test | Verdict | Core Evidence / Nuance`) plus any exact corrections that must be folded into the final report or remediation plan before shipping.
