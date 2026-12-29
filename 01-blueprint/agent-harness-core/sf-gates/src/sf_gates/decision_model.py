from __future__ import annotations

import json
import math
import os
import re
import shlex
import subprocess
from pathlib import Path
from typing import Any, Callable

from sf_gates.common import load_config
from sf_gates.intake import (
    ARCHITECTURE_BLUEPRINT_RE,
    CODE_CHANGE_RE,
    COMPLEX_CODE_RE,
    DEEP_SCOUTING_RE,
    DOCS_RE,
    EXPLICIT_ROUTINE_RE,
    ROUTINE_CODE_RE,
    UI_SPEC_RE,
    has_non_negated_mutation,
)
from sf_gates.pii_phi import scrub_text

ALLOWED_DECISION_MODES: tuple[str, ...] = (
    "ambiguous_intent",
    "deviation_cluster",
    "review_comment_triage",
    "model_tier_routing",
)

FORBIDDEN_DETERMINISTIC_GATES: frozenset[str] = frozenset(
    {
        "zero-comments",
        "zero_comments",
        "pii-phi",
        "pii_phi",
        "state-laws",
        "state_laws",
        "arch-boundaries",
        "arch_boundaries",
        "static-suite",
        "static_suite",
        "doc-sprawl",
        "doc_sprawl",
        "verify-diff",
        "verify_diff",
        "dune-contracts",
        "dune_contracts",
    }
)

DEFAULT_DECISION_MODEL_CONFIG: dict[str, Any] = {
    "enabled": True,
    "default_model": "github-copilot/gemini-4-hydrogen",
    "fallback_model": "github-copilot/gpt-6.1-terra",
    "local_command": "",
    "timeout_seconds": 6.0,
    "confidence_threshold": 0.75,
    "mode_thresholds": {},
    "max_input_chars": 2048,
    "max_output_tokens": 160,
    "escalate_on_ambiguous_intent": False,
    "escalate_on_grey_model_tier": False,
}

VALID_INTENT_MODES: frozenset[str] = frozenset(
    {
        "explicit_no_framework",
        "explicit_swarm_audit",
        "answer_only",
        "hotfix_live_and_explain",
        "ship_pr_converge",
    }
)

VALID_EFFORT_TIERS: frozenset[str] = frozenset(
    {
        "T0_INLINE",
        "T1_SURGICAL",
        "T2_SCOPED",
        "T3_WAVE_EPIC",
    }
)

VALID_IMPOSSIBILITY_RUNGS: frozenset[str] = frozenset(
    {
        "architecture",
        "types_or_lint",
        "behavioral_test",
        "judgment_prose",
    }
)

VALID_REVIEW_CLASSIFICATIONS: frozenset[str] = frozenset(
    {
        "valid_bug",
        "false_positive",
        "nitpick_style",
        "needs_structural_lint",
    }
)

VALID_RECOMMENDED_TIERS: frozenset[str] = frozenset(
    {
        "crud_fast",
        "complex_code",
        "none",
    }
)

VALID_EXECUTION_TIERS: frozenset[str] = frozenset(
    {
        "crud_fast",
        "complex_code",
        "docs_routine",
        "docs_architecture",
        "scouting_fast",
        "scouting_deep_cache",
        "ui_ux_spec_readonly",
    }
)

VALID_THINKING_HINTS: frozenset[str] = frozenset(
    {
        "medium",
        "high",
        "xhigh",
    }
)

_EXTRA_SECRET_PATTERNS: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"\bsk-[A-Za-z0-9_-]{20,}\b"), "[REDACTED_API_KEY]"),
    (re.compile(r"\bxox[baprs]-[A-Za-z0-9-]{10,}\b"), "[REDACTED_SLACK_TOKEN]"),
    (re.compile(r"(?i)(?:api[_-]?key|secret[_-]?key|access[_-]?token|password|passwd)\s*[:=]\s*['\"]?[^\s'\",;]{8,}['\"]?"), "[REDACTED_SECRET]"),
    (re.compile(r"-----BEGIN [A-Z0-9 ]+ PRIVATE KEY-----[\s\S]*?-----END [A-Z0-9 ]+ PRIVATE KEY-----"), "[REDACTED_PRIVATE_KEY]"),
)

_READONLY_CUE_RE = re.compile(
    r"\b(?:look\s+into|check\s+why|check\s+if|check\s+whether|inspect|investigate|see\s+why|see\s+if|explain|read\s+only|read-only|what\s+does|why\s+does|why\s+is|take\s+a\s+look|diagnose)\b",
    re.IGNORECASE,
)

_MUTATION_CUE_RE = re.compile(
    r"\b(?:fix|patch|update|change|modify|edit|implement|refactor|rewrite|delete|remove|add|create|deploy|merge|push|open\s+pr|ship|migrate|bump)\b",
    re.IGNORECASE,
)

_CONDITIONAL_NEGATION_RE = re.compile(
    r"(?:"
    r"\bdon['’]?t\s+(?:touch|change|modify|edit|deploy|push|merge|ship|mutate)\b"
    r"|\bdo\s+not\s+(?:touch|change|modify|edit|deploy|push|merge|ship|mutate)\b"
    r"|\bnot\s+yet\b"
    r"|\bbefore\s+(?:fixing|changing|touching|deploying|merging)\b"
    r"|\bwithout\s+(?:changing|touching|modifying|deploying|merging)\b"
    r"|\bonly\s+if\b"
    r"|\bif\s+(?:needed|necessary|safe|broken|easy|simple|possible)\b"
    r"|\bmaybe\s+(?:fix|patch|update|change|refactor)\b"
    r"|\bhold\s+off\s+on\b"
    r")",
    re.IGNORECASE,
)

_UNCERTAINTY_CLAUSE_RE = re.compile(
    r"(?:"
    r"\bshould\s+we\b"
    r"|\bor\s+should\b"
    r"|\bnot\s+sure\s+(?:if|whether)\b"
    r"|\bunsure\s+(?:if|whether)\b"
    r"|\blet\s+me\s+know\s+if\s+we\s+should\b"
    r"|\bdepending\s+on\b"
    r")",
    re.IGNORECASE,
)

_CLEAR_SHIP_RE = re.compile(
    r"\b(?:implement|build|create|refactor|open\s+pr|ship|merge|deploy|migrate)\b",
    re.IGNORECASE,
)

_CLEAR_QUESTION_START_RE = re.compile(
    r"^\s*(?:what|why|how|where|when|who|which|explain|describe|list|show)\b",
    re.IGNORECASE,
)

_HARD_BUG_REVIEW_RE = re.compile(
    r"\b(?:sql\s+injection|xss|csrf|race\s+condition|deadlock|null\s+deref|none\s+type|keyerror|indexerror|crash|security|vulnerability|leak|data\s+loss|corruption|infinite\s+loop|unhandled\s+exception|broken\s+auth|bypass|privilege\s+escalation|rce|ssrf|path\s+traversal)\b",
    re.IGNORECASE,
)

_STRUCTURAL_LINT_REVIEW_RE = re.compile(
    r"\b(?:inline\s+comments?|remove\s+comments?|strip\s+comments?|explanatory\s+comments?|zero[- ]comments|commented[- ]out|docstring|pii|phi|secret|hardcoded|noqa|type:\s*ignore|eslint-disable|allowlist|forbidden|banned|cross-platform|mojibake|chmod|100755|lint\s+rule|linter)\b",
    re.IGNORECASE,
)

_NITPICK_REVIEW_RE = re.compile(
    r"\b(?:nit|nitpick|style|naming|typo|formatting|whitespace|prefer|optional|minor|consider\s+renaming|cosmetic)\b",
    re.IGNORECASE,
)

_FALSE_POSITIVE_REVIEW_RE = re.compile(
    r"\b(?:already\s+handled|false\s+positive|not\s+reachable|unreachable|intentionally|by\s+design|out\s+of\s+scope|misread|stale\s+comment)\b",
    re.IGNORECASE,
)

_ARCH_RUNG_RE = re.compile(
    r"\b(?:boundary|layer|architecture|isolation|worktree|disjoint|sandbox|permission|iam|network|schema\s+lock|ownership)\b",
    re.IGNORECASE,
)

_LINT_RUNG_RE = re.compile(
    r"\b(?:lint|comment|docstring|type|mypy|ruff|eslint|regex|static|suppression|noqa|encoding|mojibake|import|allowlist)\b",
    re.IGNORECASE,
)

_TEST_RUNG_RE = re.compile(
    r"\b(?:test|pytest|regression|assert|race|edge\s+case|contract|fixture|integration|behavior|timeout|retry)\b",
    re.IGNORECASE,
)


def _decision_cfg(config_path: str | Path | None = None) -> dict[str, Any]:
    merged = dict(DEFAULT_DECISION_MODEL_CONFIG)
    try:
        cfg = load_config(config_path)
    except FileNotFoundError:
        if config_path is not None:
            raise
        cfg = {}
    section = cfg.get("decision_model")
    if isinstance(section, dict):
        merged.update(section)
    merged["max_input_chars"] = max(256, min(2048, int(merged.get("max_input_chars", 2048))))
    merged["max_output_tokens"] = max(32, min(160, int(merged.get("max_output_tokens", 160))))
    merged["timeout_seconds"] = max(0.5, float(merged.get("timeout_seconds", 6.0)))
    merged["confidence_threshold"] = max(0.0, min(1.0, float(merged.get("confidence_threshold", 0.75))))
    raw_mt = merged.get("mode_thresholds")
    cleaned_mt: dict[str, float] = {}
    if isinstance(raw_mt, dict):
        for k, v in raw_mt.items():
            if isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(float(v)):
                cleaned_mt[str(k)] = max(0.0, min(1.0, float(v)))
    merged["mode_thresholds"] = cleaned_mt
    return merged


def _validate_mode(mode: str) -> str:
    cleaned = str(mode or "").strip()
    if cleaned in FORBIDDEN_DETERMINISTIC_GATES:
        raise ValueError(
            f"Deterministic gate {cleaned!r} must never be routed through decision_model"
        )
    if cleaned not in ALLOWED_DECISION_MODES:
        raise ValueError(
            f"Unsupported decision mode {cleaned!r}; allowed modes: {', '.join(ALLOWED_DECISION_MODES)}"
        )
    return cleaned


def scrub_payload_text(text: str) -> tuple[str, int]:
    scrubbed, count = scrub_text(text)
    for pattern, replacement in _EXTRA_SECRET_PATTERNS:
        scrubbed, extra = pattern.subn(replacement, scrubbed)
        count += extra
    return scrubbed, count


def _scrub_value(value: Any) -> tuple[Any, int]:
    if isinstance(value, str):
        return scrub_payload_text(value)
    if isinstance(value, float) and not math.isfinite(value):
        return None, 1
    if isinstance(value, list):
        total = 0
        out_list: list[Any] = []
        for item in value:
            clean_item, cnt = _scrub_value(item)
            out_list.append(clean_item)
            total += cnt
        return out_list, total
    if isinstance(value, dict):
        total = 0
        out_dict: dict[str, Any] = {}
        for k, v in value.items():
            clean_k, ck = scrub_payload_text(str(k))
            clean_v, cv = _scrub_value(v)
            out_dict[clean_k] = clean_v
            total += ck + cv
        return out_dict, total
    if value is None or isinstance(value, (bool, int, float)):
        return value, 0
    return scrub_payload_text(str(value))


_MAX_STRING_FIELD_CHARS = 240
_LOOPBACK_HOSTS: frozenset[str] = frozenset({"127.0.0.1", "localhost", "::1"})


def _serialize_compact(obj: Any) -> str:
    return json.dumps(obj, separators=(",", ":"), sort_keys=True, ensure_ascii=False, allow_nan=False)


def _find_longest_string_ref(node: Any) -> tuple[int, Any, Any] | None:
    best: tuple[int, Any, Any] | None = None
    if isinstance(node, dict):
        for k, v in node.items():
            if isinstance(v, str):
                cand = (len(v), node, k)
                if best is None or cand[0] > best[0]:
                    best = cand
            elif isinstance(v, (dict, list)):
                sub = _find_longest_string_ref(v)
                if sub is not None and (best is None or sub[0] > best[0]):
                    best = sub
    elif isinstance(node, list):
        for idx, v in enumerate(node):
            if isinstance(v, str):
                cand = (len(v), node, idx)
                if best is None or cand[0] > best[0]:
                    best = cand
            elif isinstance(v, (dict, list)):
                sub = _find_longest_string_ref(v)
                if sub is not None and (best is None or sub[0] > best[0]):
                    best = sub
    return best


def _shrink_largest_container(node: Any) -> bool:
    if isinstance(node, dict):
        for k, v in list(node.items()):
            if isinstance(v, list) and len(v) > 1:
                node[k] = v[: max(1, len(v) // 2)]
                return True
            if isinstance(v, (dict, list)) and _shrink_largest_container(v):
                return True
        for k, v in list(node.items()):
            if isinstance(v, dict) and len(v) > 1:
                keys = sorted(v.keys())
                keep = keys[: max(1, len(keys) // 2)]
                node[k] = {kk: v[kk] for kk in keep}
                return True
    elif isinstance(node, list):
        for v in node:
            if isinstance(v, (dict, list)) and _shrink_largest_container(v):
                return True
    return False


def sanitize_and_cap_payload(
    payload: dict[str, Any],
    *,
    max_input_chars: int = 2048,
) -> tuple[dict[str, Any], str, int, bool]:
    cap = max(256, min(2048, int(max_input_chars)))
    cleaned, redactions = _scrub_value(dict(payload))
    serialized = _serialize_compact(cleaned)
    truncated = False
    if len(serialized) <= cap:
        return cleaned, serialized, redactions, truncated

    truncated = True
    trimmed: dict[str, Any] = json.loads(serialized)
    while len(serialized) > cap:
        ref = _find_longest_string_ref(trimmed)
        if ref is not None and ref[0] > 128:
            length, container, key = ref
            new_len = max(64, length // 2)
            container[key] = container[key][:new_len]
        elif _shrink_largest_container(trimmed):
            pass
        elif ref is not None and ref[0] > 8:
            length, container, key = ref
            new_len = max(8, length // 2)
            container[key] = container[key][:new_len]
        elif len(trimmed) > 1:
            longest_top_key = max(
                trimmed.keys(),
                key=lambda k: len(_serialize_compact({k: trimmed[k]})),
            )
            del trimmed[longest_top_key]
        else:
            if ref is not None and ref[0] > 0:
                length, container, key = ref
                container[key] = container[key][: max(0, length - 1)]
            else:
                trimmed = {"truncated": True}
        serialized = _serialize_compact(trimmed)
        if trimmed == {"truncated": True}:
            break

    return trimmed, serialized, redactions, truncated


def detect_intent_ambiguity(prompt: str) -> dict[str, Any]:
    text = str(prompt or "").strip()
    if not text:
        return {
            "is_ambiguous": False,
            "reason": "empty_prompt",
            "signals": [],
            "has_readonly_cue": False,
            "has_mutation_cue": False,
            "has_conditional_negation": False,
            "has_uncertainty_clause": False,
        }

    has_readonly = bool(_READONLY_CUE_RE.search(text))
    has_mutation_word = bool(_MUTATION_CUE_RE.search(text))
    has_non_negated = has_non_negated_mutation(text)
    has_conditional_neg = bool(_CONDITIONAL_NEGATION_RE.search(text))
    has_uncertainty = bool(_UNCERTAINTY_CLAUSE_RE.search(text))

    signals: list[str] = []
    if has_readonly:
        signals.append("readonly_cue")
    if has_mutation_word:
        signals.append("mutation_cue")
    if has_conditional_neg:
        signals.append("conditional_negation")
    if has_uncertainty:
        signals.append("uncertainty_clause")

    if has_readonly and not has_mutation_word and not has_conditional_neg and not has_uncertainty:
        return {
            "is_ambiguous": False,
            "reason": "clear_read_only",
            "signals": signals,
            "has_readonly_cue": has_readonly,
            "has_mutation_cue": False,
            "has_conditional_negation": False,
            "has_uncertainty_clause": False,
        }

    if _CLEAR_QUESTION_START_RE.search(text) and not has_mutation_word and not has_conditional_neg and not has_uncertainty:
        return {
            "is_ambiguous": False,
            "reason": "clear_read_only",
            "signals": signals,
            "has_readonly_cue": has_readonly,
            "has_mutation_cue": False,
            "has_conditional_negation": False,
            "has_uncertainty_clause": False,
        }

    if has_non_negated and _CLEAR_SHIP_RE.search(text) and not has_readonly and not has_conditional_neg and not has_uncertainty:
        return {
            "is_ambiguous": False,
            "reason": "clear_mutation",
            "signals": signals,
            "has_readonly_cue": False,
            "has_mutation_cue": True,
            "has_conditional_negation": False,
            "has_uncertainty_clause": False,
        }

    if has_mutation_word and not has_readonly and not has_conditional_neg and not has_uncertainty:
        return {
            "is_ambiguous": False,
            "reason": "clear_mutation",
            "signals": signals,
            "has_readonly_cue": False,
            "has_mutation_cue": True,
            "has_conditional_negation": False,
            "has_uncertainty_clause": False,
        }

    mixed_readonly_mutation = has_readonly and has_mutation_word
    conditional_mutation = has_conditional_neg and (has_mutation_word or has_readonly)
    uncertain_multi = has_uncertainty and (has_mutation_word or has_readonly)

    is_ambiguous = mixed_readonly_mutation or conditional_mutation or uncertain_multi
    reason = "mixed_intent_signals" if is_ambiguous else "deterministic_clear"
    return {
        "is_ambiguous": is_ambiguous,
        "reason": reason,
        "signals": signals,
        "has_readonly_cue": has_readonly,
        "has_mutation_cue": has_mutation_word,
        "has_conditional_negation": has_conditional_neg,
        "has_uncertainty_clause": has_uncertainty,
    }


def _slugify(raw: str, default: str = "general_deviation") -> str:
    words = re.findall(r"[a-z0-9]+", str(raw or "").lower())
    if not words:
        return default
    return "_".join(words[:5])[:48]


def _deterministic_fast_path(mode: str, cleaned: dict[str, Any]) -> dict[str, Any] | None:
    if mode == "ambiguous_intent":
        prompt = str(cleaned.get("prompt", ""))
        amb = detect_intent_ambiguity(prompt)
        if amb["is_ambiguous"]:
            return None
        if amb["has_mutation_cue"] and has_non_negated_mutation(prompt):
            return {
                "choice": "ship_pr_converge",
                "intent_mode": "ship_pr_converge",
                "effort_tier_hint": "T1_SURGICAL",
                "should_mutate": True,
                "confidence": 0.95,
                "rationale": amb["reason"],
            }
        return {
            "choice": "answer_only",
            "intent_mode": "answer_only",
            "effort_tier_hint": "T0_INLINE",
            "should_mutate": False,
            "confidence": 0.96,
            "rationale": amb["reason"],
        }

    if mode == "deviation_cluster":
        known_class = str(cleaned.get("mistake_class", "")).strip()
        hit_count = int(cleaned.get("hit_count", 0) or 0)
        if known_class and hit_count >= 2:
            rung = "types_or_lint"
            text_blob = f"{known_class} {cleaned.get('snippet', '')}"
            if _ARCH_RUNG_RE.search(text_blob):
                rung = "architecture"
            elif _TEST_RUNG_RE.search(text_blob):
                rung = "behavioral_test"
            return {
                "choice": _slugify(known_class),
                "is_real_repeat": True,
                "mistake_class": _slugify(known_class),
                "impossibility_rung": rung,
                "lint_rule_idea": f"Enforce deterministic check for {_slugify(known_class)}",
                "structural_impossibility_idea": f"Block {_slugify(known_class)} structurally before runtime",
                "confidence": 0.93,
            }
        return None

    if mode == "review_comment_triage":
        comment = str(cleaned.get("comment", ""))
        is_bot = bool(cleaned.get("deterministic_rule_hit", False))
        if _HARD_BUG_REVIEW_RE.search(comment) and not _FALSE_POSITIVE_REVIEW_RE.search(comment):
            return {
                "choice": "valid_bug",
                "classification": "valid_bug",
                "recommended_tier": "complex_code",
                "promote_to_gate": False,
                "confidence": 0.91,
            }
        if is_bot or (_STRUCTURAL_LINT_REVIEW_RE.search(comment) and not _FALSE_POSITIVE_REVIEW_RE.search(comment)):
            return {
                "choice": "needs_structural_lint",
                "classification": "needs_structural_lint",
                "recommended_tier": "crud_fast",
                "promote_to_gate": True,
                "confidence": 0.92,
            }
        return None

    if mode == "model_tier_routing":
        prompt = str(cleaned.get("prompt", ""))
        framework = str(cleaned.get("framework", "gsd")).lower()
        lane = str(cleaned.get("lane", "quick")).lower()
        changed_files = cleaned.get("changed_files") or []
        if framework == "direct":
            if UI_SPEC_RE.search(prompt):
                return {
                    "choice": "ui_ux_spec_readonly",
                    "execution_tier": "ui_ux_spec_readonly",
                    "thinking_hint": "high",
                    "confidence": 0.96,
                    "rationale": "clear_ui_ux_readonly_spec",
                }
            if DEEP_SCOUTING_RE.search(prompt):
                return {
                    "choice": "scouting_deep_cache",
                    "execution_tier": "scouting_deep_cache",
                    "thinking_hint": "medium",
                    "confidence": 0.94,
                    "rationale": "clear_deep_scouting",
                }
            if (
                len(prompt) < 120
                and _CLEAR_QUESTION_START_RE.search(prompt)
                and not re.search(
                    r"\b(?:all|across|history|historical|audit|every|compare)\b",
                    prompt,
                    re.IGNORECASE,
                )
            ):
                return {
                    "choice": "scouting_fast",
                    "execution_tier": "scouting_fast",
                    "thinking_hint": "medium",
                    "confidence": 0.93,
                    "rationale": "clear_fast_lookup",
                }
            return None
        if framework in {"gsd", "bmad"}:
            code_change = CODE_CHANGE_RE.search(prompt)
            if DOCS_RE.search(prompt) and not code_change:
                if ARCHITECTURE_BLUEPRINT_RE.search(prompt) or (framework == "bmad" and lane == "epic"):
                    return {
                        "choice": "docs_architecture",
                        "execution_tier": "docs_architecture",
                        "thinking_hint": "xhigh",
                        "confidence": 0.94,
                        "rationale": "explicit_architecture_docs_cue",
                    }
                return {
                    "choice": "docs_routine",
                    "execution_tier": "docs_routine",
                    "thinking_hint": "high",
                    "confidence": 0.94,
                    "rationale": "explicit_routine_docs_cue",
                }
            if EXPLICIT_ROUTINE_RE.search(prompt) and not code_change:
                return {
                    "choice": "crud_fast",
                    "execution_tier": "crud_fast",
                    "thinking_hint": "medium",
                    "confidence": 0.94,
                    "rationale": "explicit_routine_code",
                }
            snowflake_join = bool(
                re.search(r"\bsnowflake\b", prompt, re.IGNORECASE)
                and re.search(r"\bjoin(?:s|ing)?\b", prompt, re.IGNORECASE)
            )
            complex_ext = any(
                str(f).lower().endswith((".sql", ".opal", ".tf"))
                for f in changed_files
            )
            if COMPLEX_CODE_RE.search(prompt) or snowflake_join or complex_ext:
                return {
                    "choice": "complex_code",
                    "execution_tier": "complex_code",
                    "thinking_hint": "high",
                    "confidence": 0.95,
                    "rationale": "explicit_complex_domain_cue",
                }
            if ROUTINE_CODE_RE.search(prompt) and framework == "gsd" and lane == "quick":
                return {
                    "choice": "crud_fast",
                    "execution_tier": "crud_fast",
                    "thinking_hint": "medium",
                    "confidence": 0.92,
                    "rationale": "explicit_routine_quick_cue",
                }
        return None

    return None


def _calibrated_local_fallback(mode: str, cleaned: dict[str, Any]) -> dict[str, Any]:
    if mode == "ambiguous_intent":
        prompt = str(cleaned.get("prompt", ""))
        amb = detect_intent_ambiguity(prompt)
        if amb["has_conditional_negation"] or (amb["has_readonly_cue"] and not has_non_negated_mutation(prompt)):
            return {
                "choice": "answer_only",
                "intent_mode": "answer_only",
                "effort_tier_hint": "T0_INLINE",
                "should_mutate": False,
                "confidence": 0.80,
                "rationale": "Read-only or deferred-mutation cues dominate; avoid mutating until confirmed.",
            }
        if amb["has_readonly_cue"] and amb["has_mutation_cue"]:
            return {
                "choice": "hotfix_live_and_explain",
                "intent_mode": "hotfix_live_and_explain",
                "effort_tier_hint": "T1_SURGICAL",
                "should_mutate": True,
                "confidence": 0.78,
                "rationale": "Combined diagnosis and fix cues indicate surgical fix with explanation.",
            }
        return {
            "choice": "ship_pr_converge" if has_non_negated_mutation(prompt) else "answer_only",
            "intent_mode": "ship_pr_converge" if has_non_negated_mutation(prompt) else "answer_only",
            "effort_tier_hint": "T1_SURGICAL" if has_non_negated_mutation(prompt) else "T0_INLINE",
            "should_mutate": bool(has_non_negated_mutation(prompt)),
            "confidence": 0.76,
            "rationale": "Calibrated fallback classification from prompt cues.",
        }

    if mode == "deviation_cluster":
        snippet = str(cleaned.get("snippet", "") or cleaned.get("description", ""))
        history = cleaned.get("history")
        prior_hits = len(history) if isinstance(history, list) else int(cleaned.get("hit_count", 0) or 0)
        is_repeat = prior_hits >= 1 or bool(re.search(r"\b(?:again|repeat|recurring|second\s+time|multiple\s+times)\b", snippet, re.IGNORECASE))
        if _ARCH_RUNG_RE.search(snippet):
            rung = "architecture"
        elif _LINT_RUNG_RE.search(snippet):
            rung = "types_or_lint"
        elif _TEST_RUNG_RE.search(snippet):
            rung = "behavioral_test"
        else:
            rung = "judgment_prose"
        slug = _slugify(cleaned.get("mistake_class") or snippet)
        return {
            "choice": slug,
            "is_real_repeat": is_repeat,
            "mistake_class": slug,
            "impossibility_rung": rung,
            "lint_rule_idea": f"Add static check detecting {slug}",
            "structural_impossibility_idea": f"Constrain interface or gate so {slug} cannot occur",
            "confidence": 0.79,
        }

    comment = str(cleaned.get("comment", ""))
    if _FALSE_POSITIVE_REVIEW_RE.search(comment):
        return {
            "choice": "false_positive",
            "classification": "false_positive",
            "recommended_tier": "none",
            "promote_to_gate": False,
            "confidence": 0.86,
        }
    if _HARD_BUG_REVIEW_RE.search(comment):
        return {
            "choice": "valid_bug",
            "classification": "valid_bug",
            "recommended_tier": "complex_code",
            "promote_to_gate": False,
            "confidence": 0.88,
        }
    if _STRUCTURAL_LINT_REVIEW_RE.search(comment):
        return {
            "choice": "needs_structural_lint",
            "classification": "needs_structural_lint",
            "recommended_tier": "crud_fast",
            "promote_to_gate": True,
            "confidence": 0.87,
        }
    if _NITPICK_REVIEW_RE.search(comment):
        return {
            "choice": "nitpick_style",
            "classification": "nitpick_style",
            "recommended_tier": "none",
            "promote_to_gate": False,
            "confidence": 0.85,
        }
    if mode == "model_tier_routing":
        framework = str(cleaned.get("framework", "gsd")).lower()
        lane = str(cleaned.get("lane", "quick")).lower()
        if framework == "direct":
            return {
                "choice": "scouting_fast",
                "execution_tier": "scouting_fast",
                "thinking_hint": "medium",
                "confidence": 0.78,
                "rationale": "Calibrated fallback for direct read-only lookup.",
            }
        if framework == "bmad" or lane in {"epic", "phase"}:
            return {
                "choice": "complex_code",
                "execution_tier": "complex_code",
                "thinking_hint": "high",
                "confidence": 0.78,
                "rationale": "Calibrated fallback for architectural or phased work.",
            }
        return {
            "choice": "crud_fast",
            "execution_tier": "crud_fast",
            "thinking_hint": "medium",
            "confidence": 0.78,
            "rationale": "Calibrated fallback for scoped quick execution.",
        }

    return {
        "choice": "valid_bug",
        "classification": "valid_bug",
        "recommended_tier": "crud_fast",
        "promote_to_gate": False,
        "confidence": 0.76,
    }


def _require_str_field(raw: dict[str, Any], key: str, *, allow_empty: bool = False) -> str:
    val = raw.get(key)
    if not isinstance(val, str):
        raise ValueError(f"{key} must be a string")
    cleaned = val.strip()
    if not allow_empty and not cleaned:
        raise ValueError(f"{key} must be a non-empty string")
    return cleaned


def _optional_str_field(raw: dict[str, Any], key: str, default: str) -> str:
    if key not in raw or raw[key] is None:
        return default
    val = raw[key]
    if not isinstance(val, str):
        raise ValueError(f"{key} must be a string")
    cleaned = val.strip()
    return cleaned or default


def _validate_decision_schema(mode: str, raw: Any) -> dict[str, Any]:
    if not isinstance(raw, dict):
        raise ValueError("Decision response must be a JSON object")

    conf_raw = raw.get("confidence")
    if isinstance(conf_raw, bool) or not isinstance(conf_raw, (int, float)):
        raise ValueError("Decision response missing numeric confidence")
    confidence = float(conf_raw)
    if not math.isfinite(confidence) or confidence < 0.0 or confidence > 1.0:
        raise ValueError("Decision confidence must be a finite number within [0.0, 1.0]")

    if mode == "ambiguous_intent":
        intent_mode = _require_str_field(raw, "intent_mode")
        if intent_mode not in VALID_INTENT_MODES:
            raise ValueError(f"Invalid intent_mode: {intent_mode!r}")
        tier_hint = _require_str_field(raw, "effort_tier_hint")
        if tier_hint not in VALID_EFFORT_TIERS:
            raise ValueError(f"Invalid effort_tier_hint: {tier_hint!r}")
        should_mutate = raw.get("should_mutate")
        if not isinstance(should_mutate, bool):
            raise ValueError("should_mutate must be a boolean")
        rationale = _require_str_field(raw, "rationale")[:_MAX_STRING_FIELD_CHARS]
        choice = _optional_str_field(raw, "choice", intent_mode)
        if choice not in VALID_INTENT_MODES:
            raise ValueError(f"Invalid choice for ambiguous_intent: {choice!r}")
        return {
            "choice": choice,
            "intent_mode": intent_mode,
            "effort_tier_hint": tier_hint,
            "should_mutate": should_mutate,
            "confidence": round(confidence, 4),
            "rationale": rationale,
        }

    if mode == "deviation_cluster":
        is_real_repeat = raw.get("is_real_repeat")
        if not isinstance(is_real_repeat, bool):
            raise ValueError("is_real_repeat must be a boolean")
        raw_mistake = _require_str_field(raw, "mistake_class")[:_MAX_STRING_FIELD_CHARS]
        mistake_class = _slugify(raw_mistake, default="")
        if not mistake_class:
            raise ValueError("mistake_class must be a non-empty slug")
        rung = _require_str_field(raw, "impossibility_rung")
        if rung not in VALID_IMPOSSIBILITY_RUNGS:
            raise ValueError(f"Invalid impossibility_rung: {rung!r}")
        lint_idea = _require_str_field(raw, "lint_rule_idea")[:_MAX_STRING_FIELD_CHARS]
        struct_idea = _require_str_field(raw, "structural_impossibility_idea")[:_MAX_STRING_FIELD_CHARS]
        choice = _slugify(_optional_str_field(raw, "choice", mistake_class)[:_MAX_STRING_FIELD_CHARS], default="")
        if not choice:
            raise ValueError("choice must be a non-empty slug")
        return {
            "choice": choice,
            "is_real_repeat": is_real_repeat,
            "mistake_class": mistake_class,
            "impossibility_rung": rung,
            "lint_rule_idea": lint_idea,
            "structural_impossibility_idea": struct_idea,
            "confidence": round(confidence, 4),
        }

    if mode == "model_tier_routing":
        execution_tier = _require_str_field(raw, "execution_tier")
        if execution_tier not in VALID_EXECUTION_TIERS:
            raise ValueError(f"Invalid execution_tier: {execution_tier!r}")
        thinking_hint = _require_str_field(raw, "thinking_hint")
        if thinking_hint not in VALID_THINKING_HINTS:
            raise ValueError(f"Invalid thinking_hint: {thinking_hint!r}")
        rationale = _require_str_field(raw, "rationale")[:_MAX_STRING_FIELD_CHARS]
        choice = _optional_str_field(raw, "choice", execution_tier)
        if choice not in VALID_EXECUTION_TIERS:
            raise ValueError(f"Invalid choice for model_tier_routing: {choice!r}")
        return {
            "choice": choice,
            "execution_tier": execution_tier,
            "thinking_hint": thinking_hint,
            "confidence": round(confidence, 4),
            "rationale": rationale,
        }

    classification = _require_str_field(raw, "classification")
    if classification not in VALID_REVIEW_CLASSIFICATIONS:
        raise ValueError(f"Invalid classification: {classification!r}")
    rec_tier = _require_str_field(raw, "recommended_tier")
    if rec_tier not in VALID_RECOMMENDED_TIERS:
        raise ValueError(f"Invalid recommended_tier: {rec_tier!r}")
    promote = raw.get("promote_to_gate")
    if not isinstance(promote, bool):
        raise ValueError("promote_to_gate must be a boolean")
    choice = _optional_str_field(raw, "choice", classification)
    if choice not in VALID_REVIEW_CLASSIFICATIONS:
        raise ValueError(f"Invalid choice for review_comment_triage: {choice!r}")
    return {
        "choice": choice,
        "classification": classification,
        "recommended_tier": rec_tier,
        "promote_to_gate": promote,
        "confidence": round(confidence, 4),
    }


def _decision_json_schema(mode: str) -> dict[str, Any]:
    if mode == "ambiguous_intent":
        schema: dict[str, Any] = {
            "type": "object",
            "additionalProperties": False,
            "required": [
                "intent_mode",
                "effort_tier_hint",
                "should_mutate",
                "confidence",
                "rationale",
            ],
            "properties": {
                "choice": {"type": "string", "enum": sorted(VALID_INTENT_MODES)},
                "intent_mode": {"type": "string", "enum": sorted(VALID_INTENT_MODES)},
                "effort_tier_hint": {"type": "string", "enum": sorted(VALID_EFFORT_TIERS)},
                "should_mutate": {"type": "boolean"},
                "confidence": {"type": "number", "minimum": 0.0, "maximum": 1.0},
                "rationale": {"type": "string", "maxLength": _MAX_STRING_FIELD_CHARS},
            },
        }
    elif mode == "deviation_cluster":
        schema = {
            "type": "object",
            "additionalProperties": False,
            "required": [
                "is_real_repeat",
                "mistake_class",
                "impossibility_rung",
                "lint_rule_idea",
                "structural_impossibility_idea",
                "confidence",
            ],
            "properties": {
                "choice": {"type": "string", "maxLength": _MAX_STRING_FIELD_CHARS},
                "is_real_repeat": {"type": "boolean"},
                "mistake_class": {"type": "string", "maxLength": _MAX_STRING_FIELD_CHARS},
                "impossibility_rung": {"type": "string", "enum": sorted(VALID_IMPOSSIBILITY_RUNGS)},
                "lint_rule_idea": {"type": "string", "maxLength": _MAX_STRING_FIELD_CHARS},
                "structural_impossibility_idea": {"type": "string", "maxLength": _MAX_STRING_FIELD_CHARS},
                "confidence": {"type": "number", "minimum": 0.0, "maximum": 1.0},
            },
        }
    elif mode == "model_tier_routing":
        schema = {
            "type": "object",
            "additionalProperties": False,
            "required": [
                "execution_tier",
                "thinking_hint",
                "confidence",
                "rationale",
            ],
            "properties": {
                "choice": {"type": "string", "enum": sorted(VALID_EXECUTION_TIERS)},
                "execution_tier": {"type": "string", "enum": sorted(VALID_EXECUTION_TIERS)},
                "thinking_hint": {"type": "string", "enum": sorted(VALID_THINKING_HINTS)},
                "confidence": {"type": "number", "minimum": 0.0, "maximum": 1.0},
                "rationale": {"type": "string", "maxLength": _MAX_STRING_FIELD_CHARS},
            },
        }
    else:
        schema = {
            "type": "object",
            "additionalProperties": False,
            "required": [
                "classification",
                "recommended_tier",
                "promote_to_gate",
                "confidence",
            ],
            "properties": {
                "choice": {"type": "string", "enum": sorted(VALID_REVIEW_CLASSIFICATIONS)},
                "classification": {"type": "string", "enum": sorted(VALID_REVIEW_CLASSIFICATIONS)},
                "recommended_tier": {"type": "string", "enum": sorted(VALID_RECOMMENDED_TIERS)},
                "promote_to_gate": {"type": "boolean"},
                "confidence": {"type": "number", "minimum": 0.0, "maximum": 1.0},
            },
        }
    return {
        "type": "json_schema",
        "json_schema": {
            "name": f"sf_decision_{mode}",
            "strict": True,
            "schema": schema,
        },
    }


def _parse_local_command(raw_cmd: str | list[str] | None) -> list[str]:
    if isinstance(raw_cmd, list):
        return [str(part) for part in raw_cmd if str(part).strip()]
    cleaned = str(raw_cmd or "").strip()
    if not cleaned:
        return []
    return shlex.split(cleaned, posix=(os.name != "nt"))


def _invoke_local_decision_command(
    *,
    argv: list[str],
    model: str,
    mode: str,
    cleaned_payload: dict[str, Any],
    max_output_tokens: int,
    timeout_seconds: float,
) -> tuple[dict[str, Any], int]:
    if not argv:
        raise ValueError("Empty local decision command")
    request_envelope = {
        "type": "sf_decision_request",
        "mode": mode,
        "model": model,
        "max_output_tokens": max_output_tokens,
        "schema": _decision_json_schema(mode),
        "state": cleaned_payload,
    }
    stdin_text = json.dumps(request_envelope, separators=(",", ":"), sort_keys=True, ensure_ascii=False, allow_nan=False)
    proc = subprocess.run(
        argv,
        input=stdin_text,
        capture_output=True,
        text=True,
        timeout=timeout_seconds,
        check=False,
    )
    if proc.returncode != 0:
        raise ValueError(f"local_command_exit_{proc.returncode}")
    out_raw = (proc.stdout or "").strip()
    if not out_raw:
        raise ValueError("Empty stdout from local decision command")
    parsed_out = json.loads(out_raw)
    if not isinstance(parsed_out, dict):
        raise ValueError("Local decision output root must be a JSON object")
    tokens_used = 0
    raw_tok = parsed_out.get("_tokens_used")
    if isinstance(raw_tok, (int, float)) and not isinstance(raw_tok, bool) and math.isfinite(float(raw_tok)):
        tokens_used = max(0, int(raw_tok))
    inner = parsed_out.get("decision") if isinstance(parsed_out.get("decision"), dict) else parsed_out
    return inner, tokens_used


def invoke_decision_backend(
    mode: str,
    cleaned_payload: dict[str, Any],
    serialized_payload: str,
    *,
    config_path: str | Path | None = None,
    model_fn: Callable[[str, dict[str, Any], dict[str, Any]], Any] | None = None,
) -> dict[str, Any]:
    validated_mode = _validate_mode(mode)
    cfg = _decision_cfg(config_path)
    default_model = str(cfg.get("default_model", DEFAULT_DECISION_MODEL_CONFIG["default_model"]))
    fallback_model = str(cfg.get("fallback_model", DEFAULT_DECISION_MODEL_CONFIG["fallback_model"]))
    max_output_tokens = int(cfg["max_output_tokens"])
    timeout_seconds = float(cfg["timeout_seconds"])

    if not bool(cfg.get("enabled", True)):
        fallback_decision = _validate_decision_schema(
            validated_mode,
            _calibrated_local_fallback(validated_mode, cleaned_payload),
        )
        return {
            "backend": "calibrated_local_fallback",
            "model": "local_disabled",
            "model_invoked": False,
            "tokens_used": 0,
            "decision": fallback_decision,
            "fallback_reason": "decision_model_disabled",
        }

    if model_fn is not None:
        try:
            call_meta = {
                "model": default_model,
                "fallback_model": fallback_model,
                "max_output_tokens": max_output_tokens,
                "max_input_chars": int(cfg["max_input_chars"]),
                "serialized_payload": serialized_payload,
                "response_schema": _decision_json_schema(validated_mode),
            }
            raw_out = model_fn(validated_mode, cleaned_payload, call_meta)
            tokens_used = 0
            if isinstance(raw_out, str):
                raw_obj = json.loads(raw_out)
            elif isinstance(raw_out, dict):
                raw_tok = raw_out.get("_tokens_used", 0)
                if isinstance(raw_tok, (int, float)) and not isinstance(raw_tok, bool) and math.isfinite(float(raw_tok)):
                    tokens_used = max(0, int(raw_tok))
                raw_obj = raw_out
            else:
                raise ValueError("model_fn returned unsupported type")
            validated = _validate_decision_schema(validated_mode, raw_obj)
            return {
                "backend": "callable_injection",
                "model": default_model,
                "model_invoked": True,
                "tokens_used": tokens_used,
                "decision": validated,
                "fallback_reason": None,
            }
        except Exception as exc:
            fallback_decision = _validate_decision_schema(
                validated_mode,
                _calibrated_local_fallback(validated_mode, cleaned_payload),
            )
            return {
                "backend": "calibrated_local_fallback",
                "model": fallback_model,
                "model_invoked": True,
                "tokens_used": 0,
                "decision": fallback_decision,
                "fallback_reason": f"callable_error:{type(exc).__name__}",
            }

    local_cmd_raw = os.environ.get("SF_DECISION_LOCAL_CMD") or cfg.get("local_command") or ""
    local_argv = _parse_local_command(local_cmd_raw)
    if local_argv:
        last_error: str | None = None
        for model_name in (default_model, fallback_model):
            try:
                raw_obj, tokens_used = _invoke_local_decision_command(
                    argv=local_argv,
                    model=model_name,
                    mode=validated_mode,
                    cleaned_payload=cleaned_payload,
                    max_output_tokens=max_output_tokens,
                    timeout_seconds=timeout_seconds,
                )
                validated = _validate_decision_schema(validated_mode, raw_obj)
                return {
                    "backend": "local_command_stdio",
                    "model": model_name,
                    "model_invoked": True,
                    "tokens_used": tokens_used,
                    "decision": validated,
                    "fallback_reason": None,
                }
            except (subprocess.SubprocessError, OSError, json.JSONDecodeError, ValueError, TypeError, KeyError) as exc:
                last_error = f"local_command_error:{type(exc).__name__}"
        fallback_decision = _validate_decision_schema(
            validated_mode,
            _calibrated_local_fallback(validated_mode, cleaned_payload),
        )
        return {
            "backend": "calibrated_local_fallback",
            "model": fallback_model,
            "model_invoked": True,
            "tokens_used": 0,
            "decision": fallback_decision,
            "fallback_reason": last_error or "local_command_failed",
        }

    fallback_decision = _validate_decision_schema(
        validated_mode,
        _calibrated_local_fallback(validated_mode, cleaned_payload),
    )
    return {
        "backend": "calibrated_local_fallback",
        "model": "local_calibrated",
        "model_invoked": False,
        "tokens_used": 0,
        "decision": fallback_decision,
        "fallback_reason": "no_local_decision_runner_configured",
    }


def run_decision_triage(
    mode: str,
    payload: dict[str, Any],
    *,
    config_path: str | Path | None = None,
    model_fn: Callable[[str, dict[str, Any], dict[str, Any]], Any] | None = None,
    force_escalate: bool = False,
) -> dict[str, Any]:
    validated_mode = _validate_mode(mode)
    if not isinstance(payload, dict):
        raise ValueError("payload must be a dictionary")

    cfg = _decision_cfg(config_path)
    max_input_chars = int(cfg["max_input_chars"])
    max_output_tokens = int(cfg["max_output_tokens"])
    mode_thresholds = cfg.get("mode_thresholds") or {}
    confidence_threshold = float(mode_thresholds.get(validated_mode, cfg["confidence_threshold"]))

    cleaned_payload, serialized_payload, redactions, truncated = sanitize_and_cap_payload(
        payload,
        max_input_chars=max_input_chars,
    )

    if not force_escalate:
        fast = _deterministic_fast_path(validated_mode, cleaned_payload)
        if fast is not None:
            validated_fast = _validate_decision_schema(validated_mode, fast)
            return {
                "ok": True,
                "mode": validated_mode,
                "deterministic_fast_path": True,
                "model_invoked": False,
                "backend": "deterministic_rules",
                "model": None,
                "tokens_used": 0,
                "redactions": redactions,
                "payload_truncated": truncated,
                "payload_chars": len(serialized_payload),
                "max_input_chars": max_input_chars,
                "max_output_tokens": max_output_tokens,
                "confidence_threshold": confidence_threshold,
                "meets_confidence_threshold": validated_fast["confidence"] >= confidence_threshold,
                "fallback_reason": None,
                "decision": validated_fast,
            }

    backend_res = invoke_decision_backend(
        validated_mode,
        cleaned_payload,
        serialized_payload,
        config_path=config_path,
        model_fn=model_fn,
    )
    decision = backend_res["decision"]
    return {
        "ok": True,
        "mode": validated_mode,
        "deterministic_fast_path": False,
        "model_invoked": bool(backend_res["model_invoked"]),
        "backend": backend_res["backend"],
        "model": backend_res["model"],
        "tokens_used": int(backend_res["tokens_used"]),
        "redactions": redactions,
        "payload_truncated": truncated,
        "payload_chars": len(serialized_payload),
        "max_input_chars": max_input_chars,
        "max_output_tokens": max_output_tokens,
        "confidence_threshold": confidence_threshold,
        "meets_confidence_threshold": decision["confidence"] >= confidence_threshold,
        "fallback_reason": backend_res["fallback_reason"],
        "decision": decision,
    }
