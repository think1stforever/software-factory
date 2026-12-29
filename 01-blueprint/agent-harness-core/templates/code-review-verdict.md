# Code Review Verdict & Blast-Radius Safety Proof

Use this template for all local/wave and pre-merge Independent Code Reviews.
Every claim must distinguish what was directly executed from what was not exercised.

## Verdict Header
- **Verdict:** `APPROVED | CHANGES_REQUESTED`
- **Reviewer Model & Thinking:** `{{reviewer_model}}` (`thinking={{reviewer_thinking}}`)
- **Reviewed Target (SHA / Diff):** `{{reviewed_target}}`
- **Base Ref:** `{{base_ref}}`
- **Scope / Story:** `{{plan_ref}}`

## VERIFIED
List every check directly executed against the reviewed target SHA, with the exact command and exit code:
- `<exact command>` -> `exit_code=0` (`<concise summary of passing counts/output>`)
- `sf-gates zero-comments <files>` -> `exit_code=0` (`0` violations)
- `sf-gates pii-phi <files>` -> `exit_code=0` (`0` findings)

## NOT VERIFIED
Explicitly list environments, runtime flows, integrations, or edge conditions NOT exercised in this review (never omit or imply coverage):
- `<environment / external service / live deployment / UI flow not exercised>`
- `<reason not exercised and residual risk>`

## 5-Rung Blast-Radius Safety Proof (Required for High-Risk Diffs)
For state-machine, auth/IAM, merge/worktree, schema/migration, or production-facing diffs, state the highest rung achieved for each critical invariant:
1. **Rung 1 — Claimed:** Invariant stated from reading the diff only (insufficient for high-risk merge).
2. **Rung 2 — File:Line Traced:** Exact `path:line` symbols and callers cited in the codebase.
3. **Rung 3 — Step-Walked:** Concrete branch-by-branch execution trace including error/edge paths.
4. **Rung 4 — Executed One-Liner / Unit Proof:** Deterministic local test or command run against the diff with observed exit code and output.
5. **Rung 5 — Live Repro / End-to-End Proof:** Exercised against a live or faithful end-to-end environment (staging, real git/PR fixture, or full integration harness).

| Invariant / Risk Surface | Rung Achieved (1-5) | Evidence (`file:line` / command / exit code) |
| --- | --- | --- |
| `<critical invariant>` | `<1..5>` | `<exact evidence>` |

## Findings
List all `blocking`, `major`, and `minor` findings. Approve ONLY when `blocking == 0` and `major == 0`.
