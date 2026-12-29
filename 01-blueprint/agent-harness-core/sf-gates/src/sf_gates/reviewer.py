from __future__ import annotations

from pathlib import Path
from typing import Any

from sf_gates.common import load_config
from sf_gates.model_policy import DEFAULT_ALLOWED_REVIEWERS, forbidden_model_ids, is_model_allowed, model_id

RUBRIC_DIMENSIONS = [
    "correctness_edge_cases_security_pii_pat",
    "requirement_and_spec_alignment",
    "leanness_self_documenting_clarity_anti_bloat",
    "deterministic_gate_alignment",
]

VALID_SCOPES = {"local", "story", "wave", "pre_merge_pr"}


def _model_family(selector: str) -> str:
    return model_id(selector).split("-", 1)[0]


def resolve_reviewer(
    *,
    scope: str = "local",
    domain: str = "general",
    author_agent: str | None = None,
    author_model: str | None = None,
    config_path: str | Path | None = None,
) -> dict[str, Any]:
    if scope not in VALID_SCOPES:
        return {
            "ok": False,
            "cross_family_applied": False,
            "error": f"Invalid scope: {scope}. Expected one of {sorted(VALID_SCOPES)}",
        }
    cfg = load_config(config_path)
    review_cfg = cfg.get("code_review", {})
    enabled = bool(review_cfg.get("enabled", True))
    forbid_self_review = bool(review_cfg.get("forbid_self_review", True))
    max_rework_rounds = int(review_cfg.get("max_rework_rounds", 3))
    raw_max_local = review_cfg.get("max_local_review_rounds", 2)
    if isinstance(raw_max_local, bool) or not isinstance(raw_max_local, int) or raw_max_local < 1 or raw_max_local > 2:
        return {
            "ok": False,
            "cross_family_applied": False,
            "error": f"code_review.max_local_review_rounds must be 1..2, got {raw_max_local!r}",
            "scope": scope,
            "domain": domain,
        }
    max_local_review_rounds = raw_max_local
    allowed_reviewers = review_cfg.get("allowed_reviewers", DEFAULT_ALLOWED_REVIEWERS)
    if not allowed_reviewers:
        return {
            "ok": False,
            "cross_family_applied": False,
            "error": "code_review.allowed_reviewers must not be empty",
            "scope": scope,
            "domain": domain,
        }
    forbidden = forbidden_model_ids(cfg.get("model_routing", {}))
    overrides = review_cfg.get("overrides_by_domain", {})

    scope_required = True
    if scope == "local":
        scope_required = bool(review_cfg.get("require_for_local_non_pr_code", True))
    elif scope == "story":
        scope_required = bool(review_cfg.get("require_for_bmad_stories", True))
    elif scope == "wave":
        scope_required = bool(review_cfg.get("require_for_gsd_waves", True))

    if scope == "pre_merge_pr":
        model = str(review_cfg.get("pre_merge_pr_reviewer_model", ""))
        thinking = str(review_cfg.get("pre_merge_pr_reviewer_thinking", ""))
    elif domain != "general" and isinstance(overrides, dict) and domain in overrides:
        dom_cfg = overrides[domain]
        model = str(dom_cfg.get("model", review_cfg.get("default_reviewer_model", "")))
        thinking = str(dom_cfg.get("thinking", review_cfg.get("default_reviewer_thinking", "")))
    else:
        model = str(review_cfg.get("default_reviewer_model", ""))
        thinking = str(review_cfg.get("default_reviewer_thinking", ""))

    if not model or not thinking:
        return {
            "ok": False,
            "cross_family_applied": False,
            "error": "Resolved reviewer model or thinking is empty in sf-config.toml",
            "scope": scope,
            "domain": domain,
        }

    error = ""
    if model_id(model) in forbidden:
        error = f"Resolved reviewer {model} is forbidden by model_routing"
    elif not is_model_allowed(model, thinking, allowed_reviewers):
        error = f"Resolved reviewer {model} ({thinking}) is not in code_review.allowed_reviewers"
    if error:
        return {
            "ok": False,
            "cross_family_applied": False,
            "error": error,
            "model": model,
            "thinking": thinking,
            "scope": scope,
            "domain": domain,
        }

    cross_family_applied = False
    if (
        scope == "pre_merge_pr"
        and review_cfg.get("prefer_cross_family_on_pre_merge_pr", False)
        and author_model
        and _model_family(author_model) == _model_family(model)
    ):
        alternate_model = str(review_cfg.get("cross_family_pr_reviewer_model", ""))
        alternate_thinking = str(review_cfg.get("cross_family_pr_reviewer_thinking", ""))
        if (
            alternate_model
            and alternate_thinking
            and model_id(alternate_model) not in forbidden
            and _model_family(alternate_model) != _model_family(author_model)
            and is_model_allowed(alternate_model, alternate_thinking, allowed_reviewers)
        ):
            model, thinking = alternate_model, alternate_thinking
            cross_family_applied = True

    return {
        "ok": True,
        "cross_family_applied": cross_family_applied,
        "scope": scope,
        "domain": domain,
        "model": model,
        "thinking": thinking,
        "enabled": enabled and scope_required,
        "forbid_self_review": forbid_self_review,
        "max_rework_rounds": max_rework_rounds,
        "max_local_review_rounds": max_local_review_rounds,
        "author_agent_banned": author_agent if forbid_self_review and author_agent else None,
        "rubric_dimensions": RUBRIC_DIMENSIONS,
    }
