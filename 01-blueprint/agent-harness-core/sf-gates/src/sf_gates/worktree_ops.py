from __future__ import annotations

import json
import os
import time
from pathlib import Path
from typing import Any, Callable

from sf_gates.common import resolve_tool_bin, run_cmd
from sf_gates.gh_pr_audit import REPO_SLUG_RE, sanitize_untrusted_pr_text

GIT_BIN = resolve_tool_bin("git")
GH_BIN = resolve_tool_bin("gh")

PR_SWEEP_FIELDS = "number,title,url,isDraft,mergeStateStatus,reviewDecision,statusCheckRollup"
PR_SWEEP_LIMIT = 200
FAILING_CHECK_CONCLUSIONS = frozenset({"FAILURE", "TIMED_OUT", "ACTION_REQUIRED", "STARTUP_FAILURE", "ERROR", "CANCELLED"})
FAILING_CHECK_STATES = frozenset({"FAILURE", "ERROR"})
PENDING_CHECK_STATES = frozenset({"PENDING", "EXPECTED", "QUEUED", "IN_PROGRESS", "WAITING", "REQUESTED"})
CONFLICT_MERGE_STATES = frozenset({"DIRTY", "BEHIND"})
READY_MERGE_STATES = frozenset({"CLEAN", "HAS_HOOKS"})


def _parse_porcelain_worktrees(output: str) -> list[dict[str, Any]]:
    entries: list[dict[str, Any]] = []
    current: dict[str, Any] = {}
    for raw_line in output.splitlines():
        line = raw_line.strip()
        if not line:
            if current.get("path"):
                entries.append(current)
            current = {}
            continue
        if line.startswith("worktree "):
            if current.get("path"):
                entries.append(current)
            current = {
                "path": line[len("worktree ") :].strip(),
                "head": "",
                "branch": "",
                "detached": False,
                "bare": False,
                "locked": False,
            }
        elif line.startswith("HEAD "):
            current["head"] = line[len("HEAD ") :].strip()
        elif line.startswith("branch "):
            ref = line[len("branch ") :].strip()
            prefix = "refs/heads/"
            current["branch"] = ref[len(prefix) :] if ref.startswith(prefix) else ref
        elif line == "detached":
            current["detached"] = True
        elif line == "bare":
            current["bare"] = True
        elif line == "locked" or line.startswith("locked "):
            current["locked"] = True
    if current.get("path"):
        entries.append(current)
    return entries


def _compute_dir_size_bytes(root: Path) -> int:
    total = 0
    if not root.exists():
        return 0
    for dirpath, _, filenames in os.walk(root):
        for fname in filenames:
            fpath = Path(dirpath) / fname
            try:
                if not fpath.is_symlink():
                    total += fpath.stat().st_size
            except OSError:
                continue
    return total


def _compute_age_minutes(path: Path, now_ts: float) -> float:
    try:
        mtime = path.stat().st_mtime
    except OSError:
        return 0.0
    delta_s = max(0.0, now_ts - mtime)
    return round(delta_s / 60.0, 2)


def _count_dirty_files(wt_path: Path) -> int | None:
    if not wt_path.is_dir():
        return None
    rc, out, _ = run_cmd([GIT_BIN, "status", "--porcelain"], cwd=wt_path)
    if rc != 0:
        return None
    return sum(1 for line in out.splitlines() if line.strip())


def _resolve_base_commit(repo_path: Path, base_ref: str) -> str | None:
    for candidate in (base_ref, f"origin/{base_ref}"):
        rc, out, _ = run_cmd([GIT_BIN, "rev-parse", "--verify", f"{candidate}^{{commit}}"], cwd=repo_path)
        if rc == 0 and out.strip():
            return out.strip()
    return None


def _is_merged_into_base(repo_path: Path, head_sha: str, base_commit: str | None) -> bool | None:
    if not head_sha or not base_commit:
        return None
    rc, _, _ = run_cmd([GIT_BIN, "merge-base", "--is-ancestor", head_sha, base_commit], cwd=repo_path)
    if rc == 0:
        return True
    if rc == 1:
        return False
    return None


def _is_primary_worktree(wt_path: Path, repo_path: Path, is_first_entry: bool) -> bool:
    if is_first_entry:
        return True
    git_marker = wt_path / ".git"
    if git_marker.is_dir():
        return True
    if git_marker.is_file():
        return False
    return wt_path == repo_path


def _classify_worktree(
    *,
    is_primary: bool,
    is_locked: bool,
    dirty_count: int | None,
    merged_into_base: bool | None,
) -> str:
    if is_primary:
        return "primary_protected"
    if is_locked or dirty_count is None or merged_into_base is None:
        return "unknown_protected"
    if dirty_count > 0:
        return "active_dirty"
    if merged_into_base:
        return "merged_clean_reapable"
    return "unmerged_clean"


def _discover_repos(repo_dir: str | Path | None, worktree_root: str | Path | None) -> list[Path]:
    repos: list[Path] = []
    if repo_dir is not None:
        candidate = Path(repo_dir).expanduser().resolve()
        if candidate.is_dir():
            repos.append(candidate)
    if worktree_root is not None:
        root_path = Path(worktree_root).expanduser().resolve()
        if root_path.is_dir():
            seen: set[Path] = set(repos)
            for child in sorted(root_path.iterdir()):
                if not child.is_dir():
                    continue
                if (child / ".git").exists():
                    rc, out, _ = run_cmd([GIT_BIN, "rev-parse", "--git-common-dir"], cwd=child)
                    if rc == 0 and out.strip():
                        common_dir = Path(out.strip())
                        if not common_dir.is_absolute():
                            common_dir = (child / common_dir).resolve()
                        repo_root = common_dir.parent if common_dir.name == ".git" else child.resolve()
                        if repo_root not in seen:
                            seen.add(repo_root)
                            repos.append(repo_root)
    if not repos and repo_dir is None and worktree_root is None:
        cwd = Path.cwd().resolve()
        rc, out, _ = run_cmd([GIT_BIN, "rev-parse", "--show-toplevel"], cwd=cwd)
        if rc == 0 and out.strip():
            repos.append(Path(out.strip()).resolve())
    return repos


def run_worktree_audit(
    *,
    repo_dir: str | Path | None = None,
    worktree_root: str | Path | None = None,
    base_ref: str = "main",
) -> dict[str, Any]:
    repos = _discover_repos(repo_dir, worktree_root)
    if not repos:
        return {
            "ok": False,
            "error": "No git repositories found to audit",
            "worktrees": [],
            "counts": {
                "total": 0,
                "active_dirty": 0,
                "unmerged_clean": 0,
                "merged_clean_reapable": 0,
                "primary_protected": 0,
                "unknown_protected": 0,
            },
            "total_disk_bytes": 0,
        }

    filter_root = Path(worktree_root).expanduser().resolve() if worktree_root is not None else None
    now_ts = time.time()
    seen_paths: set[str] = set()
    rows: list[dict[str, Any]] = []
    counts = {
        "total": 0,
        "active_dirty": 0,
        "unmerged_clean": 0,
        "merged_clean_reapable": 0,
        "primary_protected": 0,
        "unknown_protected": 0,
    }
    total_disk_bytes = 0

    for repo_path in repos:
        rc, out, err = run_cmd([GIT_BIN, "worktree", "list", "--porcelain"], cwd=repo_path)
        if rc != 0:
            return {
                "ok": False,
                "error": f"git worktree list failed in {repo_path}: {(err or out).strip()[:200]}",
                "worktrees": rows,
                "counts": counts,
                "total_disk_bytes": total_disk_bytes,
            }
        base_commit = _resolve_base_commit(repo_path, base_ref)
        for idx, entry in enumerate(_parse_porcelain_worktrees(out)):
            wt_path = Path(entry["path"]).resolve()
            wt_key = str(wt_path)
            if wt_key in seen_paths:
                continue
            if filter_root is not None and wt_path != filter_root and filter_root not in wt_path.parents:
                continue
            seen_paths.add(wt_key)
            if entry.get("bare"):
                continue

            is_primary = _is_primary_worktree(wt_path, repo_path, idx == 0)
            dirty_count = _count_dirty_files(wt_path)
            merged = _is_merged_into_base(repo_path, str(entry.get("head") or ""), base_commit)
            classification = _classify_worktree(
                is_primary=is_primary,
                is_locked=bool(entry.get("locked")),
                dirty_count=dirty_count,
                merged_into_base=merged,
            )
            disk_bytes = _compute_dir_size_bytes(wt_path)
            age_minutes = _compute_age_minutes(wt_path, now_ts)

            row = {
                "path": wt_key,
                "repo": str(repo_path),
                "branch": entry.get("branch") or ("(detached)" if entry.get("detached") else ""),
                "head": entry.get("head") or "",
                "disk_size_bytes": disk_bytes,
                "dirty_file_count": dirty_count,
                "merged_into_base": merged,
                "age_minutes": age_minutes,
                "classification": classification,
                "reapable": classification == "merged_clean_reapable",
                "is_primary": is_primary,
            }
            rows.append(row)
            counts["total"] += 1
            counts[classification] += 1
            total_disk_bytes += disk_bytes

    return {
        "ok": True,
        "base_ref": base_ref,
        "worktrees": rows,
        "counts": counts,
        "total_disk_bytes": total_disk_bytes,
    }


def _has_failing_checks(rollup: Any) -> bool:
    if not isinstance(rollup, list):
        return False
    for item in rollup:
        if not isinstance(item, dict):
            continue
        conclusion = str(item.get("conclusion") or "").upper()
        state = str(item.get("state") or "").upper()
        if conclusion in FAILING_CHECK_CONCLUSIONS or state in FAILING_CHECK_STATES:
            return True
    return False


def _has_pending_checks(rollup: Any) -> bool:
    if not isinstance(rollup, list):
        return False
    for item in rollup:
        if not isinstance(item, dict):
            continue
        status = str(item.get("status") or "").upper()
        state = str(item.get("state") or "").upper()
        conclusion = str(item.get("conclusion") or "").upper()
        if status in PENDING_CHECK_STATES or state in PENDING_CHECK_STATES:
            return True
        if status and status != "COMPLETED" and not conclusion:
            return True
    return False


def _categorize_pr(pr: dict[str, Any]) -> str:
    if bool(pr.get("isDraft", False)):
        return "drafts"
    rollup = pr.get("statusCheckRollup")
    if _has_failing_checks(rollup):
        return "failing_checks"
    review_decision = str(pr.get("reviewDecision") or "").upper()
    merge_state = str(pr.get("mergeStateStatus") or "UNKNOWN").upper()
    if review_decision == "CHANGES_REQUESTED" or merge_state in CONFLICT_MERGE_STATES:
        return "changes_requested_or_conflicts"
    if (
        merge_state in READY_MERGE_STATES
        and review_decision not in {"CHANGES_REQUESTED", "REVIEW_REQUIRED"}
        and not _has_pending_checks(rollup)
    ):
        return "ready_to_merge"
    return "pending_review_or_checks"


def _default_gh_pr_list_runner(repo: str) -> tuple[int, str, str]:
    cmd = [
        GH_BIN,
        "pr",
        "list",
        "--repo",
        repo,
        "--state",
        "open",
        "--limit",
        str(PR_SWEEP_LIMIT),
        "--json",
        PR_SWEEP_FIELDS,
    ]
    return run_cmd(cmd)


def run_needs_you_sweep(
    *,
    repos: list[str] | None = None,
    gh_runner: Callable[[str], Any] | None = None,
) -> dict[str, Any]:
    target_repos = list(repos or [])
    if not target_repos:
        return {
            "ok": True,
            "repos_swept": [],
            "failing_checks": [],
            "changes_requested_or_conflicts": [],
            "pending_review_or_checks": [],
            "drafts": [],
            "ready_to_merge": [],
            "truncated_warning": False,
            "truncated_repos": [],
            "errors": [],
            "total_open_prs": 0,
            "llm_tokens_used": 0,
        }

    buckets: dict[str, list[dict[str, Any]]] = {
        "failing_checks": [],
        "changes_requested_or_conflicts": [],
        "pending_review_or_checks": [],
        "drafts": [],
        "ready_to_merge": [],
    }
    errors: list[dict[str, str]] = []
    swept: list[str] = []
    truncated_repos: list[str] = []
    total_prs = 0

    for repo in target_repos:
        if not isinstance(repo, str) or not REPO_SLUG_RE.fullmatch(repo):
            errors.append({"repo": str(repo), "error": f"Invalid repo slug: {repo!r}"})
            continue
        swept.append(repo)
        if gh_runner is not None:
            raw_res = gh_runner(repo)
            if isinstance(raw_res, tuple) and len(raw_res) == 3:
                rc, out, err = raw_res
                if rc != 0:
                    errors.append({"repo": repo, "error": (err or out).strip()[:200]})
                    continue
                try:
                    prs = json.loads(out) if isinstance(out, str) else out
                except json.JSONDecodeError as exc:
                    errors.append({"repo": repo, "error": f"Invalid JSON from gh runner: {exc}"})
                    continue
            elif isinstance(raw_res, list):
                prs = raw_res
            else:
                errors.append({"repo": repo, "error": "Unsupported gh_runner return type"})
                continue
        else:
            rc, out, err = _default_gh_pr_list_runner(repo)
            if rc != 0:
                errors.append({"repo": repo, "error": (err or out).strip()[:200]})
                continue
            try:
                prs = json.loads(out)
            except json.JSONDecodeError as exc:
                errors.append({"repo": repo, "error": f"Invalid JSON from gh pr list: {exc}"})
                continue

        if not isinstance(prs, list):
            errors.append({"repo": repo, "error": "Expected list of PR objects"})
            continue

        if len(prs) >= PR_SWEEP_LIMIT:
            truncated_repos.append(repo)

        for pr in prs:
            if not isinstance(pr, dict):
                continue
            category = _categorize_pr(pr)
            buckets[category].append(
                {
                    "repo": repo,
                    "number": pr.get("number"),
                    "title": sanitize_untrusted_pr_text(pr.get("title")),
                    "url": sanitize_untrusted_pr_text(pr.get("url")),
                    "isDraft": bool(pr.get("isDraft", False)),
                    "mergeStateStatus": str(pr.get("mergeStateStatus") or "UNKNOWN"),
                    "reviewDecision": pr.get("reviewDecision"),
                }
            )
            total_prs += 1

    return {
        "ok": len(errors) == 0,
        "repos_swept": swept,
        "failing_checks": buckets["failing_checks"],
        "changes_requested_or_conflicts": buckets["changes_requested_or_conflicts"],
        "pending_review_or_checks": buckets["pending_review_or_checks"],
        "drafts": buckets["drafts"],
        "ready_to_merge": buckets["ready_to_merge"],
        "truncated_warning": len(truncated_repos) > 0,
        "truncated_repos": truncated_repos,
        "errors": errors,
        "total_open_prs": total_prs,
        "llm_tokens_used": 0,
    }
