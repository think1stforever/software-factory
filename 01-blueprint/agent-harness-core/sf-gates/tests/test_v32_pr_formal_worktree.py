from __future__ import annotations

import json
import shutil
from pathlib import Path

from sf_gates.common import resolve_harness_home, resolve_tool_bin, run_cmd
from sf_gates.gh_pr_audit import (
    run_gh_pr_audit,
    sanitize_untrusted_pr_text,
    verify_merged_pr,
)
from sf_gates.state_laws import (
    compute_machine_coverage_manifest,
    run_state_laws,
)
from sf_gates.worktree_ops import (
    run_needs_you_sweep,
    run_worktree_audit,
)

GIT_BIN = resolve_tool_bin("git")


def _git(repo: Path, *args: str) -> str:
    rc, out, err = run_cmd([GIT_BIN, *args], cwd=repo)
    assert rc == 0, f"git {' '.join(args)} failed: {err or out}"
    return out.strip()


def _init_git_repo(repo: Path) -> str:
    repo.mkdir(parents=True, exist_ok=True)
    _git(repo, "init", "-b", "main")
    _git(repo, "config", "user.name", "CI Bot")
    _git(repo, "config", "user.email", "ci" + "@" + "local")
    (repo / "app.py").write_text("VALUE = 1\n", encoding="utf-8")
    _git(repo, "add", "app.py")
    _git(repo, "commit", "-m", "initial")
    return _git(repo, "rev-parse", "HEAD")


def _write_pr_fixture(path: Path, pr_node: dict) -> Path:
    payload = {"data": {"repository": {"pullRequest": pr_node}}}
    path.write_text(json.dumps(payload), encoding="utf-8")
    return path


def test_sanitize_untrusted_pr_text_strips_ansi_osc_and_control_chars(tmp_path: Path) -> None:
    dirty = "\x1b[31mRED\x1b[0m\x1b]8;;https://evil.example\x07CLICK\x1b]8;;\x07\x00\x07\x08ok\n\tline2"
    cleaned = sanitize_untrusted_pr_text(dirty)
    assert "\x1b" not in cleaned
    assert "\x00" not in cleaned
    assert "\x07" not in cleaned
    assert "\x08" not in cleaned
    assert cleaned == "REDCLICKok\n\tline2"

    fx = _write_pr_fixture(
        tmp_path / "ansi_pr.json",
        {
            "title": "\x1b[1;31mInjected Title\x1b[0m\x07",
            "headRefOid": "aaaa1111bbbb2222",
            "mergeStateStatus": "CLEAN",
            "reviewDecision": "APPROVED",
            "commits": {
                "nodes": [
                    {
                        "commit": {
                            "oid": "aaaa1111bbbb2222",
                            "committedDate": "2026-12-20T00:00:00Z",
                            "statusCheckRollup": {"state": "SUCCESS"},
                        }
                    }
                ]
            },
            "reviews": {
                "pageInfo": {"hasNextPage": False, "endCursor": None},
                "nodes": [
                    {
                        "author": {"login": "reviewer\x1b[31m"},
                        "state": "COMMENTED",
                        "body": "<details>\x1b[33msecret finding\x1b[0m\x07</details>",
                        "submittedAt": "2026-12-20T01:00:00Z",
                        "commit": {"oid": "aaaa1111bbbb2222"},
                    }
                ],
            },
            "comments": {"pageInfo": {"hasNextPage": False, "endCursor": None}, "nodes": []},
            "reviewThreads": {
                "pageInfo": {"hasNextPage": False, "endCursor": None},
                "nodes": [
                    {
                        "id": "T1",
                        "isResolved": False,
                        "isOutdated": False,
                        "path": "src/\x1b[32ma.py\x1b[0m",
                        "line": 10,
                        "comments": {
                            "nodes": [
                                {
                                    "author": {"login": "bot\x1b[31m"},
                                    "body": "\x1b]0;title\x07Check null\x00",
                                    "createdAt": "2026-12-20T01:00:00Z",
                                }
                            ]
                        },
                    }
                ],
            },
        },
    )
    res = run_gh_pr_audit(repo="acme/example-service", pr_number=42, offline_fixture=fx)
    assert res["title"] == "Injected Title"
    assert res["unresolved_threads"][0]["author"] == "bot"
    assert res["unresolved_threads"][0]["path"] == "src/a.py"
    assert res["unresolved_threads"][0]["preview"] == "Check null"
    assert res["details_findings"][0]["author"] == "reviewer"
    assert res["details_findings"][0]["preview"] == "secret finding"


def test_cross_repository_fork_guard_blocks_by_default_and_allows_explicit_opt_in(tmp_path: Path) -> None:
    pr_node = {
        "title": "External fork change",
        "headRefOid": "1111222233334444",
        "isCrossRepository": True,
        "mergeStateStatus": "CLEAN",
        "reviewDecision": "APPROVED",
        "commits": {
            "nodes": [
                {
                    "commit": {
                        "oid": "1111222233334444",
                        "committedDate": "2026-12-20T00:00:00Z",
                        "statusCheckRollup": {"state": "SUCCESS"},
                    }
                }
            ]
        },
        "reviews": {"pageInfo": {"hasNextPage": False, "endCursor": None}, "nodes": []},
        "comments": {"pageInfo": {"hasNextPage": False, "endCursor": None}, "nodes": []},
        "reviewThreads": {"pageInfo": {"hasNextPage": False, "endCursor": None}, "nodes": []},
    }
    fx = _write_pr_fixture(tmp_path / "fork_pr.json", pr_node)

    blocked = run_gh_pr_audit(repo="acme/example-service", pr_number=43, offline_fixture=fx)
    assert blocked["is_cross_repository"] is True
    assert blocked["ok"] is False
    assert "cross_repository_fork_blocked" in blocked["blocking_reasons"]

    allowed = run_gh_pr_audit(
        repo="acme/example-service",
        pr_number=43,
        offline_fixture=fx,
        allow_fork_prs=True,
    )
    assert allowed["is_cross_repository"] is True
    assert allowed["ok"] is True
    assert "cross_repository_fork_blocked" not in allowed["blocking_reasons"]


def test_verify_merged_pr_ancestor_squash_patch_id_mismatch_and_late_push_race(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    base_sha = _init_git_repo(repo)

    _git(repo, "checkout", "-b", "feat/direct")
    (repo / "app.py").write_text("VALUE = 2\n", encoding="utf-8")
    _git(repo, "add", "app.py")
    _git(repo, "commit", "-m", "feat direct")
    direct_head = _git(repo, "rev-parse", "HEAD")

    _git(repo, "checkout", "main")
    _git(repo, "merge", "--no-ff", "feat/direct", "-m", "merge feat/direct")
    direct_merge = _git(repo, "rev-parse", "HEAD")

    anc_res = verify_merged_pr(
        repo_dir=repo,
        head_sha=direct_head,
        merge_sha=direct_merge,
        base_sha=base_sha,
        remote_head_sha=direct_head,
    )
    assert anc_res["ok"] is True
    assert anc_res["verified_mode"] == "ancestor"
    assert anc_res["unlanded_late_push_detected"] is False

    squash_base = direct_merge
    _git(repo, "checkout", "-b", "feat/squash")
    (repo / "feature.py").write_text("FLAG = True\n", encoding="utf-8")
    _git(repo, "add", "feature.py")
    _git(repo, "commit", "-m", "squash part 1")
    (repo / "feature.py").write_text("FLAG = True\nCOUNT = 3\n", encoding="utf-8")
    _git(repo, "add", "feature.py")
    _git(repo, "commit", "-m", "squash part 2")
    squash_head = _git(repo, "rev-parse", "HEAD")

    _git(repo, "checkout", "main")
    _git(repo, "merge", "--squash", "feat/squash")
    _git(repo, "commit", "-m", "squash feat/squash")
    squash_merge = _git(repo, "rev-parse", "HEAD")

    squash_ok = verify_merged_pr(
        repo_dir=repo,
        head_sha=squash_head,
        merge_sha=squash_merge,
        base_sha=squash_base,
        remote_head_sha=squash_head,
    )
    assert squash_ok["ok"] is True
    assert squash_ok["verified_mode"] == "squash_patch_id"
    assert squash_ok["head_patch_id"] == squash_ok["merge_patch_id"]

    _git(repo, "checkout", "feat/squash")
    (repo / "feature.py").write_text("FLAG = True\nCOUNT = 4\n", encoding="utf-8")
    _git(repo, "add", "feature.py")
    _git(repo, "commit", "-m", "late push after squash")
    late_push_head = _git(repo, "rev-parse", "HEAD")

    race_res = verify_merged_pr(
        repo_dir=repo,
        head_sha=squash_head,
        merge_sha=squash_merge,
        base_sha=squash_base,
        remote_head_sha=late_push_head,
    )
    assert race_res["ok"] is False
    assert race_res["verified_mode"] == "late_push_race"
    assert race_res["unlanded_late_push_detected"] is True

    mismatch_res = verify_merged_pr(
        repo_dir=repo,
        head_sha=late_push_head,
        merge_sha=squash_merge,
        base_sha=squash_base,
    )
    assert mismatch_res["ok"] is False
    assert mismatch_res["verified_mode"] == "squash_patch_id_mismatch"

    fx = _write_pr_fixture(
        tmp_path / "merged_pr.json",
        {
            "title": "Squash PR",
            "headRefOid": squash_head,
            "baseRefOid": squash_base,
            "mergeCommit": {"oid": squash_merge},
            "mergeStateStatus": "CLEAN",
            "reviewDecision": "APPROVED",
            "commits": {
                "nodes": [
                    {
                        "commit": {
                            "oid": squash_head,
                            "committedDate": "2026-12-20T00:00:00Z",
                            "statusCheckRollup": {"state": "SUCCESS"},
                        }
                    }
                ]
            },
            "reviews": {"pageInfo": {"hasNextPage": False, "endCursor": None}, "nodes": []},
            "comments": {"pageInfo": {"hasNextPage": False, "endCursor": None}, "nodes": []},
            "reviewThreads": {"pageInfo": {"hasNextPage": False, "endCursor": None}, "nodes": []},
        },
    )
    missing_head_res = run_gh_pr_audit(
        repo="acme/example-service",
        pr_number=44,
        offline_fixture=fx,
        verify_merged=True,
        repo_dir=repo,
    )
    assert missing_head_res["ok"] is False
    assert missing_head_res["merge_verification"]["verified_mode"] == "missing_expected_head_sha"

    integrated_ok = run_gh_pr_audit(
        repo="acme/example-service",
        pr_number=44,
        offline_fixture=fx,
        verify_merged=True,
        repo_dir=repo,
        head_sha=squash_head,
        remote_head_sha=squash_head,
    )
    assert integrated_ok["ok"] is True
    assert integrated_ok["merge_verification"]["verified_mode"] == "squash_patch_id"

    integrated_race = run_gh_pr_audit(
        repo="acme/example-service",
        pr_number=44,
        offline_fixture=fx,
        verify_merged=True,
        repo_dir=repo,
        head_sha=squash_head,
        remote_head_sha=late_push_head,
    )
    assert integrated_race["ok"] is False
    assert "unlanded_late_push_detected" in integrated_race["blocking_reasons"]


def test_state_laws_sync_manifest_tracks_and_detects_formal_model_drift(tmp_path: Path) -> None:
    src_machines = resolve_harness_home() / "machines"
    copied_machines = tmp_path / "machines"
    shutil.copytree(src_machines, copied_machines)

    manifest_path = tmp_path / "state-sync-manifest.json"
    manifest = compute_machine_coverage_manifest(copied_machines)
    assert "pr-converge/machine.toml" in manifest["files"]
    assert "pr-converge/nodes/pr_ops.py" in manifest["files"]
    assert "bmad-gsd-wave/machine.toml" in manifest["files"]
    assert "bmad-gsd-wave/nodes/wave_ops.py" in manifest["files"]
    assert manifest["missing_files"] == []

    same_path_res = run_state_laws(
        machines_dir=copied_machines,
        write_sync_manifest=manifest_path,
        verify_sync_manifest=manifest_path,
    )
    assert same_path_res["ok"] is False
    assert any(
        "cannot simultaneously write and verify the same sync manifest path" in v
        for v in same_path_res["violations"]
    )
    assert not manifest_path.exists()

    write_res = run_state_laws(
        machines_dir=copied_machines,
        write_sync_manifest=manifest_path,
    )
    assert write_res["ok"] is True, write_res["violations"]
    assert manifest_path.is_file()

    verify_ok_res = run_state_laws(
        machines_dir=copied_machines,
        verify_sync_manifest=manifest_path,
    )
    assert verify_ok_res["ok"] is True, verify_ok_res["violations"]

    pr_ops = copied_machines / "pr-converge/nodes/pr_ops.py"
    pr_ops.write_text(pr_ops.read_text(encoding="utf-8") + "\nDRIFT_SENTINEL = 1\n", encoding="utf-8")

    drift_res = run_state_laws(
        machines_dir=copied_machines,
        verify_sync_manifest=manifest_path,
    )
    assert drift_res["ok"] is False
    assert any("formal_model_drift" in v and "pr-converge/nodes/pr_ops.py" in v for v in drift_res["violations"])


def test_worktree_audit_classifies_dirty_unmerged_and_reapable_read_only(tmp_path: Path) -> None:
    repo = tmp_path / "main-repo"
    _init_git_repo(repo)

    wt_root = tmp_path / "worktrees"
    wt_root.mkdir()

    wt_merged = wt_root / "wt-merged"
    _git(repo, "worktree", "add", "-b", "branch-merged", str(wt_merged), "main")

    wt_unmerged = wt_root / "wt-unmerged"
    _git(repo, "worktree", "add", "-b", "branch-unmerged", str(wt_unmerged), "main")
    (wt_unmerged / "unmerged.py").write_text("X = 1\n", encoding="utf-8")
    _git(wt_unmerged, "add", "unmerged.py")
    _git(wt_unmerged, "commit", "-m", "unmerged commit")

    wt_dirty = wt_root / "wt-dirty"
    _git(repo, "worktree", "add", "-b", "branch-dirty", str(wt_dirty), "main")
    (wt_dirty / "scratch.py").write_text("DIRTY = True\n", encoding="utf-8")

    audit = run_worktree_audit(repo_dir=repo, worktree_root=wt_root, base_ref="main")
    assert audit["ok"] is True
    assert audit["counts"]["total"] == 3
    assert audit["counts"]["active_dirty"] == 1
    assert audit["counts"]["unmerged_clean"] == 1
    assert audit["counts"]["merged_clean_reapable"] == 1
    assert audit["total_disk_bytes"] > 0

    by_branch = {row["branch"]: row for row in audit["worktrees"]}
    assert by_branch["branch-dirty"]["classification"] == "active_dirty"
    assert by_branch["branch-dirty"]["dirty_file_count"] == 1
    assert by_branch["branch-unmerged"]["classification"] == "unmerged_clean"
    assert by_branch["branch-unmerged"]["merged_into_base"] is False
    assert by_branch["branch-merged"]["classification"] == "merged_clean_reapable"
    assert by_branch["branch-merged"]["merged_into_base"] is True
    assert wt_merged.exists()
    assert wt_dirty.exists()


def test_needs_you_sweep_categorizes_open_prs_with_zero_llm_tokens() -> None:
    fake_prs = [
        {
            "number": 101,
            "title": "\x1b[31mBroken CI PR\x1b[0m",
            "url": "https://github.com/acme/example-service/pull/101",
            "isDraft": False,
            "mergeStateStatus": "CLEAN",
            "reviewDecision": "APPROVED",
            "statusCheckRollup": [{"conclusion": "FAILURE", "state": "COMPLETED"}],
        },
        {
            "number": 102,
            "title": "Needs rebase",
            "url": "https://github.com/acme/example-service/pull/102",
            "isDraft": False,
            "mergeStateStatus": "DIRTY",
            "reviewDecision": "APPROVED",
            "statusCheckRollup": [{"conclusion": "SUCCESS", "state": "COMPLETED"}],
        },
        {
            "number": 103,
            "title": "WIP draft",
            "url": "https://github.com/acme/example-service/pull/103",
            "isDraft": True,
            "mergeStateStatus": "CLEAN",
            "reviewDecision": "",
            "statusCheckRollup": [],
        },
        {
            "number": 104,
            "title": "Ship it",
            "url": "https://github.com/acme/example-service/pull/104",
            "isDraft": False,
            "mergeStateStatus": "CLEAN",
            "reviewDecision": "APPROVED",
            "statusCheckRollup": [{"conclusion": "SUCCESS", "state": "COMPLETED"}],
        },
    ]

    def _runner(repo: str) -> tuple[int, str, str]:
        assert repo == "acme/example-service"
        return 0, json.dumps(fake_prs), ""

    res = run_needs_you_sweep(repos=["acme/example-service"], gh_runner=_runner)
    assert res["ok"] is True
    assert res["llm_tokens_used"] == 0
    assert res["total_open_prs"] == 4
    assert [p["number"] for p in res["failing_checks"]] == [101]
    assert res["failing_checks"][0]["title"] == "Broken CI PR"
    assert [p["number"] for p in res["changes_requested_or_conflicts"]] == [102]
    assert [p["number"] for p in res["drafts"]] == [103]
    assert [p["number"] for p in res["ready_to_merge"]] == [104]


def test_v32_templates_contain_verified_not_verified_5_rung_and_4_h2_ui_map() -> None:
    templates_dir = resolve_harness_home() / "templates"
    verdict_md = (templates_dir / "code-review-verdict.md").read_text(encoding="utf-8")
    assert "## VERIFIED" in verdict_md
    assert "## NOT VERIFIED" in verdict_md
    assert "5-Rung Blast-Radius Safety Proof" in verdict_md
    assert "Rung 1" in verdict_md and "Rung 5" in verdict_md

    ui_map_md = (templates_dir / "ui-feature-map.md").read_text(encoding="utf-8")
    assert "## 1. Sub-features" in ui_map_md
    assert "## 2. How to get to it (user POV)" in ui_map_md
    assert "## 3. Driving it with control-<app> (ARIA / data-action-id)" in ui_map_md
    assert "## 4. Gotchas & Settle Rules" in ui_map_md

def test_sanitize_untrusted_pr_text_strips_c1_csi_and_c1_controls() -> None:
    dirty = "\x9b31mC1RED\x9b0m\x85\x90\x9fCLEAN"
    cleaned = sanitize_untrusted_pr_text(dirty)
    assert "\x9b" not in cleaned
    assert "\x85" not in cleaned
    assert "\x90" not in cleaned
    assert "\x9f" not in cleaned
    assert cleaned == "C1REDCLEAN"


def test_gh_pr_audit_fail_closed_thread_pagination_and_comment_triage(tmp_path: Path) -> None:
    fx = _write_pr_fixture(
        tmp_path / "truncated_threads_pr.json",
        {
            "title": "Pagination truncation check",
            "headRefName": "feat/paginate",
            "headRefOid": "aaaa1111bbbb2222",
            "mergeStateStatus": "CLEAN",
            "reviewDecision": "APPROVED",
            "commits": {
                "nodes": [
                    {
                        "commit": {
                            "oid": "aaaa1111bbbb2222",
                            "committedDate": "2026-12-20T00:00:00Z",
                            "statusCheckRollup": {"state": "SUCCESS"},
                        }
                    }
                ]
            },
            "reviews": {
                "pageInfo": {"hasNextPage": False, "endCursor": None},
                "nodes": [
                    {
                        "author": {"login": "copilot-pull-request-reviewer[bot]"},
                        "state": "COMMENTED",
                        "body": "<details>Possible race condition on shared cache</details>",
                        "submittedAt": "2026-12-20T01:00:00Z",
                        "commit": {"oid": "aaaa1111bbbb2222"},
                    }
                ],
            },
            "comments": {"pageInfo": {"hasNextPage": False, "endCursor": None}, "nodes": []},
            "reviewThreads": {
                "pageInfo": {"hasNextPage": False, "endCursor": None},
                "nodes": [
                    {
                        "id": "T-trunc",
                        "isResolved": False,
                        "isOutdated": False,
                        "path": "src/app.py",
                        "line": 12,
                        "comments": {
                            "pageInfo": {"hasNextPage": True, "endCursor": "C100"},
                            "nodes": [
                                {
                                    "author": {"login": "copilot-pull-request-reviewer[bot]"},
                                    "body": "Null dereference bug when config is missing",
                                    "createdAt": "2026-12-20T01:00:00Z",
                                }
                            ],
                        },
                    }
                ],
            },
        },
    )
    res = run_gh_pr_audit(
        repo="acme/example-service",
        pr_number=55,
        offline_fixture=fx,
        require_copilot_head=True,
        triage_comments=True,
    )
    assert res["ok"] is False
    assert res["pagination_truncated"] is True
    assert res["incomplete_pagination"] is True
    assert "incomplete_graphql_pagination" in res["blocking_reasons"]
    assert "comment_triage" in res
    assert len(res["comment_triage"]) == 2
    assert all(item["triage"]["mode"] == "review_comment_triage" for item in res["comment_triage"])
    assert all(item["triage"]["ok"] is True for item in res["comment_triage"])


def test_verify_merged_catches_displaced_head_ref_oid_and_missing_merge_commit(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    base_sha = _init_git_repo(repo)

    _git(repo, "checkout", "-b", "feat/race")
    (repo / "app.py").write_text("VALUE = 10\n", encoding="utf-8")
    _git(repo, "add", "app.py")
    _git(repo, "commit", "-m", "reviewed commit")
    reviewed_head = _git(repo, "rev-parse", "HEAD")

    _git(repo, "checkout", "main")
    _git(repo, "merge", "--squash", "feat/race")
    _git(repo, "commit", "-m", "squash feat/race")
    merge_sha = _git(repo, "rev-parse", "HEAD")

    _git(repo, "checkout", "feat/race")
    (repo / "app.py").write_text("VALUE = 11\n", encoding="utf-8")
    _git(repo, "add", "app.py")
    _git(repo, "commit", "-m", "displaced late push")
    displaced_head = _git(repo, "rev-parse", "HEAD")

    fx_displaced = _write_pr_fixture(
        tmp_path / "displaced_pr.json",
        {
            "title": "Displaced headRefOid PR",
            "headRefName": "feat/race",
            "headRefOid": displaced_head,
            "baseRefOid": base_sha,
            "mergeCommit": {"oid": merge_sha},
            "mergeStateStatus": "CLEAN",
            "reviewDecision": "APPROVED",
            "commits": {
                "nodes": [
                    {
                        "commit": {
                            "oid": displaced_head,
                            "committedDate": "2026-12-20T00:00:00Z",
                            "statusCheckRollup": {"state": "SUCCESS"},
                        }
                    }
                ]
            },
            "reviews": {"pageInfo": {"hasNextPage": False, "endCursor": None}, "nodes": []},
            "comments": {"pageInfo": {"hasNextPage": False, "endCursor": None}, "nodes": []},
            "reviewThreads": {"pageInfo": {"hasNextPage": False, "endCursor": None}, "nodes": []},
        },
    )
    res_displaced = run_gh_pr_audit(
        repo="acme/example-service",
        pr_number=56,
        offline_fixture=fx_displaced,
        verify_merged=True,
        repo_dir=repo,
        head_sha=reviewed_head,
    )
    assert res_displaced["ok"] is False
    assert res_displaced["merge_verification"]["unlanded_late_push_detected"] is True
    assert "unlanded_late_push_detected" in res_displaced["blocking_reasons"]

    fx_no_merge = _write_pr_fixture(
        tmp_path / "no_merge_commit_pr.json",
        {
            "title": "Unmerged PR",
            "headRefName": "feat/race",
            "headRefOid": reviewed_head,
            "baseRefOid": base_sha,
            "mergeCommit": None,
            "mergeStateStatus": "CLEAN",
            "reviewDecision": "APPROVED",
            "commits": {
                "nodes": [
                    {
                        "commit": {
                            "oid": reviewed_head,
                            "committedDate": "2026-12-20T00:00:00Z",
                            "statusCheckRollup": {"state": "SUCCESS"},
                        }
                    }
                ]
            },
            "reviews": {"pageInfo": {"hasNextPage": False, "endCursor": None}, "nodes": []},
            "comments": {"pageInfo": {"hasNextPage": False, "endCursor": None}, "nodes": []},
            "reviewThreads": {"pageInfo": {"hasNextPage": False, "endCursor": None}, "nodes": []},
        },
    )
    res_no_merge = run_gh_pr_audit(
        repo="acme/example-service",
        pr_number=57,
        offline_fixture=fx_no_merge,
        verify_merged=True,
        repo_dir=repo,
        head_sha=reviewed_head,
        merge_sha=merge_sha,
    )
    assert res_no_merge["ok"] is False
    assert res_no_merge["merge_verification"]["verified_mode"] == "missing_merge_commit"


def test_state_laws_auto_verifies_default_sync_manifest_and_sync_commit_drift(
    tmp_path: Path,
    monkeypatch,
) -> None:
    fake_home = tmp_path / "harness_home"
    copied_machines = fake_home / "machines"
    shutil.copytree(resolve_harness_home() / "machines", copied_machines)
    default_manifest = copied_machines / "state_laws_sync.json"

    monkeypatch.setenv("SF_HARNESS_HOME", str(fake_home))

    write_res = run_state_laws(write_sync_manifest=default_manifest)
    assert write_res["ok"] is True, write_res["violations"]
    assert default_manifest.is_file()

    auto_ok = run_state_laws()
    assert auto_ok["ok"] is True, auto_ok["violations"]

    recorded = json.loads(default_manifest.read_text(encoding="utf-8"))
    recorded["sync_commit"] = "deadbeef1234567890"
    default_manifest.write_text(json.dumps(recorded, indent=2) + "\n", encoding="utf-8")

    auto_drift = run_state_laws()
    assert auto_drift["ok"] is False
    assert any("formal_model_drift: sync_commit drifted" in v for v in auto_drift["violations"])


def test_worktree_audit_protects_primary_failed_status_and_unresolvable_base_ref(
    tmp_path: Path,
    monkeypatch,
) -> None:
    import sf_gates.worktree_ops as worktree_ops_mod

    repo = tmp_path / "main-repo"
    _init_git_repo(repo)
    wt_root = tmp_path / "worktrees"
    wt_root.mkdir()
    wt_clean = wt_root / "wt-clean"
    _git(repo, "worktree", "add", "-b", "branch-clean", str(wt_clean), "main")

    primary_audit = run_worktree_audit(repo_dir=repo, base_ref="main")
    assert primary_audit["ok"] is True
    by_path = {row["path"]: row for row in primary_audit["worktrees"]}
    primary_row = by_path[str(repo.resolve())]
    assert primary_row["is_primary"] is True
    assert primary_row["classification"] == "primary_protected"
    assert primary_row["reapable"] is False

    bad_base_audit = run_worktree_audit(repo_dir=repo, worktree_root=wt_root, base_ref="nonexistent-base-ref")
    assert bad_base_audit["ok"] is True
    assert bad_base_audit["counts"]["merged_clean_reapable"] == 0
    assert bad_base_audit["counts"]["unknown_protected"] == 1
    assert bad_base_audit["worktrees"][0]["classification"] == "unknown_protected"
    assert bad_base_audit["worktrees"][0]["reapable"] is False

    real_run_cmd = worktree_ops_mod.run_cmd

    def _failing_status_cmd(cmd, cwd=None, **kwargs):
        if len(cmd) >= 3 and cmd[1] == "status" and cmd[2] == "--porcelain":
            return 128, "", "fatal: corrupt index"
        return real_run_cmd(cmd, cwd=cwd, **kwargs)

    monkeypatch.setattr(worktree_ops_mod, "run_cmd", _failing_status_cmd)
    failed_status_audit = run_worktree_audit(repo_dir=repo, worktree_root=wt_root, base_ref="main")
    assert failed_status_audit["ok"] is True
    assert failed_status_audit["counts"]["merged_clean_reapable"] == 0
    assert failed_status_audit["counts"]["unknown_protected"] == 1
    assert failed_status_audit["worktrees"][0]["classification"] == "unknown_protected"
    assert failed_status_audit["worktrees"][0]["reapable"] is False


def test_needs_you_sweep_blocks_review_required_pending_checks_and_flags_truncation() -> None:
    prs = [
        {
            "number": 201,
            "title": "Needs review approval",
            "url": "https://github.com/acme/example-service/pull/201",
            "isDraft": False,
            "mergeStateStatus": "CLEAN",
            "reviewDecision": "REVIEW_REQUIRED",
            "statusCheckRollup": [{"conclusion": "SUCCESS", "state": "COMPLETED"}],
        },
        {
            "number": 202,
            "title": "Checks still running",
            "url": "https://github.com/acme/example-service/pull/202",
            "isDraft": False,
            "mergeStateStatus": "CLEAN",
            "reviewDecision": "APPROVED",
            "statusCheckRollup": [{"status": "IN_PROGRESS", "conclusion": ""}],
        },
        {
            "number": 203,
            "title": "Blocked by branch protection",
            "url": "https://github.com/acme/example-service/pull/203",
            "isDraft": False,
            "mergeStateStatus": "BLOCKED",
            "reviewDecision": "APPROVED",
            "statusCheckRollup": [{"conclusion": "SUCCESS", "state": "COMPLETED"}],
        },
        {
            "number": 204,
            "title": "Unknown merge state",
            "url": "https://github.com/acme/example-service/pull/204",
            "isDraft": False,
            "mergeStateStatus": "UNKNOWN",
            "reviewDecision": "APPROVED",
            "statusCheckRollup": [{"conclusion": "SUCCESS", "state": "COMPLETED"}],
        },
        {
            "number": 205,
            "title": "Has hooks ready",
            "url": "https://github.com/acme/example-service/pull/205",
            "isDraft": False,
            "mergeStateStatus": "HAS_HOOKS",
            "reviewDecision": "APPROVED",
            "statusCheckRollup": [{"conclusion": "SUCCESS", "state": "COMPLETED"}],
        },
    ]
    res = run_needs_you_sweep(repos=["acme/example-service"], gh_runner=lambda _repo: prs)
    assert res["ok"] is True
    assert res["truncated_warning"] is False
    assert [p["number"] for p in res["ready_to_merge"]] == [205]
    assert [p["number"] for p in res["pending_review_or_checks"]] == [201, 202, 203, 204]

    many_prs = [
        {
            "number": i,
            "title": f"PR {i}",
            "url": f"https://github.com/acme/example-service/pull/{i}",
            "isDraft": False,
            "mergeStateStatus": "CLEAN",
            "reviewDecision": "APPROVED",
            "statusCheckRollup": [{"conclusion": "SUCCESS", "state": "COMPLETED"}],
        }
        for i in range(1, 201)
    ]
    trunc_res = run_needs_you_sweep(repos=["acme/example-service"], gh_runner=lambda _repo: many_prs)
    assert trunc_res["truncated_warning"] is True
    assert trunc_res["truncated_repos"] == ["acme/example-service"]



def test_merge_override_mismatch_and_locked_gitfile_primary_worktree(tmp_path: Path) -> None:
    from sf_gates.gh_pr_audit import _attach_merge_verification
    from sf_gates.worktree_ops import _classify_worktree, _is_primary_worktree, _parse_porcelain_worktrees

    mismatch_res = _attach_merge_verification(
        {"ok": True, "head_oid": "a" * 40, "merge_commit_oid": "b" * 40, "base_oid": "c" * 40, "blocking_reasons": []},
        verify_merged=True,
        repo_dir=tmp_path,
        head_sha="a" * 40,
        expected_head_sha="a" * 40,
        merge_sha="d" * 40,
        base_sha="c" * 40,
        remote_head_sha=None,
    )
    assert mismatch_res["ok"] is False
    assert mismatch_res["merge_verification"]["verified_mode"] == "merge_commit_mismatch"

    moved_head_res = _attach_merge_verification(
        {"ok": True, "head_oid": "f" * 40, "merge_commit_oid": "b" * 40, "base_oid": "c" * 40, "blocking_reasons": []},
        verify_merged=True,
        repo_dir=tmp_path,
        head_sha="a" * 40,
        expected_head_sha="a" * 40,
        merge_sha=None,
        base_sha="c" * 40,
        remote_head_sha="a" * 40,
    )
    assert moved_head_res["ok"] is False
    assert moved_head_res["merge_verification"]["unlanded_late_push_detected"] is True

    wt_dir = tmp_path / "sep-primary"
    wt_dir.mkdir()
    (wt_dir / ".git").write_text("gitdir: /tmp/separate.git\n", encoding="utf-8")
    assert _is_primary_worktree(wt_dir, wt_dir, True) is True

    porcelain = (
        f"worktree {wt_dir}\nHEAD {'1'*40}\nbranch refs/heads/main\n\n"
        f"worktree {tmp_path / 'linked-locked'}\nHEAD {'2'*40}\nbranch refs/heads/feat\nlocked reason\n"
    )
    parsed = _parse_porcelain_worktrees(porcelain)
    assert parsed[1]["locked"] is True
    assert _classify_worktree(is_primary=False, is_locked=True, dirty_count=0, merged_into_base=True) == "unknown_protected"


def test_pr_ops_merge_landing_verifier_fails_closed_on_missing_head_fetch_and_squash_mismatch(tmp_path: Path) -> None:
    import importlib.util
    import subprocess as _sp

    pr_ops_file = Path(__file__).resolve().parents[2] / "machines" / "pr-converge" / "nodes" / "pr_ops.py"
    spec = importlib.util.spec_from_file_location("pr_ops_v32_test", str(pr_ops_file))
    assert spec and spec.loader
    pr_ops = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(pr_ops)

    git_bin = pr_ops.GIT_BIN
    origin_dir = tmp_path / "origin.git"
    _sp.run([git_bin, "init", "--bare", "-b", "main", str(origin_dir)], check=True, capture_output=True)

    repo = tmp_path / "repo"
    repo.mkdir()
    _sp.run([git_bin, "init", "-b", "main"], cwd=repo, check=True, capture_output=True)
    _sp.run([git_bin, "config", "user.name", "Tester"], cwd=repo, check=True, capture_output=True)
    _sp.run([git_bin, "config", "user.email", "ci" + "@" + "local"], cwd=repo, check=True, capture_output=True)
    _sp.run([git_bin, "remote", "add", "origin", str(origin_dir)], cwd=repo, check=True, capture_output=True)

    (repo / "a.txt").write_text("base\n", encoding="utf-8")
    _sp.run([git_bin, "add", "a.txt"], cwd=repo, check=True, capture_output=True)
    _sp.run([git_bin, "commit", "-m", "base"], cwd=repo, check=True, capture_output=True)
    _sp.run([git_bin, "push", "origin", "main"], cwd=repo, check=True, capture_output=True)

    _sp.run([git_bin, "checkout", "-b", "feat/pr"], cwd=repo, check=True, capture_output=True)
    (repo / "feat.txt").write_text("feature_v1\n", encoding="utf-8")
    _sp.run([git_bin, "add", "feat.txt"], cwd=repo, check=True, capture_output=True)
    _sp.run([git_bin, "commit", "-m", "feat"], cwd=repo, check=True, capture_output=True)
    head_sha = _sp.run([git_bin, "rev-parse", "HEAD"], cwd=repo, check=True, capture_output=True, text=True).stdout.strip()

    _sp.run([git_bin, "checkout", "main"], cwd=repo, check=True, capture_output=True)
    (repo / "other.txt").write_text("displaced_main\n", encoding="utf-8")
    _sp.run([git_bin, "add", "other.txt"], cwd=repo, check=True, capture_output=True)
    _sp.run([git_bin, "commit", "-m", "advance main"], cwd=repo, check=True, capture_output=True)
    displaced_base_sha = _sp.run([git_bin, "rev-parse", "HEAD"], cwd=repo, check=True, capture_output=True, text=True).stdout.strip()

    (repo / "feat.txt").write_text("feature_v1\n", encoding="utf-8")
    _sp.run([git_bin, "add", "feat.txt"], cwd=repo, check=True, capture_output=True)
    _sp.run([git_bin, "commit", "-m", "squash feat"], cwd=repo, check=True, capture_output=True)
    good_squash_sha = _sp.run([git_bin, "rev-parse", "HEAD"], cwd=repo, check=True, capture_output=True, text=True).stdout.strip()
    _sp.run([git_bin, "push", "origin", "main"], cwd=repo, check=True, capture_output=True)

    mode = pr_ops._verify_merged_landing_fail_closed(
        str(repo),
        head_sha,
        good_squash_sha,
        displaced_base_sha,
        head_sha,
    )
    assert mode == "squash_patch_id"

    try:
        pr_ops._verify_merged_landing_fail_closed(str(repo), head_sha, good_squash_sha, displaced_base_sha, "")
        assert False, "missing post_head_oid must fail closed"
    except RuntimeError as exc:
        assert "late_push_race" in str(exc)

    (repo / "feat.txt").write_text("tampered_squash\n", encoding="utf-8")
    _sp.run([git_bin, "add", "feat.txt"], cwd=repo, check=True, capture_output=True)
    _sp.run([git_bin, "commit", "-m", "bad squash"], cwd=repo, check=True, capture_output=True)
    bad_squash_sha = _sp.run([git_bin, "rev-parse", "HEAD"], cwd=repo, check=True, capture_output=True, text=True).stdout.strip()
    _sp.run([git_bin, "push", "origin", "main"], cwd=repo, check=True, capture_output=True)

    try:
        pr_ops._verify_merged_landing_fail_closed(str(repo), head_sha, bad_squash_sha, displaced_base_sha, head_sha)
        assert False, "mismatched squash patch-id must fail closed"
    except RuntimeError as exc:
        assert "squash_patch_id_mismatch" in str(exc)
