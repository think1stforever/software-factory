from __future__ import annotations

import json
from pathlib import Path

from sf_gates.harness_audit import run_harness_audit


def _write_skill(root: Path, name: str, body: str, extra_fm: str = "") -> Path:
    sdir = root / name
    sdir.mkdir(parents=True, exist_ok=True)
    fm = f"---\nname: {name}\ndescription: Test skill {name}\n{extra_fm}---\n"
    p = sdir / "SKILL.md"
    p.write_text(fm + body, encoding="utf-8")
    return p


def _write_min_config(path: Path) -> None:
    path.write_text(
        'schema_version = 1\n[code_review]\nprovider = "github-copilot"\nmodel = "gemini-4-neon"\nthinking = "high"\n',
        encoding="utf-8",
    )


def test_harness_audit_excludes_disabled_skills_from_turn0_budget(tmp_path: Path) -> None:
    home = tmp_path / "harness_home"
    bundled = tmp_path / "bundled"
    (home / "skills").mkdir(parents=True)
    bundled.mkdir(parents=True)
    (home / "AGENTS.md").write_text("# Contract\n", encoding="utf-8")
    _write_min_config(home / "sf-config.toml")

    (home / "settings.json").write_text(
        json.dumps(
            {
                "skills": ["-disabled-by-settings"],
                "bundledSkills": {"websearch": False},
            }
        ),
        encoding="utf-8",
    )

    _write_skill(bundled, "active-bundled", "Active bundled body\n")
    _write_skill(bundled, "websearch", "Websearch body\n")
    _write_skill(bundled, "disabled-by-settings", "Disabled body\n")
    _write_skill(
        home / "skills",
        "hidden-user-skill",
        "Selector: gpt-6.1-sol\n",
        extra_fm="disable-model-invocation: true\n",
    )
    _write_skill(home / "skills", "active-user-skill", "Active user body\n")

    res = run_harness_audit(
        harness_home=home,
        bundled_skills_dir=bundled,
        config_path=home / "sf-config.toml",
    )

    budget = res["turn0_budget"]
    assert budget["skills_count"] == 2
    assert budget["inactive_skills_count"] == 3
    assert len(res["retired_model_hits"]) == 1
    assert res["retired_model_hits"][0]["selector"] == "gpt-6.1-sol"
    assert res["ok"] is False


def test_harness_audit_ignores_model_bans_and_retrospective_pocs(tmp_path: Path) -> None:
    (tmp_path / "AGENTS.md").write_text(
        "Forbidden traps: never use gpt-6-astra, gpt-6-luna, or claude-haiku-5.5 as workers.\n"
        "Do **not** use gemini-4-carbon for implementation.\n"
        "Previously used GPT-6 Luna as a reviewer in a POC.\n",
        encoding="utf-8",
    )
    _write_skill(tmp_path / "skills", "a-skill", "Avoid gpt-5.6-luna.\nDo not choose gpt-6.1-sol.\n")
    _write_min_config(tmp_path / "sf-config.toml")
    memories = {
        "policy": {"id": "policy", "content": "Ban gpt-6.1-sol. Avoid gpt-6-astra."},
        "example_llm_transcript_scorer": {
            "id": "example_llm_transcript_scorer",
            "content": "GPT-6 Luna is a current low-cost candidate to capability-test for static transcript scoring.",
        },
    }
    (tmp_path / "harness_state.json").write_text(json.dumps({"entries": {"memory": memories}}), encoding="utf-8")

    result = run_harness_audit(harness_home=tmp_path)
    assert result["ok"] is True
    assert result["errors"] == []
    assert result["retired_model_hits"] == []


def test_harness_audit_flags_affirmative_retired_model_uses(tmp_path: Path) -> None:
    (tmp_path / "AGENTS.md").write_text("Use GPT-6 Luna as reviewer for historical audits.\n", encoding="utf-8")
    _write_skill(tmp_path / "skills", "review", "Agentic worker: github-copilot/gpt-6-luna\n")
    _write_skill(tmp_path / "skills", "scout", "Selector: gpt-6.1-sol\nUse claude-haiku-5.5 for scouting.\n")
    _write_min_config(tmp_path / "sf-config.toml")
    memory = {"id": "worker-routing", "content": "Use github-copilot/gpt-6-luna as a worker."}
    (tmp_path / "harness_state.json").write_text(
        json.dumps({"entries": {"memory": {memory["id"]: memory}}}), encoding="utf-8"
    )

    result = run_harness_audit(harness_home=tmp_path)
    assert result["ok"] is False
    assert [hit["selector"].lower() for hit in result["retired_model_hits"]] == [
        "gpt-6 luna", "gpt-6-luna", "gpt-6.1-sol", "claude-haiku-5.5", "gpt-6-luna",
    ]
    assert result["retired_model_hits"][-1]["file"] == "memory:worker-routing"


def test_harness_audit_rejects_forbidden_models_in_config_allowlists(tmp_path: Path) -> None:
    (tmp_path / "sf-config.toml").write_text(
        """schema_version = 1
[model_routing]
forbidden_models = ["github-copilot/gpt-6-luna", "example/another-forbidden-model"]
allowed_workers = [{ model = "gpt-6-luna", thinking = ["high"] }]
[model_routing.tiers]
crud_fast = { model = "gpt-6-astra", alt_model = "example/another-forbidden-model" }
complex_code = { model = "gemini-4-neon", alt_model = "claude-haiku-5.5" }
[code_review]
allowed_reviewers = [{ model = "example/another-forbidden-model", thinking = ["high"] }]
default_reviewer_model = "gpt-6.1-sol"
pre_merge_pr_reviewer_model = "gpt-5.6-luna"
cross_family_pr_reviewer_model = "other-provider/another-forbidden-model"
[code_review.overrides_by_domain]
sql = { model = "gpt-6-luna" }
""",
        encoding="utf-8",
    )
    result = run_harness_audit(harness_home=tmp_path)
    assert result["ok"] is False
    assert result["config_ok"] is False
    assert result["errors"] == [
        "model_routing.allowed_workers contains forbidden model: gpt-6-luna",
        "code_review.allowed_reviewers contains forbidden model: example/another-forbidden-model",
        "model_routing.tiers.crud_fast.model contains forbidden model: gpt-6-astra",
        "model_routing.tiers.crud_fast.alt_model contains forbidden model: example/another-forbidden-model",
        "model_routing.tiers.complex_code.alt_model contains forbidden model: claude-haiku-5.5",
        "code_review.default_reviewer_model contains forbidden model: gpt-6.1-sol",
        "code_review.pre_merge_pr_reviewer_model contains forbidden model: gpt-5.6-luna",
        "code_review.cross_family_pr_reviewer_model contains forbidden model: other-provider/another-forbidden-model",
        "code_review.overrides_by_domain.sql.model contains forbidden model: gpt-6-luna",
    ]


def test_harness_audit_passes_on_live_home() -> None:
    result = run_harness_audit()
    assert result["ok"] is True
    assert result["config_ok"] is True
    assert result["errors"] == []
    assert result["warnings"] == []
