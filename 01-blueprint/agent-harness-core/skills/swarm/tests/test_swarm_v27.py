from __future__ import annotations

import shlex
import subprocess
import sys
from pathlib import Path

import swarm


def test_validate_disjoint_lanes_passes_and_detects_collisions() -> None:
    clean = swarm.validate_disjoint_lanes(
        [
            {"name": "lane-a", "write_paths": ["src/alpha.py", "tests/test_alpha.py"]},
            {"name": "lane-b", "write_paths": ["src/beta.py", "docs/readme.md"]},
        ]
    )
    assert clean["ok"] is True
    assert clean["lane_count"] == 2
    assert clean["collisions"] == []

    exact_overlap = swarm.validate_disjoint_lanes(
        [
            {"name": "lane-a", "write_paths": ["src/shared.py"]},
            {"name": "lane-b", "write_paths": ["src/shared.py"]},
        ]
    )
    assert exact_overlap["ok"] is False
    assert exact_overlap["collisions"][0]["reason"] == "exact_overlap"

    nested_overlap = swarm.validate_disjoint_lanes(
        [
            {"name": "lane-a", "write_paths": ["src/pkg"]},
            {"name": "lane-b", "write_paths": ["src/pkg/sub/file.py"]},
        ]
    )
    assert nested_overlap["ok"] is False
    assert nested_overlap["collisions"][0]["reason"] == "nested_parent_child_overlap"


def _init_git_repo(path: Path) -> None:
    git_bin = swarm._resolve_git_bin()
    subprocess.run([git_bin, "init", "-q"], cwd=str(path), check=True)
    subprocess.run([git_bin, "config", "user.email", "test-bot"], cwd=str(path), check=True)
    subprocess.run([git_bin, "config", "user.name", "Test"], cwd=str(path), check=True)
    (path / "app.py").write_text("x = 1\n", encoding="utf-8")
    subprocess.run([git_bin, "add", "app.py"], cwd=str(path), check=True)
    subprocess.run([git_bin, "commit", "-q", "-m", "init"], cwd=str(path), check=True)


def test_score_best_of_n_picks_smallest_passing_diff_and_handles_all_fail(tmp_path: Path) -> None:
    wt_a = tmp_path / "cand_a"
    wt_b = tmp_path / "cand_b"
    wt_c = tmp_path / "cand_c"
    for d in (wt_a, wt_b, wt_c):
        d.mkdir()
        _init_git_repo(d)

    (wt_a / "app.py").write_text("x = 1\ny = 2\nz = 3\nw = 4\n", encoding="utf-8")
    (wt_b / "app.py").write_text("x = 2\n", encoding="utf-8")
    (wt_c / "app.py").write_text("raise SystemExit(1)\n", encoding="utf-8")

    py_cmd = f"{shlex.quote(sys.executable)} app.py"
    scored = swarm.score_best_of_n(
        [
            {"name": "cand_a", "worktree_path": str(wt_a)},
            {"name": "cand_b", "worktree_path": str(wt_b)},
            {"name": "cand_c", "worktree_path": str(wt_c)},
        ],
        eval_commands=[py_cmd],
        timeout_s=30.0,
    )
    assert scored["ok"] is True
    assert scored["passing_count"] == 2
    assert scored["winner"] == "cand_b"

    all_fail = swarm.score_best_of_n(
        [{"name": "cand_c", "worktree_path": str(wt_c)}],
        eval_commands=[py_cmd],
        timeout_s=30.0,
    )
    assert all_fail["ok"] is False
    assert all_fail["winner"] is None
    assert all_fail["passing_count"] == 0


def test_score_best_of_n_counts_committed_diffs_untracked_and_excludes_git_failures(tmp_path: Path) -> None:
    git_bin = swarm._resolve_git_bin()
    py_cmd = f"{shlex.quote(sys.executable)} app.py"

    wt_committed_big = tmp_path / "committed_big"
    wt_committed_small = tmp_path / "committed_small"
    wt_untracked = tmp_path / "untracked_cand"
    wt_non_git = tmp_path / "not_a_repo"
    for d in (wt_committed_big, wt_committed_small, wt_untracked):
        d.mkdir()
        _init_git_repo(d)
    wt_non_git.mkdir()
    (wt_non_git / "app.py").write_text("x = 1\n", encoding="utf-8")

    (wt_committed_big / "app.py").write_text("x = 1\na = 2\nb = 3\nc = 4\nd = 5\n", encoding="utf-8")
    subprocess.run([git_bin, "add", "app.py"], cwd=str(wt_committed_big), check=True)
    subprocess.run([git_bin, "commit", "-q", "-m", "big change"], cwd=str(wt_committed_big), check=True)

    (wt_committed_small / "app.py").write_text("x = 2\n", encoding="utf-8")
    subprocess.run([git_bin, "add", "app.py"], cwd=str(wt_committed_small), check=True)
    subprocess.run([git_bin, "commit", "-q", "-m", "small change"], cwd=str(wt_committed_small), check=True)

    (wt_untracked / "extra.py").write_text("line1 = 1\nline2 = 2\nline3 = 3\nline4 = 4\nline5 = 5\nline6 = 6\n", encoding="utf-8")

    scored = swarm.score_best_of_n(
        [
            {"name": "committed_big", "worktree_path": str(wt_committed_big)},
            {"name": "committed_small", "worktree_path": str(wt_committed_small)},
            {"name": "untracked_cand", "worktree_path": str(wt_untracked)},
            {"name": "not_a_repo", "worktree_path": str(wt_non_git)},
        ],
        eval_commands=[py_cmd],
        timeout_s=30.0,
    )
    by_name = {item["name"]: item for item in scored["results"]}
    assert by_name["committed_big"]["diff_lines"] > by_name["committed_small"]["diff_lines"]
    assert by_name["committed_small"]["diff_lines"] > 0
    assert by_name["untracked_cand"]["diff_lines"] == 6
    assert by_name["not_a_repo"]["git_ok"] is False
    assert by_name["not_a_repo"]["all_passed"] is False
    assert scored["winner"] == "committed_small"

    owned_violation = swarm.score_best_of_n(
        [
            {
                "name": "untracked_outside_owned",
                "worktree_path": str(wt_untracked),
                "owned_paths": ["app.py"],
            }
        ],
        eval_commands=[py_cmd],
        timeout_s=30.0,
    )
    assert owned_violation["ok"] is False
    assert owned_violation["results"][0]["git_ok"] is False
