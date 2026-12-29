from __future__ import annotations

import json
from pathlib import Path

from sf_gates.cli import main
from sf_gates.dod import evaluate_dod, resolve_or_persist_dod
from sf_gates.harness_audit import run_harness_audit
from sf_gates.intake import route_intake
from sf_gates.preflight import run_preflight
from sf_gates.reviewer import resolve_reviewer


def test_multiclause_contrast_and_direct_override_mutation_precedence() -> None:
    mutation_prompts = [
        "Inspect the UI spec and remove the deprecated button in the dashboard",
        "Review the config and apply the updated schema changes",
        "Check the current handler, then replace the retry loop with backoff",
        "Audit the stylesheet and change the header padding",
        "Direct read-only: inspect the UI/UX spec and remove the old button",
        "Inspect the UI/UX spec without screenshots but remove the old button",
        "Direct read-only: inspect the UI/UX spec and remove the old button without changing the form",
        "Inspect the UI/UX spec without screenshots and remove the old button",
    ]
    for prompt in mutation_prompts:
        res_auto = route_intake(prompt=prompt)
        res_direct = route_intake(prompt=prompt, override="direct")
        for res in (res_auto, res_direct):
            assert res["ok"] is True
            assert res["framework"] in {"gsd", "bmad"}, f"Unexpected direct routing for: {prompt}"
            assert res["execution_tier"] != "ui_ux_spec_readonly"
            assert "claude-opus-5.5" not in str(res["recommended_model"])


def test_negated_and_coordinated_negation_remain_direct_readonly() -> None:
    readonly_prompts = [
        "Audit the UI/UX layout spec without modifying or removing any files",
        "Audit the UI/UX spec; do not remove the button or move the form",
    ]
    for prompt in readonly_prompts:
        res = route_intake(prompt=prompt)
        assert res["ok"] is True, prompt
        assert res["framework"] == "direct", prompt
        assert res["execution_tier"] == "ui_ux_spec_readonly", prompt


def test_explicit_vs_vague_dod_and_cli_lock_guards(tmp_path: Path) -> None:
    cfg = tmp_path / "sf-config.toml"
    dod_dir = tmp_path / "dod"
    base_cfg = (Path.home() / ".software-factory/sf-config.toml").read_text(encoding="utf-8")
    patched_cfg = base_cfg.replace(
        f'dod_root = "{Path.home().as_posix()}/.software-factory/dod"',
        f'dod_root = "{dod_dir}"',
    )
    cfg.write_text(patched_cfg, encoding="utf-8")

    explicit = evaluate_dod(
        prompt="Fix retry delay",
        dod_text="- Must pass pytest tests/test_retry.py\n- Must pass sf-gates zero-comments with 0 findings",
        config_path=cfg,
    )
    assert explicit["source"] == "explicit"
    assert explicit["status"] == "locked"
    assert explicit["needs_refinement"] is False
    assert explicit["max_local_review_rounds"] == 2

    for vague_text in (
        "clean it up as needed",
        "The product should feel smoother and be more intuitive for most people",
        "Acceptance criteria: a nicer dashboard",
        "Acceptance criteria: Must pass",
        "The dashboard in dashboard.py should feel smoother",
        "pytest",
    ):
        vague = evaluate_dod(prompt="Improve UX", dod_text=vague_text, lock_refined=True, config_path=cfg)
        assert vague["source"] == "vague", vague_text
        assert vague["status"] == "needs_refinement", vague_text
        assert vague["needs_refinement"] is True, vague_text

    refused_lock = resolve_or_persist_dod(
        prompt="Make it better",
        dod_text="clean it up as needed",
        task_id="adhoc-vague",
        lock=True,
        config_path=cfg,
    )
    assert refused_lock["ok"] is False

    persisted_vague = resolve_or_persist_dod(
        prompt="Make it better",
        dod_text="clean it up as needed",
        task_id="adhoc-vague",
        lock=False,
        config_path=cfg,
    )
    vague_file = Path(persisted_vague["dod_file"])
    pre_fail = run_preflight(dod_file=vague_file, require_locked_dod=True, config_path=cfg)
    assert pre_fail["ok"] is False
    assert pre_fail["checks"]["dod_locked"] is False

    rc = main(
        [
            "resolve-dod",
            "--task-id",
            "adhoc-vague",
            "--criterion",
            "parse_retry_header() returns HTTP 429 retry-after seconds in retry.py",
            "--criterion",
            "Must pass pytest and sf-gates zero-comments with 0 findings",
            "--lock",
            "--config",
            str(cfg),
        ]
    )
    assert rc == 0
    locked_data = json.loads(vague_file.read_text(encoding="utf-8"))
    assert locked_data["status"] == "locked"
    pre_ok = run_preflight(dod_file=vague_file, require_locked_dod=True, config_path=cfg)
    assert pre_ok["ok"] is True
    assert pre_ok["checks"]["dod_locked"] is True


def test_max_local_review_rounds_rejects_above_two(tmp_path: Path) -> None:
    cfg_bad = tmp_path / "sf-config-bad.toml"
    base_cfg = (Path.home() / ".software-factory/sf-config.toml").read_text(encoding="utf-8")
    cfg_bad.write_text(base_cfg.replace("max_local_review_rounds = 2", "max_local_review_rounds = 3"), encoding="utf-8")

    pre = run_preflight(config_path=cfg_bad)
    assert pre["ok"] is False
    assert any("max_local_review_rounds" in e for e in pre["errors"])

    rev = resolve_reviewer(config_path=cfg_bad)
    assert rev["ok"] is False
    assert "max_local_review_rounds" in rev["error"]

    ha = run_harness_audit(config_path=cfg_bad)
    assert ha["ok"] is False
    assert any("max_local_review_rounds" in e for e in ha["errors"])
