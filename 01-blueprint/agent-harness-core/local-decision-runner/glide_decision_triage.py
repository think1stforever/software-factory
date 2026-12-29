from __future__ import annotations

import http.client
import json
import math
import os
import re
import sys
import urllib.parse
from typing import Any

DEFAULT_URL = os.environ.get("GLIDE_DECISION_URL", "http://127.0.0.1:11435/v1/systemone")
DEFAULT_TIMEOUT = float(os.environ.get("GLIDE_DECISION_TIMEOUT", "5.5"))


def _slugify(raw: Any, default: str = "general_deviation") -> str:
    words = re.findall(r"[a-z0-9]+", str(raw or "").lower())
    if not words:
        return default
    return "_".join(words[:5])[:48]


def _clamp_prob(val: Any, default: float = 0.5) -> float:
    try:
        f = float(val)
    except (TypeError, ValueError):
        return default
    if not math.isfinite(f):
        return default
    return round(max(0.0, min(1.0, f)), 4)


def _questions_for_mode(mode: str, state: dict[str, Any] | None = None) -> dict[str, Any]:
    state = state or {}
    if mode == "ambiguous_intent":
        return {
            "intent_mode": {
                "type": "choice",
                "instructions": "Classify the user's primary operational intent.",
                "criteria": {
                    "answer_only": "Read-only investigation, question, audit, or explicit deferral such as don't change yet or report first before editing.",
                    "hotfix_live_and_explain": "Immediate targeted fix or live patch plus root-cause explanation without a full multi-file PR lifecycle.",
                    "ship_pr_converge": "Implement code changes, run tests, open or update a GitHub PR, and converge to merge.",
                    "explicit_no_framework": "User explicitly opted out of Software Factory or BMAD/GSD framework orchestration.",
                    "explicit_swarm_audit": "User explicitly requested a multi-agent parallel swarm audit across repos or modules.",
                },
            },
            "effort_tier_hint": {
                "type": "choice",
                "instructions": "Estimate effort tier from scope.",
                "criteria": {
                    "T0_INLINE": "Read-only answer or 1 file under 40 lines.",
                    "T1_SURGICAL": "Focused fix across 1 to 3 files under 150 lines.",
                    "T2_SCOPED": "Scoped feature or refactor across 4 to 10 files or 150 to 1000 lines.",
                    "T3_WAVE_EPIC": "Large multi-module wave or epic over 10 files or 1000 lines.",
                },
            },
            "should_mutate": {
                "type": "choice",
                "instructions": "Should the agent edit files or mutate state right now?",
                "criteria": {
                    "true": "User authorized immediate code or state mutation.",
                    "false": "User wants read-only analysis, confirmation first, or explicitly deferred changes.",
                },
            },
        }
    if mode == "deviation_cluster":
        return {
            "is_real_repeat": {
                "type": "choice",
                "instructions": "Is this a recurring agent deviation pattern rather than a one-off?",
                "criteria": {
                    "true": "History or hit_count >= 2 shows recurrence, or snippet explicitly notes the same mistake happened again or repeatedly.",
                    "false": "First-time isolated mistake with hit_count <= 1 and no prior recurrence evidence.",
                },
            },
            "impossibility_rung": {
                "type": "choice",
                "instructions": "Pick the highest Dune impossibility rung that permanently prevents this deviation.",
                "criteria": {
                    "architecture": "Prevent via system boundary, worktree/process isolation, single-writer ownership, IAM/network policy, or database schema lock.",
                    "types_or_lint": "Prevent via static AST lint, regex gate, mypy/type signature, forbidden-import check, comment/noqa ban, or encoding check.",
                    "behavioral_test": "Prevent via automated pytest regression, SQL/OPAL grain contract test, retry/race simulation, or integration assertion.",
                    "judgment_prose": "Cannot be mechanized in architecture, lint, or tests; requires human judgment or prose guidance.",
                },
            },
        }
    if mode == "review_comment_triage":
        return {
            "classification": {
                "type": "choice",
                "instructions": "Classify this PR review or Copilot comment.",
                "criteria": {
                    "valid_bug": "Genuine correctness, concurrency, race condition, SQL/OPAL fan-out, null dereference, infinite retry, or security bug.",
                    "false_positive": "Reviewer misread the code, missed an existing guard above, or flagged an unreachable/intentional path.",
                    "nitpick_style": "Purely cosmetic naming, formatting, variable rename, or optional style preference with no behavioral impact.",
                    "needs_structural_lint": "Recurring policy violation such as inline comment, noqa/type-ignore suppression, hardcoded secret/path, or forbidden pattern that should become a lint gate.",
                },
            },
            "recommended_tier": {
                "type": "choice",
                "instructions": "Select the execution tier needed to address this comment.",
                "criteria": {
                    "complex_code": "Concurrency, race, deadlock, SQL/OPAL grain, auth/IAM, or state-machine fix.",
                    "crud_fast": "Localized null check, bounds guard, config tweak, or straightforward lint cleanup.",
                    "none": "No code change required (false positive or cosmetic nitpick).",
                },
            },
            "promote_to_gate": {
                "type": "choice",
                "instructions": "Should this class of issue be promoted to an automated static lint gate?",
                "criteria": {
                    "true": "Static policy violation (comments, suppressions, hardcoded paths/secrets, forbidden calls) enforceable by a linter.",
                    "false": "Diff-specific logic bug, false positive, or cosmetic nitpick not suited for a static gate.",
                },
            },
        }
    if mode == "model_tier_routing":
        framework = str(state.get("framework", "gsd")).lower()
        if framework == "direct":
            tier_criteria = {
                "scouting_fast": "Single-file lookup, localized function explanation, quick status check, or targeted small read-only question.",
                "scouting_deep_cache": "Multi-session log investigation, cross-module audit, long-horizon trace comparison, or deep cache-heavy read-only synthesis.",
            }
        else:
            tier_criteria = {
                "crud_fast": "Localized helper, CLI flag, timeout/constant tweak, simple config/test edit, or straightforward single-module change.",
                "complex_code": "Subtle concurrency, race condition, lease starvation, deadlock, retry/backoff state machine, SQL/OPAL join fan-out, auth/security, or gnarly distributed logic.",
                "docs_routine": "Routine README, runbook, changelog, or operational guide update without code changes.",
                "docs_architecture": "High-level architecture blueprint, RFC, or multi-system design specification without code changes.",
            }
        return {
            "execution_tier": {
                "type": "choice",
                "instructions": "Select the right-sized execution tier for this task.",
                "criteria": tier_criteria,
            },
            "thinking_hint": {
                "type": "choice",
                "instructions": "Select thinking depth needed for this task.",
                "criteria": {
                    "medium": "Routine lookup, simple helper, flag, constant, or straightforward edit.",
                    "high": "Non-trivial debugging, concurrency/SQL fix, or thorough documentation.",
                    "xhigh": "Deep architectural blueprint or extreme concurrency/SQL correctness proof.",
                },
            },
        }
    raise ValueError(f"Unsupported mode: {mode!r}")


def _format_model_state(mode: str, state: dict[str, Any]) -> Any:
    if mode in {"ambiguous_intent", "model_tier_routing"}:
        lines: list[str] = []
        for k, v in state.items():
            if k in {"deterministic_intent_mode", "deterministic_effort_tier"}:
                continue
            if v is None:
                continue
            if isinstance(v, list):
                if not v:
                    continue
                val = ", ".join(str(x) for x in v)
            elif isinstance(v, dict):
                val = json.dumps(v, separators=(",", ":"), ensure_ascii=False)
            else:
                val = str(v)
            lines.append(f"{k}: {val}")
        return "\n".join(lines)[:2048]
    raw = json.dumps(state, separators=(",", ":"), ensure_ascii=False)
    if len(raw) <= 2048:
        return state
    return {"raw": raw[:2000]}


def _post_systemone(state: Any, questions: dict[str, Any]) -> dict[str, Any]:
    parsed = urllib.parse.urlparse(DEFAULT_URL)
    if parsed.scheme != "http" or parsed.hostname not in {"127.0.0.1", "localhost", "::1"}:
        raise ValueError("glide-decision-triage only permits loopback http URLs")
    body = json.dumps(
        {"state": state, "questions": questions},
        separators=(",", ":"),
        ensure_ascii=False,
    ).encode("utf-8")
    conn = http.client.HTTPConnection(parsed.hostname, parsed.port or 11435, timeout=DEFAULT_TIMEOUT)
    try:
        conn.request(
            "POST",
            parsed.path or "/v1/systemone",
            body=body,
            headers={"Content-Type": "application/json"},
        )
        resp = conn.getresponse()
        if resp.status != 200:
            raise ValueError(f"glide-decision-triage http status {resp.status}")
        return json.loads(resp.read().decode("utf-8"))
    finally:
        conn.close()


def _pick_choice_and_prob(answers: dict[str, Any], key: str, default_choice: str) -> tuple[str, float]:
    ans = answers.get(key)
    if not isinstance(ans, dict):
        return default_choice, 0.5
    choice = str(ans.get("choice") or default_choice).strip() or default_choice
    probs = ans.get("probabilities")
    if isinstance(probs, dict) and choice in probs:
        prob = _clamp_prob(probs[choice], 0.5)
    else:
        prob = _clamp_prob(ans.get("confidence"), 0.5)
    return choice, prob


def _build_decision(mode: str, state: dict[str, Any], answers: dict[str, Any]) -> dict[str, Any]:
    if mode == "ambiguous_intent":
        intent_mode, p_intent = _pick_choice_and_prob(answers, "intent_mode", "answer_only")
        effort_tier, _ = _pick_choice_and_prob(answers, "effort_tier_hint", "T0_INLINE")
        mutate_str, _ = _pick_choice_and_prob(answers, "should_mutate", "false")
        should_mutate = mutate_str.lower() == "true"
        if intent_mode == "answer_only":
            should_mutate = False
            effort_tier = "T0_INLINE"
        elif intent_mode in ("hotfix_live_and_explain", "ship_pr_converge"):
            should_mutate = True
            if effort_tier == "T0_INLINE" and state.get("diff_source") == "prompt_heuristic":
                effort_tier = "T1_SURGICAL"
        rationale = f"GLiDE-9B classified intent_mode={intent_mode} (p={p_intent:.2f}, mutate={should_mutate})."[:240]
        return {
            "choice": intent_mode,
            "intent_mode": intent_mode,
            "effort_tier_hint": effort_tier,
            "should_mutate": should_mutate,
            "confidence": p_intent,
            "rationale": rationale,
        }

    if mode == "deviation_cluster":
        repeat_str, p_repeat = _pick_choice_and_prob(answers, "is_real_repeat", "false")
        rung, p_rung = _pick_choice_and_prob(answers, "impossibility_rung", "types_or_lint")
        slug = _slugify(
            state.get("mistake_class") or state.get("snippet") or state.get("description"),
            default="general_deviation",
        )
        conf = _clamp_prob((p_repeat + p_rung) / 2.0, 0.5)
        return {
            "choice": slug,
            "is_real_repeat": repeat_str.lower() == "true",
            "mistake_class": slug,
            "impossibility_rung": rung,
            "lint_rule_idea": f"Add deterministic {rung} check flagging {slug}"[:240],
            "structural_impossibility_idea": f"Constrain {rung} boundary so {slug} cannot pass"[:240],
            "confidence": conf,
        }

    if mode == "model_tier_routing":
        framework = str(state.get("framework", "gsd")).lower()
        default_tier = "scouting_fast" if framework == "direct" else "crud_fast"
        execution_tier, p_tier = _pick_choice_and_prob(answers, "execution_tier", default_tier)
        thinking_hint, _ = _pick_choice_and_prob(answers, "thinking_hint", "medium")
        if framework == "direct" and execution_tier not in {"scouting_fast", "scouting_deep_cache"}:
            execution_tier = "scouting_fast"
        elif framework != "direct" and execution_tier not in {"crud_fast", "complex_code", "docs_routine", "docs_architecture"}:
            execution_tier = "crud_fast"
        if execution_tier == "docs_architecture":
            thinking_hint = "xhigh"
        elif execution_tier in {"complex_code", "docs_routine"} and thinking_hint == "medium":
            thinking_hint = "high"
        elif execution_tier in {"scouting_fast", "scouting_deep_cache"} and thinking_hint == "xhigh":
            thinking_hint = "medium"
        rationale = f"GLiDE-9B routed execution_tier={execution_tier} (p={p_tier:.2f}, thinking={thinking_hint})."[:240]
        return {
            "choice": execution_tier,
            "execution_tier": execution_tier,
            "thinking_hint": thinking_hint,
            "confidence": p_tier,
            "rationale": rationale,
        }

    classification, p_cls = _pick_choice_and_prob(answers, "classification", "valid_bug")
    rec_tier, _ = _pick_choice_and_prob(answers, "recommended_tier", "crud_fast")
    promote_str, _ = _pick_choice_and_prob(answers, "promote_to_gate", "false")
    if classification in ("false_positive", "nitpick_style"):
        rec_tier = "none"
    promote_to_gate = promote_str.lower() == "true" or classification == "needs_structural_lint"
    return {
        "choice": classification,
        "classification": classification,
        "recommended_tier": rec_tier,
        "promote_to_gate": promote_to_gate,
        "confidence": p_cls,
    }


def main() -> int:
    raw = sys.stdin.read().strip()
    if not raw:
        return 1
    req = json.loads(raw)
    if not isinstance(req, dict):
        return 1
    mode = str(req.get("mode") or "").strip()
    state = req.get("state")
    if not isinstance(state, dict):
        state = {"raw": str(state or "")}
    questions = _questions_for_mode(mode, state)
    model_state = _format_model_state(mode, state)
    resp = _post_systemone(model_state, questions)
    answers = resp.get("answers")
    if not isinstance(answers, dict):
        return 1
    decision = _build_decision(mode, state, answers)
    out = {"decision": decision, "_tokens_used": 0}
    sys.stdout.write(json.dumps(out, separators=(",", ":"), ensure_ascii=False) + "\n")
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except (http.client.HTTPException, OSError, TimeoutError, ValueError, KeyError, json.JSONDecodeError) as exc:
        sys.stderr.write(f"glide-decision-triage error: {exc}\n")
        raise SystemExit(1)
