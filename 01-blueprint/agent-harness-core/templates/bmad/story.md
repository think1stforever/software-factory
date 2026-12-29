# Story: <Story Title>

- **Story ID:** `story-<slug>`
- **Task Slug:** `<task-slug>`
- **Work Item:** `AB#<id>`
- **Wave:** `Wave <N>`
- **Target Repo:** `<abs-repo-path>`
- **Executor Model:** `crud_fast`: `github-copilot/gemini-4-hydrogen` (`medium`) / `github-copilot/gpt-6.1-terra` (`high`); `complex_code`: `github-copilot/gemini-4-neon` (`high`) / `github-copilot/gpt-6.2-sol` (`high`)

## 1. Definition of Done & EARS Acceptance Criteria

- **DoD Mode & Status:** `explicit | vague` -> `locked` (refined before execution if vague)
- **Local Review Cap:** Max `2` parent REPL review rounds (`max_local_review_rounds = 2`)

1. **WHEN** <trigger/event>, **THE SYSTEM SHALL** <observable behavior>.
2. **IF** <error/edge condition>, **THEN THE SYSTEM SHALL** <safe fallback/response>.
3. **WHILE** <precondition/state>, **THE SYSTEM SHALL** <invariant>.

## 2. Active Bounded Task (`prov-dlc`)

| Field | Contract |
| :--- | :--- |
| **Allowed Paths** | `<path/a>`, `<path/b>` |
| **Forbidden Actions** | Do not edit outside Allowed Paths; 0 comments in code; no Apple CLT stubs; no secret reads/logging; no cloud sandboxes |
| **Worktree Requirement** | Required (`/tmp/sf-wt-...`) if `>= 2` parallel writers touch this repo |
| **Repair Limit** | Max `3` machine rework rounds (`max_local_review_rounds = 2` for ad-hoc parent REPL reviews) |

## 3. Deterministic Gates (`~/.local/bin/sf-gates`)

- [ ] `sf-gates zero-comments --repo-dir <dir>`
- [ ] `sf-gates pii-phi --repo-dir <dir>`
- [ ] `sf-gates static-suite --repo-dir <dir>`
- [ ] `sf-gates sql-contract` / `opal-contract` (if data-scoped)

## 4. Source Evidence Table

| Criterion # | Verification Command / Artifact | Commit SHA | Result (`passed | failed | blocked | not run`) |
| :--- | :--- | :--- | :--- |
| 1 | `<command or artifact path>` | `<sha>` | `not run` |

## 5. Mandatory Pluggable Independent Code Review Sign-Off

- **Config Source:** `${HARNESS_HOME}/sf-config.toml` (`[code_review]`)
- **Self-Review Forbidden:** Reviewer MUST be a fresh, strictly read-only agent distinct from the executor.
- **Reviewer Model & Thinking:** `<resolved model / thinking>`
- **Reviewed Target (SHA / Files):** `<sha or file list>`
- **Verdict:** `PENDING | APPROVED | CHANGES_REQUESTED`
- **Blocking Findings Count:** `0`
