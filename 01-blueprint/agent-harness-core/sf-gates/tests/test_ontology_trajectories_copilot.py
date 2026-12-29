from __future__ import annotations

import json
import sqlite3
from pathlib import Path

from sf_gates.cli import main
from sf_gates.gh_pr_audit import run_gh_pr_audit
from sf_gates.harness_audit import run_harness_audit
from sf_gates.ontology import (
    run_ontology_schema,
    validate_ontology_bundle,
    validate_ontology_record,
)
from sf_gates.preflight import run_preflight
from sf_gates.trajectories import run_index_trajectories, run_query_trajectories
from sf_gates.wiki_lint import run_wiki_lint


def test_ontology_schema_and_all_four_modules_valid() -> None:
    schema = run_ontology_schema()
    assert schema["ok"] is True
    assert schema["shape_count"] >= 18
    assert "sf:CopilotPRConvergenceContract" in schema["shapes"]
    assert "sf:CopilotReviewThread" in schema["shapes"]

    bundle = [
        {
            "id": "urn:sf:infra:service:example-service",
            "type": "sf-infra:Service",
            "name": "example-service",
            "authoritative_record": "https://servicenow.internal/cmdb/example-service",
            "owner_sources": {
                "technical": "Platform Engineering",
                "business": "Clinical Ops",
                "support": "Platform On-Call",
            },
        },
        {
            "id": "urn:sf:infra:node:dev-worker-1",
            "type": "sf-infra:InfrastructureNode",
            "deployment_environment": "dev",
            "snowflake_environment": "dev",
            "edges": [
                {
                    "target": "urn:sf:infra:node:prod-worker-1",
                    "target_environment": "prod",
                    "relation": "promotes_to",
                }
            ],
        },
        {
            "id": "urn:sf:infra:node:prod-worker-1",
            "type": "sf-infra:InfrastructureNode",
            "deployment_environment": "prod",
            "snowflake_environment": "prod",
        },
        {
            "id": "urn:sf:lineage:warehouse_asset:qoe-incidents",
            "type": "sf-lineage:WarehouseAsset",
            "asset_kind": "DYNAMIC_TABLE",
            "grain": "1 row per incident_id",
            "environment": "prod",
        },
        {
            "id": "urn:sf:lineage:metric:mttr-minutes",
            "type": "sf-lineage:SemanticMetric",
            "term_code": "MTTR_MIN",
            "grain": "incident",
            "timestamp_anchor": "resolved_at_utc",
            "authoritative_mapping": "PROD.OBS.VW_INCIDENT_METRICS.MTTR_MIN",
        },
        {
            "id": "urn:sf:epistemic:claim:live-check-1",
            "type": "sf-epistemic:Claim",
            "subject": "urn:sf:lineage:warehouse_asset:qoe-incidents",
            "predicate": "has_row_count_gt_zero",
            "object": "true",
            "epistemic_state": "observed_live",
            "evidence_pointers": ["snowflake:query_id:01ab23cd"],
            "verified_at": "2026-12-18T12:00:00Z",
            "verified_by_command": "cortex exec -c ACME_PAT",
        },
        {
            "id": "urn:sf:epistemic:runbook:failover",
            "type": "sf-epistemic:RunbookDocument",
            "title": "Failover Procedure",
            "last_reviewed_at": "2026-12-15",
            "last_executed_verified_at": "2026-12-14",
        },
        {
            "id": "urn:sf:sf:run:wave-1",
            "type": "sf:OrchestrationRun",
            "pattern": "parallel_lanes",
            "user_prompt_verbatim": "Implement ontology and trajectory indexer",
        },
        {
            "id": "urn:sf:sf:copilot_pr_contract:acme-example:pr-10:abc123",
            "type": "sf:CopilotPRConvergenceContract",
            "repo": "acme/example-service",
            "pr_number": 10,
            "head_oid": "abc123def456",
            "copilot_reviewed_head": True,
            "unresolved_threads_count": 0,
            "unaddressed_head_comments_count": 0,
            "ci_state": "SUCCESS",
            "merge_eligible": True,
        },
        {
            "id": "urn:sf:sf:copilot_thread:acme-example:pr-10:t1",
            "type": "sf:CopilotReviewThread",
            "thread_id": "PRRT_123",
            "path": "src/app.py",
            "is_resolved": True,
            "disposition": "fixed_in_commit",
            "fix_commit_oid": "abc123def456",
        },
    ]

    res = validate_ontology_bundle(bundle)
    assert res["ok"] is True
    assert res["record_count"] == len(bundle)
    assert res["violation_count"] == 0


def test_ontology_closed_world_rejects_placeholders_cross_env_and_invalid_copilot_merge() -> None:
    bad_service = {
        "id": "urn:sf:infra:service:bad-svc",
        "type": "sf-infra:Service",
        "name": "bad-svc",
        "authoritative_record": "REPLACE_WITH_CMDB_URL",
        "owner_sources": {"technical": "TBD", "business": "TODO", "support": "UNKNOWN"},
    }
    res_svc = validate_ontology_record(bad_service)
    assert res_svc["ok"] is False
    assert res_svc["violation_count"] == 4

    bad_env = {
        "id": "urn:sf:infra:node:dev-leak",
        "type": "sf-infra:InfrastructureNode",
        "deployment_environment": "dev",
        "snowflake_environment": "dev",
        "edges": [{"target": "urn:sf:infra:node:prod-db", "target_environment": "prod", "relation": "writes_to"}],
    }
    res_env = validate_ontology_record(bad_env)
    assert res_env["ok"] is False
    assert any(v["rule"] == "cross_env_isolation" for v in res_env["violations"])

    bad_claim = {
        "id": "urn:sf:epistemic:claim:unverified",
        "type": "sf-epistemic:Claim",
        "subject": "s",
        "predicate": "p",
        "object": "o",
        "epistemic_state": "observed_live",
        "evidence_pointers": ["log:1"],
    }
    res_claim = validate_ontology_record(bad_claim)
    assert res_claim["ok"] is False
    assert res_claim["violation_count"] == 2

    bad_contract = {
        "id": "urn:sf:sf:copilot_pr_contract:acme-example:pr-11:deadbeef",
        "type": "sf:CopilotPRConvergenceContract",
        "repo": "acme/example-service",
        "pr_number": 11,
        "head_oid": "deadbeef",
        "copilot_reviewed_head": False,
        "unresolved_threads_count": 2,
        "unaddressed_head_comments_count": 1,
        "ci_state": "FAILURE",
        "merge_eligible": True,
    }
    res_contract = validate_ontology_record(bad_contract)
    assert res_contract["ok"] is False
    rules = {v["rule"] for v in res_contract["violations"]}
    assert "copilot_head_required" in rules
    assert "zero_unresolved_threads_required" in rules
    assert "zero_unaddressed_head_comments_required" in rules
    assert "passing_ci_required" in rules

    bad_thread = {
        "id": "urn:sf:sf:copilot_thread:acme-example:pr-11:t9",
        "type": "sf:CopilotReviewThread",
        "thread_id": "PRRT_999",
        "path": "src/main.py",
        "is_resolved": True,
        "disposition": "rebutted_with_evidence",
    }
    res_thread = validate_ontology_record(bad_thread)
    assert res_thread["ok"] is False
    assert any(v["rule"] == "rebuttal_requires_evidence_reply" for v in res_thread["violations"])


def test_ontology_validate_cli(tmp_path: Path, capsys) -> None:
    payload = {
        "id": "urn:sf:sf:copilot_pr_contract:acme-demo:pr-1:abc123",
        "type": "sf:CopilotPRConvergenceContract",
        "repo": "ACME/demo",
        "pr_number": 1,
        "head_oid": "abc123",
        "copilot_reviewed_head": True,
        "unresolved_threads_count": 0,
        "unaddressed_head_comments_count": 0,
        "ci_state": "SUCCESS",
        "merge_eligible": True,
    }
    f = tmp_path / "contract.json"
    f.write_text(json.dumps(payload), encoding="utf-8")
    rc = main(["ontology-validate", "--file", str(f)])
    assert rc == 0
    out = json.loads(capsys.readouterr().out)
    assert out["ok"] is True


def test_gh_pr_audit_require_copilot_head_and_ontology_contract(tmp_path: Path) -> None:
    pr_payload = {
        "data": {
            "repository": {
                "pullRequest": {
                    "headRefOid": "head999",
                    "mergeStateStatus": "CLEAN",
                    "reviewDecision": "APPROVED",
                    "commits": {"nodes": [{"commit": {"oid": "head999", "statusCheckRollup": {"state": "SUCCESS"}}}]},
                    "reviews": {
                        "nodes": [
                            {
                                "author": {"login": "copilot-pull-request-reviewer"},
                                "state": "COMMENTED",
                                "body": "<details><summary>Findings</summary>Fix edge case</details>",
                                "commit": {"oid": "head999"},
                            }
                        ]
                    },
                    "comments": {"nodes": []},
                    "reviewThreads": {"pageInfo": {"hasNextPage": False, "endCursor": None}, "nodes": []},
                }
            }
        }
    }
    fx = tmp_path / "pr.json"
    fx.write_text(json.dumps(pr_payload), encoding="utf-8")

    res_default = run_gh_pr_audit(repo="acme/example-service", pr_number=7, offline_fixture=fx)
    assert res_default["ok"] is True
    assert res_default["head_details_findings_count"] == 1
    assert res_default["ontology_contract"]["type"] == "sf:CopilotPRConvergenceContract"
    assert res_default["ontology_contract"]["merge_eligible"] is False
    assert validate_ontology_record(res_default["ontology_contract"])["ok"] is True

    res_strict = run_gh_pr_audit(
        repo="acme/example-service",
        pr_number=7,
        offline_fixture=fx,
        require_copilot_head=True,
    )
    assert res_strict["ok"] is False
    assert "head_details_findings:1" in res_strict["blocking_reasons"]


def test_preflight_and_harness_audit_validate_pr_copilot_convergence(tmp_path: Path) -> None:
    harness = tmp_path / "harness"
    harness.mkdir()
    (harness / "AGENTS.md").write_text("Zero comments in code.\n", encoding="utf-8")
    cfg_path = harness / "sf-config.toml"
    cfg_path.write_text(
        "schema_version = 1\n"
        "[pr_copilot_convergence]\n"
        "enabled = true\n"
        "mandatory_on_every_push = true\n"
        "require_copilot_review_on_head = false\n"
        "require_zero_unresolved_threads = true\n"
        "forbid_pausing_mid_loop = true\n",
        encoding="utf-8",
    )
    pre = run_preflight(config_path=cfg_path)
    assert pre["ok"] is False
    assert pre["checks"]["pr_copilot_convergence_valid"] is False

    ha = run_harness_audit(harness_home=harness, config_path=cfg_path)
    assert ha["ok"] is False
    assert ha["config_ok"] is False


def test_wiki_lint_placeholders_anchors_and_staleness(tmp_path: Path) -> None:
    (tmp_path / "service.md").write_text(
        "---\ntitle: Service\nowner: REPLACE_WITH_OWNER\n---\n# Service\n## Overview\n## Overview\nSee [Second](#overview-1)\n",
        encoding="utf-8",
    )
    (tmp_path / "ops_runbook.md").write_text(
        "---\ntitle: Ops Runbook\ntype: runbook\nlast_reviewed_at: 2026-12-01\n---\n# Ops Runbook\nSteps.\n",
        encoding="utf-8",
    )
    res = run_wiki_lint(wiki_dir=tmp_path)
    assert res["ok"] is False
    assert any("placeholder value" in e for e in res["errors"])
    assert len(res["staleness_warnings"]) == 1


def test_trajectory_indexer_and_query_synthetic(tmp_path: Path) -> None:
    harness = tmp_path / "harness"
    (harness / "sessions").mkdir(parents=True)
    (harness / "session-artifacts" / "sess-1" / "sub-a1").mkdir(parents=True)
    (harness / "usage-ledger").mkdir(parents=True)

    sess_lines = [
        json.dumps({"type": "session", "id": "sess-1", "timestamp": "2026-12-18T10:00:00Z", "cwd": "/tmp/demo", "rlmDepth": 0}),
        json.dumps({"type": "model_change", "provider": "github-copilot", "modelId": "gemini-4-neon", "timestamp": "2026-12-18T10:00:01Z"}),
        json.dumps({"type": "message", "timestamp": "2026-12-18T10:00:02Z", "message": {"role": "user", "content": "Run cortex exec and fix PR"}}),
        json.dumps({"type": "message", "timestamp": "2026-12-18T10:00:03Z", "message": {"role": "toolResult", "content": "Traceback (most recent call last):\n  File a.py\nValueError: bad input"}}),
        json.dumps({"type": "message", "timestamp": "2026-12-18T10:00:04Z", "message": {"role": "assistant", "content": "cortex exec -c ACME_PAT && gh pr merge 42 --repo acme/example-service"}}),
    ]
    (harness / "sessions" / "sess-1.jsonl").write_text("\n".join(sess_lines) + "\n", encoding="utf-8")
    (harness / "session-artifacts" / "sess-1" / "sub-a1" / "rlm-subagent.json").write_text(
        json.dumps(
            {
                "childId": "sub-a1",
                "sessionName": "worker-1",
                "status": "completed",
                "createdAt": 1797588000000,
                "model": {"provider": "github-copilot", "modelId": "gemini-4-hydrogen"},
            }
        ),
        encoding="utf-8",
    )
    (harness / "usage-ledger" / "sess-1.jsonl").write_text(
        json.dumps({"id": "e1", "usage": {"input": 100, "output": 50, "cacheRead": 20, "cacheWrite": 0, "totalTokens": 170, "cost": {"total": 0.01}}}) + "\n",
        encoding="utf-8",
    )

    ag_db = tmp_path / "ag.db"
    ag_conn = sqlite3.connect(str(ag_db))
    ag_conn.execute(
        "CREATE TABLE conversation_summaries (conversation_id text, title text, step_count int, "
        "last_modified_time text, workspace_uris text, status text, agent_name text, "
        "parent_conversation_id text, nesting_depth int)"
    )
    ag_conn.execute(
        "INSERT INTO conversation_summaries VALUES ('ag-1', 'Review plan', 5, '2026-12-18T10:05:00Z', '/tmp/demo', 'idle', 'ag', '', 0)"
    )
    ag_conn.commit()
    ag_conn.close()

    cortex = tmp_path / "cortex"
    (cortex / "conversations").mkdir(parents=True)
    (cortex / "logs").mkdir(parents=True)
    (cortex / "conversations" / "cx-1.json").write_text(
        json.dumps(
            {
                "session_id": "cx-1",
                "title": "Snowflake check",
                "working_directory": "/tmp/demo",
                "created_at": "2026-12-18T10:00:10Z",
                "last_updated": "2026-12-18T10:01:00Z",
                "history_length": 4,
            }
        ),
        encoding="utf-8",
    )
    (cortex / "logs" / "coco_errors.log").write_text(
        json.dumps({"ts": "2026-12-18T10:00:20Z", "logger": "coco.agent", "session_id": "cx-1", "msg": "Tool bash error"}) + "\n",
        encoding="utf-8",
    )

    sf_runs = tmp_path / "sf_runs"
    (sf_runs / "sf-run-1" / "evidence").mkdir(parents=True)
    (sf_runs / "sf-run-1" / "run-state.json").write_text(
        json.dumps(
            {
                "run_id": "sf-run-1",
                "status": "completed",
                "adapter": "local",
                "phase": "verify",
                "completed_handoffs": ["plan", "execute"],
                "created_at": "2026-12-18T10:00:00Z",
                "updated_at": "2026-12-18T10:02:00Z",
            }
        ),
        encoding="utf-8",
    )

    out_db = tmp_path / "telemetry" / "trajectories.db"
    idx_res = run_index_trajectories(
        db_path=out_db,
        harness_home=harness,
        antigravity_db=ag_db,
        cortex_home=cortex,
        copilot_sf_runs=sf_runs,
    )
    assert idx_res["ok"] is True
    assert idx_res["counts"]["sessions"] == 5
    assert idx_res["counts"]["delegation_edges"] == 4
    assert idx_res["counts"]["failure_patterns"] == 2
    assert idx_res["counts"]["pr_convergence_events"] == 1
    assert idx_res["counts"]["usage_rollups"] == 1

    q_res = run_query_trajectories(db_path=out_db, query="ValueError")
    assert q_res["ok"] is True
    assert q_res["match_count"] == 1
    assert q_res["results"][0]["session_id"] == "sess-1"


def test_gh_pr_audit_strict_slug_exact_bot_states_dispositions_and_pagination(tmp_path: Path) -> None:
    bad_slug = run_gh_pr_audit(repo="ACME/@evil/extra", pr_number=1)
    assert bad_slug["ok"] is False
    assert "Invalid --repo" in bad_slug["error"]

    spoofed_and_pending = {
        "data": {
            "repository": {
                "pullRequest": {
                    "headRefOid": "head111",
                    "mergeStateStatus": "CLEAN",
                    "reviewDecision": "COMMENTED",
                    "commits": {
                        "nodes": [
                            {
                                "commit": {
                                    "oid": "head111",
                                    "committedDate": "2026-12-18T12:00:00Z",
                                    "statusCheckRollup": {"state": "SUCCESS"},
                                }
                            }
                        ]
                    },
                    "reviews": {
                        "pageInfo": {"hasNextPage": False, "endCursor": None},
                        "nodes": [
                            {
                                "author": {"login": "not-copilot-user"},
                                "state": "COMMENTED",
                                "body": "",
                                "commit": {"oid": "head111"},
                            },
                            {
                                "author": {"login": "copilot-pull-request-reviewer[bot]"},
                                "state": "PENDING",
                                "body": "",
                                "commit": {"oid": "head111"},
                            },
                            {
                                "author": {"login": "copilot-pull-request-reviewer[bot]"},
                                "state": "DISMISSED",
                                "body": "",
                                "commit": {"oid": "head111"},
                            },
                        ],
                    },
                    "comments": {
                        "pageInfo": {"hasNextPage": False, "endCursor": None},
                        "nodes": [
                            {
                                "author": {"login": "copilot-pull-request-reviewer[bot]"},
                                "body": "Copilot summary finding without follow-up",
                                "createdAt": "2026-12-18T12:01:00Z",
                            }
                        ],
                    },
                    "reviewThreads": {
                        "pageInfo": {"hasNextPage": False, "endCursor": None},
                        "nodes": [
                            {
                                "id": "t-no-evidence",
                                "isResolved": True,
                                "path": "a.py",
                                "line": 3,
                                "comments": {
                                    "nodes": [
                                        {
                                            "author": {"login": "copilot-pull-request-reviewer[bot]"},
                                            "body": "Check null",
                                        },
                                        {
                                            "author": {"login": "dev"},
                                            "body": "ok",
                                        },
                                    ]
                                },
                            }
                        ],
                    },
                }
            }
        }
    }
    fx1 = tmp_path / "spoofed.json"
    fx1.write_text(json.dumps(spoofed_and_pending), encoding="utf-8")
    res1 = run_gh_pr_audit(repo="acme/example-service", pr_number=9, offline_fixture=fx1, require_copilot_head=True)
    assert res1["ok"] is False
    assert res1["copilot_reviewed_head"] is False
    assert res1["unaddressed_top_level_copilot_comments_count"] == 1
    assert res1["invalid_resolved_dispositions_count"] == 1
    assert "copilot_not_reviewed_head" in res1["blocking_reasons"]
    assert "unaddressed_top_level_copilot_comments:1" in res1["blocking_reasons"]
    assert "invalid_resolved_dispositions:1" in res1["blocking_reasons"]

    changes_req_and_incomplete = [
        {
            "data": {
                "repository": {
                    "pullRequest": {
                        "headRefOid": "head222",
                        "mergeStateStatus": "CLEAN",
                        "reviewDecision": "CHANGES_REQUESTED",
                        "commits": {"nodes": [{"commit": {"oid": "head222", "statusCheckRollup": {"state": "SUCCESS"}}}]},
                        "reviews": {
                            "pageInfo": {"hasNextPage": True, "endCursor": "r1"},
                            "nodes": [
                                {
                                    "author": {"login": "copilot-pull-request-reviewer[bot]"},
                                    "state": "CHANGES_REQUESTED",
                                    "body": "",
                                    "commit": {"oid": "head222"},
                                }
                            ],
                        },
                        "comments": {"pageInfo": {"hasNextPage": False, "endCursor": None}, "nodes": []},
                        "reviewThreads": {"pageInfo": {"hasNextPage": False, "endCursor": None}, "nodes": []},
                    }
                }
            }
        }
    ]
    fx2 = tmp_path / "changes_req.json"
    fx2.write_text(json.dumps(changes_req_and_incomplete), encoding="utf-8")
    res2 = run_gh_pr_audit(repo="acme/example-service", pr_number=10, offline_fixture=fx2, require_copilot_head=True)
    assert res2["ok"] is False
    assert res2["incomplete_pagination"] is True
    assert res2["head_changes_requested_count"] == 1
    assert "incomplete_pagination" in res2["blocking_reasons"]
    assert "changes_requested_on_head:1" in res2["blocking_reasons"]

    clean_pr = {
        "data": {
            "repository": {
                "pullRequest": {
                    "headRefOid": "head333",
                    "mergeStateStatus": "CLEAN",
                    "reviewDecision": "APPROVED",
                    "commits": {
                        "nodes": [
                            {
                                "commit": {
                                    "oid": "head333",
                                    "committedDate": "2026-12-18T12:00:00Z",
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
                                "body": "",
                                "commit": {"oid": "head333"},
                            }
                        ],
                    },
                    "comments": {
                        "pageInfo": {"hasNextPage": False, "endCursor": None},
                        "nodes": [
                            {
                                "author": {"login": "copilot-pull-request-reviewer[bot]"},
                                "body": "Summary note",
                                "createdAt": "2026-12-18T12:01:00Z",
                            },
                            {
                                "author": {"login": "dev"},
                                "body": "Addressed in abcdef123456",
                                "createdAt": "2026-12-18T12:02:00Z",
                            },
                        ],
                    },
                    "reviewThreads": {
                        "pageInfo": {"hasNextPage": False, "endCursor": None},
                        "nodes": [
                            {
                                "id": "t-ok",
                                "isResolved": True,
                                "path": "a.py",
                                "line": 3,
                                "comments": {
                                    "nodes": [
                                        {
                                            "author": {"login": "copilot-pull-request-reviewer[bot]"},
                                            "body": "Check null",
                                        },
                                        {
                                            "author": {"login": "dev"},
                                            "body": "Fixed in commit deadbeef123",
                                        },
                                    ]
                                },
                            }
                        ],
                    },
                }
            }
        }
    }
    fx3 = tmp_path / "clean.json"
    fx3.write_text(json.dumps(clean_pr), encoding="utf-8")
    res3 = run_gh_pr_audit(repo="acme/example-service", pr_number=11, offline_fixture=fx3, require_copilot_head=True)
    assert res3["ok"] is True
    assert res3["ontology_contract"]["merge_eligible"] is True
    assert validate_ontology_record(res3["ontology_contract"])["ok"] is True


def test_ontology_jsonld_closed_world_types_and_dates() -> None:
    schema = run_ontology_schema()
    assert schema["context"]["id"] == "@id"
    assert schema["context"]["type"] == "@type"
    assert len(schema["shape_definitions"]) == 18
    assert schema["shape_definitions"]["sf-infra:Service"]["sh:closed"] is True

    jsonld_rec = {
        "@id": "urn:sf:epistemic:runbook:rb-1",
        "@type": "sf-epistemic:RunbookDocument",
        "title": "Valid Runbook",
        "last_reviewed_at": "2026-12-15",
        "last_executed_verified_at": "2026-12-16T00:00:00Z",
    }
    assert validate_ontology_record(jsonld_rec)["ok"] is True

    unknown_prop = dict(jsonld_rec, unexpected_extra_key="boom")
    res_unk = validate_ontology_record(unknown_prop)
    assert res_unk["ok"] is False
    assert any(v["rule"] == "unexpected_property" for v in res_unk["violations"])

    bad_date = dict(jsonld_rec, last_reviewed_at="not-a-date")
    res_date = validate_ontology_record(bad_date)
    assert res_date["ok"] is False
    assert any(v["rule"] == "iso_datetime" for v in res_date["violations"])

    malformed_types = {
        "@id": "urn:sf:infra:service:bad-types",
        "@type": "sf-infra:Service",
        "name": ["not", "a", "string"],
        "authoritative_record": {"nested": True},
        "owner_sources": ["bad"],
    }
    res_types = validate_ontology_record(malformed_types)
    assert res_types["ok"] is False
    assert any(v["rule"] == "type_mismatch" for v in res_types["violations"])

    bad_prefix = {
        "@id": "urn:sf:lineage:service:mismatch",
        "@type": "sf-infra:Service",
        "name": "svc",
        "authoritative_record": "https://cmdb.internal/svc",
        "owner_sources": {"technical": "eng", "business": "ops", "support": "oncall"},
    }
    res_pref = validate_ontology_record(bad_prefix)
    assert res_pref["ok"] is False
    assert any(v["rule"] == "module_namespace_match" for v in res_pref["violations"])


def test_wiki_lint_fenced_code_unicode_slugs_null_owner_and_date_order(tmp_path: Path) -> None:
    (tmp_path / "doc.md").write_text(
        "---\ntitle: Café Guide\nowner: null\n---\n"
        "# Café Guide\n"
        "## Café Setup\n"
        "See [Café](#café-setup)\n"
        "```markdown\n"
        "# Fake Heading Inside Fence\n"
        "[Broken Link Inside Fence](does-not-exist.md)\n"
        "```\n",
        encoding="utf-8",
    )
    (tmp_path / "stale_runbook.md").write_text(
        "---\ntitle: Stale Runbook\ntype: runbook\nlast_reviewed_at: 2026-12-18\nlast_executed_verified_at: 2026-11-01\n---\n"
        "# Stale Runbook\nSteps.\n",
        encoding="utf-8",
    )
    res = run_wiki_lint(wiki_dir=tmp_path)
    assert res["ok"] is False
    assert any("placeholder value not allowed in frontmatter 'owner'" in e for e in res["errors"])
    assert not any("does-not-exist.md" in e for e in res["errors"])
    assert not any("broken local anchor #café-setup" in e for e in res["errors"])
    assert any("older than last_reviewed_at" in w for w in res["staleness_warnings"])


def test_trajectories_scrubs_pii_secrets_handles_corrupt_lines_and_indexes_cortex_fts(tmp_path: Path) -> None:
    harness = tmp_path / "harness"
    (harness / "sessions").mkdir(parents=True)
    fake_email = "user" + "@" + "example.com"
    fake_secret = "password=" + "SuperSecretValue12345"
    lines = [
        json.dumps({"type": "session", "id": "sess-sec", "timestamp": "2026-12-18T10:00:00Z", "cwd": "/tmp/demo", "rlmDepth": 0}),
        '{"type":"message", "corrupt": true',
        json.dumps({"type": "message", "timestamp": "2026-12-18T10:00:01Z", "message": {"role": "user", "content": f"Help {fake_email} with {fake_secret}"}}),
        json.dumps({"type": "message", "timestamp": "2026-12-18T10:00:02Z", "message": {"role": "toolResult", "content": f"Traceback (most recent call last):\nRuntimeError: failed for {fake_email}"}}),
    ]
    (harness / "sessions" / "sess-sec.jsonl").write_text("\n".join(lines) + "\n", encoding="utf-8")

    cortex = tmp_path / "cortex"
    (cortex / "conversations").mkdir(parents=True)
    (cortex / "logs").mkdir(parents=True)
    (cortex / "conversations" / "cx-err.json").write_text(
        json.dumps({"session_id": "cx-err", "title": "Cortex Failure Test", "created_at": "2026-12-18T10:00:00Z"}),
        encoding="utf-8",
    )
    (cortex / "logs" / "coco_errors.log").write_text(
        json.dumps({"ts": "2026-12-18T10:00:05Z", "logger": "coco.net", "session_id": "cx-err", "msg": f"TimeoutError: {fake_email}"}) + "\n",
        encoding="utf-8",
    )

    out_db = tmp_path / "telemetry" / "trajectories.db"
    idx = run_index_trajectories(
        db_path=out_db,
        harness_home=harness,
        antigravity_db=tmp_path / "missing.db",
        cortex_home=cortex,
        copilot_sf_runs=tmp_path / "missing_runs",
    )
    assert idx["ok"] is True
    assert idx["pii_findings"] == 0
    assert idx["rejected_rows"] >= 1
    assert (out_db.stat().st_mode & 0o777) == 0o600

    conn = sqlite3.connect(str(out_db))
    all_text = " ".join(
        str(val)
        for tbl in ("sessions", "failure_patterns", "trajectories_fts")
        for row in conn.execute(f"SELECT * FROM {tbl}")
        for val in row
        if isinstance(val, str)
    )
    conn.close()
    assert fake_email not in all_text
    assert "SuperSecretValue12345" not in all_text

    q_cx = run_query_trajectories(db_path=out_db, query="TimeoutError", harness="cortex")
    assert q_cx["ok"] is True
    assert q_cx["match_count"] == 1
    assert q_cx["results"][0]["session_id"] == "cx-err"


def test_gh_pr_audit_rejects_trailing_newline_negated_rebuttal_and_commented_clearing_changes_requested(tmp_path: Path) -> None:
    newline_slug = run_gh_pr_audit(repo="acme/example-service\n", pr_number=1)
    assert newline_slug["ok"] is False
    assert "Invalid --repo" in newline_slug["error"]

    payload = {
        "data": {
            "repository": {
                "pullRequest": {
                    "headRefOid": "abcdef1234567890",
                    "mergeStateStatus": "CLEAN",
                    "reviewDecision": "CHANGES_REQUESTED",
                    "commits": {
                        "nodes": [
                            {
                                "commit": {
                                    "oid": "abcdef1234567890",
                                    "committedDate": "2026-12-18T12:00:00Z",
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
                                "state": "CHANGES_REQUESTED",
                                "body": "",
                                "commit": {"oid": "abcdef1234567890"},
                            },
                            {
                                "author": {"login": "copilot-pull-request-reviewer[bot]"},
                                "state": "COMMENTED",
                                "body": "",
                                "commit": {"oid": "abcdef1234567890"},
                            },
                        ],
                    },
                    "comments": {
                        "pageInfo": {"hasNextPage": False, "endCursor": None},
                        "nodes": [
                            {
                                "author": {"login": "copilot-pull-request-reviewer[bot]"},
                                "body": "Top-level finding",
                                "createdAt": "2026-12-18T12:01:00Z",
                            },
                            {
                                "author": {"login": "dev"},
                                "body": "rebuttal: no evidence found so we will handle next sprint",
                                "createdAt": "2026-12-18T12:02:00Z",
                            },
                        ],
                    },
                    "reviewThreads": {
                        "pageInfo": {"hasNextPage": False, "endCursor": None},
                        "nodes": [
                            {
                                "id": "t-bogus-sha",
                                "isResolved": True,
                                "path": "a.py",
                                "line": 4,
                                "comments": {
                                    "nodes": [
                                        {
                                            "author": {"login": "copilot-pull-request-reviewer[bot]"},
                                            "body": "Check bounds",
                                        },
                                        {
                                            "author": {"login": "dev"},
                                            "body": "Fixed in 0000000",
                                        },
                                    ]
                                },
                            }
                        ],
                    },
                }
            }
        }
    }
    fx = tmp_path / "hardening.json"
    fx.write_text(json.dumps(payload), encoding="utf-8")
    res = run_gh_pr_audit(repo="acme/example-service", pr_number=12, offline_fixture=fx, require_copilot_head=True)
    assert res["ok"] is False
    assert res["head_changes_requested_count"] == 1
    assert res["invalid_resolved_dispositions_count"] == 1
    assert res["unaddressed_top_level_copilot_comments_count"] == 1
