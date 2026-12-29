# Architecture Spine: <Task / Initiative Title>

- **Task Slug:** `<task-slug>`
- **Framework Lane:** `[Framework: BMAD — Fast | Epic]`
- **Work Items:** `AB#<id>`
- **Target Repositories:** `<repo-1>`, `<repo-2>`
- **Owner / Session:** `<session-id>`

## 1. Problem Statement & Business Outcome

- **Goal:** <1-2 sentences describing user-visible outcome>
- **Non-Goals:** <explicit exclusions to prevent scope creep>
- **Start / End Outcome Targets:** <latency, accuracy, row-count parity, error-rate bounds>

## 2. System Boundaries & Blast Radius (`CodebaseMemory` MCP)

| Component / Service | Repo Path | Upstream Dependencies | Downstream Callers (`CodebaseMemory`) | Change Type |
| :--- | :--- | :--- | :--- | :--- |
| `<component>` | `<path>` | `<deps>` | `<callers>` | `create | modify | contract-only` |

## 3. Data, Snowflake & Observe Contracts

- **Snowflake Isolation Tier:** `Tier 1 (TEMPORARY TABLE)` | `Tier 2 (TRANSIENT/CLONE + cleanup)` | `Tier 3 (Read-only CTE parity)`
- **Auth Invariant:** PAT-only (`WAREHOUSE_PAT` / `PROGRAMMATIC_ACCESS_TOKEN`, zero SSO/browser auth, least-privilege role, minimize `ACCOUNTADMIN`).
- **Grain & Timezone Contract:** Primary key `<pk>`, timezone `America/Los_Angeles` vs. `UTC` boundary rule, null-rate threshold.
- **Observe OPAL Contract:** Dataset `<name>`, align/timechart bin alignment, non-empty window assertion.
- **PII / PHI Hygiene:** All extracts scrubbed via `sf-gates pii-phi --scrub` before persisting to `PLAN_DIR` or wiki inbox.

## 4. Security, RBAC & Operational Constraints

- **Execution Boundary:** 100% local execution on your local machine (zero cloud coding agents/sandboxes).
- **RBAC / Least Privilege:** <roles, namespaces, IAM/Terraform scope>
- **Failure & Rollback Plan:** <how to revert safely without leaving orphan tables/tasks/worktrees>

## 5. Active Bounded Task Boundaries (Cross-Story Invariants)

| Story ID | Repo | Allowed Paths (Exclusive) | Forbidden Actions | Wave |
| :--- | :--- | :--- | :--- | :--- |
| `story-01` | `<repo>` | `<paths>` | <no prod deploy, no secrets, no comments> | `Wave 1` |

## 6. Plan-Check Sign-Off

- [ ] EARS criteria testable and unambiguous
- [ ] Zero overlapping allowed paths across parallel wave stories
- [ ] Pluggable reviewer resolved from `${HARNESS_HOME}/sf-config.toml`
