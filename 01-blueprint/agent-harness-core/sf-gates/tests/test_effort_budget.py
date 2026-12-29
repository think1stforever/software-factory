from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from sf_gates.common import resolve_tool_bin
from sf_gates.effort_budget import run_gauge_effort
from sf_gates.intake import route_intake


def test_explicit_no_framework_answer_question() -> None:
    res = run_gauge_effort(
        prompt="do not do software factory or framework anything, answer the question"
    )
    assert res["ok"] is True
    assert res["intent_mode"] == "explicit_no_framework"
    assert res["effort_tier"] == "T0_INLINE"
    assert res["auto_open_pr"] is False
    assert res["background_swarm_allowed"] is False
    assert res["worktree_allowed"] is False
    assert res["max_concurrent_workers"] == 0
    assert res["max_total_spawns"] == 0


def test_pr398_hotfix_live_and_explain() -> None:
    res = run_gauge_effort(
        prompt="fix this and why does it take so long to load when I refresh",
        changed_files=2,
        changed_loc=100,
    )
    assert res["ok"] is True
    assert res["effort_tier"] == "T1_SURGICAL"
    assert res["intent_mode"] == "hotfix_live_and_explain"
    assert res["diff_source"] == "explicit"
    assert res["answer_before_background_pr"] is True
    assert res["max_concurrent_workers"] == 1
    assert res["max_reviewers"] == 1
    assert res["max_total_spawns"] == 2
    assert res["worktree_allowed"] is False
    assert res["prefer_inline_execution"] is True
    assert res["background_swarm_allowed"] is False
    assert "[Effort: T1_SURGICAL | Intent: hotfix_live_and_explain |" in res["banner_tag"]


def test_t2_scoped_and_t3_wave_epic_loc_boundary() -> None:
    t2 = run_gauge_effort(
        prompt="refactor the auth handlers and update tests",
        changed_files=5,
        changed_loc=1000,
    )
    assert t2["ok"] is True
    assert t2["effort_tier"] == "T2_SCOPED"
    assert t2["max_concurrent_workers"] == 2
    assert t2["max_reviewers"] == 1
    assert t2["max_total_spawns"] == 4
    assert t2["worktree_allowed"] is True

    t3 = run_gauge_effort(
        prompt="refactor the auth handlers and update tests",
        changed_files=5,
        changed_loc=1001,
    )
    assert t3["ok"] is True
    assert t3["effort_tier"] == "T3_WAVE_EPIC"
    assert t3["max_concurrent_workers"] >= 8
    assert t3["background_swarm_allowed"] is True
    assert t3["worktree_allowed"] is True


def test_explicit_swarm_audit_promotes_to_t3() -> None:
    res = run_gauge_effort(
        prompt="send out agents to verify every equation in our project"
    )
    assert res["ok"] is True
    assert res["intent_mode"] == "explicit_swarm_audit"
    assert res["effort_tier"] == "T3_WAVE_EPIC"
    assert res["background_swarm_allowed"] is True
    assert res["worktree_allowed"] is True


def test_answer_only_read_only_and_deep_scout() -> None:
    simple = run_gauge_effort(prompt="explain how the retry backoff works")
    assert simple["ok"] is True
    assert simple["intent_mode"] == "answer_only"
    assert simple["effort_tier"] == "T0_INLINE"
    assert simple["max_concurrent_workers"] == 0
    assert simple["max_total_spawns"] == 0
    assert simple["auto_open_pr"] is False

    deep = run_gauge_effort(prompt="inspect all repositories for historical log audit")
    assert deep["ok"] is True
    assert deep["intent_mode"] == "answer_only"
    assert deep["effort_tier"] == "T0_INLINE"
    assert deep["max_total_spawns"] == 1


def test_per_sha_reviewer_spawn_rejected() -> None:
    res = run_gauge_effort(
        prompt="fix login regression",
        changed_files=2,
        changed_loc=60,
        check_spawn="reviewer:premerge-verify-41d18dab",
    )
    assert res["ok"] is False
    assert res["spawn_check"]["spawn_allowed"] is False
    assert res["spawn_check"]["violation"] == "per_sha_or_duplicate_reviewer_forbidden"


def test_stateful_spawn_ledger_reuse_and_budget_cap(tmp_path: Path) -> None:
    kwargs = dict(
        prompt="fix dashboard refresh bug",
        changed_files=2,
        changed_loc=80,
        task_id="pr398",
        harness_home=tmp_path,
    )
    r1 = run_gauge_effort(**kwargs, record_spawn="worker:worker-pr398")
    assert r1["ok"] is True
    assert r1["spawns_used"] == 1
    assert r1["spawns_remaining"] == 1

    r2 = run_gauge_effort(**kwargs, record_spawn="reviewer:reviewer-pr398")
    assert r2["ok"] is True
    assert r2["spawns_used"] == 2
    assert r2["spawns_remaining"] == 0

    r_reuse = run_gauge_effort(**kwargs, record_spawn="reviewer:reviewer-pr398")
    assert r_reuse["ok"] is True
    assert r_reuse["spawn_check"]["reused"] is True
    assert r_reuse["spawns_used"] == 2

    r_dup_rev = run_gauge_effort(**kwargs, check_spawn="reviewer:reviewer-second")
    assert r_dup_rev["ok"] is False
    assert r_dup_rev["spawn_check"]["violation"] == "duplicate_reviewer_handle_use_agent_message_instead"

    r_cap = run_gauge_effort(**kwargs, check_spawn="worker:worker-fix2")
    assert r_cap["ok"] is False
    assert r_cap["spawn_check"]["violation"] == "spawn_budget_exhausted"

    r_override = run_gauge_effort(
        **kwargs,
        record_spawn="worker:worker-fix2",
        escalate_override=True,
    )
    assert r_override["ok"] is True
    assert r_override["spawns_used"] == 3


def test_invalid_task_id_rejected(tmp_path: Path) -> None:
    with pytest.raises(ValueError):
        run_gauge_effort(
            prompt="fix bug",
            task_id="../escape",
            harness_home=tmp_path,
        )


def test_git_diff_measurement(tmp_path: Path) -> None:
    git_bin = resolve_tool_bin("git")
    subprocess.run([git_bin, "init"], cwd=tmp_path, check=True, capture_output=True)
    subprocess.run([git_bin, "config", "user.email", "ci" + "@" + "local"], cwd=tmp_path, check=True, capture_output=True)
    subprocess.run([git_bin, "config", "user.name", "Test"], cwd=tmp_path, check=True, capture_output=True)
    tracked = tmp_path / "app.py"
    tracked.write_text("x = 1\n", encoding="utf-8")
    subprocess.run([git_bin, "add", "app.py"], cwd=tmp_path, check=True, capture_output=True)
    subprocess.run([git_bin, "commit", "-m", "init"], cwd=tmp_path, check=True, capture_output=True)

    tracked.write_text("x = 1\n" + "\n".join(f"v{i} = {i}" for i in range(60)) + "\n", encoding="utf-8")
    extra = tmp_path / "helper.py"
    extra.write_text("def f():\n    return 1\n", encoding="utf-8")

    res = run_gauge_effort(prompt="fix app loader", repo_dir=tmp_path)
    assert res["ok"] is True
    assert res["diff_source"] == "git_diff"
    assert res["changed_files"] == 2
    assert res["changed_loc"] >= 62
    assert res["effort_tier"] == "T1_SURGICAL"


def test_route_intake_embeds_effort_budget_preserving_banner() -> None:
    res = route_intake(prompt="fix the dashboard refresh bug and why does it take so long")
    assert res["ok"] is True
    assert res["banner"] == "[Framework: GSD — Quick]"
    assert "effort_budget" in res
    assert res["effort_budget"]["effort_tier"] == "T1_SURGICAL"
    assert res["effort_budget"]["intent_mode"] == "hotfix_live_and_explain"
    assert res["effort_banner"].startswith("[Framework: GSD — Quick] [Effort: T1_SURGICAL")


def test_r3_role_caps_enforced_for_t0_and_t1(tmp_path: Path) -> None:
    t0_worker = run_gauge_effort(
        prompt="fix typo in README",
        changed_files=1,
        changed_loc=5,
        task_id="t0-role",
        harness_home=tmp_path,
        check_spawn="worker:worker-probe",
    )
    assert t0_worker["effort_tier"] == "T0_INLINE"
    assert t0_worker["max_concurrent_workers"] == 0
    assert t0_worker["ok"] is False
    assert t0_worker["spawn_check"]["spawn_allowed"] is False
    assert t0_worker["spawn_check"]["violation"] == "worker_cap_exceeded"

    t0_rev = run_gauge_effort(
        prompt="fix typo in README",
        changed_files=1,
        changed_loc=5,
        task_id="t0-role",
        harness_home=tmp_path,
        check_spawn="reviewer:reviewer-probe",
    )
    assert t0_rev["ok"] is False
    assert t0_rev["spawn_check"]["violation"] == "reviewer_cap_exceeded"

    t1_kwargs = dict(
        prompt="fix login regression",
        changed_files=2,
        changed_loc=80,
        task_id="t1-role",
        harness_home=tmp_path,
    )
    w1 = run_gauge_effort(**t1_kwargs, record_spawn="worker:worker-first")
    assert w1["ok"] is True
    w1_reuse = run_gauge_effort(**t1_kwargs, record_spawn="worker:worker-first")
    assert w1_reuse["ok"] is True
    assert w1_reuse["spawn_check"]["reused"] is True
    w2 = run_gauge_effort(**t1_kwargs, check_spawn="worker:worker-other")
    assert w2["ok"] is False
    assert w2["spawn_check"]["spawn_allowed"] is False
    assert w2["spawn_check"]["violation"] == "worker_cap_exceeded"


def test_r3_negated_fanout_opts_out_of_swarm() -> None:
    res = run_gauge_effort(prompt="Fix typo. Do not fan out.")
    assert res["ok"] is True
    assert res["intent_mode"] != "explicit_swarm_audit"
    assert res["effort_tier"] == "T0_INLINE"
    assert res["background_swarm_allowed"] is False
    assert res["max_concurrent_workers"] == 0

    res2 = run_gauge_effort(prompt="Patch auth handler without subagents and no swarm.")
    assert res2["ok"] is True
    assert res2["intent_mode"] != "explicit_swarm_audit"
    assert res2["background_swarm_allowed"] is False
    assert res2["max_concurrent_workers"] == 0


def test_r3_concurrent_record_spawn_serialized_by_lock(tmp_path: Path) -> None:
    from concurrent.futures import ThreadPoolExecutor

    def attempt(idx: int) -> dict:
        return run_gauge_effort(
            prompt="fix login regression",
            changed_files=2,
            changed_loc=80,
            task_id="race-task",
            harness_home=tmp_path,
            record_spawn=f"worker:worker-race-{idx}",
        )

    with ThreadPoolExecutor(max_workers=6) as pool:
        results = list(pool.map(attempt, range(6)))

    allowed = [r for r in results if r["ok"]]
    rejected = [r for r in results if not r["ok"]]
    assert len(allowed) == 1
    assert len(rejected) == 5
    ledger_path = tmp_path / "telemetry" / "spawn-ledger" / "race-task.json"
    import json

    ledger_data = json.loads(ledger_path.read_text(encoding="utf-8"))
    assert len(ledger_data["spawns"]) == 1
    assert len(ledger_data["workers"]) == 1


def test_r4_cross_role_handle_collision_rejected(tmp_path: Path) -> None:
    import json

    kwargs = dict(
        prompt="fix login regression",
        changed_files=2,
        changed_loc=80,
        task_id="role-collision",
        harness_home=tmp_path,
    )
    r_worker = run_gauge_effort(**kwargs, record_spawn="worker:shared")
    assert r_worker["ok"] is True
    assert r_worker["spawn_check"]["reused"] is False

    r_rev_collision = run_gauge_effort(**kwargs, record_spawn="reviewer:shared")
    assert r_rev_collision["ok"] is False
    assert r_rev_collision["spawn_check"]["spawn_allowed"] is False
    assert r_rev_collision["spawn_check"]["reused"] is False
    assert r_rev_collision["spawn_check"]["violation"] == "handle_role_conflict"

    ledger_path = tmp_path / "telemetry" / "spawn-ledger" / "role-collision.json"
    ledger_data = json.loads(ledger_path.read_text(encoding="utf-8"))
    assert ledger_data["bindings"] == {"shared": "worker"}
    assert ledger_data["workers"] == ["shared"]
    assert ledger_data["reviewers"] == []
    assert ledger_data["reviewer_handle"] is None
