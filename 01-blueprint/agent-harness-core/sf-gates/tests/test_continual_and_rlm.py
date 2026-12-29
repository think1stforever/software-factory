from __future__ import annotations

import os
import time
from pathlib import Path

from sf_gates.continual_learning import (
    run_analyze_trajectories,
    run_bootstrap_prune,
    run_continual_learn,
)
from sf_gates.rlm_exec import run_rlm_exec


def test_rlm_exec_explicit_persistence_and_secret_exclusion(tmp_path: Path) -> None:
    sample = tmp_path / "data.txt"
    sample.write_text("\n".join(f"row-{i}" for i in range(1, 50)), encoding="utf-8")

    r1 = run_rlm_exec(
        code=(
            "txt = read_file('data.txt'); "
            "ephemeral_tok = 'gh' + 'p_' + ('A' * 28); "
            "save_var('lines_n', len(txt.splitlines())); "
            "save_var('bad_secret', ephemeral_tok); "
            "STATE['lines_n']"
        ),
        session_id="sess-a",
        cwd=tmp_path,
        harness_home=tmp_path / "harness",
    )
    assert r1["ok"] is True
    assert r1["result"] == "49"
    assert r1["persisted_vars"] == ["lines_n"]
    assert "bad_secret" in r1["dropped_vars"]

    r2 = run_rlm_exec(
        code="print(lines_n, slice_lines('data.txt', 2, 3))",
        session_id="sess-a",
        cwd=tmp_path,
        harness_home=tmp_path / "harness",
    )
    assert r2["ok"] is True
    assert "49" in r2["stdout"]
    assert "2: row-2" in r2["stdout"]

    r_reset = run_rlm_exec(reset=True, session_id="sess-a", harness_home=tmp_path / "harness")
    assert r_reset["reset"] is True
    assert r_reset["persisted_vars"] == []


def test_continual_learn_enforces_poteto_gate_and_syncs_harnesses(tmp_path: Path) -> None:
    h_home = tmp_path / "harness"
    ws = tmp_path / "workspace"
    h_home.mkdir()
    (h_home / "AGENTS.md").write_text("# Contract\n", encoding="utf-8")

    scar_res = run_continual_learn(
        "record",
        title="Hotfix scar",
        content="Workaround for bug in auth.py:142 on sub-1234abcd",
        harness_home=h_home,
    )
    assert scar_res["ok"] is False
    assert scar_res.get("rejected_overfitted") is True

    policy_res = run_continual_learn(
        "record",
        title="Cross-session workflow preference",
        content="Always use read-only cross-family verification policy before merge.",
        occurrences=3,
        distinct_sessions=3,
        harness_home=h_home,
    )
    assert policy_res["ok"] is True
    assert policy_res["entry"]["scope"] == "turn0"

    tactic_res = run_continual_learn(
        "record",
        title="Snowflake pagination helper",
        content="Paginate large result cursors in chunks of 5000 rows.",
        occurrences=1,
        distinct_sessions=1,
        harness_home=h_home,
    )
    assert tactic_res["ok"] is True
    assert tactic_res["entry"]["scope"] == "on_demand"
    assert (h_home / "skills" / "software-factory" / "learned-tactics.md").is_file()

    sync_res = run_continual_learn("sync", harness_home=h_home, workspace=ws)
    assert sync_res["ok"] is True
    assert (ws / ".github" / "copilot-instructions.md").is_file()
    assert (ws / ".cursor" / "rules" / "software-factory-learned.mdc").is_file()
    assert (ws / "CLAUDE.md").is_file()
    assert "SF_CONTINUAL_LEARNING_START" in (ws / "CLAUDE.md").read_text(encoding="utf-8")


def test_analyze_trajectories_and_one_time_bootstrap_prune(tmp_path: Path) -> None:
    h_home = tmp_path / "harness"
    sess_dir = h_home / "sessions"
    skills_dir = h_home / "skills"
    sess_dir.mkdir(parents=True)
    for idx in range(20):
        (sess_dir / f"s{idx}.jsonl").write_text(
            '{"verdict": "APPROVED", "reviewer_model": "github-copilot/gpt-6.2-sol", "skill": "swarm"}\n'
            '{"verdict": "REWORK_REQUIRED", "reviewer_model": "github-copilot/gemini-4-neon"}\n',
            encoding="utf-8",
        )

    disabled_skill = skills_dir / "disabled-legacy-skill"
    disabled_skill.mkdir(parents=True)
    (disabled_skill / "SKILL.md").write_text(
        "---\nname: disabled-legacy-skill\ndisable-model-invocation: true\n---\nBody\n",
        encoding="utf-8",
    )

    unused_only_skill = skills_dir / "unused-report-only-skill"
    unused_only_skill.mkdir(parents=True)
    sm = unused_only_skill / "SKILL.md"
    sm.write_text("---\nname: unused-report-only-skill\ndescription: report only\n---\n", encoding="utf-8")
    old_ts = time.time() - (45 * 86400)
    os.utime(sm, (old_ts, old_ts))

    active_skill = skills_dir / "swarm"
    active_skill.mkdir(parents=True)
    (active_skill / "SKILL.md").write_text("---\nname: swarm\ndescription: active\n---\n", encoding="utf-8")

    (h_home / "settings.json.pre-sf-v27.bak").write_text("{}", encoding="utf-8")
    (h_home / "AGENTS.md").write_text(
        "# Rules\n"
        "- Enforce deterministic blast-radius verification before opening pull requests.\n"
        "- Enforce deterministic blast-radius verification before opening pull requests.\n",
        encoding="utf-8",
    )
    repo_dir = tmp_path / "repo"
    repo_dir.mkdir()
    (repo_dir / "AGENTS.md").write_text(
        "# Repo Rules\n"
        "- Require deterministic schema validation before deployment.\n"
        "- Require deterministic schema validation before deployment.\n",
        encoding="utf-8",
    )

    ana = run_analyze_trajectories(harness_home=h_home)
    assert ana["ok"] is True
    assert ana["review_and_trace_analysis"]["review_verdicts"]["approved"] == 20
    assert ana["review_and_trace_analysis"]["review_verdicts"]["rework_required"] == 20
    assert "unused-report-only-skill" in ana["unused_skill_candidates"]

    dry = run_bootstrap_prune(harness_home=h_home, repo_dir=repo_dir, apply=False, stale_days=30.0)
    assert dry["ok"] is True
    assert dry["bloat_finding_count"] >= 5

    applied = run_bootstrap_prune(harness_home=h_home, repo_dir=repo_dir, apply=True, stale_days=30.0)
    assert applied["ok"] is True
    assert not disabled_skill.exists()
    assert unused_only_skill.exists()
    assert active_skill.exists()
    assert not (h_home / "settings.json.pre-sf-v27.bak").exists()
    inst_backups = [x for x in applied["archived_items"] if x["kind"] == "instruction_dedup"]
    assert len({x["archived_to"] for x in inst_backups}) == 2

    second = run_bootstrap_prune(harness_home=h_home, apply=True, stale_days=30.0)
    assert second["already_completed"] is True
