from __future__ import annotations

import os
import re
from pathlib import Path
from typing import Any

from sf_gates.common import load_config
from sf_gates.model_policy import (
    DEFAULT_ALLOWED_WORKERS,
    HYDROGEN,
    NEON,
    OPUS,
    SOL,
    TERRA,
    forbidden_model_ids,
    is_model_allowed,
    model_id,
)

READONLY_PATTERNS = [
    re.compile(r"\b(what is|what's|check status|status of|show me|list all|explain|summarize|inspect|audit|review|read-only|readonly)\b", re.IGNORECASE),
    re.compile(r"\b(gh pr status|pr #\d+ status|how does|why did)\b", re.IGNORECASE),
]

MUTATION_VERB_RE = re.compile(
    r"\b(?:fix|implement|build|create|write|add|update|refactor|edit|modify|deploy|migrate|push|merge|delete|remove|apply|replace|change|patch|upgrade|wire|integrate|purge|rename|move|drop)\b",
    re.IGNORECASE,
)
NEGATED_SCOPE_RE = re.compile(
    r"\b(?:without|not|never|don['’]?t|do\s+not|no|avoid|forbid|refrain\s+from|instead\s+of)\b",
    re.IGNORECASE,
)
MUTATION_GERUND_RE = re.compile(
    r"\b(?:fixing|implementing|building|creating|writing|adding|updating|refactoring|editing|modifying|deploying|migrating|pushing|merging|deleting|removing|applying|replacing|changing|patching|upgrading|wiring|integrating|purging|renaming|moving|dropping)\b",
    re.IGNORECASE,
)
EDIT_PATTERNS = [MUTATION_VERB_RE]


def has_non_negated_mutation(
    text: str,
    *,
    allow_doc_or_ui_spec_authoring: bool = False,
) -> bool:
    major_clauses = re.split(
        r"[.!?;:\n]+|\b(?:but|however|though|although|yet|except|then|afterwards|next|also)\b",
        text,
        flags=re.IGNORECASE,
    )
    for major in major_clauses:
        stripped_major = major.strip()
        if not stripped_major:
            continue
        sub_clauses = re.split(r"\s+(\b(?:and|or|nor)\b)|,", stripped_major, flags=re.IGNORECASE)
        segments: list[tuple[str, str]] = []
        pending_conj = ""
        for part in sub_clauses:
            if part is None:
                continue
            token = part.strip()
            if not token:
                continue
            if token.lower() in {"and", "or", "nor"}:
                pending_conj = token.lower()
            else:
                segments.append((pending_conj, token))
                pending_conj = ""

        negated_verb_carry = False
        carry_kind = ""
        for conj, clause in segments:
            clause_had_negated_verb = False
            clause_carry_kind = ""
            first_verb = MUTATION_VERB_RE.search(clause)
            first_gerund = MUTATION_GERUND_RE.search(clause)
            starts_bare_verb = first_verb is not None and first_verb.start() == 0
            starts_bare_gerund = first_gerund is not None and first_gerund.start() == 0
            if not (starts_bare_verb or starts_bare_gerund):
                negated_verb_carry = False
                carry_kind = ""
            elif conj == "and" and carry_kind == "without":
                negated_verb_carry = False
                carry_kind = ""

            for match in MUTATION_VERB_RE.finditer(clause):
                prefix = clause[: match.start()]
                neg_hit = NEGATED_SCOPE_RE.search(prefix)
                if neg_hit is not None or (negated_verb_carry and match.start() == 0):
                    clause_had_negated_verb = True
                    clause_carry_kind = (
                        "without"
                        if (neg_hit is not None and neg_hit.group(0).lower() == "without")
                        else (carry_kind or "do_not")
                    )
                    continue
                verb = match.group(0).lower()
                if allow_doc_or_ui_spec_authoring and verb in {"write", "create", "add", "update"}:
                    if UI_SPEC_RE.search(clause) and not re.search(
                        r"\b(?:in\s+the\s+(?:app|repo|code|ui|frontend|service)|from\s+the\s+spec|to\s+the\s+(?:page|component|app|view|repo))\b",
                        clause,
                        re.IGNORECASE,
                    ):
                        continue
                return True

            for gmatch in MUTATION_GERUND_RE.finditer(clause):
                prefix = clause[: gmatch.start()]
                neg_hit = NEGATED_SCOPE_RE.search(prefix)
                if neg_hit is not None or (negated_verb_carry and gmatch.start() == 0):
                    clause_had_negated_verb = True
                    clause_carry_kind = (
                        "without"
                        if (neg_hit is not None and neg_hit.group(0).lower() == "without")
                        else (carry_kind or "do_not")
                    )
                    continue
                if re.search(r"\b(?:by|start|begin|continue|finish)\s+$", prefix, re.IGNORECASE):
                    return True

            negated_verb_carry = clause_had_negated_verb
            carry_kind = clause_carry_kind
    return False

BMAD_EPIC_PATTERNS = [
    re.compile(r"\b(end-to-end|greenfield|multi-domain|cross-team|new platform|new architecture|full stack|spanning)\b", re.IGNORECASE),
    re.compile(r"\b(design a new|architect a new|epic)\b", re.IGNORECASE),
]

BMAD_ARCH_ACTION_RE = re.compile(
    r"(?:^|[.!?;\n]|\b(?:and|then|also|please|can you|could you|should we|we should)\b)\s*"
    r"(?:design|architect|propose|structure|compare options|figure out how|spec out)\b(?!\s+of\b)",
    re.IGNORECASE,
)
BMAD_ARCH_CUES = [
    re.compile(r"\b(design|architect|architecture|trade-?offs?|figure out how|should we structure|compare options|ambiguous|unclear|spec out|rfc|proposal)\b", re.IGNORECASE),
]

CROSS_OR_MULTI_REPO_PATTERNS = [
    re.compile(r"\b(cross-repo|multi-repo|multiple repos|multi-day|multi-wave|across\s+\S+\s+and\s+\S+|roll out|rollout|phased|phase \d|wave \d)\b", re.IGNORECASE),
]


DEFAULT_MODEL_TIERS = {
    "crud_fast": (HYDROGEN, "medium", TERRA, "high"),
    "complex_code": (NEON, "high", SOL, "high"),
    "docs_routine": (HYDROGEN, "high", TERRA, "high"),
    "docs_architecture": (NEON, "xhigh", SOL, "xhigh"),
    "scouting_fast": (HYDROGEN, "medium", HYDROGEN, "high"),
    "scouting_deep_cache": (SOL, "medium", TERRA, "high"),
    "ui_ux_spec_readonly": (OPUS, "high", OPUS, "xhigh"),
}
DEEP_SCOUTING_RE = re.compile(
    r"(?:>\s*25|2[6-9]|[3-9]\d|\d{3,})[\s-]*turns?\b"
    r"|\b(?:trajector(?:y|ies)|all repo(?:s|sitories)|across all|deep audit|historical|"
    r"multi[- ]repo|cross[- ]repo|multiple repos|full[- ]catalog|log audit|audit[^.\n]*\blogs?)\b",
    re.IGNORECASE,
)
UI_SPEC_RE = re.compile(
    r"\b(?:ui\s*/\s*ux|(?:ui|ux)(?: design)? spec|visual critique|layout spec|playwright visual)\b",
    re.IGNORECASE,
)
UI_IMPLEMENTATION_RE = re.compile(
    r"\b(?:implement|build|fix|refactor|edit|modify|deploy|migrate|push|merge|delete|remove|apply|replace|change|patch|wire|integrate|purge|rename|move|drop)\b",
    re.IGNORECASE,
)
ARCHITECTURE_DOC_KIND = r"(?:blueprints?|doc(?:ument(?:ation)?)?s?|rfcs?)"
ARCHITECTURE_BLUEPRINT_RE = re.compile(
    rf"\b(?:architectur(?:e|al) {ARCHITECTURE_DOC_KIND}|executive blueprints?)\b",
    re.IGNORECASE,
)
DOCS_RE = re.compile(
    rf"\b(?:docs|documentation|runbooks?|readme|feature[- ]maps?|wiki)\b|{ARCHITECTURE_BLUEPRINT_RE.pattern}",
    re.IGNORECASE,
)
CODE_CHANGE_RE = re.compile(
    r"\b(?:implement|refactor|migrate|deploy|wire|patch|apply|replace)\b"
    r"|\b(?:change|update|modify|replace|redesign) (?:the )?(?:code |system |service )?architecture\b"
    rf"(?! {ARCHITECTURE_DOC_KIND}\b)",
    re.IGNORECASE,
)
COMPLEX_CODE_RE = re.compile(
    r"\b(?:state[- ]machines?|async(?:hronous|io)?|concurren(?:cy|t)|graphql|opal|terraform|rbac|security|"
    r"multi[- ]table)\b",
    re.IGNORECASE,
)
ROUTINE_CODE_RE = re.compile(
    r"\b(?:crud|configs?|configuration|boilerplate|small scripts?|unit tests?|small tests?)\b",
    re.IGNORECASE,
)
EXPLICIT_ROUTINE_RE = re.compile(
    r"\b(?:(?:pure|only|just)\s+(?:a\s+)?(?:crud|configs?|configuration|boilerplate|"
    r"(?:small |unit )?tests?)|(?:config|crud|boilerplate)[- ]only|small (?:unit )?tests?)\b",
    re.IGNORECASE,
)


def _parse_prompt_override(prompt: str) -> tuple[str | None, str | None]:
    lowered = prompt.lower()
    if re.search(
        r"\b(no framework|do\s+not\s+do\s+software\s+factory|don['’]?t\s+do\s+software\s+factory|without\s+software\s+factory|answer\s+the\s+question|just\s+answer(?:\s+this)?|direct\s+read-?only)\b",
        lowered,
    ):
        return "direct", "Read-Only"
    if re.search(r"\bbmad[\s_-]+epic\b", lowered):
        return "bmad", "Epic"
    if re.search(r"\bbmad[\s_-]+fast\b", lowered):
        return "bmad", "Fast"
    if re.search(r"\b(use bmad|start with bmad)\b", lowered):
        return "bmad", None
    if re.search(r"\bgsd[\s_-]+phase\b", lowered):
        return "gsd", "Phase"
    if re.search(r"\bgsd[\s_-]+quick\b", lowered):
        return "gsd", "Quick"
    if re.search(r"\b(use gsd|start with gsd)\b", lowered):
        return "gsd", None
    return None, None


def _matches_any(patterns: list[re.Pattern[str]], text: str) -> bool:
    return any(p.search(text) is not None for p in patterns)


def _select_framework(prompt: str, override: str, cfg: dict[str, Any]) -> tuple[str, str]:
    routing_cfg = cfg.get("framework_routing", {})
    default_gsd_lane = str(routing_cfg.get("gsd_default_lane", "quick")).capitalize()
    default_bmad_alt = str(routing_cfg.get("bmad_default_altitude", "fast")).capitalize()
    prompt_fw, selected_mode = _parse_prompt_override(prompt)
    selected_fw = override if override != "auto" else prompt_fw

    is_bmad_epic = _matches_any(BMAD_EPIC_PATTERNS, prompt)
    has_arch_action = BMAD_ARCH_ACTION_RE.search(prompt) is not None
    is_bmad_arch = has_arch_action or _matches_any(BMAD_ARCH_CUES, prompt)
    is_multi_repo = _matches_any(CROSS_OR_MULTI_REPO_PATTERNS, prompt)
    has_mutation_strict = has_non_negated_mutation(prompt, allow_doc_or_ui_spec_authoring=False)
    has_mutation_for_ui = has_non_negated_mutation(prompt, allow_doc_or_ui_spec_authoring=True)
    ui_deliverable = (
        UI_SPEC_RE.search(prompt) is not None
        and not has_mutation_for_ui
        and (
            not has_mutation_strict
            or re.search(r"\b(?:design|spec|critique|recommendations?|wireframe)\b", prompt, re.IGNORECASE) is not None
        )
    )

    if selected_fw == "direct" and (has_mutation_for_ui or (has_mutation_strict and not ui_deliverable)):
        selected_fw, selected_mode = None, None

    if selected_fw is None:
        has_readonly = _matches_any(READONLY_PATTERNS, prompt)
        if ui_deliverable:
            selected_fw = "direct"
        elif has_readonly and not (has_mutation_strict or has_arch_action):
            selected_fw = "direct"
        elif is_bmad_epic or (is_multi_repo and is_bmad_arch):
            selected_fw, selected_mode = "bmad", "Epic"
        elif is_bmad_arch:
            selected_fw, selected_mode = "bmad", "Fast"
        elif is_multi_repo:
            selected_fw, selected_mode = "gsd", "Phase"
        else:
            selected_fw, selected_mode = "gsd", default_gsd_lane

    if selected_fw == "direct":
        return selected_fw, "Read-Only"
    if selected_fw == "bmad":
        if selected_mode not in {"Fast", "Epic"}:
            selected_mode = "Epic" if is_bmad_epic or is_multi_repo else default_bmad_alt
    elif selected_mode not in {"Quick", "Phase"}:
        selected_mode = "Phase" if is_multi_repo else default_gsd_lane
    return selected_fw, selected_mode


def _classify_model_tier(prompt: str, framework: str, mode: str) -> str:
    if framework == "direct":
        if UI_SPEC_RE.search(prompt):
            return "ui_ux_spec_readonly"
        if DEEP_SCOUTING_RE.search(prompt):
            return "scouting_deep_cache"
        return "scouting_fast"

    code_change = CODE_CHANGE_RE.search(prompt)
    clauses = re.split(r"\b(?:and|then|also)\b|[;\n]", prompt, flags=re.IGNORECASE)
    code_edit = any(
        COMPLEX_CODE_RE.search(clause) and _matches_any(EDIT_PATTERNS, clause) and not DOCS_RE.search(clause)
        for clause in clauses
    )
    if DOCS_RE.search(prompt) and not (code_change or code_edit):
        if ARCHITECTURE_BLUEPRINT_RE.search(prompt) or (framework == "bmad" and mode == "Epic"):
            return "docs_architecture"
        return "docs_routine"

    if EXPLICIT_ROUTINE_RE.search(prompt) and not code_change:
        return "crud_fast"
    snowflake_join = re.search(r"\bsnowflake\b", prompt, re.IGNORECASE) and re.search(
        r"\bjoin(?:s|ing)?\b", prompt, re.IGNORECASE
    )
    if COMPLEX_CODE_RE.search(prompt) or snowflake_join:
        return "complex_code"
    if (framework == "bmad" or mode == "Phase") and (code_change or not ROUTINE_CODE_RE.search(prompt)):
        return "complex_code"
    return "crud_fast"


def _resolve_model_tier(tier: str, cfg: dict[str, Any]) -> dict[str, Any]:
    if tier not in DEFAULT_MODEL_TIERS:
        return {"ok": False, "tier": tier, "error": f"Invalid tier: {tier}. Expected one of {sorted(DEFAULT_MODEL_TIERS)}"}
    model_cfg = cfg.get("model_routing", {})
    tier_cfg = model_cfg.get("tiers", {}).get(tier)
    if tier_cfg is None:
        model, thinking, alt_model, alt_thinking = DEFAULT_MODEL_TIERS[tier]
    else:
        model = tier_cfg.get("model", "")
        thinking = tier_cfg.get("thinking", "")
        alt_model = tier_cfg.get("alt_model")
        alt_thinking = tier_cfg.get("alt_thinking")

    readonly = tier == "ui_ux_spec_readonly"
    allowed_workers = (
        [{"model": OPUS, "thinking": ["high", "xhigh"]}]
        if readonly else model_cfg.get("allowed_workers", DEFAULT_ALLOWED_WORKERS)
    )
    forbidden = forbidden_model_ids(model_cfg)
    candidates = [("Resolved", model, thinking)]
    if alt_model is not None or alt_thinking is not None:
        candidates.append(("Alternate", alt_model, alt_thinking))
    for label, candidate, level in candidates:
        if model_id(str(candidate)) in forbidden:
            raise ValueError(f"{label} model {candidate} is forbidden by model_routing")
        if not is_model_allowed(candidate, level, allowed_workers):
            if readonly:
                raise ValueError(
                    f"{label} model {candidate} ({level}): Read-only UI/UX requires {OPUS} with high or xhigh thinking"
                )
            raise ValueError(f"{label} model {candidate} ({level}) is not in model_routing.allowed_workers")
    return {
        "ok": True,
        "tier": tier,
        "model": model,
        "thinking": thinking,
        "alt_model": alt_model,
        "alt_thinking": alt_thinking,
        "readonly": readonly,
    }


def _is_grey_zone_tier_prompt(prompt: str, framework: str, mode: str) -> bool:
    from sf_gates.decision_model import _deterministic_fast_path

    det_tier = _classify_model_tier(prompt, framework, mode)
    if det_tier == "ui_ux_spec_readonly":
        return False
    if (framework == "bmad" or mode == "Phase") and det_tier == "complex_code" and not EXPLICIT_ROUTINE_RE.search(prompt):
        return False
    fast = _deterministic_fast_path(
        "model_tier_routing",
        {"prompt": prompt, "framework": framework, "lane": mode},
    )
    return fast is None


def _should_escalate_model_tier(
    cfg: dict[str, Any],
    *,
    use_decision_tiebreaker: bool,
    decision_model_fn: Any,
) -> bool:
    if use_decision_tiebreaker or decision_model_fn is not None:
        return True
    dm_cfg = cfg.get("decision_model")
    if not isinstance(dm_cfg, dict):
        return False
    if not bool(dm_cfg.get("escalate_on_grey_model_tier", False)):
        return False
    return bool(os.environ.get("SF_DECISION_LOCAL_CMD") or dm_cfg.get("local_command"))


def _classify_model_tier_with_tiebreaker(
    prompt: str,
    framework: str,
    mode: str,
    cfg: dict[str, Any],
    *,
    config_path: str | Path | None = None,
    use_decision_tiebreaker: bool = False,
    decision_model_fn: Any = None,
) -> tuple[str, dict[str, Any] | None]:
    det_tier = _classify_model_tier(prompt, framework, mode)
    if not _should_escalate_model_tier(
        cfg,
        use_decision_tiebreaker=use_decision_tiebreaker,
        decision_model_fn=decision_model_fn,
    ):
        return det_tier, None
    if not _is_grey_zone_tier_prompt(prompt, framework, mode):
        return det_tier, None

    from sf_gates.decision_model import run_decision_triage

    triage = run_decision_triage(
        "model_tier_routing",
        {"prompt": prompt, "framework": framework, "lane": mode},
        config_path=config_path,
        model_fn=decision_model_fn,
    )
    proposed = str(triage["decision"].get("execution_tier") or det_tier)
    allowed_tiers = (
        {"scouting_fast", "scouting_deep_cache"}
        if framework == "direct"
        else {"crud_fast", "complex_code", "docs_routine", "docs_architecture"}
    )
    applied = False
    clamped = False
    final_tier = det_tier
    if proposed == "ui_ux_spec_readonly" and framework != "direct":
        clamped = True
    elif triage.get("meets_confidence_threshold") and proposed in allowed_tiers:
        final_tier = proposed
        applied = proposed != det_tier
    meta = {
        "invoked": bool(triage.get("model_invoked")),
        "backend": triage.get("backend"),
        "deterministic_tier": det_tier,
        "proposed_tier": proposed,
        "final_tier": final_tier,
        "thinking_hint": triage["decision"].get("thinking_hint"),
        "confidence": triage["decision"].get("confidence"),
        "confidence_threshold": triage.get("confidence_threshold"),
        "meets_confidence_threshold": bool(triage.get("meets_confidence_threshold")),
        "applied": applied,
        "clamped": clamped,
        "tokens_used": int(triage.get("tokens_used", 0)),
    }
    return final_tier, meta


def resolve_model_tier(
    *,
    tier: str | None = None,
    prompt: str = "",
    config_path: str | Path | None = None,
    use_decision_tiebreaker: bool = False,
    decision_model_fn: Any = None,
) -> dict[str, Any]:
    cfg = load_config(config_path)
    tier_meta: dict[str, Any] | None = None
    if tier is None:
        framework, mode = _select_framework(prompt, "auto", cfg)
        tier, tier_meta = _classify_model_tier_with_tiebreaker(
            prompt,
            framework,
            mode,
            cfg,
            config_path=config_path,
            use_decision_tiebreaker=use_decision_tiebreaker,
            decision_model_fn=decision_model_fn,
        )
    try:
        resolved = _resolve_model_tier(tier, cfg)
    except ValueError as exc:
        return {"ok": False, "tier": tier, "error": str(exc)}
    if tier_meta is not None and (use_decision_tiebreaker or decision_model_fn is not None or tier_meta.get("invoked")):
        resolved["decision_tier_routing"] = tier_meta
    return resolved


def route_intake(
    *,
    prompt: str,
    override: str = "auto",
    dod: str | None = None,
    config_path: str | Path | None = None,
    use_decision_tiebreaker: bool = False,
    decision_model_fn: Any = None,
) -> dict[str, Any]:
    from sf_gates.dod import evaluate_dod
    from sf_gates.effort_budget import run_gauge_effort

    valid_overrides = {"auto", "bmad", "gsd", "direct"}
    if override not in valid_overrides:
        return {
            "ok": False,
            "error": f"Invalid override: {override}. Expected one of {sorted(valid_overrides)}",
        }
    cfg = load_config(config_path)
    framework, mode = _select_framework(prompt, override, cfg)
    tier, tier_meta = _classify_model_tier_with_tiebreaker(
        prompt,
        framework,
        mode,
        cfg,
        config_path=config_path,
        use_decision_tiebreaker=use_decision_tiebreaker,
        decision_model_fn=decision_model_fn,
    )
    try:
        recommendation = _resolve_model_tier(tier, cfg)
    except ValueError as exc:
        recommendation = {"ok": False, "error": str(exc)}
    direct = framework == "direct"
    dod_eval = evaluate_dod(
        prompt=prompt,
        dod_text=dod,
        is_readonly=direct,
        config_path=config_path,
    )
    dod_summary = {
        "source": dod_eval["source"],
        "status": dod_eval["status"],
        "needs_refinement": dod_eval["needs_refinement"],
        "criteria": dod_eval["criteria"],
        "max_local_review_rounds": dod_eval["max_local_review_rounds"],
    }
    effort_eval = run_gauge_effort(prompt=prompt, config_path=config_path)
    effort_summary = {
        "effort_tier": effort_eval["effort_tier"],
        "intent_mode": effort_eval["intent_mode"],
        "max_concurrent_workers": effort_eval["max_concurrent_workers"],
        "max_reviewers": effort_eval["max_reviewers"],
        "max_total_spawns": effort_eval["max_total_spawns"],
        "worktree_allowed": effort_eval["worktree_allowed"],
        "auto_open_pr": effort_eval["auto_open_pr"],
        "background_swarm_allowed": effort_eval["background_swarm_allowed"],
        "answer_before_background_pr": effort_eval["answer_before_background_pr"],
        "banner_tag": effort_eval["banner_tag"],
    }
    banner = "[Framework: Direct Read-Only]" if direct else f"[Framework: {framework.upper()} — {mode}]"
    result = {
        "ok": recommendation["ok"],
        "framework": framework,
        "mode_or_altitude": mode,
        "banner": banner,
        "effort_banner": f"{banner} {effort_eval['banner_tag']}",
        "effort_budget": effort_summary,
        "requires_code_review": not direct,
        "max_local_review_rounds": dod_eval["max_local_review_rounds"],
        "planning_dir_needed": mode in {"Epic", "Phase"},
        "execution_tier": tier,
        "recommended_model": recommendation.get("model"),
        "recommended_thinking": recommendation.get("thinking"),
        "alt_model": recommendation.get("alt_model"),
        "alt_thinking": recommendation.get("alt_thinking"),
        "definition_of_done": dod_summary,
    }
    if tier_meta is not None:
        result["model_tier_escalation"] = tier_meta
    if not recommendation["ok"]:
        result["error"] = recommendation["error"]
    return result
