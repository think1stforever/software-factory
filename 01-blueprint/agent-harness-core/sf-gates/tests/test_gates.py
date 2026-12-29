from __future__ import annotations

import json
from pathlib import Path

from sf_gates.cli import main
from sf_gates.gh_pr_audit import run_gh_pr_audit
from sf_gates.harness_audit import run_harness_audit
from sf_gates.opal_contract import run_opal_contract
from sf_gates.pii_phi import run_pii_phi
from sf_gates.preflight import run_preflight
from sf_gates.sql_contract import run_sql_contract
from sf_gates.static_suite import run_static_suite
from sf_gates.wiki_lint import run_wiki_lint


def test_preflight_passes_with_local_config() -> None:
    res = run_preflight()
    assert res["ok"] is True
    assert res["checks"]["config_valid"] is True
    assert res["checks"]["toolchain"]["uv"] is True
    assert res["checks"]["toolchain"]["git"] is True
    assert res["checks"]["toolchain"]["gh"] is True
    assert res["checks"]["toolchain"]["python312"] is True


def test_pii_phi_scan_and_scrub(tmp_path: Path) -> None:
    sample = tmp_path / "extract.txt"
    fake_ssn = "-".join(("123", "45", "6789"))
    fake_mrn = "MR" + "N: AB123456"
    fake_email = "alice" + "@" + "example.com"
    fake_tok = "Bearer" + " tok_1234567890abcdef1234"
    sample.write_text(
        f"Patient SSN {fake_ssn} {fake_mrn} email {fake_email} {fake_tok}\n",
        encoding="utf-8",
    )
    scan_res = run_pii_phi([sample], scrub=False)
    assert scan_res["ok"] is False
    assert scan_res["finding_count"] >= 4

    scrub_res = run_pii_phi([sample], scrub=True)
    assert scrub_res["ok"] is True
    assert scrub_res["files_scrubbed"] == 1
    post_text = sample.read_text(encoding="utf-8")
    assert fake_ssn not in post_text
    assert fake_email not in post_text
    assert run_pii_phi([sample], scrub=False)["ok"] is True


def test_pii_phi_skips_git_and_venv_dirs_and_cli_repo_dir(tmp_path: Path, capsys) -> None:
    git_dir = tmp_path / ".git"
    git_dir.mkdir()
    git_cfg = git_dir / "config"
    fake_dev_email = "dev" + "@" + "example.com"
    fake_ghp = "ghp_" + "1234567890abcdefghij123456"
    original_git_cfg = f"[user]\n\temail = {fake_dev_email}\n\ttoken = {fake_ghp}\n"
    git_cfg.write_text(original_git_cfg, encoding="utf-8")

    clean_py = tmp_path / "app.py"
    clean_py.write_text("value = 42\n", encoding="utf-8")

    rc_pii = main(["pii-phi", "--scrub", "--repo-dir", str(tmp_path)])
    assert rc_pii == 0
    pii_out = json.loads(capsys.readouterr().out)
    assert pii_out["ok"] is True
    assert pii_out["finding_count"] == 0
    assert git_cfg.read_text(encoding="utf-8") == original_git_cfg

    rc_zc = main(["zero-comments", "--repo-dir", str(tmp_path)])
    assert rc_zc == 0
    zc_out = json.loads(capsys.readouterr().out)
    assert zc_out["ok"] is True
    assert zc_out["files_scanned"] == 1

    rc_zc_empty = main(["zero-comments"])
    assert rc_zc_empty == 1
    empty_out = json.loads(capsys.readouterr().out)
    assert empty_out["ok"] is False


def test_static_suite_valid_and_invalid(tmp_path: Path) -> None:
    (tmp_path / "ok.py").write_text("x = 1 + 2\n", encoding="utf-8")
    (tmp_path / "ok.json").write_text('{"a": 1}\n', encoding="utf-8")
    (tmp_path / "ok.toml").write_text('a = "b"\n', encoding="utf-8")
    (tmp_path / "ok.yaml").write_text("a: 1\n", encoding="utf-8")
    assert run_static_suite(paths=[tmp_path])["ok"] is True

    (tmp_path / "broken.json").write_text("{bad json\n", encoding="utf-8")
    bad_res = run_static_suite(paths=[tmp_path])
    assert bad_res["ok"] is False
    assert len(bad_res["failures"]) >= 1


def test_sql_contract_invariants_and_deltas(tmp_path: Path) -> None:
    good_sql = tmp_path / "good.sql"
    good_sql.write_text(
        "CREATE TEMPORARY TABLE TMP_WORK AS SELECT 1 AS id;\nSELECT COUNT(*) FROM TMP_WORK;\n",
        encoding="utf-8",
    )
    res_good = run_sql_contract(file_path=good_sql)
    assert res_good["ok"] is True
    assert res_good["isolation_tier"] == "tier1_temporary"

    bad_sql = tmp_path / "bad.sql"
    bad_sql.write_text(
        "USE ROLE ACCOUNTADMIN;\nCREATE TRANSIENT TABLE STG_LEAK AS SELECT 1;\n",
        encoding="utf-8",
    )
    res_bad = run_sql_contract(file_path=bad_sql)
    assert res_bad["ok"] is False
    assert len(res_bad["errors"]) == 2

    b_file = tmp_path / "base.json"
    c_file = tmp_path / "cand.json"
    b_file.write_text(json.dumps({"row_count": 1000, "null_rate": 0.01, "latency_ms": 120}), encoding="utf-8")
    c_file.write_text(json.dumps({"row_count": 500, "null_rate": 0.09, "pk_unique": False}), encoding="utf-8")
    res_delta = run_sql_contract(file_path=good_sql, baseline_json=b_file, candidate_json=c_file)
    assert res_delta["ok"] is False
    assert len(res_delta["errors"]) == 3


def test_opal_contract_timezone_and_schema(tmp_path: Path) -> None:
    bad_opal = tmp_path / "bad.opal"
    bad_opal.write_text("timechart 5m, count()\n", encoding="utf-8")
    assert run_opal_contract(file_path=bad_opal)["ok"] is False

    good_manifest = tmp_path / "good.json"
    good_manifest.write_text(
        json.dumps(
            {
                "opal": "timechart 5m, count() // timezone America/Los_Angeles",
                "timezone": "America/Los_Angeles",
                "columns": ["timestamp", "count"],
                "row_count": 42,
                "latency_ms": 310,
                "window": "24h",
            }
        ),
        encoding="utf-8",
    )
    res_good = run_opal_contract(file_path=good_manifest, min_rows=1, max_latency_ms=1000)
    assert res_good["ok"] is True
    assert res_good["timezone_aligned"] is True


def test_wiki_lint_valid_and_broken_links(tmp_path: Path) -> None:
    (tmp_path / "README.md").write_text(
        "---\ntitle: Home\n---\n# Home\nSee [Guide](guide.md#setup)\n",
        encoding="utf-8",
    )
    (tmp_path / "guide.md").write_text("# Guide\n## Setup\nDone.\n", encoding="utf-8")
    ok_res = run_wiki_lint(wiki_dir=tmp_path, require_ab_link="Fixes AB#12345")
    assert ok_res["ok"] is True
    assert ok_res["ab_link_verified"] is True

    (tmp_path / "broken.md").write_text("# Broken\nSee [Missing](missing.md)\n", encoding="utf-8")
    bad_res = run_wiki_lint(wiki_dir=tmp_path, require_ab_link="No work item")
    assert bad_res["ok"] is False
    assert len(bad_res["errors"]) >= 2


def test_gh_pr_audit_paginated_fixture_and_details(tmp_path: Path) -> None:
    fixture = tmp_path / "pr_pages.json"
    pages = [
        {
            "data": {
                "repository": {
                    "pullRequest": {
                        "headRefOid": "abc123",
                        "mergeStateStatus": "CLEAN",
                        "reviewDecision": "APPROVED",
                        "commits": {"nodes": [{"commit": {"oid": "abc123", "statusCheckRollup": {"state": "SUCCESS"}}}]},
                        "reviews": {
                            "nodes": [
                                {
                                    "author": {"login": "copilot-pull-request-reviewer"},
                                    "state": "COMMENTED",
                                    "body": "<details><summary>Suppressed</summary>Check null handling</details>",
                                    "commit": {"oid": "abc123"},
                                }
                            ]
                        },
                        "comments": {"nodes": []},
                        "reviewThreads": {
                            "pageInfo": {"hasNextPage": True, "endCursor": "c1"},
                            "nodes": [{"id": "t1", "isResolved": True, "path": "a.py", "line": 1, "comments": {"nodes": []}}],
                        },
                    }
                }
            }
        },
        {
            "data": {
                "repository": {
                    "pullRequest": {
                        "reviewThreads": {
                            "pageInfo": {"hasNextPage": False, "endCursor": None},
                            "nodes": [
                                {
                                    "id": "t2",
                                    "isResolved": False,
                                    "path": "b.py",
                                    "line": 9,
                                    "comments": {"nodes": [{"author": {"login": "copilot"}, "body": "Fix me"}]},
                                }
                            ],
                        }
                    }
                }
            }
        },
    ]
    fixture.write_text(json.dumps(pages), encoding="utf-8")
    res = run_gh_pr_audit(repo="acme/example-service", pr_number=42, offline_fixture=fixture)
    assert res["ok"] is False
    assert res["head_oid"] == "abc123"
    assert res["unresolved_threads_count"] == 1
    assert res["copilot_reviewed_head"] is True
    assert res["details_findings_count"] == 1
    assert res["ci_state"] == "SUCCESS"


def test_harness_audit_detects_drift_and_frontmatter_budget(tmp_path: Path) -> None:
    harness = tmp_path / "harness"
    (harness / "skills" / "old-skill").mkdir(parents=True)
    (harness / "harness").mkdir(parents=True)
    (harness / "AGENTS.md").write_text(
        "Use gemini-4-neon or gemini-4-carbon for deep architectural changes.\nZero comments in code.\n",
        encoding="utf-8",
    )
    (harness / "sf-config.toml").write_text("schema_version = 1\n", encoding="utf-8")
    large_body = "x" * 10000
    (harness / "skills" / "old-skill" / "SKILL.md").write_text(
        f"---\nname: old-skill\ndescription: Short summary.\n---\nSelector: gpt-6.1-sol\n{large_body}\n",
        encoding="utf-8",
    )
    (harness / "harness" / "harness_state.json").write_text(
        json.dumps(
            {
                "entries": {
                    "memory": {
                        "pref1": {
                            "id": "pref1",
                            "path": "preferences/coding",
                            "title": "Zero comments in code",
                            "content": "Zero comments in code gemini-4-neon",
                        },
                        "dup1": {
                            "id": "dup1",
                            "path": "general",
                            "title": "Zero comments in code",
                            "content": "Zero comments in code gemini-4-neon",
                        },
                    }
                }
            }
        ),
        encoding="utf-8",
    )
    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / "AGENTS.md").write_text("Allowed marker: TODO(AB#123) and // eslint-disable\n", encoding="utf-8")

    res = run_harness_audit(harness_home=harness, config_path=harness / "sf-config.toml", repo_dir=repo)
    assert res["ok"] is False
    assert res["turn0_budget"]["skills_bytes"] < 500
    assert len(res["retired_model_hits"]) == 1
    assert len(res["contradictions"]) == 1
    assert len(res["repo_conflicts"]) == 1
    assert "pref1" in res["intentional_preference_memories"]
    assert "dup1" in res["duplicate_memories"]


def test_zero_laptop_tethered_infra_in_static_suite_and_preflight(tmp_path: Path, monkeypatch) -> None:
    from sf_gates.preflight import run_preflight
    from sf_gates.static_suite import run_static_suite

    proj = tmp_path / "proj"
    proj.mkdir()
    plist = proj / "com.team.sync.plist"
    plist.write_text(
        "<plist version=\"1.0\"><dict><key>Label</key><string>com.team.sync</string>"
        "<key>ProgramArguments</key><array><string>/bin/sh</string></array>"
        "<key>StartInterval</key><integer>300</integer></dict></plist>",
        encoding="utf-8",
    )
    deploy_sh = proj / "deploy.sh"
    deploy_sh.write_text("launchctl bootstrap gui/501 ~/Library/LaunchAgents/com.team.sync.plist\n", encoding="utf-8")
    wf_dir = proj / ".github" / "workflows"
    wf_dir.mkdir(parents=True)
    (wf_dir / "scheduled.yml").write_text(
        "on:\n  schedule:\n    - cron: '0 * * * *'\njobs:\n  run:\n    steps:\n      - run: ls /Users/foo/data\n",
        encoding="utf-8",
    )
    sync_py = proj / "sync_data.py"
    sync_py.write_text('DATA_DIR = "/Users/foo/data"\n', encoding="utf-8")

    res = run_static_suite(repo_dir=proj)
    assert res["ok"] is False
    assert any("laptop-tethered launchd plist" in f for f in res["failures"])
    assert any("launchctl bootstrap/load" in f for f in res["failures"])
    assert any("scheduled GitHub workflow" in f for f in res["failures"])
    assert any("hardcoded /Users/<user>/ path in sync script" in f for f in res["failures"])

    neg = tmp_path / "neg"
    (neg / "tests" / "fixtures").mkdir(parents=True)
    (neg / "tests" / "fixtures" / "example.plist").write_text(
        "<plist version=\"1.0\"><dict><key>Label</key><string>com.test.fix</string>"
        "<key>ProgramArguments</key><array><string>/bin/sh</string></array>"
        "<key>StartInterval</key><integer>60</integer></dict></plist>",
        encoding="utf-8",
    )
    (neg / "empty.plist").write_text("<plist version=\"1.0\"><dict/></plist>", encoding="utf-8")
    neg_wf = neg / ".github" / "workflows"
    neg_wf.mkdir(parents=True)
    (neg / "check_cron.sh").write_text(
        "#!/bin/sh\n# crontab /tmp/foo\necho crontab /tmp/bar\ncrontab -l\n",
        encoding="utf-8",
    )
    (neg_wf / "ci.yml").write_text(
        "on:\n  push:\njobs:\n  test:\n    steps:\n      - run: |\n          echo schedule: cron: /Users/foo/ok\n",
        encoding="utf-8",
    )
    neg_res = run_static_suite(repo_dir=neg)
    assert neg_res["ok"] is True

    self_res = run_static_suite(repo_dir=Path(__file__).resolve().parents[1])
    assert self_res["ok"] is True

    fake_home = tmp_path / "home"
    la_dir = fake_home / "Library" / "LaunchAgents"
    la_dir.mkdir(parents=True)
    (la_dir / "com.example.test.plist").write_text(
        "<plist version=\"1.0\"><dict><key>Label</key><string>com.example.test</string>"
        "<key>ProgramArguments</key><array><string>/bin/sh</string></array>"
        "<key>StartInterval</key><integer>300</integer></dict></plist>",
        encoding="utf-8",
    )
    (la_dir / "com.citrix.CitrixEpaAgent.plist").write_text(
        "<plist version=\"1.0\"><dict><key>Label</key><string>com.citrix.CitrixEpaAgent</string>"
        "<key>ProgramArguments</key><array><string>/bin/sh</string></array>"
        "<key>KeepAlive</key><true/></dict></plist>",
        encoding="utf-8",
    )
    (la_dir / "com.example.empty.plist").write_text("<plist version=\"1.0\"><dict/></plist>", encoding="utf-8")
    monkeypatch.setattr("sf_gates.preflight.HOME_DIR", fake_home)
    monkeypatch.setattr(
        "sf_gates.preflight.load_config",
        lambda *args, **kwargs: {"infrastructure_hygiene": {"forbid_laptop_team_daemons": True, "forbidden_paths": ["~/Library/LaunchAgents"]}},
    )
    pf_res = run_preflight()
    assert pf_res["checks"]["laptop_tethered_launch_agents"] == ["com.example.test.plist"]
    assert any(str(la_dir / "com.example.test.plist") in w for w in pf_res["warnings"])
