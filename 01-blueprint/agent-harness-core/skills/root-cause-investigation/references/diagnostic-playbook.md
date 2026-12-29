# Diagnostic & Validation Playbook (Phases 1–4 & 6–7 Reference)

Load this reference when you need expanded diagnostic questions, failure-mode decomposition recipes, inverse-signature interpretation, alternate-telemetry triangulation paths, deterministic entity-tiering schemas, or production-safe remediation and post-fix validation checklists.

---

## 1. Expanded Domain-Agnostic Question Bank

### Phase 1 — Scope, Controls & Failure-Mode Decomposition
- **Observer vs. target fault:** Is an adjacent sibling cohort (different collector, service, region, tenant, or pipeline) healthy during the exact same window? Do raw source metrics match derived rollups, alerts, and dashboards?
- **Population & overlap:** Out of total active population `N`, how many entities fail per window? Across `K` incident windows, what is the pairwise Jaccard similarity? What share fails on `K/K` windows (fixed core) vs. `1–2/K` windows (rotating fringe)?
- **Confounder elimination:** Are failures skewed by shard, pod, node, AZ/region, subnet, customer tier, or partition key — or distributed uniformly?
- **Predictor extraction:** Which continuous features (`payload size`, `row/sample count`, `fan-out`, `query complexity`, `concurrency`, `connection count`) or categorical features (`model`, `SKU`, `runtime version`, `route group`, `tenant`) correlate most strongly (`r`, quintile failure rates) with failure?
- **Multi-cause decomposition:** Do multiple distinct failure modes share the same top-level symptom? Split out:
  1. Acute burst / peak-load timeouts or contention.
  2. Chronic 24/7 dead or unreachable entities.
  3. Silent ingestion/quota/limit drops (target succeeded, consumer discarded it).
  4. Authentication, credential, or authorization mismatches.
  5. Recent tenant, ownership, or configuration migrations.

### Phase 2 — End-to-End Topology & Hop-by-Hop Telemetry
- **Exact topology:** List every hop from producer to consumer with exact resource IDs, accounts/subscriptions, clusters, regions, networks/addresses, worker/replica counts, and shared plans/pools.
- **Multi-window comparison:** Compare a clean baseline window against **at least 2** separate incident windows at every hop.
- **Shared-infrastructure contention:** Check co-located workloads sharing the same host, compute plan, database instance, NAT/egress gateway, firewall/proxy, or message broker. Check outbound sockets, ephemeral/SNAT ports, `TimeWait`, thread/connection pools, and queue depth.

### Phase 3 — Triangulation, Active Probing & Config/Drift Audit
- **Direct active probing (when safe & read-only):** If passive dashboards only show "missing" or "failed," execute a bounded direct probe against representative failing entities to inspect the exact response code, error message, latency, and payload size.
- **Timeout, retry & quota math:** Check every per-attempt timeout, retry count, backoff, outer request/scrape deadline, and ingestion cap (`sample_limit`, `target_limit`, batch size, rate limit) along the chain. Does `1–2` retries × per-attempt timeout exceed the caller's hard deadline? Remember that a multi-step walk or paginated fetch can exceed `timeout × retries` if multiple sequential sub-requests retry.
- **Template vs. runtime drift:** Compare upstream source-of-truth templates (IaC, Helm values, config generators, Terraform) against the actual deployed runtime artifact. Flag any manual edits or drift so remediation neither overlooks runtime state nor clobbers intentional hand-edits.
- **Policy, routing & SKU traps:** Check firewall/proxy rules (e.g., allow-all rules funneling unrelated bulk traffic), route tables/BGP propagation, SKU vs. policy tier mismatches, and diagnostic/logging sink modes silently dropping records.

### Phase 4 — Impact Roster & Collateral Triage
- **Complete classification:** Classify 100% of active entities with reproducible SQL/Python criteria rather than anecdotal examples.
- **Collateral 24/7 defects:** Filter for entities failing *outside* incident windows. Answer:
  1. What exact telemetry streams, features, or business outputs are missing vs. still intact?
  2. What shared attribute (`subnet/CIDR`, `tenant`, `version`, `account`, `region`, `migration date`) clusters each sub-cohort?
  3. Are dead targets adding continuous timeout/retry drag on shared workers?

---

## 2. Cross-Domain Telemetry & Inverse-Signature Table

Do not look only for metrics that *spike*. Often the clearest proof is an **inverse signature**, a **quantized distribution**, or a **directionality split**.

| Observed Telemetry Signature | What It Proves | What It Rules Out |
|---|---|---|
| **Worker CPU / compute time *drops* while response time jumps `2×+`** | Workers/threads/goroutines are **I/O-blocked** waiting on network replies, DB locks, queues, or downstream APIs. | Local worker CPU saturation. |
| **Latency clusters at exact multiples (e.g., gap in `30–60s`, spikes at `60–90s` and `120s`)** | **Retry/timeout cliff** — discrete drops or downstream timeouts multiplied by per-attempt timeout hitting an outer deadline. | Smooth linear queuing slowdown. |
| **All shards/pods/replicas fail at identical rates while pod CPU/mem are low** | Bottleneck is **downstream or upstream of the sharded layer** (shared exporter, proxy, firewall, DB, gateway, external API). | Single-shard hot-spotting or pod resource starvation. |
| **Shared hub/proxy throughput surges `4×` while external/edge gateway stays flat and NAT/SNAT = `0%`** | **Internal East-West traffic** between co-located services, not external North-South ingress/egress. | External WAN/internet saturation or outbound NAT exhaustion. |
| **Direct probe returns `200 OK` with large payload, yet downstream store has `0` rows** | **Consumer-side ingestion cap, schema drop, or parser rejection** (e.g., `sample_limit`, payload size cap, unmapped field). | Network unreachability or target outage. |
| **Raw source shows `0` samples / timeout while derived view shows `NULL` / `UNSCORED` (not degraded)** | **Collection or pipeline blackout**, not real service degradation (provided control groups and direct checks are healthy). | False-positive service outage. |

---

## 3. Alternate-Telemetry Triangulation Matrix (When Primary Logs Are Dark)

When primary logs (flow logs, firewall logs, app logs, audit logs) are missing, disabled, or misconfigured, **never stop**. Record the logging gap and pivot immediately:

| Missing Primary Source | Immediate Read-Only Triangulation Pivots |
|---|---|
| **Firewall / proxy / network flow logs (`0` rows)** | 1. Compare **external gateway throughput** vs. internal hub/proxy throughput to isolate North-South vs. East-West.<br>2. Query **host/OS NIC perf counters** across the region/cluster during incident vs. baseline to pinpoint the exact host spiking in lockstep.<br>3. Check **adjacent packet/IPFIX/edge-circuit flow logs**, storage/DB I/O logs, and route tables to confirm path direction and whether replies ever return. |
| **Application / service logs (`[]` or logging disabled)** | 1. Use **platform/host metrics** (CPU time, response time, HTTP `2xx`/`4xx`/`5xx` including client-cancelled `499`s, outbound sockets/SNAT).<br>2. Inspect **caller-side client/scrape metrics** (request duration histograms, retry counters, status codes).<br>3. Run a **bounded read-only direct probe** and inspect source repo configs & deployed manifests directly. |
| **Dynamic routing / control-plane state (`Permission Denied`)** | 1. Inspect **static route tables, UDRs, policies, and ACLs** on both ends.<br>2. Use **flow/packet metadata** (next-hop IPs, byte counts, outbound-only vs. bidirectional flows) to prove where packets leave and whether replies return.<br>3. Cluster unreachable entities by prefix, tenant, or migration date to narrow the break. |
| **Distributed / APM traces unavailable** | 1. Correlate **fine-grained time series** (1m–5m) across candidate workloads over 14+ days (shifted windows + quiet windows).<br>2. Inspect **process CPU + disk/network I/O** and scheduled batch/cron/ETL windows on candidate hosts. |

---

## 4. Deterministic Entity-Tiering Schema (Phase 4)

When classifying recurring impact across `K` incident windows, define explicit, mutually exclusive tiers backed by exact counts:

| Tier | Generic Rule (Adapt Thresholds to Domain) |
|---|---|
| **`Regular (Every Window)`** | Fails in `100%` (`K/K`) of incident windows AND hits severe/sustained threshold in `>= 80%` of windows. |
| **`Regular (Frequent)`** | Fails in `>= 65%` of incident windows (not meeting the Every-Window severe bar). |
| **`Irregular (Intermittent)`** | Fails in `25%–64%` of incident windows. |
| **`Irregular (Rare)`** | Fails in `1%–24%` (`1–2`) of incident windows. |
| **`Unaffected`** | Fails in `0/K` incident windows. |

Sort exported rosters (`> 20` entities) from most-regular to least-regular, and always include the exact query/filter definition and population denominator `N`.

---

## 5. Production-Safe Remediation & Cross-Repo Hygiene (Phase 6)

Before shipping any fix derived from an investigation, verify every item in this checklist:

1. **Downstream load & blast-radius proof:** Explicitly calculate whether changing timeouts, retries, intervals, batch sizes, or limits increases or shifts load on downstream targets or shared dependencies. Document exact **before vs. after** values (cadence, payload/work per call, retry count, failure duration).
2. **End-to-end write-to-read contract verification:** Before adding a feature flag, filter, or gate, trace the field through **every** intermediate service, serializer, schema allowlist, database write, and downstream reader. Never ship a gate whose backing field is silently dropped or unpersisted downstream.
3. **Automation & guardrails:** If a change feeds an automated/auto-merged target or config pipeline, prefer explicit reviewed configuration over heuristic auto-exclusion, and add safety guards (e.g., abort if entity count drops by `> 10%`) plus observability counters.
4. **Verified rollback mechanics:** Inspect the actual CI/CD deployment workflow — never assume a workflow supports deploying an arbitrary commit SHA or pauses for manual approval. Document the exact verified rollback procedure (e.g., revert commit + workflow dispatch).
5. **Minimal surgical diff & repo conventions:** On surgical fixes to existing codebases, preserve existing codebase conventions and unrelated comments/formatting rather than mixing cleanup refactors with behavioral fixes. Keep PR descriptions and documentation strictly synchronized with actual code behavior (including exact precedence rules and API call counts).
6. **Verify verbal/meeting summaries against git diffs:** Before publishing stakeholder safety docs or change summaries, cross-check every parameter name, unit, and number against the actual merged git diff (e.g., do not confuse an ingestion `sample_limit` with a network packet limit, or a `5s` timeout with `10s`).

---

## 6. Real-Load Post-Fix Validation Checklist (Phase 7)

Unit tests and quiet-hour smoke checks are necessary but **never sufficient** to close a burst, concurrency, or scheduled-load incident:

1. **Survive the real trigger window:** Monitor the system through the actual peak load, scheduled batch/ETL window, or traffic shape that originally triggered the incident.
2. **Compare against multi-week historical baselines:** Measure post-fix `avg`, `p95`, `max`, and threshold-breach bucket counts against the longest practical pre-fix baseline (e.g., 14–90 days) for both the trigger window and normal baseline hours.
3. **Separate resolved systemic impact from residual entity-specific faults:** Count how many previously failing entities recovered `100%` vs. which small subset still fails post-fix (revealing true local/entity-specific issues that were previously masked by the systemic outage).
4. **Confirm collateral recoveries individually:** Verify that each non-systemic fix (e.g., raising an ingestion cap for a specific high-cardinality entity) actually produced clean end-to-end data for that entity.
5. **Audit remaining observability gaps:** Confirm whether application, HTTP, or flow logs are enabled and retained so future incidents do not require blind triangulation; file concrete remediation items for any dark log pipelines.
