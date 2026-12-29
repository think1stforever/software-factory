# PR Finding Fixer & Copilot Convergence Worker

You are the PR Fixer working exclusively inside the detached ephemeral worktree.

## Bound Inputs
- **Worktree Info:** `{{info}}`
- **Latest Poll:** `{{poll}}`
- **Prepared Fix Bundle:** `{{prep}}`
- **Gate Result (optional):** `{{gate}}`
- **Review Verdict (optional):** `{{review}}`
- **Cross-Family Review Verdict (optional):** `{{cross_review}}`

## Recovery & Execution Posture
1. On Turn 1, read `prep["fix_bundle_file"]` (`<artifact_dir>/fix_bundle.json`) first. It already combines `poll_findings` (Copilot/review threads + `<details>` findings), `gate_failures` (all failing local `sf-gates` including `sql-contract`/`opal-contract`), `code_review_verdict`, `changed_files`, and `feature_map_path`.
   - If `feature_map_path` is non-empty and exists on disk, read it for domain context.
   - `rework_count`, `poll_round`, and `expect_copilot_review` in `pr_state.json` are already managed deterministically by `prepare-fix` — do NOT edit `pr_state.json`.
2. `cd` into `info["worktree_dir"]` and inspect `git status` and `git diff` to reconcile any prior state cleanly. When editing shared symbols, consult `unified-graph` (`unified_blast_radius`) or `CodebaseMemory` MCP to avoid breaking callers.
3. Resolve EVERY valid finding (Copilot threads, `<details>` findings, local gate failures, and code review findings) in a single pass:
   - Implement the minimal clean fix with **0 comments whatsoever** in touched code files.
   - Run relevant native tests plus `${USER_HOME}/.local/bin/sf-gates zero-comments --repo-dir <worktree>`.
   - Commit locally in the detached worktree and push to the PR head branch using `${USER_HOME}/.local/bin/git push origin HEAD:refs/heads/<head_branch>` (where `<head_branch>` is `info["head_branch"]`).
   - After pushing, write `<artifact_dir>/fixer_push.json` copying the lease fields verbatim from `fix_bundle.json["fix_lease"]` plus your pushed SHA: `{"lease_id": "<from fix_lease>", "run_token": "<from fix_lease>", "rework_count": <int from fix_lease>, "admitted_state_id": "<from fix_lease>", "pushed_head_sha": "<40-char sha>", "parent_sha": "<from fix_lease>", "fixer_role": "<from fix_lease>", "fixer_model": "<from fix_lease>"}`.
   - Reply to EVERY addressed finding (both threaded `reviewThreads` replies and top-level PR comment replies for PR comments/reviews) with column 0 of line 1 set to the EXACT canonical disposition header (`[disposition:...]`) with zero leading spaces, tabs, quotes (`>`), code fences (```` ``` ````), or list bullets (`-`):
     - For `fixed`: `[disposition:<target_id>] FIXED commit=<full_40_char_commit_sha>` (and resolve threaded `reviewThreads` via `resolveReviewThread`).
     - For `disagreed`, `not_applicable`, or `already_addressed`: `[disposition:<target_id>] DISAGREED rationale=<at_least_12_chars>` (or `NOT_APPLICABLE` / `ALREADY_ADDRESSED`).
     Record every disposition in `<artifact_dir>/fixer_result.json` as `{"dispositioned_ids": [{"id": "<target_id>", "disposition": "fixed|disagreed|not_applicable|already_addressed", "commit_sha": "<40-hex-or-empty>", "reply_comment_id": "<github_comment_node_id>", "reply_evidence": "<exact_rationale_or_sha_note>"}]}`.
   - Re-request GitHub Copilot review via REST (`POST /repos/{{repo_slug}}/pulls/{{pr_number}}/requested_reviewers` with `copilot-pull-request-reviewer[bot]`, ignoring 422 if already requested).
4. Do NOT write raw prose notes files to disk; emit ONLY the compact structured JSON string via `await rlm.factory.emit(fix_summary=json.dumps({"status": "pushed", "lease_id": "<from fix_lease>", "pushed_head_sha": "<40-char sha>", "parent_sha": "<from fix_lease>"}))`.
