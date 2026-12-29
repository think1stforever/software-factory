from __future__ import annotations

import json
import re
import subprocess
from pathlib import Path
from typing import Any

from sf_gates.common import resolve_tool_bin, run_cmd
from sf_gates.decision_model import run_decision_triage
from sf_gates.ontology import build_copilot_convergence_contract

GH_BIN = resolve_tool_bin("gh")
GIT_BIN = resolve_tool_bin("git")

REPO_SLUG_RE = re.compile(r"\A[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+\Z")
GIT_REF_RE = re.compile(r"\A[0-9A-Za-z._/@^{}~-]+\Z")
ANSI_OSC_RE = re.compile(r"\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)")
ANSI_CSI_RE = re.compile(r"\x1b\[[0-9;?]*[ -/]*[@-~]")
ANSI_C1_CSI_RE = re.compile(r"\x9b[0-9;?]*[ -/]*[@-~]")
ANSI_ESC_RE = re.compile(r"\x1b[@-Z\\-_]")
CTRL_CHAR_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0d\x0e-\x1f\x7f\x80-\x9f]")
DETAILS_RE = re.compile(r"<details\b[^>]*>(.*?)</details>", re.IGNORECASE | re.DOTALL)
COMMIT_DISPOSITION_RE = re.compile(
    r"\b(?:fixed\s+in(?:\s+commit)?|resolved\s+in(?:\s+commit)?|addressed\s+in(?:\s+commit)?|commit)\s+([0-9a-f]{7,40})\b",
    re.IGNORECASE,
)
REBUTTAL_PREFIX_RE = re.compile(
    r"^(?:rebuttal|rationale|not\s+applicable)\s*:\s*(.+)$",
    re.IGNORECASE,
)
NEGATED_OR_DEFERRED_RE = re.compile(
    r"\b(?:no\s+evidence|not\s+addressed|next\s+sprint|will\s+fix\s+later|follow[-\s]?up\s+pr)\b",
    re.IGNORECASE,
)

COPILOT_REVIEWER_LOGINS = frozenset(
    {
        "copilot-pull-request-reviewer",
        "copilot-pull-request-reviewer[bot]",
        "github-copilot[bot]",
    }
)
ELIGIBLE_REVIEW_STATES = frozenset({"COMMENTED", "APPROVED", "CHANGES_REQUESTED"})
MAX_PAGINATION_PAGES = 20

PR_QUERY = """
query(
  $owner: String!,
  $name: String!,
  $number: Int!,
  $threadsCursor: String,
  $reviewsCursor: String,
  $commentsCursor: String
) {
  repository(owner: $owner, name: $name) {
    pullRequest(number: $number) {
      title
      headRefName
      headRefOid
      baseRefOid
      isCrossRepository
      mergeCommit { oid }
      mergeStateStatus
      reviewDecision
      commits(last: 1) {
        nodes {
          commit {
            oid
            committedDate
            statusCheckRollup {
              state
            }
          }
        }
      }
      reviews(first: 100, after: $reviewsCursor) {
        pageInfo {
          hasNextPage
          endCursor
        }
        nodes {
          author { login }
          state
          body
          submittedAt
          commit { oid }
        }
      }
      comments(first: 100, after: $commentsCursor) {
        pageInfo {
          hasNextPage
          endCursor
        }
        nodes {
          author { login }
          body
          createdAt
        }
      }
      reviewThreads(first: 100, after: $threadsCursor) {
        pageInfo {
          hasNextPage
          endCursor
        }
        nodes {
          id
          isResolved
          isOutdated
          path
          line
          comments(first: 100) {
            pageInfo {
              hasNextPage
              endCursor
            }
            nodes {
              author { login }
              body
              createdAt
            }
          }
        }
      }
    }
  }
}
"""


def sanitize_untrusted_pr_text(text: str | None) -> str:
    if text is None:
        return ""
    raw = str(text)
    cleaned = ANSI_OSC_RE.sub("", raw)
    cleaned = ANSI_CSI_RE.sub("", cleaned)
    cleaned = ANSI_C1_CSI_RE.sub("", cleaned)
    cleaned = ANSI_ESC_RE.sub("", cleaned)
    cleaned = CTRL_CHAR_RE.sub("", cleaned)
    return cleaned


def _extract_details_blocks(body: str) -> list[str]:
    sanitized = sanitize_untrusted_pr_text(body)
    if not sanitized:
        return []
    blocks: list[str] = []
    for m in DETAILS_RE.finditer(sanitized):
        cleaned = re.sub(r"<[^>]+>", " ", m.group(1))
        collapsed = " ".join(cleaned.split())
        if collapsed:
            blocks.append(collapsed[:160])
    return blocks


def _normalize_login(login: str | None) -> str:
    if not isinstance(login, str):
        return ""
    cleaned = login.strip().lower()
    if cleaned.startswith("/app/"):
        cleaned = cleaned[5:]
    elif cleaned.startswith("app/"):
        cleaned = cleaned[4:]
    return cleaned


def _is_copilot_login(login: str | None) -> bool:
    return _normalize_login(login) in COPILOT_REVIEWER_LOGINS


def _collect_known_commit_oids(pr: dict[str, Any], head_oid: str) -> set[str]:
    oids: set[str] = set()
    if head_oid and re.fullmatch(r"[0-9a-fA-F]{7,40}", head_oid):
        oids.add(head_oid.lower())
    for node in pr.get("commits", {}).get("nodes", []):
        oid = str((node.get("commit") or {}).get("oid") or "")
        if oid and re.fullmatch(r"[0-9a-fA-F]{7,40}", oid):
            oids.add(oid.lower())
    return oids


def _is_valid_disposition_body(body: str, known_commit_oids: set[str]) -> bool:
    collapsed = " ".join(str(body or "").split()).strip()
    if not collapsed or NEGATED_OR_DEFERRED_RE.search(collapsed):
        return False
    for match in COMMIT_DISPOSITION_RE.finditer(collapsed):
        token = match.group(1).lower()
        if not known_commit_oids:
            return True
        if any(oid.startswith(token) or token.startswith(oid) for oid in known_commit_oids):
            return True
    rebuttal_match = REBUTTAL_PREFIX_RE.match(collapsed)
    if rebuttal_match and len(rebuttal_match.group(1).strip()) >= 24:
        return True
    return False


def _is_addressing_top_level_reply(
    body: str,
    author: str | None = None,
    known_commit_oids: set[str] | None = None,
) -> bool:
    if _is_copilot_login(author):
        return False
    return _is_valid_disposition_body(body, known_commit_oids or set())


def _has_positive_thread_disposition(
    replies: list[dict[str, Any]],
    known_commit_oids: set[str] | None = None,
) -> bool:
    oids = known_commit_oids or set()
    for reply in replies:
        author = (reply.get("author") or {}).get("login")
        if _is_copilot_login(author):
            continue
        if _is_valid_disposition_body(str(reply.get("body") or ""), oids):
            return True
    return False


def _evaluate_pr_payload(
    pr: dict[str, Any],
    all_threads: list[dict[str, Any]],
    all_reviews: list[dict[str, Any]],
    all_comments: list[dict[str, Any]],
    *,
    repo: str = "unknown/unknown",
    pr_number: int = 1,
    require_copilot_head: bool = False,
    incomplete_pagination: bool = False,
    allow_fork_prs: bool = False,
) -> dict[str, Any]:
    head_ref_name = sanitize_untrusted_pr_text(pr.get("headRefName"))
    head_oid = str(pr.get("headRefOid") or "")
    base_oid = str(pr.get("baseRefOid") or "")
    merge_commit_oid = str((pr.get("mergeCommit") or {}).get("oid") or "")
    title = sanitize_untrusted_pr_text(pr.get("title"))
    is_cross_repository = bool(pr.get("isCrossRepository", False))
    merge_state = str(pr.get("mergeStateStatus") or "UNKNOWN")
    review_decision = pr.get("reviewDecision")

    ci_state = "UNKNOWN"
    head_committed_date = ""
    commit_nodes = pr.get("commits", {}).get("nodes", [])
    known_commit_oids = _collect_known_commit_oids(pr, head_oid)
    if commit_nodes:
        latest_commit = commit_nodes[-1].get("commit", {})
        head_committed_date = str(latest_commit.get("committedDate") or "")
        rollup = latest_commit.get("statusCheckRollup")
        if rollup and rollup.get("state"):
            ci_state = str(rollup["state"])

    unresolved: list[dict[str, Any]] = []
    unresolved_copilot_count = 0
    invalid_resolved_dispositions_count = 0
    thread_comments_truncated = False
    for thread in all_threads:
        t_comments_conn = thread.get("comments") or {}
        if bool((t_comments_conn.get("pageInfo") or {}).get("hasNextPage", False)):
            thread_comments_truncated = True
        t_comments = t_comments_conn.get("nodes", [])
        raw_first_author = (t_comments[0].get("author") or {}).get("login") if t_comments else None
        first_author = sanitize_untrusted_pr_text(raw_first_author) if raw_first_author is not None else None
        first_body = sanitize_untrusted_pr_text(t_comments[0].get("body", ""))[:100] if t_comments else ""
        is_copilot_thread = _is_copilot_login(first_author)
        if not thread.get("isResolved", False):
            if is_copilot_thread:
                unresolved_copilot_count += 1
            unresolved.append(
                {
                    "id": thread.get("id"),
                    "path": sanitize_untrusted_pr_text(thread.get("path")) if thread.get("path") is not None else None,
                    "line": thread.get("line"),
                    "author": first_author,
                    "preview": " ".join(first_body.split()),
                }
            )
        elif is_copilot_thread:
            if not _has_positive_thread_disposition(t_comments[1:], known_commit_oids):
                invalid_resolved_dispositions_count += 1

    copilot_reviewed_head = False
    details_findings: list[dict[str, Any]] = []
    head_details_findings_count = 0
    latest_head_review_state_by_author: dict[str, str] = {}

    for rev in all_reviews:
        raw_author = (rev.get("author") or {}).get("login")
        author_login = sanitize_untrusted_pr_text(raw_author) if raw_author is not None else None
        norm_author = _normalize_login(author_login)
        rev_commit = (rev.get("commit") or {}).get("oid")
        rev_state = str(rev.get("state") or "").upper()
        is_head_review = bool(head_oid and rev_commit == head_oid)

        if is_head_review and norm_author:
            prior_state = latest_head_review_state_by_author.get(norm_author)
            if rev_state == "CHANGES_REQUESTED":
                latest_head_review_state_by_author[norm_author] = "CHANGES_REQUESTED"
            elif rev_state == "APPROVED":
                latest_head_review_state_by_author[norm_author] = "APPROVED"
            elif rev_state == "DISMISSED" and prior_state != "CHANGES_REQUESTED":
                latest_head_review_state_by_author[norm_author] = "DISMISSED"

        if _is_copilot_login(author_login) and is_head_review and rev_state in ELIGIBLE_REVIEW_STATES:
            copilot_reviewed_head = True

        for snippet in _extract_details_blocks(str(rev.get("body") or "")):
            if is_head_review and rev_state in ELIGIBLE_REVIEW_STATES:
                head_details_findings_count += 1
            details_findings.append(
                {
                    "source": "review",
                    "author": author_login,
                    "commit_oid": rev_commit,
                    "state": rev_state,
                    "preview": snippet,
                }
            )

    head_changes_requested_count = sum(
        1 for st in latest_head_review_state_by_author.values() if st == "CHANGES_REQUESTED"
    )

    unaddressed_top_level_copilot_comments_count = 0
    for idx, cmt in enumerate(all_comments):
        raw_author = (cmt.get("author") or {}).get("login")
        author_login = sanitize_untrusted_pr_text(raw_author) if raw_author is not None else None
        body = sanitize_untrusted_pr_text(cmt.get("body") or "")
        created_at = str(cmt.get("createdAt") or "")
        is_copilot_cmt = _is_copilot_login(author_login)
        is_addressed = False
        if is_copilot_cmt:
            for follow in all_comments[idx + 1 :]:
                follow_raw_author = (follow.get("author") or {}).get("login")
                follow_author = sanitize_untrusted_pr_text(follow_raw_author) if follow_raw_author is not None else None
                if _is_copilot_login(follow_author):
                    continue
                if _is_addressing_top_level_reply(
                    sanitize_untrusted_pr_text(follow.get("body") or ""),
                    author=follow_author,
                    known_commit_oids=known_commit_oids,
                ):
                    is_addressed = True
                    break
            if not is_addressed:
                unaddressed_top_level_copilot_comments_count += 1

        is_at_or_after_head = bool(head_committed_date and created_at and created_at >= head_committed_date)
        for snippet in _extract_details_blocks(body):
            if (is_copilot_cmt and not is_addressed) or is_at_or_after_head:
                head_details_findings_count += 1
            details_findings.append(
                {
                    "source": "comment",
                    "author": author_login,
                    "created_at": created_at,
                    "preview": snippet,
                }
            )

    ci_ok = ci_state in {"SUCCESS", "NEUTRAL", "SKIPPED"}
    blocking_reasons: list[str] = []
    if is_cross_repository and not allow_fork_prs:
        blocking_reasons.append("cross_repository_fork_blocked")
    if len(unresolved) > 0:
        blocking_reasons.append(f"unresolved_threads:{len(unresolved)}")
    if not ci_ok:
        blocking_reasons.append(f"ci_not_passing:{ci_state}")
    if head_changes_requested_count > 0:
        blocking_reasons.append(f"changes_requested_on_head:{head_changes_requested_count}")
    pagination_truncated = bool(incomplete_pagination or thread_comments_truncated)
    if require_copilot_head:
        if pagination_truncated:
            blocking_reasons.append("incomplete_pagination")
            blocking_reasons.append("incomplete_graphql_pagination")
        if not copilot_reviewed_head:
            blocking_reasons.append("copilot_not_reviewed_head")
        if head_details_findings_count > 0:
            blocking_reasons.append(f"head_details_findings:{head_details_findings_count}")
        if unaddressed_top_level_copilot_comments_count > 0:
            blocking_reasons.append(
                f"unaddressed_top_level_copilot_comments:{unaddressed_top_level_copilot_comments_count}"
            )
        if invalid_resolved_dispositions_count > 0:
            blocking_reasons.append(
                f"invalid_resolved_dispositions:{invalid_resolved_dispositions_count}"
            )

    ready = len(blocking_reasons) == 0
    unaddressed_total = head_details_findings_count + unaddressed_top_level_copilot_comments_count
    contract = build_copilot_convergence_contract(
        repo=repo,
        pr_number=pr_number,
        head_oid=head_oid,
        copilot_reviewed_head=copilot_reviewed_head,
        unresolved_threads_count=len(unresolved),
        unaddressed_head_comments_count=unaddressed_total,
        ci_state=ci_state,
        incomplete_pagination=pagination_truncated,
        invalid_resolved_dispositions_count=invalid_resolved_dispositions_count,
        head_changes_requested_count=head_changes_requested_count,
    )

    return {
        "ok": ready,
        "title": title,
        "head_ref_name": head_ref_name,
        "head_oid": head_oid,
        "base_oid": base_oid,
        "merge_commit_oid": merge_commit_oid,
        "is_cross_repository": is_cross_repository,
        "unresolved_threads_count": len(unresolved),
        "unresolved_copilot_threads_count": unresolved_copilot_count,
        "unresolved_threads": unresolved[:10],
        "details_findings_count": len(details_findings),
        "head_details_findings_count": head_details_findings_count,
        "unaddressed_top_level_copilot_comments_count": unaddressed_top_level_copilot_comments_count,
        "invalid_resolved_dispositions_count": invalid_resolved_dispositions_count,
        "head_changes_requested_count": head_changes_requested_count,
        "incomplete_pagination": pagination_truncated,
        "pagination_truncated": pagination_truncated,
        "details_findings": details_findings[:5],
        "copilot_reviewed_head": copilot_reviewed_head,
        "ci_state": ci_state,
        "review_decision": review_decision,
        "mergeStateStatus": merge_state,
        "blocking_reasons": blocking_reasons,
        "ontology_contract": contract,
    }


def _is_valid_git_ref(ref: str | None) -> bool:
    if not isinstance(ref, str) or not ref or ref.startswith("-"):
        return False
    return bool(GIT_REF_RE.fullmatch(ref))


def _compute_patch_id(repo_path: Path, diff_spec: str) -> tuple[str | None, str | None]:
    diff_proc = subprocess.run(
        [GIT_BIN, "diff", "--binary", diff_spec],
        cwd=str(repo_path),
        capture_output=True,
        text=False,
        timeout=60,
        check=False,
    )
    if diff_proc.returncode != 0:
        err_txt = (diff_proc.stderr or diff_proc.stdout).decode("utf-8", errors="replace").strip()[:200]
        return None, f"git diff failed for {diff_spec}: {err_txt}"
    if not diff_proc.stdout:
        return "", None
    proc = subprocess.run(
        [GIT_BIN, "patch-id", "--stable"],
        cwd=str(repo_path),
        input=diff_proc.stdout,
        capture_output=True,
        text=False,
        timeout=60,
        check=False,
    )
    if proc.returncode != 0:
        err_txt = (proc.stderr or proc.stdout).decode("utf-8", errors="replace").strip()[:200]
        return None, f"git patch-id failed: {err_txt}"
    out_txt = proc.stdout.decode("utf-8", errors="replace").strip()
    first_line = out_txt.splitlines()[0] if out_txt else ""
    patch_id = first_line.split()[0] if first_line else ""
    return patch_id, None


def verify_merged_pr(
    *,
    repo_dir: str | Path,
    head_sha: str,
    merge_sha: str,
    base_sha: str | None = None,
    remote_head_sha: str | None = None,
) -> dict[str, Any]:
    repo_path = Path(repo_dir).expanduser().resolve()
    if not repo_path.is_dir():
        return {
            "ok": False,
            "verified_mode": "error",
            "unlanded_late_push_detected": False,
            "error": f"Repository directory not found: {repo_path}",
        }
    for label, ref in (
        ("head_sha", head_sha),
        ("merge_sha", merge_sha),
    ):
        if not _is_valid_git_ref(ref):
            return {
                "ok": False,
                "verified_mode": "invalid_ref",
                "unlanded_late_push_detected": False,
                "error": f"Invalid git ref for {label}: {ref!r}",
            }
    if base_sha is not None and not _is_valid_git_ref(base_sha):
        return {
            "ok": False,
            "verified_mode": "invalid_ref",
            "unlanded_late_push_detected": False,
            "error": f"Invalid git ref for base_sha: {base_sha!r}",
        }
    if remote_head_sha is not None and not _is_valid_git_ref(remote_head_sha):
        return {
            "ok": False,
            "verified_mode": "invalid_ref",
            "unlanded_late_push_detected": False,
            "error": f"Invalid git ref for remote_head_sha: {remote_head_sha!r}",
        }

    rc_head, out_head, err_head = run_cmd([GIT_BIN, "rev-parse", "--verify", f"{head_sha}^{{commit}}"], cwd=repo_path)
    if rc_head != 0:
        return {
            "ok": False,
            "verified_mode": "missing_commit",
            "unlanded_late_push_detected": False,
            "error": f"Unable to resolve head_sha: {(err_head or out_head).strip()[:200]}",
        }
    resolved_head = out_head.strip()

    rc_merge, out_merge, err_merge = run_cmd([GIT_BIN, "rev-parse", "--verify", f"{merge_sha}^{{commit}}"], cwd=repo_path)
    if rc_merge != 0:
        return {
            "ok": False,
            "verified_mode": "missing_commit",
            "unlanded_late_push_detected": False,
            "error": f"Unable to resolve merge_sha: {(err_merge or out_merge).strip()[:200]}",
        }
    resolved_merge = out_merge.strip()

    resolved_remote: str | None = None
    if remote_head_sha:
        rc_rem, out_rem, _ = run_cmd([GIT_BIN, "rev-parse", "--verify", f"{remote_head_sha}^{{commit}}"], cwd=repo_path)
        resolved_remote = out_rem.strip() if rc_rem == 0 else remote_head_sha.strip()
        if resolved_remote != resolved_head:
            return {
                "ok": False,
                "verified_mode": "late_push_race",
                "head_sha": resolved_head,
                "merge_sha": resolved_merge,
                "remote_head_sha": resolved_remote,
                "unlanded_late_push_detected": True,
                "error": "Remote branch head moved past reviewed head_sha during merge",
            }

    rc_anc, _, _ = run_cmd([GIT_BIN, "merge-base", "--is-ancestor", resolved_head, resolved_merge], cwd=repo_path)
    if rc_anc == 0:
        return {
            "ok": True,
            "verified_mode": "ancestor",
            "head_sha": resolved_head,
            "merge_sha": resolved_merge,
            "remote_head_sha": resolved_remote,
            "unlanded_late_push_detected": False,
        }

    resolved_base = base_sha
    if not resolved_base:
        rc_mb, out_mb, err_mb = run_cmd([GIT_BIN, "merge-base", f"{resolved_merge}^", resolved_head], cwd=repo_path)
        if rc_mb != 0 or not out_mb.strip():
            return {
                "ok": False,
                "verified_mode": "squash_missing_base",
                "head_sha": resolved_head,
                "merge_sha": resolved_merge,
                "remote_head_sha": resolved_remote,
                "unlanded_late_push_detected": False,
                "error": f"Unable to determine base_sha for squash verification: {(err_mb or out_mb).strip()[:200]}",
            }
        resolved_base = out_mb.strip()

    head_patch_id, head_err = _compute_patch_id(repo_path, f"{resolved_base}...{resolved_head}")
    if head_err is not None:
        return {
            "ok": False,
            "verified_mode": "squash_diff_error",
            "head_sha": resolved_head,
            "merge_sha": resolved_merge,
            "base_sha": resolved_base,
            "unlanded_late_push_detected": False,
            "error": head_err,
        }
    merge_patch_id, merge_err = _compute_patch_id(repo_path, f"{resolved_merge}^..{resolved_merge}")
    if merge_err is not None:
        return {
            "ok": False,
            "verified_mode": "squash_diff_error",
            "head_sha": resolved_head,
            "merge_sha": resolved_merge,
            "base_sha": resolved_base,
            "unlanded_late_push_detected": False,
            "error": merge_err,
        }

    matched = bool(head_patch_id) and head_patch_id == merge_patch_id
    result: dict[str, Any] = {
        "ok": matched,
        "verified_mode": "squash_patch_id" if matched else "squash_patch_id_mismatch",
        "head_sha": resolved_head,
        "merge_sha": resolved_merge,
        "base_sha": resolved_base,
        "remote_head_sha": resolved_remote,
        "head_patch_id": head_patch_id,
        "merge_patch_id": merge_patch_id,
        "unlanded_late_push_detected": False,
    }
    if not matched:
        result["error"] = "Squash merge patch-id does not match reviewed PR diff"
    return result


def _resolve_remote_branch_head(repo_dir: str | Path, head_ref_name: str) -> str | None:
    if not head_ref_name or not _is_valid_git_ref(head_ref_name):
        return None
    repo_path = Path(repo_dir).expanduser().resolve()
    if not repo_path.is_dir():
        return None
    rc, out, _ = run_cmd(
        [GIT_BIN, "ls-remote", "origin", f"refs/heads/{head_ref_name}"],
        cwd=repo_path,
    )
    if rc != 0 or not out.strip():
        return None
    first_line = out.strip().splitlines()[0]
    parts = first_line.split()
    return parts[0] if parts else None


def _attach_comment_triage(
    audit_result: dict[str, Any],
    *,
    triage_comments: bool,
) -> dict[str, Any]:
    if not triage_comments:
        return audit_result
    triaged: list[dict[str, Any]] = []
    for thread in audit_result.get("unresolved_threads") or []:
        if not isinstance(thread, dict):
            continue
        payload = {
            "source": "review_thread",
            "id": thread.get("id"),
            "path": thread.get("path"),
            "line": thread.get("line"),
            "author": thread.get("author"),
            "comment": str(thread.get("preview") or ""),
        }
        res = run_decision_triage("review_comment_triage", payload)
        triaged.append(
            {
                "source": "review_thread",
                "id": thread.get("id"),
                "path": thread.get("path"),
                "author": thread.get("author"),
                "preview": thread.get("preview"),
                "triage": res,
            }
        )
    for finding in audit_result.get("details_findings") or []:
        if not isinstance(finding, dict):
            continue
        payload = {
            "source": finding.get("source") or "details",
            "author": finding.get("author"),
            "comment": str(finding.get("preview") or ""),
        }
        res = run_decision_triage("review_comment_triage", payload)
        triaged.append(
            {
                "source": finding.get("source") or "details",
                "author": finding.get("author"),
                "preview": finding.get("preview"),
                "triage": res,
            }
        )
    out = dict(audit_result)
    out["comment_triage"] = triaged
    return out


def _attach_merge_verification(
    audit_result: dict[str, Any],
    *,
    verify_merged: bool,
    repo_dir: str | Path | None,
    head_sha: str | None,
    expected_head_sha: str | None,
    merge_sha: str | None,
    base_sha: str | None,
    remote_head_sha: str | None,
) -> dict[str, Any]:
    if not verify_merged:
        return audit_result
    explicit_head = expected_head_sha or head_sha
    pr_head_oid = str(audit_result.get("head_oid") or "")
    pr_merge_oid = str(audit_result.get("merge_commit_oid") or "")
    target_merge = merge_sha or pr_merge_oid
    target_base = base_sha or (str(audit_result.get("base_oid") or "") or None)
    if not repo_dir:
        verification = {
            "ok": False,
            "verified_mode": "missing_repo_dir",
            "unlanded_late_push_detected": False,
            "error": "repo_dir is required when verify_merged=True",
        }
    elif not explicit_head:
        verification = {
            "ok": False,
            "verified_mode": "missing_expected_head_sha",
            "unlanded_late_push_detected": False,
            "error": "Explicit head_sha / expected_head_sha is required when verify_merged=True",
        }
    elif not pr_merge_oid:
        verification = {
            "ok": False,
            "verified_mode": "missing_merge_commit",
            "unlanded_late_push_detected": False,
            "error": "PR mergeCommit.oid is required when verify_merged=True",
        }
    elif merge_sha and merge_sha.strip() and merge_sha.strip() != pr_merge_oid:
        verification = {
            "ok": False,
            "verified_mode": "merge_commit_mismatch",
            "unlanded_late_push_detected": False,
            "error": f"Caller merge_sha {merge_sha.strip()} disagrees with PR mergeCommit.oid {pr_merge_oid}",
        }
    elif pr_head_oid and pr_head_oid != explicit_head:
        verification = {
            "ok": False,
            "verified_mode": "late_push_race",
            "unlanded_late_push_detected": True,
            "error": f"PR headRefOid {pr_head_oid} moved past reviewed head_sha {explicit_head}",
        }
    else:
        ls_remote_head = _resolve_remote_branch_head(
            repo_dir,
            str(audit_result.get("head_ref_name") or ""),
        )
        effective_remote_head = remote_head_sha
        if ls_remote_head and ls_remote_head != explicit_head:
            effective_remote_head = ls_remote_head
        elif not effective_remote_head:
            effective_remote_head = ls_remote_head or pr_head_oid or None
        verification = verify_merged_pr(
            repo_dir=repo_dir,
            head_sha=explicit_head,
            merge_sha=pr_merge_oid,
            base_sha=target_base,
            remote_head_sha=effective_remote_head,
        )
    out = dict(audit_result)
    out["merge_verification"] = verification
    if not verification.get("ok"):
        reasons = list(out.get("blocking_reasons") or [])
        if verification.get("unlanded_late_push_detected"):
            reasons.append("unlanded_late_push_detected")
        else:
            reasons.append(f"merge_verification_failed:{verification.get('verified_mode', 'unknown')}")
        out["blocking_reasons"] = reasons
        out["ok"] = False
    return out


def run_gh_pr_audit(
    *,
    repo: str,
    pr_number: int,
    offline_fixture: str | Path | None = None,
    require_copilot_head: bool = False,
    allow_fork_prs: bool = False,
    verify_merged: bool = False,
    repo_dir: str | Path | None = None,
    head_sha: str | None = None,
    expected_head_sha: str | None = None,
    merge_sha: str | None = None,
    base_sha: str | None = None,
    remote_head_sha: str | None = None,
    triage_comments: bool = False,
) -> dict[str, Any]:
    if not isinstance(repo, str) or not REPO_SLUG_RE.fullmatch(repo):
        return {"ok": False, "error": f"Invalid --repo format (expected owner/name): {repo!r}"}
    if isinstance(pr_number, bool) or not isinstance(pr_number, int) or pr_number < 1:
        return {"ok": False, "error": f"Invalid --pr number (expected positive integer): {pr_number!r}"}

    if offline_fixture is not None:
        raw = json.loads(Path(offline_fixture).expanduser().read_text(encoding="utf-8"))
        if isinstance(raw, list):
            all_threads: list[dict[str, Any]] = []
            all_reviews: list[dict[str, Any]] = []
            all_comments: list[dict[str, Any]] = []
            pr_obj: dict[str, Any] = {}
            head_oid_seen = ""
            threads_more = False
            reviews_more = False
            comments_more = False
            snapshot_changed = False
            for page in raw:
                pr_node = page.get("data", {}).get("repository", {}).get("pullRequest", {})
                if not pr_obj:
                    pr_obj = pr_node
                page_head = str(pr_node.get("headRefOid") or "")
                if page_head:
                    if not head_oid_seen:
                        head_oid_seen = page_head
                    elif page_head != head_oid_seen:
                        snapshot_changed = True
                if "reviewThreads" in pr_node:
                    rt = pr_node.get("reviewThreads") or {}
                    all_threads.extend(rt.get("nodes", []))
                    threads_more = bool((rt.get("pageInfo") or {}).get("hasNextPage", False))
                if "reviews" in pr_node:
                    rv = pr_node.get("reviews") or {}
                    all_reviews.extend(rv.get("nodes", []))
                    reviews_more = bool((rv.get("pageInfo") or {}).get("hasNextPage", False))
                if "comments" in pr_node:
                    cm = pr_node.get("comments") or {}
                    all_comments.extend(cm.get("nodes", []))
                    comments_more = bool((cm.get("pageInfo") or {}).get("hasNextPage", False))
            incomplete = snapshot_changed or threads_more or reviews_more or comments_more
            evaluated = _evaluate_pr_payload(
                pr_obj,
                all_threads,
                all_reviews,
                all_comments,
                repo=repo,
                pr_number=pr_number,
                require_copilot_head=require_copilot_head,
                incomplete_pagination=incomplete,
                allow_fork_prs=allow_fork_prs,
            )
            evaluated = _attach_comment_triage(evaluated, triage_comments=triage_comments)
            return _attach_merge_verification(
                evaluated,
                verify_merged=verify_merged,
                repo_dir=repo_dir,
                head_sha=head_sha,
                expected_head_sha=expected_head_sha,
                merge_sha=merge_sha,
                base_sha=base_sha,
                remote_head_sha=remote_head_sha,
            )
        pr_node = raw.get("data", {}).get("repository", {}).get("pullRequest", raw)
        rt = pr_node.get("reviewThreads") or {}
        rv = pr_node.get("reviews") or {}
        cm = pr_node.get("comments") or {}
        incomplete = bool(
            (rt.get("pageInfo") or {}).get("hasNextPage", False)
            or (rv.get("pageInfo") or {}).get("hasNextPage", False)
            or (cm.get("pageInfo") or {}).get("hasNextPage", False)
        )
        evaluated = _evaluate_pr_payload(
            pr_node,
            rt.get("nodes", []),
            rv.get("nodes", []),
            cm.get("nodes", []),
            repo=repo,
            pr_number=pr_number,
            require_copilot_head=require_copilot_head,
            incomplete_pagination=incomplete,
            allow_fork_prs=allow_fork_prs,
        )
        evaluated = _attach_comment_triage(evaluated, triage_comments=triage_comments)
        return _attach_merge_verification(
            evaluated,
            verify_merged=verify_merged,
            repo_dir=repo_dir,
            head_sha=head_sha,
            expected_head_sha=expected_head_sha,
            merge_sha=merge_sha,
            base_sha=base_sha,
            remote_head_sha=remote_head_sha,
        )

    owner, name = repo.split("/", 1)
    threads_cursor: str | None = None
    reviews_cursor: str | None = None
    comments_cursor: str | None = None
    need_threads = True
    need_reviews = True
    need_comments = True
    pr_obj: dict[str, Any] = {}
    all_threads = []
    all_reviews = []
    all_comments = []
    head_oid_seen = ""
    snapshot_changed = False
    pages = 0

    while pages < MAX_PAGINATION_PAGES and (need_threads or need_reviews or need_comments):
        pages += 1
        cmd = [
            GH_BIN,
            "api",
            "graphql",
            "-f",
            f"query={PR_QUERY}",
            "-f",
            f"owner={owner}",
            "-f",
            f"name={name}",
            "-F",
            f"number={pr_number}",
        ]
        if threads_cursor:
            cmd.extend(["-f", f"threadsCursor={threads_cursor}"])
        if reviews_cursor:
            cmd.extend(["-f", f"reviewsCursor={reviews_cursor}"])
        if comments_cursor:
            cmd.extend(["-f", f"commentsCursor={comments_cursor}"])
        rc, out, err = run_cmd(cmd)
        if rc != 0:
            return {"ok": False, "error": f"gh api graphql failed: {(err or out).strip()[:240]}"}
        data = json.loads(out)
        pr_node = data.get("data", {}).get("repository", {}).get("pullRequest")
        if not pr_node:
            return {"ok": False, "error": f"PR #{pr_number} not found in {repo}"}
        if not pr_obj:
            pr_obj = pr_node
        page_head = str(pr_node.get("headRefOid") or "")
        if page_head:
            if not head_oid_seen:
                head_oid_seen = page_head
            elif page_head != head_oid_seen:
                snapshot_changed = True
                break

        if need_threads:
            rt = pr_node.get("reviewThreads") or {}
            all_threads.extend(rt.get("nodes", []))
            pi = rt.get("pageInfo") or {}
            if pi.get("hasNextPage") and pi.get("endCursor"):
                threads_cursor = str(pi["endCursor"])
            else:
                need_threads = bool(pi.get("hasNextPage", False))
                if not need_threads:
                    threads_cursor = None

        if need_reviews:
            rv = pr_node.get("reviews") or {}
            all_reviews.extend(rv.get("nodes", []))
            pi = rv.get("pageInfo") or {}
            if pi.get("hasNextPage") and pi.get("endCursor"):
                reviews_cursor = str(pi["endCursor"])
            else:
                need_reviews = bool(pi.get("hasNextPage", False))
                if not need_reviews:
                    reviews_cursor = None

        if need_comments:
            cm = pr_node.get("comments") or {}
            all_comments.extend(cm.get("nodes", []))
            pi = cm.get("pageInfo") or {}
            if pi.get("hasNextPage") and pi.get("endCursor"):
                comments_cursor = str(pi["endCursor"])
            else:
                need_comments = bool(pi.get("hasNextPage", False))
                if not need_comments:
                    comments_cursor = None

    incomplete = snapshot_changed or need_threads or need_reviews or need_comments
    evaluated = _evaluate_pr_payload(
        pr_obj,
        all_threads,
        all_reviews,
        all_comments,
        repo=repo,
        pr_number=pr_number,
        require_copilot_head=require_copilot_head,
        incomplete_pagination=incomplete,
        allow_fork_prs=allow_fork_prs,
    )
    evaluated = _attach_comment_triage(evaluated, triage_comments=triage_comments)
    return _attach_merge_verification(
        evaluated,
        verify_merged=verify_merged,
        repo_dir=repo_dir,
        head_sha=head_sha,
        expected_head_sha=expected_head_sha,
        merge_sha=merge_sha,
        base_sha=base_sha,
        remote_head_sha=remote_head_sha,
    )
