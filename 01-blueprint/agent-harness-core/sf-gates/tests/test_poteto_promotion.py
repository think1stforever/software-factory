from __future__ import annotations

import json
import sqlite3
from pathlib import Path

from sf_gates.harness_audit import detect_overfitted_rules, run_harness_audit
from sf_gates.trajectories import SCHEMA_SQL, classify_poteto_promotion, run_query_trajectories


def _write_minimal_config(cfg_path: Path, *, strict_overfitting: bool = False) -> None:
    strict_block = (
        "\n[harness_hygiene]\nstrict_anti_overfitting = true\n"
        if strict_overfitting
        else ""
    )
    cfg_path.write_text(
        (
            'schema_version = 1\n'
            '[code_review]\n'
            'provider = "github-copilot"\n'
            'model = "gemini-4-neon"\n'
            'thinking = "high"\n'
            + strict_block
        ),
        encoding="utf-8",
    )


def test_classify_poteto_promotion_all_four_tiers() -> None:
    t1 = classify_poteto_promotion("TypeError", "unexpected keyword argument 'foo'", occurrences=4, distinct_sessions=2)
    assert t1["tier"] == 1
    assert t1["target"] == "api_or_type_refactor"
    assert t1["turn0_token_cost"] == 0
    assert t1["eligible_for_turn0"] is False

    t2 = classify_poteto_promotion("SyntaxError", "invalid syntax in SQL lint check", occurrences=3, distinct_sessions=2)
    assert t2["tier"] == 2
    assert t2["target"] == "deterministic_sf_gate"
    assert t2["turn0_token_cost"] == 0
    assert t2["eligible_for_turn0"] is False

    t3 = classify_poteto_promotion("CliFlagError", "unknown --dry-run flag on custom tool", occurrences=1, distinct_sessions=1)
    assert t3["tier"] == 3
    assert t3["target"] == "on_demand_skill_reference"
    assert t3["turn0_token_cost"] == 0
    assert t3["eligible_for_turn0"] is False

    t4_single = classify_poteto_promotion(
        "PolicyPreferenceError",
        "behavioral workflow rule: always use PAT auth",
        occurrences=3,
        distinct_sessions=1,
    )
    assert t4_single["tier"] == 4
    assert t4_single["target"] == "turn0_memory_last_resort"
    assert t4_single["eligible_for_turn0"] is False

    t4_multi = classify_poteto_promotion(
        "PolicyPreferenceError",
        "behavioral workflow rule: always use PAT auth",
        occurrences=3,
        distinct_sessions=2,
    )
    assert t4_multi["tier"] == 4
    assert t4_multi["target"] == "turn0_memory_last_resort"
    assert t4_multi["eligible_for_turn0"] is True


def test_run_query_trajectories_enriches_top_failures(tmp_path: Path) -> None:
    db_path = tmp_path / "trajectories.db"
    conn = sqlite3.connect(db_path)
    conn.executescript(SCHEMA_SQL)
    conn.execute(
        "INSERT INTO sessions (session_iri, harness, session_id, title, status, updated_at, tool_error_count) "
        "VALUES ('urn:s1', 'harness', 's1', 'Run 1', 'completed', '2026-12-20T00:00:00Z', 2)"
    )
    conn.execute(
        "INSERT INTO sessions (session_iri, harness, session_id, title, status, updated_at, tool_error_count) "
        "VALUES ('urn:s2', 'harness', 's2', 'Run 2', 'completed', '2026-12-20T01:00:00Z', 1)"
    )
    conn.execute(
        "INSERT INTO failure_patterns (pattern_iri, harness, session_iri, exception_class, signature, occurrences, observed_at) "
        "VALUES ('urn:p1', 'harness', 'urn:s1', 'ValueError', 'bad argument', 2, '2026-12-20T00:00:00Z')"
    )
    conn.execute(
        "INSERT INTO failure_patterns (pattern_iri, harness, session_iri, exception_class, signature, occurrences, observed_at) "
        "VALUES ('urn:p2', 'harness', 'urn:s2', 'ValueError', 'bad argument', 1, '2026-12-20T01:00:00Z')"
    )
    conn.execute(
        "INSERT INTO failure_patterns (pattern_iri, harness, session_iri, exception_class, signature, occurrences, observed_at) "
        "VALUES ('urn:p3', 'harness', 'urn:s1', 'PolicyPreferenceError', 'always use PAT behavioral rule', 2, '2026-12-20T00:00:00Z')"
    )
    conn.commit()
    conn.close()

    res = run_query_trajectories(db_path=db_path)
    assert res["ok"] is True
    assert res["promotion_hierarchy_order"] == [
        "api_or_type_refactor",
        "deterministic_sf_gate",
        "on_demand_skill_reference",
        "turn0_memory_last_resort",
    ]
    assert len(res["promotion_recommendations"]) == 2

    by_exc = {row["exception_class"]: row for row in res["top_failures"]}
    assert by_exc["ValueError"]["distinct_sessions"] == 2
    assert by_exc["ValueError"]["total_occurrences"] == 3
    assert by_exc["ValueError"]["poteto_tier"]["tier"] == 1

    assert by_exc["PolicyPreferenceError"]["distinct_sessions"] == 1
    assert by_exc["PolicyPreferenceError"]["poteto_tier"]["tier"] == 4
    assert by_exc["PolicyPreferenceError"]["poteto_tier"]["eligible_for_turn0"] is False


def test_detect_overfitted_rules_catches_scars_and_allows_clean_decisions() -> None:
    sha = "a1b2c3d4e5f60718293a4b5c6d7e8f9012345678"
    entries = [
        {
            "id": "scar_ephemeral",
            "scope": "global",
            "path": "preferences/workflow",
            "title": "Debug sub-1234abcd",
            "content": "Check /tmp/sf-foo scratch output",
        },
        {
            "id": "scar_file_line",
            "scope": "global",
            "path": "policy/coding",
            "title": "Patch",
            "content": "Apply foo.py:412 workaround for bug in parser",
        },
        {
            "id": "scar_sha",
            "scope": "global",
            "path": "preferences/git",
            "title": "Pin commit",
            "content": f"Revert if {sha} appears",
        },
        {
            "id": "clean_decision",
            "scope": "global",
            "path": "projects/example-analytics/decisions",
            "title": "2026-12-15 architecture decision",
            "content": f"Baseline commit {sha} and sub-1234abcd architectural note",
        },
        {
            "id": "clean_pref",
            "scope": "global",
            "path": "preferences/coding",
            "title": "Self-documenting code",
            "content": "Prefer explicit type annotations and short functions.",
        },
    ]
    skill_path = Path("skills/demo/SKILL.md")
    skill_text = f"Never touch foo.py:412 workaround for bug or {sha} or /tmp/sf-bar"
    hits = detect_overfitted_rules(entries, [(skill_path, skill_text)])

    sources = {h["source"] for h in hits}
    signals = {h["signal"] for h in hits}
    assert "memory:scar_ephemeral" in sources
    assert "memory:scar_file_line" in sources
    assert "memory:scar_sha" in sources
    assert str(skill_path) in sources
    assert "memory:clean_decision" not in sources
    assert "memory:clean_pref" not in sources
    assert {"ephemeral_scar", "file_line_bug_scar", "commit_sha_scar"} <= signals


def test_run_harness_audit_overfitting_warning_and_strict_mode(tmp_path: Path) -> None:
    home = tmp_path / "harness_home"
    (home / "harness").mkdir(parents=True)
    (home / "AGENTS.md").write_text("# Contract\n", encoding="utf-8")
    cfg_path = home / "sf-config.toml"
    _write_minimal_config(cfg_path, strict_overfitting=False)

    harness_state = {
        "entries": {
            "memory": {
                "bad_scar": {
                    "id": "bad_scar",
                    "scope": "global",
                    "path": "preferences/workflow",
                    "title": "Ephemeral child",
                    "content": "Always inspect sub-deadbeef in /tmp/sf-run1",
                }
            }
        }
    }
    (home / "harness" / "harness_state.json").write_text(json.dumps(harness_state), encoding="utf-8")

    warn_res = run_harness_audit(harness_home=home, config_path=cfg_path)
    assert warn_res["ok"] is True
    assert len(warn_res["overfitted_rules"]) >= 1
    assert any("overfitted" in w.lower() for w in warn_res["warnings"])
    assert warn_res["poteto_promotion_ladder"] == [
        "api_or_type_refactor",
        "deterministic_sf_gate",
        "on_demand_skill_reference",
        "turn0_memory_last_resort",
    ]

    strict_res = run_harness_audit(harness_home=home, config_path=cfg_path, strict_overfitting=True)
    assert strict_res["ok"] is False
    assert any("overfitted" in e.lower() for e in strict_res["errors"])

    _write_minimal_config(cfg_path, strict_overfitting=True)
    cfg_strict_res = run_harness_audit(harness_home=home, config_path=cfg_path)
    assert cfg_strict_res["ok"] is False
    assert any("overfitted" in e.lower() for e in cfg_strict_res["errors"])
