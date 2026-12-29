from __future__ import annotations

import json
from pathlib import Path

import pytest

from sf_gates.cli import main
from sf_gates.intake import resolve_model_tier, route_intake
from sf_gates.reviewer import resolve_reviewer


def test_resolve_reviewer_defaults_and_overrides() -> None:
    local_res = resolve_reviewer(scope="local", domain="general", author_agent="impl-1")
    assert local_res["ok"] is True
    assert local_res["model"] == "github-copilot/gemini-4-hydrogen"
    assert local_res["thinking"] == "high"
    assert local_res["forbid_self_review"] is True
    assert local_res["author_agent_banned"] == "impl-1"
    assert len(local_res["rubric_dimensions"]) == 4

    sql_res = resolve_reviewer(scope="wave", domain="sql_and_snowflake")
    assert sql_res["ok"] is True
    assert sql_res["model"] == "github-copilot/gemini-4-hydrogen"
    assert sql_res["thinking"] == "xhigh"

    sec_res = resolve_reviewer(scope="story", domain="security_and_iac")
    assert sec_res["ok"] is True
    assert sec_res["model"] == "github-copilot/gemini-4-neon"
    assert sec_res["thinking"] == "xhigh"

    pr_res = resolve_reviewer(scope="pre_merge_pr", domain="general")
    assert pr_res["ok"] is True
    assert pr_res["model"] == "github-copilot/gemini-4-neon"
    assert pr_res["thinking"] == "xhigh"
    assert pr_res["cross_family_applied"] is False


def test_resolve_reviewer_rejects_disallowed_model(tmp_path: Path) -> None:
    bad_cfg = tmp_path / "sf-config.toml"
    bad_cfg.write_text(
        """schema_version = 1

[code_review]
enabled = true
default_reviewer_model = "github-copilot/gemini-4-carbon"
default_reviewer_thinking = "low"
allowed_reviewers = [
  { model = "github-copilot/gemini-4-neon", thinking = ["high", "xhigh"] },
]
""",
        encoding="utf-8",
    )
    res = resolve_reviewer(scope="local", config_path=bad_cfg)
    assert res["ok"] is False
    assert "allowed_reviewers" in res["error"]


@pytest.mark.parametrize(
    ("selector", "thinking", "routing", "allowlist", "reason"),
    [
        ("gemini-4-hydrogen", "high", "", "", None),
        ("gemini-4-neon", "xhigh", "", "", None),
        ("gpt-6.2-sol", "high", "", "", None),
        ("gemini-4-hydrogen", "medium", "", "", "allowed_reviewers"),
        ("gpt-6.1-terra", "high", "", "", "allowed_reviewers"),
        ("gpt-6-luna", "high", "", "", "forbidden"),
        ("gpt-6-luna", "high", "", 'allowed_reviewers = [{model = "github-copilot/gpt-6-luna", thinking = "high"}]', "forbidden"),
        ("gemini-4-neon", "high", '[model_routing]\nforbidden_models = ["other-provider/GEMINI-4-NEON"]\n', "", "forbidden"),
        ("gemini-4-hydrogen", "high", "", "allowed_reviewers = []", "must not be empty"),
    ],
)
def test_resolve_reviewer_enforces_fallback_allowlist_and_forbidden_models(
    tmp_path: Path, selector: str, thinking: str, routing: str, allowlist: str, reason: str | None
) -> None:
    cfg = tmp_path / "sf-config.toml"
    cfg.write_text(
        f'''{routing}[code_review]
default_reviewer_model = "github-copilot/{selector}"
default_reviewer_thinking = "{thinking}"
{allowlist}
''',
        encoding="utf-8",
    )
    result = resolve_reviewer(config_path=cfg)
    assert result["ok"] is (reason is None)
    if reason is None:
        assert (result["model"], result["thinking"]) == (f"github-copilot/{selector}", thinking)
    else:
        assert reason in result["error"]


def test_route_intake_classification_and_overrides() -> None:
    ro = route_intake(prompt="What is the status of PR #412 in acme/example-service?")
    assert ro["framework"] == "direct"
    assert ro["banner"] == "[Framework: Direct Read-Only]"
    assert ro["requires_code_review"] is False
    assert ro["planning_dir_needed"] is False

    quick = route_intake(prompt="Fix the nil pointer panic in example_backend_service and push a PR.")
    assert quick["framework"] == "gsd"
    assert quick["mode_or_altitude"] == "Quick"
    assert quick["banner"] == "[Framework: GSD — Quick]"
    assert quick["requires_code_review"] is True
    assert quick["planning_dir_needed"] is False

    phase = route_intake(prompt="Update Terraform and Helm values across infra_terraform and app_helm to roll out sidecar.")
    assert phase["framework"] == "gsd"
    assert phase["mode_or_altitude"] == "Phase"
    assert phase["banner"] == "[Framework: GSD — Phase]"
    assert phase["planning_dir_needed"] is True

    cross_repo_exec = route_intake(prompt="Roll out the new collector version across multi-repo services.")
    assert cross_repo_exec["framework"] == "gsd"
    assert cross_repo_exec["mode_or_altitude"] == "Phase"

    cross_repo_arch = route_intake(prompt="Design a cross-repo architecture for telemetry ingestion trade-offs.")
    assert cross_repo_arch["framework"] == "bmad"
    assert cross_repo_arch["mode_or_altitude"] == "Epic"
    assert cross_repo_arch["banner"] == "[Framework: BMAD — Epic]"

    epic = route_intake(prompt="Design a new end-to-end QoE anomaly pipeline spanning Snowflake, Observe, Go API, and web dashboard.")
    assert epic["framework"] == "bmad"
    assert epic["mode_or_altitude"] == "Epic"
    assert epic["planning_dir_needed"] is True

    fast = route_intake(prompt="Figure out how we should structure sf-gates vs prov-wiki.")
    assert fast["framework"] == "bmad"
    assert fast["mode_or_altitude"] == "Fast"
    assert fast["banner"] == "[Framework: BMAD — Fast]"

    ovr_bmad = route_intake(prompt="Use BMAD to fix this bug")
    assert ovr_bmad["framework"] == "bmad"

    ovr_gsd_phase = route_intake(prompt="GSD-Phase: refactor service")
    assert ovr_gsd_phase["framework"] == "gsd"
    assert ovr_gsd_phase["mode_or_altitude"] == "Phase"

    ovr_flag_ro = route_intake(prompt="Summarize the architecture notes", override="direct")
    assert ovr_flag_ro["framework"] == "direct"
    assert ovr_flag_ro["banner"] == "[Framework: Direct Read-Only]"

    ovr_flag_mut = route_intake(prompt="Fix the bug", override="direct")
    assert ovr_flag_mut["framework"] == "gsd"


def test_cli_resolve_reviewer_stdout_under_2kb(capsys) -> None:
    rc = main([
        "resolve-reviewer", "--scope", "pre_merge_pr", "--author-agent", "worker-a",
        "--author-model", "github-copilot/gemini-4-neon",
    ])
    assert rc == 0
    out = capsys.readouterr().out
    assert len(out.encode("utf-8")) < 2048
    parsed = json.loads(out)
    assert parsed["model"] == "github-copilot/gpt-6.2-sol"
    assert parsed["cross_family_applied"] is True


@pytest.mark.parametrize(
    ("prompt", "tier", "model", "thinking"),
    [
        ("Add a unit test for an empty request", "crud_fast", "gemini-4-hydrogen", "medium"),
        ("BMAD-Epic: add a small unit test for async retries", "crud_fast", "gemini-4-hydrogen", "medium"),
        ("Implement an async state machine", "complex_code", "gemini-4-neon", "high"),
        ("Add an async worker and update the README", "complex_code", "gemini-4-neon", "high"),
        ("Optimize joins in Snowflake SQL", "complex_code", "gemini-4-neon", "high"),
        ("GSD-Phase: refactor the API", "complex_code", "gemini-4-neon", "high"),
        ("Write a Terraform recovery runbook", "docs_routine", "gemini-4-hydrogen", "high"),
        ("Update the wiki feature map", "docs_routine", "gemini-4-hydrogen", "high"),
        ("BMAD-Epic: write the migration documentation", "docs_architecture", "gemini-4-neon", "xhigh"),
        ("Draft an executive architecture blueprint", "docs_architecture", "gemini-4-neon", "xhigh"),
        ("Write an architecture blueprint for Snowflake migration", "docs_architecture", "gemini-4-neon", "xhigh"),
        ("Draft an architectural blueprint", "docs_architecture", "gemini-4-neon", "xhigh"),
        ("Update the system architecture doc", "docs_architecture", "gemini-4-neon", "xhigh"),
        ("Update the architecture RFC", "docs_architecture", "gemini-4-neon", "xhigh"),
        ("Write an executive blueprint", "docs_architecture", "gemini-4-neon", "xhigh"),
        ("What is the status of the latest PR?", "scouting_fast", "gemini-4-hydrogen", "medium"),
        ("Audit historical logs across all repos", "scouting_deep_cache", "gpt-6.2-sol", "medium"),
        ("Inspect >25 turns of agent output", "scouting_deep_cache", "gpt-6.2-sol", "medium"),
        ("Write a UI/UX design spec for the dashboard", "ui_ux_spec_readonly", "claude-opus-5.5", "high"),
        ("Implement the UI/UX design spec", "complex_code", "gemini-4-neon", "high"),
    ],
)
def test_route_intake_recommends_execution_tier(prompt: str, tier: str, model: str, thinking: str) -> None:
    result = route_intake(prompt=prompt)
    assert result["ok"] is True
    assert result["execution_tier"] == tier
    assert result["recommended_model"] == f"github-copilot/{model}"
    assert result["recommended_thinking"] == thinking
    assert result["alt_model"]
    assert result["alt_thinking"]


@pytest.mark.parametrize(
    ("prompt", "framework", "tier"),
    [
        ("Write a UI/UX design spec for the multi-repo dashboard", "direct", "ui_ux_spec_readonly"),
        ("Review the UX spec for the historical dashboard", "direct", "ui_ux_spec_readonly"),
        ("Explain the architecture of the service", "direct", "scouting_fast"),
        ("How does the Snowflake architecture work?", "direct", "scouting_fast"),
        ("Explain the design of the new architecture", "direct", "scouting_fast"),
        ("Design a new architecture for the service", "bmad", "complex_code"),
        ("Architect a cross-repo migration", "bmad", "complex_code"),
        ("Explain the current architecture and propose a replacement", "bmad", "complex_code"),
    ],
)
def test_route_intake_distinguishes_readonly_from_architecture_work(prompt: str, framework: str, tier: str) -> None:
    result = route_intake(prompt=prompt)
    assert result["framework"] == framework
    assert result["execution_tier"] == tier
    if tier == "ui_ux_spec_readonly":
        assert result["recommended_model"] == "github-copilot/claude-opus-5.5"
        assert result["recommended_thinking"] == "high"


@pytest.mark.parametrize("author_model", ["github-copilot/gemini-4-neon", "gemini-4-hydrogen"])
def test_resolve_reviewer_prefers_cross_family_pre_merge(author_model: str) -> None:
    result = resolve_reviewer(scope="pre_merge_pr", author_model=author_model)
    assert result["ok"] is True
    assert (result["model"], result["thinking"]) == ("github-copilot/gpt-6.2-sol", "xhigh")
    assert result["cross_family_applied"] is True


def test_resolve_reviewer_keeps_default_if_alternate_is_disallowed(tmp_path: Path) -> None:
    cfg = tmp_path / "sf-config.toml"
    cfg.write_text(
        """[code_review]
prefer_cross_family_on_pre_merge_pr = true
pre_merge_pr_reviewer_model = "github-copilot/gemini-4-neon"
pre_merge_pr_reviewer_thinking = "xhigh"
cross_family_pr_reviewer_model = "github-copilot/gpt-6.2-sol"
cross_family_pr_reviewer_thinking = "xhigh"
allowed_reviewers = [
  { model = "github-copilot/gemini-4-neon", thinking = ["xhigh"] },
  { model = "github-copilot/gpt-6.2-sol", thinking = ["high"] },
]
""",
        encoding="utf-8",
    )
    result = resolve_reviewer(scope="pre_merge_pr", author_model="gemini-4-neon", config_path=cfg)
    assert result["ok"] is True
    assert result["model"] == "github-copilot/gemini-4-neon"
    assert result["cross_family_applied"] is False


@pytest.mark.parametrize(
    ("author", "primary", "alternate", "forbidden", "expected"),
    [
        ("github-copilot/gpt-6.1-terra", "gpt-6.2-sol", "gemini-4-neon", "", "gemini-4-neon"),
        ("gpt-6.2-sol", "gemini-4-neon", "gpt-6.2-sol", "", "gemini-4-neon"),
        ("github-copilot/gpt-6.1-terra", "gpt-6.2-sol", "gpt-6.1-terra", "", "gpt-6.2-sol"),
        ("claude-opus-5.5", "claude-opus-5.5", "gemini-4-neon", "", "gemini-4-neon"),
        ("gemini-4-hydrogen", "gemini-4-neon", "gpt-6-luna", "", "gemini-4-neon"),
        ("gemini-4-hydrogen", "gemini-4-neon", "gpt-6.2-sol", "gpt-6.2-sol", "gemini-4-neon"),
        ("gemini-4-hydrogen", "gemini-4-neon", "gpt-6.2-sol", "gemini-4-neon", None),
    ],
)
def test_resolve_reviewer_validates_both_pre_merge_candidates(
    tmp_path: Path, author: str, primary: str, alternate: str, forbidden: str, expected: str | None
) -> None:
    cfg = tmp_path / "sf-config.toml"
    cfg.write_text(
        f'''[model_routing]
forbidden_models = {json.dumps([forbidden] if forbidden else [])}
[code_review]
prefer_cross_family_on_pre_merge_pr = true
pre_merge_pr_reviewer_model = "github-copilot/{primary}"
pre_merge_pr_reviewer_thinking = "xhigh"
cross_family_pr_reviewer_model = "github-copilot/{alternate}"
cross_family_pr_reviewer_thinking = "xhigh"
allowed_reviewers = [
  {{ model = "github-copilot/{primary}", thinking = ["xhigh"] }},
  {{ model = "github-copilot/{alternate}", thinking = ["xhigh"] }},
]
''',
        encoding="utf-8",
    )
    result = resolve_reviewer(scope="pre_merge_pr", author_model=author, config_path=cfg)
    assert result["ok"] is (expected is not None)
    assert result["cross_family_applied"] is (expected == alternate)
    if expected is None:
        assert "forbidden" in result["error"]
    else:
        assert result["model"] == f"github-copilot/{expected}"


def test_resolve_model_tier_explicit_and_prompt_with_defaults(tmp_path: Path) -> None:
    cfg = tmp_path / "sf-config.toml"
    cfg.write_text("schema_version = 1\n", encoding="utf-8")
    result = resolve_model_tier(tier="ui_ux_spec_readonly", prompt="Implement async retries", config_path=cfg)
    assert result == {
        "ok": True,
        "tier": "ui_ux_spec_readonly",
        "model": "github-copilot/claude-opus-5.5",
        "thinking": "high",
        "alt_model": "github-copilot/claude-opus-5.5",
        "alt_thinking": "xhigh",
        "readonly": True,
    }
    inferred = resolve_model_tier(prompt="Implement async retries", config_path=cfg)
    assert inferred["tier"] == "complex_code"
    assert inferred["readonly"] is False
    assert resolve_model_tier(tier="nonexistent", config_path=cfg)["ok"] is False


@pytest.mark.parametrize(
    ("model", "thinking", "tier", "reason"),
    [
        ("github-copilot/gpt-6-luna", "high", "crud_fast", "forbidden"),
        ("github-copilot/gemini-4-neon", "low", "crud_fast", "allowed_workers"),
        ("github-copilot/gemini-4-neon", "high", "ui_ux_spec_readonly", "Read-only UI/UX"),
    ],
)
def test_resolve_model_tier_rejects_policy_violations(
    tmp_path: Path, model: str, thinking: str, tier: str, reason: str
) -> None:
    cfg = tmp_path / "sf-config.toml"
    cfg.write_text(
        f"""[model_routing]
allowed_workers = [
  {{ model = "github-copilot/gpt-6-luna", thinking = ["high"] }},
  {{ model = "github-copilot/gemini-4-neon", thinking = ["high"] }},
]
[model_routing.tiers]
{tier} = {{ model = "{model}", thinking = "{thinking}" }}
""",
        encoding="utf-8",
    )
    result = resolve_model_tier(tier=tier, config_path=cfg)
    assert result["ok"] is False
    assert reason in result["error"]


@pytest.mark.parametrize(
    ("tier", "model", "alt_model", "alt_thinking", "forbidden", "error"),
    [
        ("crud_fast", "gemini-4-hydrogen", "gpt-6-luna", "high", "", "forbidden"),
        ("crud_fast", "gemini-4-hydrogen", "gemini-4-neon", "high", "gemini-4-neon", "forbidden"),
        ("crud_fast", "gemini-4-hydrogen", "gemini-4-carbon", "high", "", "allowed_workers"),
        ("crud_fast", "gemini-4-hydrogen", "gemini-4-neon", "medium", "", "allowed_workers"),
        ("crud_fast", "gemini-4-hydrogen", "gemini-4-neon", None, "", "allowed_workers"),
        ("crud_fast", "gemini-4-hydrogen", None, "high", "", "allowed_workers"),
        ("ui_ux_spec_readonly", "claude-opus-5.5", "claude-opus-5.5", "medium", "", "Read-only UI/UX"),
        ("ui_ux_spec_readonly", "claude-opus-5.5", "gemini-4-neon", "high", "", "Read-only UI/UX"),
        ("ui_ux_spec_readonly", "claude-opus-5.5", "claude-haiku-5.5", "high", "", "forbidden"),
    ],
)
def test_cli_rejects_alternate_model_policy_violations(
    tmp_path: Path, capsys, tier: str, model: str, alt_model: str | None, alt_thinking: str | None,
    forbidden: str, error: str,
) -> None:
    cfg = tmp_path / "sf-config.toml"
    prompt = "Write a UI/UX design spec" if tier == "ui_ux_spec_readonly" else "Write a small unit test"
    alt_fields = ""
    if alt_model is not None:
        alt_fields += f'alt_model = "github-copilot/{alt_model}"\n'
    if alt_thinking is not None:
        alt_fields += f'alt_thinking = "{alt_thinking}"\n'
    cfg.write_text(
        f'''[model_routing]
forbidden_models = {json.dumps([forbidden] if forbidden else [])}
[model_routing.tiers.{tier}]
model = "github-copilot/{model}"
thinking = "high"
{alt_fields}
''',
        encoding="utf-8",
    )
    for args in (["resolve-model", "--tier", tier], ["route-intake", "--prompt", prompt]):
        assert main([*args, "--config", str(cfg)]) == 1
        result = json.loads(capsys.readouterr().out)
        assert result["ok"] is False
        assert "Alternate" in result["error"]
        assert error in result["error"]


def test_cli_resolve_model_honors_config_and_writes_artifact(tmp_path: Path, capsys) -> None:
    cfg = tmp_path / "sf-config.toml"
    cfg.write_text(
        """[model_routing.tiers]
crud_fast = { model = "github-copilot/gpt-6.1-terra", thinking = "high", alt_model = "github-copilot/gemini-4-hydrogen", alt_thinking = "medium" }
""",
        encoding="utf-8",
    )
    artifact_dir = tmp_path / "artifacts"
    assert main([
        "resolve-model", "--prompt", "Add a unit test", "--config", str(cfg), "--artifact-dir", str(artifact_dir),
    ]) == 0
    parsed = json.loads(capsys.readouterr().out)
    assert parsed.pop("artifact") == str(artifact_dir / "resolve-model.json")
    assert parsed == json.loads((artifact_dir / "resolve-model.json").read_text(encoding="utf-8"))
    assert (parsed["tier"], parsed["model"]) == ("crud_fast", "github-copilot/gpt-6.1-terra")
