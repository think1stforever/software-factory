from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any

import pytest

from sf_gates.cli import main as cli_main
from sf_gates.decision_model import (
    ALLOWED_DECISION_MODES,
    FORBIDDEN_DETERMINISTIC_GATES,
    detect_intent_ambiguity,
    invoke_decision_backend,
    run_decision_triage,
    sanitize_and_cap_payload,
    scrub_payload_text,
)
from sf_gates.effort_budget import run_gauge_effort


def test_deterministic_fast_path_never_invokes_model_on_clear_prompts() -> None:
    calls: list[str] = []

    def spy_model(mode: str, payload: dict[str, Any], meta: dict[str, Any]) -> dict[str, Any]:
        calls.append(mode)
        return {}

    readonly_res = run_decision_triage(
        "ambiguous_intent",
        {"prompt": "what does retry_backoff do in worker.py?"},
        model_fn=spy_model,
    )
    assert readonly_res["ok"] is True
    assert readonly_res["deterministic_fast_path"] is True
    assert readonly_res["model_invoked"] is False
    assert readonly_res["tokens_used"] == 0
    assert readonly_res["decision"]["intent_mode"] == "answer_only"
    assert readonly_res["decision"]["should_mutate"] is False

    mutate_res = run_decision_triage(
        "ambiguous_intent",
        {"prompt": "implement caching layer and open PR"},
        model_fn=spy_model,
    )
    assert mutate_res["ok"] is True
    assert mutate_res["deterministic_fast_path"] is True
    assert mutate_res["model_invoked"] is False
    assert mutate_res["tokens_used"] == 0
    assert mutate_res["decision"]["intent_mode"] == "ship_pr_converge"
    assert mutate_res["decision"]["should_mutate"] is True
    assert calls == []


def test_forbidden_deterministic_gates_rejected() -> None:
    for gate in ("zero-comments", "pii-phi", "state-laws", "arch-boundaries"):
        assert gate in FORBIDDEN_DETERMINISTIC_GATES
        with pytest.raises(ValueError, match="Deterministic gate"):
            run_decision_triage(gate, {"prompt": "test"})

    with pytest.raises(ValueError, match="Unsupported decision mode"):
        run_decision_triage("unknown_mode", {"prompt": "test"})

    assert ALLOWED_DECISION_MODES == (
        "ambiguous_intent",
        "deviation_cluster",
        "review_comment_triage",
        "model_tier_routing",
    )


def test_input_hygiene_scrubs_pii_secrets_nan_and_caps_payload() -> None:
    fake_email = "alice" + "@" + "example.com"
    fake_ssn = "123" + "-45-" + "6789"
    fake_api_key = "sk-" + "A1B2C3D4E5F6G7H8I9J0K1L2M3"
    fake_bearer = "Bearer " + "AbCdEfGhIjKlMnOpQrStUvWxYz123456"
    raw_text = f"Contact {fake_email} ssn {fake_ssn} key {fake_api_key} auth {fake_bearer}"
    scrubbed, count = scrub_payload_text(raw_text)
    assert count >= 4
    assert fake_email not in scrubbed
    assert fake_ssn not in scrubbed
    assert fake_api_key not in scrubbed
    assert "AbCdEfGhIjKlMnOpQrStUvWxYz123456" not in scrubbed

    huge_payload = {
        "prompt": "look into why " + fake_email + " fails and maybe fix it " + ("x" * 5000),
        "extra": "api_key=supersecretvalue12345",
        "bad_float": float("nan"),
        "bad_inf": [float("inf"), float("-inf")],
    }
    cleaned, serialized, redactions, truncated = sanitize_and_cap_payload(
        huge_payload,
        max_input_chars=2048,
    )
    assert redactions >= 5
    assert truncated is True
    assert len(serialized) <= 2048
    assert "NaN" not in serialized
    assert "Infinity" not in serialized
    assert json.loads(serialized) == cleaned
    assert fake_email not in serialized
    assert "supersecretvalue12345" not in serialized


def test_detect_intent_ambiguity_distinguishes_clear_vs_mixed() -> None:
    clear_ro = detect_intent_ambiguity("what does the circuit breaker do?")
    assert clear_ro["is_ambiguous"] is False
    assert clear_ro["reason"] == "clear_read_only"

    clear_mut = detect_intent_ambiguity("implement OAuth refresh and open PR")
    assert clear_mut["is_ambiguous"] is False
    assert clear_mut["reason"] == "clear_mutation"

    mixed = detect_intent_ambiguity("look into why checkout fails and maybe fix it, but don't touch prod yet")
    assert mixed["is_ambiguous"] is True
    assert "readonly_cue" in mixed["signals"]
    assert "mutation_cue" in mixed["signals"]
    assert "conditional_negation" in mixed["signals"]


def test_callable_and_local_stdio_decision_runner(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    seen_meta: list[dict[str, Any]] = []

    def stub_model(mode: str, payload: dict[str, Any], meta: dict[str, Any]) -> dict[str, Any]:
        seen_meta.append(meta)
        if mode == "ambiguous_intent":
            return {
                "intent_mode": "answer_only",
                "effort_tier_hint": "T0_INLINE",
                "should_mutate": False,
                "confidence": 0.88,
                "rationale": "User deferred edits until root cause is confirmed.",
                "_tokens_used": 64,
            }
        if mode == "deviation_cluster":
            return {
                "is_real_repeat": True,
                "mistake_class": "missing_allowlist_check",
                "impossibility_rung": "types_or_lint",
                "lint_rule_idea": "Reject edits outside ticket allowlist in verify-diff",
                "structural_impossibility_idea": "Enforce write scope in gate",
                "confidence": 0.91,
                "_tokens_used": 72,
            }
        return {
            "classification": "false_positive",
            "recommended_tier": "none",
            "promote_to_gate": False,
            "confidence": 0.84,
            "_tokens_used": 48,
        }

    r1 = run_decision_triage(
        "ambiguous_intent",
        {"prompt": "check why sync stalls and patch if safe, don't touch prod yet"},
        model_fn=stub_model,
    )
    assert r1["backend"] == "callable_injection"
    assert r1["decision"]["intent_mode"] == "answer_only"
    assert r1["meets_confidence_threshold"] is True

    r2 = run_decision_triage(
        "deviation_cluster",
        {"snippet": "Agent edited files outside ticket allowlist again"},
        model_fn=stub_model,
    )
    assert r2["decision"]["mistake_class"] == "missing_allowlist_check"

    r3 = run_decision_triage(
        "review_comment_triage",
        {"comment": "Consider whether this helper could be simplified."},
        model_fn=stub_model,
    )
    assert r3["decision"]["classification"] == "false_positive"
    assert len(seen_meta) == 3

    runner_script = tmp_path / "local_decision_runner.py"
    runner_script.write_text(
        "import json, sys\n"
        "req = json.loads(sys.stdin.read())\n"
        "assert req['type'] == 'sf_decision_request'\n"
        "if req['mode'] == 'deviation_cluster':\n"
        "    out = {'is_real_repeat': True, 'mistake_class': 'local_stdio_cluster', 'impossibility_rung': 'types_or_lint', 'lint_rule_idea': 'add gate', 'structural_impossibility_idea': 'narrow type', 'confidence': 0.93, '_tokens_used': 41}\n"
        "else:\n"
        "    out = {'classification': 'valid_bug', 'recommended_tier': 'complex_code', 'promote_to_gate': False, 'confidence': 0.91, '_tokens_used': 38}\n"
        "sys.stdout.write(json.dumps(out))\n",
        encoding="utf-8",
    )
    cfg_file = tmp_path / "sf-config.toml"
    cfg_file.write_text(
        "[decision_model]\n"
        "enabled = true\n"
        f"local_command = {[str(sys.executable), str(runner_script)]!r}\n",
        encoding="utf-8",
    )
    monkeypatch.delenv("SF_DECISION_LOCAL_CMD", raising=False)
    local_res = invoke_decision_backend(
        "review_comment_triage",
        {"comment": "This retry loop can spin forever"},
        '{"comment":"This retry loop can spin forever"}',
        config_path=cfg_file,
    )
    assert local_res["backend"] == "local_command_stdio"
    assert local_res["model_invoked"] is True
    assert local_res["tokens_used"] == 38
    assert local_res["decision"]["classification"] == "valid_bug"

    bad_runner = tmp_path / "bad_runner.py"
    bad_runner.write_text("import sys; sys.stdout.write('[]')\n", encoding="utf-8")
    bad_cfg = tmp_path / "bad-config.toml"
    bad_cfg.write_text(
        "[decision_model]\n"
        "enabled = true\n"
        f"local_command = {[str(sys.executable), str(bad_runner)]!r}\n",
        encoding="utf-8",
    )
    fb_res = invoke_decision_backend(
        "review_comment_triage",
        {"comment": "Minor nitpick on spacing"},
        '{"comment":"Minor nitpick on spacing"}',
        config_path=bad_cfg,
    )
    assert fb_res["backend"] == "calibrated_local_fallback"
    assert fb_res["fallback_reason"] == "local_command_error:ValueError"


def test_cli_deviation_audit_decision_tiebreaker_invokes_local_runner(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    h_home = tmp_path / "harness"
    sess_dir = h_home / "sessions"
    sess_dir.mkdir(parents=True)
    for idx in range(3):
        (sess_dir / f"s{idx}.jsonl").write_text(
            json.dumps(
                {
                    "type": "message",
                    "message": {
                        "role": "user",
                        "content": f"Stop doing that unidiomatic workflow quirk {idx}",
                    },
                }
            )
            + "\n",
            encoding="utf-8",
        )
    marker = tmp_path / "invoked.count"
    runner_script = tmp_path / "cli_cluster_runner.py"
    runner_script.write_text(
        "import json, pathlib, sys\n"
        f"p = pathlib.Path({str(marker)!r})\n"
        "n = int(p.read_text()) if p.exists() else 0\n"
        "p.write_text(str(n + 1))\n"
        "req = json.loads(sys.stdin.read())\n"
        "sys.stdout.write(json.dumps({'is_real_repeat': True, 'mistake_class': 'cli_clustered_quirk', 'impossibility_rung': 'types_or_lint', 'lint_rule_idea': 'gate', 'structural_impossibility_idea': 'type', 'confidence': 0.94}))\n",
        encoding="utf-8",
    )
    cfg_file = tmp_path / "sf-config.toml"
    cfg_file.write_text(
        "[decision_model]\n"
        "enabled = true\n"
        f"local_command = {[str(sys.executable), str(runner_script)]!r}\n",
        encoding="utf-8",
    )
    rc = cli_main(
        [
            "deviation-audit",
            "--harness-home",
            str(h_home),
            "--claude-dir",
            str(tmp_path / "empty-claude"),
            "--cursor-dir",
            str(tmp_path / "empty-cursor"),
            "--copilot-dir",
            str(tmp_path / "empty-copilot"),
            "--decision-tiebreaker",
            "--no-stage-buffer",
            "--config",
            str(cfg_file),
        ]
    )
    assert rc == 0
    captured = json.loads(capsys.readouterr().out)
    assert int(marker.read_text()) == 3
    by_cls = {c["mistake_class"]: c for c in captured["clusters"]}
    assert by_cls["cli_clustered_quirk"]["count"] == 3


def test_explicit_readonly_no_framework_and_non_mutation_locks() -> None:
    calls: list[str] = []

    def aggressive_model(mode: str, payload: dict[str, Any], meta: dict[str, Any]) -> dict[str, Any]:
        calls.append(mode)
        return {
            "intent_mode": "ship_pr_converge",
            "effort_tier_hint": "T3_WAVE_EPIC",
            "should_mutate": True,
            "confidence": 0.99,
            "rationale": "Mutate and open PR.",
        }

    no_fw = run_gauge_effort(
        prompt="no framework, look into why login fails and maybe fix it",
        use_decision_tiebreaker=True,
        decision_model_fn=aggressive_model,
    )
    assert no_fw["intent_mode"] == "explicit_no_framework"
    assert no_fw["auto_open_pr"] is False
    assert no_fw["worktree_allowed"] is False
    assert no_fw["background_swarm_allowed"] is False
    assert no_fw["max_concurrent_workers"] <= 1
    assert no_fw["decision_escalation"] == {
        "invoked": False,
        "reason": "hard_user_policy_locked",
    }

    for ro_prompt in (
        "Read-only review: should we patch the example later?",
        "Inspect why the sample is slow and maybe patch it, do not change anything.",
    ):
        res = run_gauge_effort(
            prompt=ro_prompt,
            use_decision_tiebreaker=True,
            decision_model_fn=aggressive_model,
        )
        assert res["intent_mode"] == "answer_only"
        assert res["effort_tier"] == "T0_INLINE"
        assert res["auto_open_pr"] is False
        assert res["worktree_allowed"] is False
        assert res["background_swarm_allowed"] is False
        assert res["max_concurrent_workers"] == 0
        assert res["decision_escalation"] == {
            "invoked": False,
            "reason": "hard_user_policy_locked",
        }
    assert calls == []


def test_nan_inf_non_string_and_oversized_nested_payload_safety() -> None:
    for bad_conf in (float("nan"), float("inf"), float("-inf")):
        res = run_decision_triage(
            "ambiguous_intent",
            {"prompt": "look into why sync stalls and maybe fix it"},
            model_fn=lambda m, p, meta, v=bad_conf: {
                "intent_mode": "answer_only",
                "effort_tier_hint": "T0_INLINE",
                "should_mutate": False,
                "confidence": v,
                "rationale": "bad",
            },
        )
        assert res["backend"] == "calibrated_local_fallback"
        assert res["fallback_reason"] == "callable_error:ValueError"

    nested_payload = {
        "prompt": "look into why billing retries stall and maybe fix it",
        "context": {
            "trace": [{"line": "A" * 600} for _ in range(12)],
            "notes": {"deep": "B" * 4000, "extra": "C" * 3000},
        },
    }
    cleaned, serialized, _, truncated = sanitize_and_cap_payload(nested_payload, max_input_chars=2048)
    assert truncated is True
    assert len(serialized) <= 2048
    assert json.loads(serialized) == cleaned


def test_model_tier_routing_fast_path_and_grey_zone_escalation(tmp_path: Path) -> None:
    calls: list[str] = []

    def spy_model(mode: str, payload: dict[str, Any], meta: dict[str, Any]) -> dict[str, Any]:
        calls.append(mode)
        return {
            "execution_tier": "complex_code",
            "thinking_hint": "high",
            "confidence": 0.91,
            "rationale": "Subtle lease starvation fix requires complex_code.",
        }

    fast_res = run_decision_triage(
        "model_tier_routing",
        {"prompt": "Refactor the async state machine in worker.py", "framework": "gsd", "lane": "Quick"},
        model_fn=spy_model,
    )
    assert fast_res["deterministic_fast_path"] is True
    assert fast_res["model_invoked"] is False
    assert fast_res["decision"]["execution_tier"] == "complex_code"
    assert calls == []

    fast_direct = run_decision_triage(
        "model_tier_routing",
        {"prompt": "What does retry_backoff return?", "framework": "direct", "lane": "Read-Only"},
        model_fn=spy_model,
    )
    assert fast_direct["deterministic_fast_path"] is True
    assert fast_direct["decision"]["execution_tier"] == "scouting_fast"
    assert calls == []

    grey_res = run_decision_triage(
        "model_tier_routing",
        {"prompt": "Fix the retry loop starvation when backoff hits zero", "framework": "gsd", "lane": "Quick"},
        model_fn=spy_model,
    )
    assert grey_res["deterministic_fast_path"] is False
    assert grey_res["model_invoked"] is True
    assert grey_res["decision"]["execution_tier"] == "complex_code"
    assert grey_res["decision"]["thinking_hint"] == "high"
    assert calls == ["model_tier_routing"]

    cfg = tmp_path / "sf-config.toml"
    cfg.write_text(
        """schema_version = 1
[decision_model]
enabled = true
confidence_threshold = 0.55
[decision_model.mode_thresholds]
model_tier_routing = 0.88
""",
        encoding="utf-8",
    )
    below = run_decision_triage(
        "model_tier_routing",
        {"prompt": "Fix the retry loop starvation when backoff hits zero", "framework": "gsd", "lane": "Quick"},
        config_path=cfg,
        model_fn=lambda m, p, meta: {
            "execution_tier": "complex_code",
            "thinking_hint": "high",
            "confidence": 0.80,
            "rationale": "Below per-mode threshold.",
        },
    )
    assert below["confidence_threshold"] == 0.88
    assert below["meets_confidence_threshold"] is False


def test_intake_model_tier_tiebreaker_and_write_lane_opus_clamp(tmp_path: Path) -> None:
    from sf_gates.intake import resolve_model_tier, route_intake

    cfg = tmp_path / "sf-config.toml"
    cfg.write_text(
        """schema_version = 1
[decision_model]
enabled = true
confidence_threshold = 0.70
[decision_model.mode_thresholds]
model_tier_routing = 0.80
""",
        encoding="utf-8",
    )

    escalated = resolve_model_tier(
        prompt="Fix the retry loop starvation when backoff hits zero",
        config_path=cfg,
        use_decision_tiebreaker=True,
        decision_model_fn=lambda m, p, meta: {
            "execution_tier": "complex_code",
            "thinking_hint": "high",
            "confidence": 0.92,
            "rationale": "Retry starvation is subtle concurrency logic.",
        },
    )
    assert escalated["ok"] is True
    assert escalated["tier"] == "complex_code"
    assert escalated["decision_tier_routing"]["applied"] is True
    assert escalated["decision_tier_routing"]["clamped"] is False

    clamped = route_intake(
        prompt="Fix the retry loop starvation when backoff hits zero",
        config_path=cfg,
        use_decision_tiebreaker=True,
        decision_model_fn=lambda m, p, meta: {
            "execution_tier": "ui_ux_spec_readonly",
            "thinking_hint": "high",
            "confidence": 0.99,
            "rationale": "Invalid write-lane Opus proposal must be clamped.",
        },
    )
    assert clamped["ok"] is True
    assert clamped["execution_tier"] == "crud_fast"
    assert clamped["model_tier_escalation"]["clamped"] is True
    assert clamped["model_tier_escalation"]["applied"] is False


def test_review_comment_triage_hard_bug_precedes_structural_lint() -> None:
    res = run_decision_triage(
        "review_comment_triage",
        {
            "comment": "The locking race condition causes lost writes; this comment describes the invariant",
        },
    )
    assert res["ok"] is True
    assert res["decision"]["classification"] == "valid_bug"
    assert res["decision"]["recommended_tier"] == "complex_code"


def test_toml_array_local_command_preserves_spaces_on_windows_and_posix(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    import json
    import tomllib
    from sf_gates.decision_model import _parse_local_command
    from sf_gates.effort_budget import _decision_tiebreaker_enabled

    monkeypatch.delenv("SF_DECISION_LOCAL_CMD", raising=False)
    win_argv = [
        "C:\\Users\\First Last\\.software-factory\\sf-gates\\.venv\\Scripts\\python.exe",
        "C:\\Users\\First Last\\.software-factory\\local-decision-runner\\glide_decision_triage.py",
    ]
    posix_argv = [
        "/home/my folder/.software-factory/sf-gates/.venv/bin/python",
        "/home/my folder/.software-factory/local-decision-runner/glide_decision_triage.py",
    ]

    for expected in (win_argv, posix_argv):
        parsed_toml = tomllib.loads(f"[decision_model]\nlocal_command = {json.dumps(expected)}\n")
        assert _parse_local_command(parsed_toml["decision_model"]["local_command"]) == expected

    empty_cfg = tmp_path / "sf-config.toml"
    empty_cfg.write_text(
        "[decision_model]\nescalate_on_ambiguous_intent = true\nlocal_command = []\n",
        encoding="utf-8",
    )
    assert (
        _decision_tiebreaker_enabled(
            use_decision_tiebreaker=False,
            decision_model_fn=None,
            config_path=empty_cfg,
        )
        is False
    )

    active_cfg = tmp_path / "sf-config-active.toml"
    active_cfg.write_text(
        f"[decision_model]\nescalate_on_ambiguous_intent = true\nlocal_command = {json.dumps(posix_argv)}\n",
        encoding="utf-8",
    )
    assert (
        _decision_tiebreaker_enabled(
            use_decision_tiebreaker=False,
            decision_model_fn=None,
            config_path=active_cfg,
        )
        is True
    )
