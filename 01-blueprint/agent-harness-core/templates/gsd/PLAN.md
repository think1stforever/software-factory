# GSD Execution Plan: <Task Title>

- **Task Slug:** `<task-slug>`
- **Framework / Lane:** `[Framework: GSD — Phase]`
- **Work Items:** `AB#<id>`
- **Pluggable Reviewer Target:** `${HARNESS_HOME}/sf-config.toml` (`scope=<story|wave|pre_merge_pr>`, `domain=<default|sql_and_snowflake|security_and_iac|ui_and_frontend>`)

## 1. Objective & EARS Criteria
1. **WHEN** <trigger>, **THE SYSTEM SHALL** <outcome>.
2. **IF** <edge condition>, **THEN THE SYSTEM SHALL** <safe handling>.

## 2. Active Bounded Task Paths

| Wave | Story / Unit | Repo | Allowed Paths | Parallel Worktree? |
| :--- | :--- | :--- | :--- | :--- |
| `Wave 1` | `<unit-1>` | `<repo>` | `<paths>` | `no | yes (/tmp/sf-wt-...)` |
| `Wave 2` | `<unit-2>` | `<repo>` | `<paths>` | `yes (/tmp/sf-wt-...)` |

## 3. Verification Commands (`~/.local/bin/sf-gates`)
- `~/.local/bin/sf-gates zero-comments --repo-dir <repo> --artifact-dir <PLAN_DIR>/artifacts`
- `~/.local/bin/sf-gates pii-phi --repo-dir <repo> --artifact-dir <PLAN_DIR>/artifacts`
- `~/.local/bin/sf-gates static-suite --repo-dir <repo> --artifact-dir <PLAN_DIR>/artifacts`

## 4. Mandatory Independent Code Review Gate
- Resolve reviewer via `${HARNESS_HOME}/sf-config.toml` (`forbid_self_review = true`).
- Spawn fresh strictly read-only reviewer using `${HARNESS_HOME}/templates/reviews/code-review-prompt.md`.
- Do not mark wave/task complete until `verdict == "APPROVED"` and `sf_gates` all pass.
