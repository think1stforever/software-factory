from __future__ import annotations

import subprocess
from pathlib import Path
from types import SimpleNamespace

import pytest

import swarm


def _init_git_repo(repo_dir: Path) -> None:
    git_bin = str(Path.home() / ".local" / "bin" / "git")
    subprocess.run([git_bin, "init", "-b", "main", str(repo_dir)], check=True, capture_output=True)
    subprocess.run([git_bin, "-C", str(repo_dir), "config", "user.email", "tester@localhost"], check=True, capture_output=True)
    subprocess.run([git_bin, "-C", str(repo_dir), "config", "user.name", "Test User"], check=True, capture_output=True)
    (repo_dir / "README.md").write_text("seed\n")
    subprocess.run([git_bin, "-C", str(repo_dir), "add", "README.md"], check=True, capture_output=True)
    subprocess.run([git_bin, "-C", str(repo_dir), "commit", "-m", "initial"], check=True, capture_output=True)


def test_build_worker_prompt_worker_and_verifier() -> None:
    worker_prompt = swarm.build_worker_prompt(
        "api-worker",
        "Build /health endpoint",
        owned_paths=["src/api.py"],
        off_limits=["src/cli.py"],
        checks=["uv run pytest tests/test_api.py"],
        topic="backend",
    )
    assert "api-worker (worker)" in worker_prompt
    assert "src/api.py" in worker_prompt
    assert "src/cli.py" in worker_prompt
    assert "[checkpoint]" in worker_prompt
    assert "[done]" in worker_prompt
    assert "Zero comments whatsoever" in worker_prompt
    assert "agent_message.send" in worker_prompt

    verifier_prompt = swarm.build_worker_prompt(
        "verifier",
        "Check API changes",
        role="verifier",
    )
    assert "verifier (verifier)" in verifier_prompt
    assert "Never edit, create, or delete product files" in verifier_prompt


def test_plan_swarm_sizing_and_verifier_default(tmp_path: Path) -> None:
    one_task = [{"name": "solo", "brief": "Fix bug"}]
    specs_one = swarm.plan_swarm(one_task, repo_root=tmp_path)
    assert len(specs_one) == 1
    assert specs_one[0]["name"] == "solo"
    assert specs_one[0]["model"] == "github-copilot/gemini-4-neon"
    assert specs_one[0]["thinking"] == "high"
    assert specs_one[0]["cwd"] == str(tmp_path.resolve())

    three_tasks = [
        {"name": "w1", "brief": "Slice 1", "owned_paths": ["a.py"]},
        {"name": "w2", "brief": "Slice 2", "owned_paths": ["b.py"]},
        {"name": "w3", "brief": "Slice 3", "owned_paths": ["c.py"]},
    ]
    specs_three = swarm.plan_swarm(three_tasks, repo_root=tmp_path)
    assert [s["name"] for s in specs_three] == ["w1", "w2", "w3", "verifier"]
    assert specs_three[-1]["model"] == "github-copilot/gemini-4-hydrogen"
    assert specs_three[-1]["thinking"] == "high"

    specs_no_verifier = swarm.plan_swarm(three_tasks, repo_root=tmp_path, include_verifier=False)
    assert [s["name"] for s in specs_no_verifier] == ["w1", "w2", "w3"]


def test_plan_swarm_model_roster_guard() -> None:
    base_task = [{"name": "w1", "brief": "Work"}]

    for bad_model in (
        "github-copilot/gemini-4-carbon",
        "github-copilot/gpt-6-luna",
        "github-copilot/gpt-6.1-sol",
    ):
        with pytest.raises(ValueError, match="Disallowed model"):
            swarm.plan_swarm(base_task, worker_model=bad_model)

    with pytest.raises(ValueError, match="Disallowed thinking"):
        swarm.plan_swarm(base_task, worker_model="github-copilot/gemini-4-hydrogen", worker_thinking="low")

    with pytest.raises(ValueError, match="Disallowed thinking"):
        swarm.plan_swarm(base_task, worker_model="github-copilot/gemini-4-neon", worker_thinking="medium")

    for level in ("high", "xhigh"):
        neon_specs = swarm.plan_swarm(
            base_task, worker_model="github-copilot/gemini-4-neon", worker_thinking=level
        )
        assert neon_specs[0]["model"] == "github-copilot/gemini-4-neon"
        assert neon_specs[0]["thinking"] == level

    for level in ("medium", "high", "xhigh"):
        hydro_specs = swarm.plan_swarm(
            base_task, worker_model="github-copilot/gemini-4-hydrogen", worker_thinking=level
        )
        assert hydro_specs[0]["model"] == "github-copilot/gemini-4-hydrogen"
        assert hydro_specs[0]["thinking"] == level

    for level in ("medium", "high", "xhigh"):
        sol_specs = swarm.plan_swarm(
            base_task, worker_model="github-copilot/gpt-6.2-sol", worker_thinking=level
        )
        assert sol_specs[0]["model"] == "github-copilot/gpt-6.2-sol"
        assert sol_specs[0]["thinking"] == level

    terra_specs = swarm.plan_swarm(
        base_task, worker_model="github-copilot/gpt-6.1-terra", worker_thinking="high"
    )
    assert terra_specs[0]["model"] == "github-copilot/gpt-6.1-terra"
    assert terra_specs[0]["thinking"] == "high"

    with pytest.raises(ValueError, match="Disallowed thinking"):
        swarm.plan_swarm(
            base_task, worker_model="github-copilot/gpt-6.1-terra", worker_thinking="medium"
        )

    tiered_specs = swarm.plan_swarm(
        [
            {"name": "t1", "brief": "CRUD", "tier": "crud_fast"},
            {"name": "t2", "brief": "Scout", "tier": "scouting_deep_cache"},
            {"name": "t3", "brief": "Complex", "tier": "complex_alt"},
        ],
        include_verifier=False,
    )
    assert (tiered_specs[0]["model"], tiered_specs[0]["thinking"]) == (
        "github-copilot/gemini-4-hydrogen",
        "medium",
    )
    assert (tiered_specs[1]["model"], tiered_specs[1]["thinking"]) == (
        "github-copilot/gpt-6.2-sol",
        "medium",
    )
    assert (tiered_specs[2]["model"], tiered_specs[2]["thinking"]) == (
        "github-copilot/gpt-6.2-sol",
        "high",
    )

    with pytest.raises(ValueError, match="Unknown tier"):
        swarm.plan_swarm([{"name": "w1", "brief": "Work", "tier": "nonexistent"}])

    with pytest.raises(ValueError, match="Disallowed verifier thinking"):
        swarm.plan_swarm(base_task, include_verifier=True, verifier_thinking="medium")

    with pytest.raises(ValueError, match="Disallowed verifier model"):
        swarm.plan_swarm(
            base_task,
            include_verifier=True,
            verifier_model="github-copilot/gpt-6.1-terra",
            verifier_thinking="high",
        )


def test_plan_swarm_branch_requires_per_task_cwd(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="workspace='branch'"):
        swarm.plan_swarm([{"name": "w1", "brief": "Work"}], repo_root=tmp_path, workspace="branch")


def test_create_and_cleanup_worktrees(tmp_path: Path) -> None:
    repo_dir = tmp_path / "repo"
    repo_dir.mkdir()
    _init_git_repo(repo_dir)

    wt_root = tmp_path / "worktrees"
    created = swarm.create_worktrees(repo_dir, ["api", "worker-2"], root_dir=wt_root)
    assert set(created) == {"api", "worker-2"}
    assert Path(created["api"]["path"]).is_dir()
    assert Path(created["worker-2"]["path"]).is_dir()
    assert created["api"]["branch"] == "swarm/api"
    assert created["worker-2"]["branch"] == "swarm/worker-2"

    specs = swarm.plan_swarm(
        [
            {"name": "api", "brief": "API slice", "cwd": created["api"]["path"]},
            {"name": "worker-2", "brief": "Worker 2 slice", "cwd": created["worker-2"]["path"]},
        ],
        repo_root=repo_dir,
        workspace="branch",
    )
    assert specs[0]["cwd"] == str(Path(created["api"]["path"]).resolve())

    removed = swarm.cleanup_worktrees(repo_dir, created, delete_branches=True)
    assert set(removed) == {"api", "worker-2"}
    assert not Path(created["api"]["path"]).exists()
    assert not Path(created["worker-2"]["path"]).exists()

    git_bin = str(Path.home() / ".local" / "bin" / "git")
    branches = subprocess.run(
        [git_bin, "-C", str(repo_dir), "branch", "--list", "swarm/*"],
        check=True,
        capture_output=True,
        text=True,
    ).stdout.strip()
    assert branches == ""


def test_format_board_status_and_watchdog_instruction() -> None:
    board_result = {
        "latest_seq": 7,
        "posts": [
            {"seq": 4, "sender": "w1", "message": "[checkpoint] stubs landed"},
            {"seq": 7, "sender": "w1", "message": "[done] tests passing"},
        ],
    }
    subagents = [
        SimpleNamespace(session_name="w1", status="completed", latest_progress_note="done"),
        {"name": "w2", "status": "running", "latest_progress_note": "running pytest"},
    ]
    table = swarm.format_board_status(board_result, subagents)
    assert "latest_seq=7" in table
    assert "w1 | completed | #7 | [done] tests passing" in table
    assert "w2 | running | - | running pytest" in table

    instruction = swarm.watchdog_instruction(topic="backend", max_alerts=4)
    assert "'backend'" in instruction
    assert "maximum 4 stall nudges" in instruction
