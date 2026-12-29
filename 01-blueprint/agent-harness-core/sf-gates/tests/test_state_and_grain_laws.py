from __future__ import annotations

import os

import json
import time
from pathlib import Path

from sf_gates.opal_contract import run_opal_contract
from sf_gates.sql_contract import run_sql_contract
from sf_gates.state_laws import (
    DodEvent,
    DodState,
    MachineSpec,
    PrEvent,
    PrState,
    WaveEvent,
    WaveState,
    _explore_machine,
    dod_enabled_events,
    dod_init,
    dod_invariants,
    dod_step,
    dod_transition_invariants,
    pr_enabled_events,
    pr_init,
    pr_invariants,
    pr_step,
    pr_transition_invariants,
    run_state_laws,
    verify_machine_toml_laws,
    wave_enabled_events,
    wave_init,
    wave_invariants,
    wave_step,
    wave_transition_invariants,
)


def test_run_state_laws_passes_all_three_machines_fast() -> None:
    t0 = time.perf_counter()
    res = run_state_laws()
    elapsed = time.perf_counter() - t0
    assert res["ok"] is True
    assert res["violations"] == []
    assert set(res["machines_verified"]) == {
        "dod_lifecycle",
        "bmad_gsd_wave",
        "pr_copilot_convergence",
    }
    assert res["reachable_states_explored"] > 50
    assert res["transitions_verified"] > 500
    assert res["random_traces_verified"] == 750
    assert res["mutant_detection_verified"] is True
    assert elapsed < 2.0


def test_run_state_laws_rejects_unknown_machine() -> None:
    res = run_state_laws(machines=["nonexistent_machine"])
    assert res["ok"] is False
    assert res["violations"]


def test_dod_lifecycle_invariants_and_mutant_caught() -> None:
    state = dod_init()
    state = dod_step(state, DodEvent.SUBMIT_VAGUE)
    state = dod_step(state, DodEvent.LOCK)
    assert state.status != "locked"
    state = dod_step(state, DodEvent.REQUEST_MUTATION)
    assert state.mutation_permitted is False

    ro = dod_step(dod_init(), DodEvent.SUBMIT_READONLY)
    ro = dod_step(ro, DodEvent.REQUEST_MUTATION)
    assert ro.mutation_permitted is False

    def broken_dod_step(s: DodState, e: DodEvent) -> DodState:
        if e is DodEvent.LOCK:
            return DodState(
                status="locked",
                source=s.source,
                has_concrete_criteria=s.has_concrete_criteria,
                is_readonly=s.is_readonly,
                mutation_permitted=False,
            )
        return dod_step(s, e)

    mutant = MachineSpec(
        name="dod_mutant",
        init=dod_init,
        enabled_events=dod_enabled_events,
        step=broken_dod_step,
        invariants=dod_invariants,
        transition_invariants=dod_transition_invariants,
    )
    _, _, _, violations = _explore_machine(mutant, max_depth=4, random_traces=10, seed=1)
    assert any("Inv_VagueNeverLocked" in v for v in violations)


def test_wave_invariants_and_self_review_mutant_caught() -> None:
    state = wave_step(wave_init(), WaveEvent.INIT_WAVE)
    state = wave_step(state, WaveEvent.RUN_GATES_PASS)
    state = wave_step(state, WaveEvent.REVIEW_APPROVE_CURRENT_SHA)
    state = wave_step(state, WaveEvent.MUTATE_CODE_NEW_SHA)
    assert state.reviewed_sha != state.head_sha
    state = wave_step(state, WaveEvent.FINALIZE_WAVE)
    assert state.phase != "finalized"

    def broken_wave_step(s: WaveState, e: WaveEvent) -> WaveState:
        if e is WaveEvent.ASSIGN_SELF_REVIEWER:
            return WaveState(
                phase=s.phase,
                attempt_count=s.attempt_count,
                rework_round=s.rework_round,
                max_reworks=s.max_reworks,
                local_review_round=s.local_review_round,
                max_local_review_rounds=s.max_local_review_rounds,
                dod_locked=s.dod_locked,
                gates_green=s.gates_green,
                reviewer_is_author=True,
                review_verdict=s.review_verdict,
                head_sha=s.head_sha,
                reviewed_sha=s.reviewed_sha,
            )
        return wave_step(s, e)

    mutant = MachineSpec(
        name="wave_mutant",
        init=wave_init,
        enabled_events=wave_enabled_events,
        step=broken_wave_step,
        invariants=wave_invariants,
        transition_invariants=wave_transition_invariants,
    )
    _, _, _, violations = _explore_machine(mutant, max_depth=4, random_traces=10, seed=2)
    assert any("Inv_NoSelfReview" in v for v in violations)


def test_pr_convergence_push_invalidates_stale_review_and_blocks_pause() -> None:
    state = pr_init()
    state = pr_step(state, PrEvent.REQUEST_COPILOT_REVIEW)
    state = pr_step(state, PrEvent.COPILOT_REVIEW_LANDS_CLEAN)
    state = pr_step(state, PrEvent.CI_PASSES)
    state = pr_step(state, PrEvent.ATTEMPT_PAUSE_MID_LOOP)
    assert state.paused_mid_loop is False
    state = pr_step(state, PrEvent.PUSH_COMMIT)
    assert state.copilot_reviewed_oid != state.head_oid
    state = pr_step(state, PrEvent.ATTEMPT_MERGE)
    assert state.phase != "merged"

    def broken_pr_step(s: PrState, e: PrEvent) -> PrState:
        if e is PrEvent.ATTEMPT_PAUSE_MID_LOOP:
            return PrState(
                phase="paused",
                head_oid=s.head_oid,
                copilot_reviewed_oid=s.copilot_reviewed_oid,
                unresolved_threads=s.unresolved_threads,
                details_findings=s.details_findings,
                top_level_actionable=s.top_level_actionable,
                ci_green=s.ci_green,
                copilot_requested_for_oid=s.copilot_requested_for_oid,
                paused_mid_loop=True,
                forbid_pausing_mid_loop=True,
            )
        return pr_step(s, e)

    mutant = MachineSpec(
        name="pr_pause_mutant",
        init=pr_init,
        enabled_events=pr_enabled_events,
        step=broken_pr_step,
        invariants=pr_invariants,
        transition_invariants=pr_transition_invariants,
    )
    _, _, _, violations = _explore_machine(mutant, max_depth=3, random_traces=5, seed=3)
    assert any("Inv_ZeroMidLoopPause" in v for v in violations)


def test_sql_contract_grain_keys_and_fanout_laws(tmp_path: Path) -> None:
    clean_sql = tmp_path / "clean.sql"
    clean_sql.write_text("SELECT a.id, b.val FROM t_a a JOIN t_b b ON a.id = b.id\n", encoding="utf-8")
    res_clean = run_sql_contract(file_path=clean_sql, grain_keys=["id", "event_date"])
    assert res_clean["ok"] is True
    assert "grain_law_sql" in res_clean
    assert "COUNT(DISTINCT HASH(id, event_date))" in res_clean["grain_law_sql"]
    assert res_clean["warnings"] == []

    hazard_sql = tmp_path / "hazard.sql"
    hazard_sql.write_text("SELECT * FROM t_a CROSS JOIN t_b\n", encoding="utf-8")
    res_hazard = run_sql_contract(file_path=hazard_sql)
    assert res_hazard["ok"] is True
    assert any("CROSS JOIN" in w for w in res_hazard["warnings"])

    bad_manifest = tmp_path / "bad_grain.json"
    bad_manifest.write_text(
        json.dumps(
            {
                "sql": "SELECT id FROM fact_events",
                "grain_keys": ["id"],
                "row_count": 120,
                "distinct_grain_count": 100,
                "pre_join_row_count": 100,
                "post_join_row_count": 120,
            }
        ),
        encoding="utf-8",
    )
    res_bad = run_sql_contract(file_path=bad_manifest, max_join_fanout_ratio=1.0)
    assert res_bad["ok"] is False
    assert any("grain uniqueness law" in e for e in res_bad["errors"])
    assert any("Join fan-out ratio" in e for e in res_bad["errors"])

    good_manifest = tmp_path / "good_grain.json"
    good_manifest.write_text(
        json.dumps(
            {
                "sql": "SELECT id FROM fact_events",
                "grain_keys": ["id"],
                "row_count": 100,
                "distinct_grain_count": 100,
                "pre_join_row_count": 100,
                "post_join_row_count": 100,
            }
        ),
        encoding="utf-8",
    )
    res_good = run_sql_contract(file_path=good_manifest, max_join_fanout_ratio=1.0)
    assert res_good["ok"] is True
    assert "COUNT(DISTINCT id)" in res_good["grain_law_sql"]


def test_opal_contract_grain_and_fanout_laws(tmp_path: Path) -> None:
    bad_manifest = tmp_path / "bad_opal_grain.json"
    bad_manifest.write_text(
        json.dumps(
            {
                "opal": "timechart 5m, count()",
                "timezone": "UTC",
                "columns": ["timestamp", "service", "count"],
                "grain_keys": ["timestamp", "service"],
                "row_count": 150,
                "distinct_grain_count": 120,
                "pre_join_row_count": 100,
                "max_fanout_ratio": 1.1,
            }
        ),
        encoding="utf-8",
    )
    res_bad = run_opal_contract(file_path=bad_manifest)
    assert res_bad["ok"] is False
    assert any("grain_keys uniqueness law" in e for e in res_bad["errors"])
    assert any("OPAL join/lookup fan-out ratio" in e for e in res_bad["errors"])

    good_manifest = tmp_path / "good_opal_grain.json"
    good_manifest.write_text(
        json.dumps(
            {
                "opal": "timechart 5m, count()",
                "timezone": "America/Los_Angeles",
                "columns": ["timestamp", "service", "count"],
                "grain_keys": ["timestamp", "service"],
                "row_count": 100,
                "distinct_grain_count": 100,
                "pre_join_row_count": 100,
            }
        ),
        encoding="utf-8",
    )
    res_good = run_opal_contract(file_path=good_manifest, max_fanout_ratio=1.05)
    assert res_good["ok"] is True
    assert res_good["metrics"]["fanout_ratio"] == 1.0
    assert res_good["metrics"]["duplicate_grain_rows"] == 0


def test_live_machine_toml_pr_bypass_mutant_caught(tmp_path: Path) -> None:
    live_root = Path(os.environ.get("SF_HARNESS_HOME") or (Path.home() / ".software-factory")) / "machines"
    pr_src = live_root / "pr-converge" / "machine.toml"
    wave_src = live_root / "bmad-gsd-wave" / "machine.toml"

    pr_dir = tmp_path / "pr-converge"
    wave_dir = tmp_path / "bmad-gsd-wave"
    pr_dir.mkdir(parents=True)
    wave_dir.mkdir(parents=True)
    wave_dir.joinpath("machine.toml").write_text(wave_src.read_text(encoding="utf-8"), encoding="utf-8")

    mutated_pr = pr_src.read_text(encoding="utf-8").replace(
        'ready_for_gate = "static-and-comment-gate"',
        'ready_for_gate = "merge-pr"',
    )
    pr_toml = pr_dir / "machine.toml"
    pr_toml.write_text(mutated_pr, encoding="utf-8")

    direct_violations = verify_machine_toml_laws(pr_toml, "pr_copilot_convergence")
    assert direct_violations
    assert any("bypasses" in v or "routes directly to merge state" in v for v in direct_violations)

    res = run_state_laws(machines=["pr_copilot_convergence"], machines_dir=tmp_path)
    assert res["ok"] is False
    assert any("pr_copilot_convergence" in v for v in res["violations"])


def test_live_machine_toml_wave_bypass_and_missing_toml_caught(tmp_path: Path) -> None:
    live_root = Path(os.environ.get("SF_HARNESS_HOME") or (Path.home() / ".software-factory")) / "machines"
    wave_src = live_root / "bmad-gsd-wave" / "machine.toml"

    missing_res = run_state_laws(machines=["bmad_gsd_wave"], machines_dir=tmp_path)
    assert missing_res["ok"] is False
    assert any("Missing required machine TOML" in v for v in missing_res["violations"])

    wave_dir = tmp_path / "bmad-gsd-wave"
    wave_dir.mkdir(parents=True)
    mutated_wave = wave_src.read_text(encoding="utf-8").replace(
        'next = "deterministic-gates"',
        'next = "finalize-wave"',
        1,
    )
    wave_toml = wave_dir / "machine.toml"
    wave_toml.write_text(mutated_wave, encoding="utf-8")

    res = run_state_laws(machines=["bmad_gsd_wave"], machines_dir=tmp_path)
    assert res["ok"] is False
    assert any("bypasses" in v or "routes directly to terminal success" in v for v in res["violations"])


def test_sql_and_opal_zero_fanout_and_invalid_numeric_validation(tmp_path: Path) -> None:
    sql_zero_pos = tmp_path / "sql_zero_pos.json"
    sql_zero_pos.write_text(
        json.dumps(
            {
                "sql": "SELECT id FROM t",
                "pre_join_row_count": 0,
                "post_join_row_count": 1,
            }
        ),
        encoding="utf-8",
    )
    res_sql_zp = run_sql_contract(file_path=sql_zero_pos, max_join_fanout_ratio=1.0)
    assert res_sql_zp["ok"] is False
    assert res_sql_zp["deltas"]["join_fanout_ratio"] == "inf"

    sql_zero_zero = tmp_path / "sql_zero_zero.json"
    sql_zero_zero.write_text(
        json.dumps(
            {
                "sql": "SELECT id FROM t",
                "pre_join_row_count": 0,
                "post_join_row_count": 0,
            }
        ),
        encoding="utf-8",
    )
    res_sql_zz = run_sql_contract(file_path=sql_zero_zero, max_join_fanout_ratio=1.0)
    assert res_sql_zz["ok"] is True
    assert res_sql_zz["deltas"]["join_fanout_ratio"] == 0.0

    opal_zero_pos = tmp_path / "opal_zero_pos.json"
    opal_zero_pos.write_text(
        json.dumps(
            {
                "opal": "filter x = 1",
                "row_count": 1,
                "pre_join_row_count": 0,
                "max_fanout_ratio": 1.0,
            }
        ),
        encoding="utf-8",
    )
    res_opal_zp = run_opal_contract(file_path=opal_zero_pos)
    assert res_opal_zp["ok"] is False
    assert res_opal_zp["metrics"]["fanout_ratio"] == "inf"

    opal_zero_zero = tmp_path / "opal_zero_zero.json"
    opal_zero_zero.write_text(
        json.dumps(
            {
                "opal": "filter x = 1",
                "row_count": 0,
                "pre_join_row_count": 0,
                "max_fanout_ratio": 1.0,
            }
        ),
        encoding="utf-8",
    )
    res_opal_zz = run_opal_contract(file_path=opal_zero_zero, min_rows=0)
    assert res_opal_zz["ok"] is True
    assert res_opal_zz["metrics"]["fanout_ratio"] == 0.0

    bad_sql_nums = tmp_path / "bad_sql_nums.json"
    bad_sql_nums.write_text(
        json.dumps(
            {
                "sql": "SELECT id FROM t",
                "grain_keys": ["id"],
                "row_count": None,
                "distinct_grain_count": -5,
                "pre_join_row_count": "bad",
                "post_join_row_count": 10,
            }
        ),
        encoding="utf-8",
    )
    res_sql_bad_nums = run_sql_contract(file_path=bad_sql_nums, max_join_fanout_ratio=float("nan"))
    assert res_sql_bad_nums["ok"] is False
    assert len(res_sql_bad_nums["errors"]) >= 4

    bad_opal_nums = tmp_path / "bad_opal_nums.json"
    bad_opal_nums.write_text(
        json.dumps(
            {
                "opal": "filter x = 1",
                "grain_keys": ["id"],
                "row_count": None,
                "distinct_grain_count": -1,
                "pre_join_row_count": "bad",
                "latency_ms": -10,
            }
        ),
        encoding="utf-8",
    )
    res_opal_bad_nums = run_opal_contract(file_path=bad_opal_nums, max_fanout_ratio=float("inf"))
    assert res_opal_bad_nums["ok"] is False
    assert len(res_opal_bad_nums["errors"]) >= 4

    missing_metrics_sql = tmp_path / "missing_metrics_sql.json"
    missing_metrics_sql.write_text(
        json.dumps({"sql": "SELECT id FROM t", "grain_keys": ["id"]}),
        encoding="utf-8",
    )
    res_missing_sql = run_sql_contract(file_path=missing_metrics_sql, max_join_fanout_ratio=1.0)
    assert res_missing_sql["ok"] is False
    assert any("missing required grain metrics" in e for e in res_missing_sql["errors"])
    assert any("missing required fan-out metrics" in e for e in res_missing_sql["errors"])

    missing_metrics_opal = tmp_path / "missing_metrics_opal.json"
    missing_metrics_opal.write_text(
        json.dumps({"opal": "filter x = 1", "grain_keys": ["id"]}),
        encoding="utf-8",
    )
    res_missing_opal = run_opal_contract(file_path=missing_metrics_opal, max_fanout_ratio=1.0)
    assert res_missing_opal["ok"] is False
    assert any("missing required grain metrics" in e for e in res_missing_opal["errors"])
    assert any("missing required fan-out metrics" in e for e in res_missing_opal["errors"])


def test_sql_unaliased_join_regex_and_grain_sql_aliases(tmp_path: Path) -> None:
    on_sql = tmp_path / "unaliased_on.sql"
    on_sql.write_text("SELECT * FROM a JOIN b ON a.id = b.id\n", encoding="utf-8")
    res_on = run_sql_contract(file_path=on_sql, grain_keys=["id"])
    assert res_on["ok"] is True
    assert res_on["warnings"] == []
    assert "AS row_count" in res_on["grain_law_sql"]
    assert "AS distinct_grain_count" in res_on["grain_law_sql"]

    using_sql = tmp_path / "unaliased_using.sql"
    using_sql.write_text("SELECT * FROM a JOIN b USING (id)\n", encoding="utf-8")
    res_using = run_sql_contract(file_path=using_sql)
    assert res_using["ok"] is True
    assert res_using["warnings"] == []

    missing_pred_sql = tmp_path / "missing_pred.sql"
    missing_pred_sql.write_text("SELECT * FROM a JOIN b WHERE a.x = 1\n", encoding="utf-8")
    res_missing = run_sql_contract(file_path=missing_pred_sql)
    assert res_missing["ok"] is True
    assert any("missing ON/USING predicate" in w for w in res_missing["warnings"])

    legacy_aliases_manifest = tmp_path / "legacy_aliases.json"
    legacy_aliases_manifest.write_text(
        json.dumps(
            {
                "sql": "SELECT id FROM t",
                "grain_keys": ["id"],
                "total_rows": 50,
                "distinct_grain_rows": 50,
            }
        ),
        encoding="utf-8",
    )
    res_legacy = run_sql_contract(file_path=legacy_aliases_manifest)
    assert res_legacy["ok"] is True
    assert res_legacy["deltas"]["duplicate_grain_rows"] == 0


def test_r2_machine_toml_exact_outcomes_and_node_bindings(tmp_path: Path) -> None:
    live_root = Path(os.environ.get("SF_HARNESS_HOME") or (Path.home() / ".software-factory")) / "machines"
    pr_src = live_root / "pr-converge" / "machine.toml"
    wave_src = live_root / "bmad-gsd-wave" / "machine.toml"

    rework_ok_pr = tmp_path / "pr_rework_ok.toml"
    rework_ok_pr.write_text(
        pr_src.read_text(encoding="utf-8").replace(
            'approve = "merge-pr", rework = "prepare-fix"',
            'rework_ok = "merge-pr", rework = "prepare-fix"',
            1,
        ),
        encoding="utf-8",
    )
    rework_ok_violations = verify_machine_toml_laws(rework_ok_pr, "pr_copilot_convergence")
    assert rework_ok_violations
    assert any("exact approval outcome" in v for v in rework_ok_violations)

    poll_gate_pr = tmp_path / "pr_poll_gate.toml"
    poll_gate_pr.write_text(
        pr_src.read_text(encoding="utf-8").replace(
            'run = "nodes/pr_ops.py:run_local_gates"',
            'run = "nodes/pr_ops.py:poll_pr"',
        ),
        encoding="utf-8",
    )
    poll_gate_violations = verify_machine_toml_laws(poll_gate_pr, "pr_copilot_convergence")
    assert poll_gate_violations
    assert any("invalid_node_binding" in v for v in poll_gate_violations)

    author_reviewer_wave = tmp_path / "wave_author_reviewer.toml"
    author_reviewer_wave.write_text(
        wave_src.read_text(encoding="utf-8").replace(
            'agent = { role = "reviewer", prompt = "prompts/independent_code_review.md" }',
            'agent = { role = "executor", prompt = "prompts/independent_code_review.md" }',
        ),
        encoding="utf-8",
    )
    author_rev_violations = verify_machine_toml_laws(author_reviewer_wave, "bmad_gsd_wave")
    assert author_rev_violations
    assert any("invalid_node_binding" in v for v in author_rev_violations)

    not_ok_wave = tmp_path / "wave_not_ok.toml"
    not_ok_wave.write_text(
        wave_src.read_text(encoding="utf-8").replace(
            'approve = "finalize-wave", rework = "implement-wave"',
            'not_ok = "finalize-wave", rework = "implement-wave"',
            1,
        ),
        encoding="utf-8",
    )
    not_ok_violations = verify_machine_toml_laws(not_ok_wave, "bmad_gsd_wave")
    assert not_ok_violations
    assert any("exact approval outcome" in v for v in not_ok_violations)


def test_r2_sql_and_opal_lossless_counts_consistency_and_overflow(tmp_path: Path) -> None:
    sql_inconsistent = tmp_path / "sql_inconsistent.json"
    sql_inconsistent.write_text(
        json.dumps(
            {
                "sql": "SELECT id FROM t",
                "join_fanout_ratio": 1,
                "pre_join_row_count": 0,
                "post_join_row_count": 1,
            }
        ),
        encoding="utf-8",
    )
    res_inc = run_sql_contract(file_path=sql_inconsistent, max_join_fanout_ratio=1.0)
    assert res_inc["ok"] is False
    assert any("inconsistent_fanout_metrics" in e for e in res_inc["errors"])
    assert res_inc["deltas"]["join_fanout_ratio"] == "inf"

    sql_fractional_and_huge = tmp_path / "sql_frac_huge.json"
    sql_fractional_and_huge.write_text(
        json.dumps(
            {
                "sql": "SELECT id FROM t",
                "grain_keys": ["id"],
                "row_count": 10**400,
                "distinct_grain_count": 0.7,
                "pre_join_row_count": 10**400,
                "post_join_row_count": 1.5,
            }
        ),
        encoding="utf-8",
    )
    res_sql_fh = run_sql_contract(file_path=sql_fractional_and_huge, max_join_fanout_ratio=1.0)
    assert res_sql_fh["ok"] is False
    assert any("Out-of-range" in e for e in res_sql_fh["errors"])
    assert any("Fractional" in e for e in res_sql_fh["errors"])

    sql_distinct_gt_rows = tmp_path / "sql_distinct_gt_rows.json"
    sql_distinct_gt_rows.write_text(
        json.dumps(
            {
                "sql": "SELECT id FROM t",
                "grain_keys": ["id"],
                "row_count": 10,
                "distinct_grain_count": 12,
            }
        ),
        encoding="utf-8",
    )
    res_sql_dgt = run_sql_contract(file_path=sql_distinct_gt_rows)
    assert res_sql_dgt["ok"] is False
    assert any("invalid grain metrics" in e for e in res_sql_dgt["errors"])

    opal_fractional = tmp_path / "opal_frac.json"
    opal_fractional.write_text(
        json.dumps(
            {
                "opal": "filter x = 1",
                "row_count": 0.4,
                "pre_join_row_count": 0.4,
                "max_fanout_ratio": 1.0,
            }
        ),
        encoding="utf-8",
    )
    res_opal_frac = run_opal_contract(file_path=opal_fractional, min_rows=0)
    assert res_opal_frac["ok"] is False
    assert any("Fractional" in e for e in res_opal_frac["errors"])

    opal_huge = tmp_path / "opal_huge.json"
    opal_huge.write_text(
        json.dumps(
            {
                "opal": "filter x = 1",
                "grain_keys": ["id"],
                "row_count": 10**400,
                "distinct_grain_count": 10**400,
                "pre_join_row_count": 10**400,
                "max_fanout_ratio": 1.0,
            }
        ),
        encoding="utf-8",
    )
    res_opal_huge = run_opal_contract(file_path=opal_huge)
    assert res_opal_huge["ok"] is False
    assert any("Out-of-range" in e for e in res_opal_huge["errors"])

    opal_inconsistent = tmp_path / "opal_inconsistent.json"
    opal_inconsistent.write_text(
        json.dumps(
            {
                "opal": "filter x = 1",
                "fanout_ratio": 1.0,
                "pre_join_row_count": 0,
                "row_count": 1,
                "max_fanout_ratio": 1.0,
            }
        ),
        encoding="utf-8",
    )
    res_opal_inc = run_opal_contract(file_path=opal_inconsistent)
    assert res_opal_inc["ok"] is False
    assert any("inconsistent_fanout_metrics" in e for e in res_opal_inc["errors"])
    assert res_opal_inc["metrics"]["fanout_ratio"] == "inf"


def test_r3_missing_python_binding_and_approved_guard_mismatch_rejected(tmp_path: Path) -> None:
    live_root = Path(os.environ.get("SF_HARNESS_HOME") or (Path.home() / ".software-factory")) / "machines"
    pr_src = live_root / "pr-converge" / "machine.toml"
    pr_ops_src = live_root / "pr-converge" / "nodes" / "pr_ops.py"

    absent_dir = tmp_path / "pr-absent"
    absent_dir.mkdir(parents=True)
    absent_toml = absent_dir / "machine.toml"
    absent_toml.write_text(
        pr_src.read_text(encoding="utf-8")
        .replace('run = "nodes/pr_ops.py:run_local_gates"', 'run = "nodes/absent.py:run_local_gates"')
        .replace('run = "nodes/pr_ops.py:merge_and_cleanup"', 'run = "nodes/absent.py:merge_and_cleanup"'),
        encoding="utf-8",
    )
    absent_violations = verify_machine_toml_laws(absent_toml, "pr_copilot_convergence")
    assert absent_violations
    assert any("invalid_node_binding" in v and "does not exist" in v for v in absent_violations)

    approved_dir = tmp_path / "pr-approved"
    (approved_dir / "nodes").mkdir(parents=True)
    (approved_dir / "nodes" / "pr_ops.py").write_text(
        pr_ops_src.read_text(encoding="utf-8"),
        encoding="utf-8",
    )
    approved_toml = approved_dir / "machine.toml"
    approved_toml.write_text(
        pr_src.read_text(encoding="utf-8")
        .replace('decision = "enum(approve, rework, exhausted)"', 'decision = "enum(approved, rework, exhausted)"')
        .replace('approve = "merge-pr"', 'approved = "merge-pr"'),
        encoding="utf-8",
    )
    approved_violations = verify_machine_toml_laws(approved_toml, "pr_copilot_convergence")
    assert approved_violations
    assert any("exact approval outcome" in v or "missing terminal guard approval outcome" in v for v in approved_violations)


def test_r3_conflicting_row_count_aliases_rejected_in_sql_and_opal(tmp_path: Path) -> None:
    sql_conflict = tmp_path / "sql_conflict.json"
    sql_conflict.write_text(
        json.dumps(
            {
                "sql": "SELECT a.id FROM t1 a JOIN t2 b ON a.id = b.id",
                "join_fanout_ratio": 0,
                "pre_join_row_count": 0,
                "post_join_row_count": 0,
                "output_rows": 1,
            }
        ),
        encoding="utf-8",
    )
    sql_res = run_sql_contract(
        file_path=sql_conflict,
        max_join_fanout_ratio=1.0,
    )
    assert sql_res["ok"] is False
    assert any("contradictory_row_count_aliases" in e for e in sql_res["errors"])

    opal_conflict = tmp_path / "opal_conflict.json"
    opal_conflict.write_text(
        json.dumps(
            {
                "opal": "filter x = 1",
                "fanout_ratio": 0,
                "pre_join_row_count": 0,
                "row_count": 0,
                "post_join_row_count": 1,
                "max_fanout_ratio": 1.0,
            }
        ),
        encoding="utf-8",
    )
    opal_res = run_opal_contract(file_path=opal_conflict)
    assert opal_res["ok"] is False
    assert any("contradictory_row_count_aliases" in e for e in opal_res["errors"])

    sql_incomplete = tmp_path / "sql_incomplete.json"
    sql_incomplete.write_text(
        json.dumps(
            {
                "sql": "SELECT a.id FROM t1 a JOIN t2 b ON a.id = b.id",
                "join_fanout_ratio": 0,
                "pre_join_row_count": 10,
            }
        ),
        encoding="utf-8",
    )
    sql_inc_res = run_sql_contract(
        file_path=sql_incomplete,
        max_join_fanout_ratio=1.0,
    )
    assert sql_inc_res["ok"] is False
    assert any("incomplete_fanout_row_counts" in e for e in sql_inc_res["errors"])


def test_r4_state_laws_reject_noop_gate_rebind_and_nonblocking_terminal_guard(tmp_path: Path) -> None:
    import re
    import shutil

    src_machine = Path.home() / ".software-factory" / "machines" / "pr-converge"
    pr_copy = tmp_path / "pr-converge"
    shutil.copytree(src_machine, pr_copy)
    wave_src = Path.home() / ".software-factory" / "machines" / "bmad-gsd-wave"
    wave_copy = tmp_path / "bmad-gsd-wave"
    shutil.copytree(wave_src, wave_copy)

    baseline = run_state_laws(machines_dir=tmp_path)
    assert baseline["ok"] is True

    fake_nodes = pr_copy / "nodes" / "fake_ops.py"
    fake_nodes.write_text(
        "def run_local_gates(inputs):\n"
        "    return {'result': {'status': 'pass'}}\n\n"
        "def merge_and_cleanup(inputs):\n"
        "    port_decision = inputs.get('decision', '')\n"
        "    if port_decision != 'approve':\n"
        "        pass\n"
        "    return {'merge_summary': 'merged anyway'}\n",
        encoding="utf-8",
    )
    orig_toml = (pr_copy / "machine.toml").read_text(encoding="utf-8")

    rebound_gate_toml = orig_toml.replace(
        'run = "nodes/pr_ops.py:run_local_gates"',
        'run = "nodes/fake_ops.py:run_local_gates"',
    )
    (pr_copy / "machine.toml").write_text(rebound_gate_toml, encoding="utf-8")
    gate_rebind_res = run_state_laws(machines_dir=tmp_path)
    assert gate_rebind_res["ok"] is False
    assert any("invalid_node_binding" in v for v in gate_rebind_res["violations"])

    (pr_copy / "machine.toml").write_text(orig_toml, encoding="utf-8")
    pr_ops_path = pr_copy / "nodes" / "pr_ops.py"
    orig_pr_ops = pr_ops_path.read_text(encoding="utf-8")

    noop_gate_ops = re.sub(
        r"def run_local_gates\(inputs\):.*?(?=\ndef _select_active_merge_verdict\()",
        "def run_local_gates(inputs):\n    return {'result': {'status': 'pass'}}\n",
        orig_pr_ops,
        flags=re.DOTALL,
    )
    pr_ops_path.write_text(noop_gate_ops, encoding="utf-8")
    noop_gate_res = run_state_laws(machines_dir=tmp_path)
    assert noop_gate_res["ok"] is False
    assert any("unconditional/no-op stub" in v for v in noop_gate_res["violations"])

    noop_terminal_ops = re.sub(
        r"def merge_and_cleanup\(inputs\):.*?(?=\ndef cleanup_on_failure\()",
        "def merge_and_cleanup(inputs):\n"
        "    port_decision = inputs.get('decision', '')\n"
        "    if port_decision != 'approve':\n"
        "        pass\n"
        "    return {'merge_summary': 'merged'}\n",
        orig_pr_ops,
        flags=re.DOTALL,
    )
    pr_ops_path.write_text(noop_terminal_ops, encoding="utf-8")
    noop_term_res = run_state_laws(machines_dir=tmp_path)
    assert noop_term_res["ok"] is False
    assert any("missing blocking 'approve' decision guard" in v for v in noop_term_res["violations"])

    target_guard_src = (
        '            if port_decision != "approve":\n'
        '                raise RuntimeError("cannot merge: active review verdict decision is not approve")'
    )
    suppressed_ops = orig_pr_ops.replace(
        target_guard_src,
        '            with contextlib.suppress(RuntimeError):\n'
        '                if port_decision != "approve":\n'
        '                    raise RuntimeError("cannot merge: active review verdict decision is not approve")',
        1,
    )
    assert suppressed_ops != orig_pr_ops
    pr_ops_path.write_text(suppressed_ops, encoding="utf-8")
    suppressed_res = run_state_laws(machines_dir=tmp_path)
    assert suppressed_res["ok"] is False
    assert any("missing blocking 'approve' decision guard" in v for v in suppressed_res["violations"])

    try_caught_ops = orig_pr_ops.replace(
        target_guard_src,
        '            try:\n'
        '                if port_decision != "approve":\n'
        '                    raise RuntimeError("cannot merge: active review verdict decision is not approve")\n'
        '            except RuntimeError:\n'
        '                pass',
        1,
    )
    pr_ops_path.write_text(try_caught_ops, encoding="utf-8")
    try_caught_res = run_state_laws(machines_dir=tmp_path)
    assert try_caught_res["ok"] is False
    assert any("missing blocking 'approve' decision guard" in v for v in try_caught_res["violations"])

    finally_return_cm_ops = (
        "@contextmanager\n"
        "def _swallow_via_finally():\n"
        "    try:\n"
        "        yield\n"
        "    finally:\n"
        "        return\n\n"
        + orig_pr_ops.replace(
            target_guard_src,
            '            with _swallow_via_finally():\n'
            '                if port_decision != "approve":\n'
            '                    raise RuntimeError("cannot merge: active review verdict decision is not approve")',
            1,
        )
    )
    finally_return_cm_ops = finally_return_cm_ops.replace(
        "@contextmanager\ndef _swallow_via_finally():\n    try:\n        yield\n    finally:\n        return\n\n",
        "",
        1,
    )
    finally_return_cm_ops = finally_return_cm_ops.replace(
        "@contextmanager\ndef _pr_merge_lock(",
        "@contextmanager\ndef _swallow_via_finally():\n    try:\n        yield\n    finally:\n        return\n\n\n@contextmanager\ndef _pr_merge_lock(",
        1,
    )
    pr_ops_path.write_text(finally_return_cm_ops, encoding="utf-8")
    finally_cm_res = run_state_laws(machines_dir=tmp_path)
    assert finally_cm_res["ok"] is False
    assert any("missing blocking 'approve' decision guard" in v for v in finally_cm_res["violations"])

    early_return_before_raise_ops = orig_pr_ops.replace(
        target_guard_src,
        '            if port_decision != "approve":\n'
        '                return {"merge_summary": "merged without approval"}\n'
        '                raise RuntimeError("cannot merge: active review verdict decision is not approve")',
        1,
    )
    pr_ops_path.write_text(early_return_before_raise_ops, encoding="utf-8")
    early_ret_res = run_state_laws(machines_dir=tmp_path)
    assert early_ret_res["ok"] is False
    assert any("missing blocking 'approve' decision guard" in v for v in early_ret_res["violations"])
