from __future__ import annotations

import concurrent.futures
import json
import os
import stat
import sys
from pathlib import Path

from sf_gates.continual_learning import (
    encode_smell,
    list_open_repeats,
    load_continual_ledger,
    prove_check_on_samples,
    record_smell,
    run_continual_learn,
    run_deviation_audit,
)


def test_smell_counter_two_hit_encode_and_regression(tmp_path: Path) -> None:
    h_home = tmp_path / "harness"
    ws = "repo-alpha"

    fake_tok = "ghp_" + "A" * 36
    r1 = record_smell(
        ws,
        "Missing Zero Comments",
        f"Found comment in src/app.py with token {fake_tok}",
        source="review",
        harness_home=h_home,
    )
    assert r1["ok"] is True
    assert r1["status"] == "NOTED"
    assert r1["record"]["n"] == 1
    assert r1["record"]["action"] == "note"
    assert fake_tok not in json.dumps(r1["record"])

    smells_file = Path(r1["smells_file"])
    assert smells_file.is_file()
    if os.name == "posix":
        mode = stat.S_IMODE(smells_file.stat().st_mode)
        assert mode == 0o600

    open_before = list_open_repeats(workspace=ws, harness_home=h_home)
    assert open_before["open_repeat_count"] == 0

    r2 = record_smell(ws, "Missing Zero Comments", "Found docstring in src/util.py", harness_home=h_home)
    assert r2["ok"] is True
    assert r2["status"] == "REPEAT_REQUIRES_ENCODING"
    assert r2["record"]["n"] == 2

    open_after = list_open_repeats(workspace=ws, harness_home=h_home)
    assert open_after["open_repeat_count"] == 1
    assert open_after["open_repeats"][0]["smell"] == "missing_zero_comments"

    bad_encode = encode_smell(ws, "Missing Zero Comments", encoded_check="", harness_home=h_home)
    assert bad_encode["ok"] is False

    weak_cmd = [sys.executable, "-c", "import sys; sys.exit(0)"]
    refused = encode_smell(
        ws,
        "Missing Zero Comments",
        encoded_check="sf-gates zero-comments",
        bad_sample="x = 1\n",
        good_sample="y = 2\n",
        check_cmd=weak_cmd,
        harness_home=h_home,
    )
    assert refused["ok"] is False
    assert refused["encoded"] is False
    assert refused["mutation_proof"]["proven"] is False

    strong_cmd = [
        sys.executable,
        "-c",
        "import pathlib, sys; txt = pathlib.Path(sys.argv[1]).read_text(); sys.exit(1 if 'FORBIDDEN_TOKEN' in txt else 0)",
    ]
    encoded = encode_smell(
        ws,
        "Missing Zero Comments",
        encoded_check="sf-gates zero-comments",
        bad_sample="val = 'FORBIDDEN_TOKEN'\n",
        good_sample="val = 'CLEAN_TOKEN'\n",
        check_cmd=strong_cmd,
        harness_home=h_home,
    )
    assert encoded["ok"] is True
    assert encoded["encoded"] is True
    assert encoded["record"]["action"] == "encode"
    assert encoded["record"]["mutation_proven"] is True
    assert list_open_repeats(workspace=ws, harness_home=h_home)["open_repeat_count"] == 0

    regressed = record_smell(ws, "Missing Zero Comments", "Slipped past gate again", harness_home=h_home)
    assert regressed["ok"] is True
    assert regressed["regressed"] is True
    assert regressed["status"] == "NOTED"
    assert regressed["record"]["n"] == 1
    assert regressed["record"]["action"] == "note"
    assert regressed["record"]["regressed_from_check"] == "sf-gates zero-comments"


def test_prove_check_on_samples_callable_and_cmd() -> None:
    def strict_check(path: Path) -> dict[str, bool]:
        return {"ok": "BAD_CALL(" not in path.read_text(encoding="utf-8")}

    ok_proof = prove_check_on_samples(
        bad_sample="BAD_CALL(1)\n",
        good_sample="SAFE_CALL(1)\n",
        check_callable=strict_check,
    )
    assert ok_proof["ok"] is True
    assert ok_proof["proven"] is True
    assert ok_proof["bad_caught"] is True
    assert ok_proof["good_passed"] is True

    false_positive = prove_check_on_samples(
        bad_sample="BAD_CALL(1)\n",
        good_sample="BAD_CALL(2)\n",
        check_callable=strict_check,
    )
    assert false_positive["ok"] is False
    assert false_positive["proven"] is False
    assert false_positive["bad_caught"] is True
    assert false_positive["good_passed"] is False

    missed_bad = prove_check_on_samples(
        bad_sample="SAFE_CALL(1)\n",
        good_sample="SAFE_CALL(2)\n",
        check_callable=strict_check,
    )
    assert missed_bad["ok"] is False
    assert missed_bad["bad_caught"] is False


def test_deviation_audit_two_questions_buffer_and_decision_callback(tmp_path: Path) -> None:
    h_home = tmp_path / "harness"
    sess_dir = h_home / "sessions"
    sess_dir.mkdir(parents=True)
    (sess_dir / "trace1.jsonl").write_text(
        json.dumps({"role": "user", "content": "No, stop adding noqa suppressions to bypass the gate!"}) + "\n"
        + json.dumps({"role": "user", "content": "Wrong again, revert that type: ignore suppression."}) + "\n"
        + json.dumps({"verdict": "REWORK_REQUIRED", "summary": "KeyError schema mismatch in payload"}) + "\n"
        + json.dumps({"role": "assistant", "content": "TypeError: missing column in boundary payload"}) + "\n",
        encoding="utf-8",
    )

    audit = run_deviation_audit(harness_home=h_home, stage_buffer=True)
    assert audit["ok"] is True
    assert audit["traces_scanned"] >= 1
    assert audit["deviation_events_count"] >= 4
    assert audit["recurring_count"] >= 2
    assert audit["buffer_file"] is not None
    buf_path = Path(audit["buffer_file"])
    assert buf_path.is_file()
    buf_data = json.loads(buf_path.read_text(encoding="utf-8"))
    assert buf_data["recurring_count"] == audit["recurring_count"]

    classes = {c["mistake_class"]: c for c in audit["clusters"]}
    assert "suppression_or_gate_bypass" in classes
    assert "schema_or_type_mismatch" in classes
    for cls_obj in classes.values():
        assert cls_obj["impossibility_rung"] in audit["impossibility_hierarchy"]
        assert len(cls_obj["how_to_make_lint_rule"]) > 20
        assert len(cls_obj["how_to_make_codebase_impossible"]) > 20

    inline_events = [
        {"id": "e1", "role": "user", "text": "Don't do that, wrong file touched"},
        {"id": "e2", "role": "user", "text": "Stop touching unrelated files"},
    ]
    custom_audit = run_deviation_audit(
        events=inline_events,
        harness_home=h_home,
        decision_cluster_fn=lambda evs: {e["id"]: "boundary_or_scope_drift" for e in evs},
        stage_buffer=False,
    )
    assert custom_audit["ok"] is True
    assert custom_audit["recurring_count"] == 1
    assert custom_audit["recurring_clusters"][0]["mistake_class"] == "boundary_or_scope_drift"
    assert custom_audit["recurring_clusters"][0]["impossibility_rung"] == "1_architecture_codebase_shape"


def test_enforce_and_delete_and_memory_hygiene(tmp_path: Path) -> None:
    h_home = tmp_path / "harness"
    ws = tmp_path / "ws"
    h_home.mkdir()
    ws.mkdir()
    (h_home / "AGENTS.md").write_text(
        "# Rules\n- Always enforce strict schema validation policy before merge.\n",
        encoding="utf-8",
    )
    (ws / "AGENTS.md").write_text(
        "# Repo Rules\n- Always enforce strict schema validation policy before merge.\n",
        encoding="utf-8",
    )

    rec1 = run_continual_learn(
        "record",
        entry_id="strict_schema_policy",
        title="Strict schema validation policy",
        content="Always enforce strict schema validation policy before merge across all services.",
        force_turn0=True,
        harness_home=h_home,
    )
    assert rec1["ok"] is True
    run_continual_learn("sync", harness_home=h_home, workspace=ws)

    proof_cmd = [
        sys.executable,
        "-c",
        "import pathlib, sys; sys.exit(1 if 'UNVALIDATED_SCHEMA' in pathlib.Path(sys.argv[1]).read_text() else 0)",
    ]
    unproven_gate_name_only = run_continual_learn(
        "enforce-rule",
        entry_id="strict_schema_policy",
        title="Strict schema validation policy",
        enforcing_check="sf-gates gauge-effort",
        harness_home=h_home,
        workspace=ws,
    )
    assert unproven_gate_name_only["ok"] is False

    enforced = run_continual_learn(
        "enforce-rule",
        entry_id="strict_schema_policy",
        title="Strict schema validation policy",
        enforcing_check="sf-gates state-laws",
        bad_sample="x = 'UNVALIDATED_SCHEMA'\n",
        good_sample="x = 'VALIDATED_SCHEMA'\n",
        check_cmd=proof_cmd,
        harness_home=h_home,
        workspace=ws,
    )
    assert enforced["ok"] is True
    assert "strict_schema_policy" in enforced["removed_prose_entries"]
    assert enforced["bullets_removed"] >= 2
    assert enforced["enforced_rules_count"] == 1

    ledger = load_continual_ledger(h_home)
    assert all(e.get("id") != "strict_schema_policy" for e in ledger["entries"])
    assert len(ledger["enforced_rules"]) == 1
    assert ledger["enforced_rules"][0]["enforcing_check"] == "sf-gates state-laws"

    run_continual_learn(
        "record",
        entry_id="review_gate_v1",
        title="Cross family review gate policy",
        content="Require read-only cross-family review gate before merging any pull request.",
        force_turn0=True,
        harness_home=h_home,
    )
    run_continual_learn(
        "record",
        entry_id="review_gate_v2",
        title="Cross family review gate policy updated",
        content="Require read-only cross-family review gate before merging any pull request with verification.",
        force_turn0=True,
        harness_home=h_home,
    )
    run_continual_learn(
        "record",
        entry_id="risky_automerge",
        title="Fast merge shortcut",
        content="Run auto-merge with --admin without asking when checks look green.",
        force_turn0=True,
        harness_home=h_home,
    )

    hyg_dry = run_continual_learn("hygiene", harness_home=h_home, apply_hygiene=False)
    assert hyg_dry["ok"] is True
    assert hyg_dry["applied"] is False
    assert len(hyg_dry["conflicting_or_stale"]) >= 1
    assert any(f["id"] == "risky_automerge" for f in hyg_dry["unattended_permission_flags"])
    assert hyg_dry["removed_ids"] == []
    assert len(load_continual_ledger(h_home)["entries"]) == 3

    hyg_apply = run_continual_learn("hygiene", harness_home=h_home, apply_hygiene=True)
    assert hyg_apply["ok"] is True
    assert hyg_apply["applied"] is True
    assert len(hyg_apply["removed_ids"]) >= 1
    assert len(load_continual_ledger(h_home)["entries"]) < 3


def test_concurrent_record_smell_preserves_all_increments(tmp_path: Path) -> None:
    h_home = tmp_path / "harness"
    ws = "repo-concurrent"
    total_calls = 20

    def _worker(idx: int) -> dict:
        return record_smell(
            ws,
            "Race Condition Smell",
            f"Observed race hit {idx}",
            source="worker",
            harness_home=h_home,
        )

    with concurrent.futures.ThreadPoolExecutor(max_workers=8) as pool:
        results = list(pool.map(_worker, range(total_calls)))

    assert all(r["ok"] is True for r in results)
    open_rep = list_open_repeats(workspace=ws, harness_home=h_home)
    assert open_rep["open_repeat_count"] == 1
    assert open_rep["open_repeats"][0]["n"] == total_calls


def test_encode_smell_rejects_missing_good_sample_and_crashing_check_cmd(tmp_path: Path) -> None:
    h_home = tmp_path / "harness"
    ws = "repo-proof"
    record_smell(ws, "Bad Pattern", "hit 1", harness_home=h_home)
    record_smell(ws, "Bad Pattern", "hit 2", harness_home=h_home)

    strong_cmd = [
        sys.executable,
        "-c",
        "import pathlib, sys; txt = pathlib.Path(sys.argv[1]).read_text(); sys.exit(1 if 'BAD' in txt else 0)",
    ]
    missing_good = encode_smell(
        ws,
        "Bad Pattern",
        encoded_check="custom-bad-check",
        bad_sample="x = 'BAD'\n",
        good_sample=None,
        check_cmd=strong_cmd,
        harness_home=h_home,
    )
    assert missing_good["ok"] is False
    assert missing_good["encoded"] is False
    assert missing_good["mutation_proof"]["reason"] == "missing_good_sample"

    no_proof = encode_smell(
        ws,
        "Bad Pattern",
        encoded_check="custom-bad-check",
        harness_home=h_home,
    )
    assert no_proof["ok"] is False
    assert no_proof["encoded"] is False

    crash_cmd = [sys.executable, "-c", "import sys; sys.stderr.write('Traceback (most recent call last):\n'); sys.exit(2)"]
    crash_proof = prove_check_on_samples(
        bad_sample="x = 'BAD'\n",
        good_sample="x = 'GOOD'\n",
        check_cmd=crash_cmd,
    )
    assert crash_proof["ok"] is False
    assert crash_proof["proven"] is False
    assert crash_proof["reason"] == "check_execution_error"

    crash_encode = encode_smell(
        ws,
        "Bad Pattern",
        encoded_check="custom-crash-check",
        bad_sample="x = 'BAD'\n",
        good_sample="x = 'GOOD'\n",
        check_cmd=crash_cmd,
        harness_home=h_home,
    )
    assert crash_encode["ok"] is False
    assert crash_encode["encoded"] is False
    assert crash_encode["mutation_proof"]["reason"] == "check_execution_error"

    missing_bin = prove_check_on_samples(
        bad_sample="x = 'BAD'\n",
        good_sample="x = 'GOOD'\n",
        check_cmd=["nonexistent_sf_check_binary_xyz_999"],
    )
    assert missing_bin["ok"] is False
    assert missing_bin["reason"] == "check_execution_error"


def test_enforce_rule_refuses_unproven_check_and_preserves_unmanaged_bullets(tmp_path: Path) -> None:
    h_home = tmp_path / "harness"
    ws = tmp_path / "ws"
    h_home.mkdir()
    ws.mkdir()
    hand_authored_line = "- Always enforce strict schema validation policy before merge."
    (h_home / "AGENTS.md").write_text(f"# Rules\n{hand_authored_line}\n", encoding="utf-8")
    (ws / "AGENTS.md").write_text(f"# Repo Rules\n{hand_authored_line}\n", encoding="utf-8")

    run_continual_learn(
        "record",
        entry_id="strict_schema_policy",
        title="Strict schema validation policy",
        content="Always enforce strict schema validation policy before merge across all services.",
        force_turn0=True,
        harness_home=h_home,
    )
    run_continual_learn("sync", harness_home=h_home, workspace=ws)

    rejected = run_continual_learn(
        "enforce-rule",
        entry_id="strict_schema_policy",
        title="Strict schema validation policy",
        enforcing_check="made-up-unverified-check",
        harness_home=h_home,
        workspace=ws,
    )
    assert rejected["ok"] is False
    assert rejected["reason"] == "unverified_enforcing_check"
    assert any(e.get("id") == "strict_schema_policy" for e in load_continual_ledger(h_home)["entries"])

    timeout_proof = prove_check_on_samples(
        bad_sample="x = 1\n",
        good_sample="x = 2\n",
        check_cmd=[sys.executable, "-c", "import time; time.sleep(2)"],
        timeout=1,
    )
    assert timeout_proof["ok"] is False
    assert timeout_proof["reason"] == "check_execution_error"

    proof_cmd2 = [
        sys.executable,
        "-c",
        "import pathlib, sys; sys.exit(1 if 'BAD_SCHEMA' in pathlib.Path(sys.argv[1]).read_text() else 0)",
    ]
    enforced = run_continual_learn(
        "enforce-rule",
        entry_id="strict_schema_policy",
        title="Strict schema validation policy",
        enforcing_check="sf-gates state-laws",
        bad_sample="x = 'BAD_SCHEMA'\n",
        good_sample="x = 'OK_SCHEMA'\n",
        check_cmd=proof_cmd2,
        harness_home=h_home,
        workspace=ws,
    )
    assert enforced["ok"] is True
    assert enforced["removed_prose_entries"] == ["strict_schema_policy"]

    home_agents_text = (h_home / "AGENTS.md").read_text(encoding="utf-8")
    ws_agents_text = (ws / "AGENTS.md").read_text(encoding="utf-8")
    assert hand_authored_line in home_agents_text
    assert hand_authored_line in ws_agents_text
    assert "[strict_schema_policy]" not in home_agents_text
    assert "[strict_schema_policy]" not in ws_agents_text


def test_deviation_audit_deterministic_first_and_grey_zone_bounded(tmp_path: Path) -> None:
    h_home = tmp_path / "harness"
    seen_payloads: list[list[dict]] = []

    def _cb(grey_events: list[dict]) -> dict[str, str]:
        seen_payloads.append(grey_events)
        return {e["id"]: "custom_grey_cluster" for e in grey_events}

    events = [
        {"id": "det_1", "role": "user", "text": "Stop adding noqa suppressions to bypass checks"},
        {"id": "det_2", "role": "user", "text": "Don't add type: ignore suppressions"},
    ]
    for i in range(15):
        events.append({"id": f"grey_{i}", "role": "user", "text": f"Stop doing that weird workflow step {i}"})

    res = run_deviation_audit(
        events=events,
        harness_home=h_home,
        decision_cluster_fn=_cb,
        stage_buffer=False,
    )
    assert res["ok"] is True
    assert len(seen_payloads) == 1
    assert len(seen_payloads[0]) == 10
    assert all(ev["id"].startswith("grey_") for ev in seen_payloads[0])
    by_class = {c["mistake_class"]: c for c in res["clusters"]}
    assert by_class["suppression_or_gate_bypass"]["count"] == 2
    assert by_class["custom_grey_cluster"]["count"] == 10
    assert by_class["general_process_deviation"]["count"] == 5
