from __future__ import annotations

import json
import os
import re
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from sf_gates.common import HOME_DIR, load_config, resolve_harness_home

SLUG_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,79}$")
EXPLICIT_DOD_CUE_RE = re.compile(
    r"(?:\b(?:definition\s+of\s+done|dod|done\s+when|acceptance\s+criteria|must\s+pass|verify\s+with|pytest|sf-gates|zero-comments|pii-phi)\b"
    r"|(?:^|\n)\s*(?:[-*]|\d+\.)\s+\S+"
    r"|\bwhen\b.+\bshall\b)",
    re.IGNORECASE | re.DOTALL,
)
DOD_HEADING_PREFIX_RE = re.compile(
    r"^\s*(?:definition\s+of\s+done|dod|done\s+when|acceptance\s+criteria)\s*[:\-]\s*",
    re.IGNORECASE,
)
CONCRETE_OUTCOME_RE = re.compile(
    r"(?:\b(?:pytest|unittest|test_\w+|sf-gates\s+(?:zero-comments|pii-phi|static-suite|sql-contract|opal-contract|harness-audit|preflight)|"
    r"zero-comments|pii-phi|static-suite|sql-contract|opal-contract)\b"
    r"|\bexit\s+code\s*\d+\b"
    r"|\b\d+\s+(?:comments|errors|findings|failures|violations|tests|passed|bytes|ms|s)\b"
    r"|\bhttp\s+\d{3}\b"
    r"|\bstatus\s*=\s*\S+"
    r"|\b(?:returns?|raises?|rejects?|forbids?|blocks?|accepts?|emits?|writes?|persists?|asserts?|updates?|enforces?|validates?)\s+\S+)"
    r"|\bmust\s+(?:pass|return|raise|reject|forbid|block|emit|write|persist|include|exclude|remain|stay|complete|validate|enforce)\s+\S+",
    re.IGNORECASE,
)
VAGUE_ONLY_RE = re.compile(
    r"(?:\b(?:make\s+(?:it|things|this)\s+(?:better|good|clean|fast|faster|nice|nicer|smoother|work)|"
    r"clean\s+(?:it|things|this)\s+up|fix\s+(?:things|stuff|loops|issues)|"
    r"improve\s+(?:it|performance|things|quality|ux)|whatever\s+makes\s+sense|as\s+needed|tbd|vague|not\s+sure|"
    r"something\s+good|figure\s+it\s+out|feel\s+smoother|more\s+intuitive|(?:a\s+)?nicer\s+\w+)\b)",
    re.IGNORECASE,
)
PLACEHOLDER_CRITERION_RE = re.compile(
    r"^(?:refine\s+goal\s*\(|deliver\s+concrete,\s+testable\s+outcome\s+for:)",
    re.IGNORECASE,
)


def _utc_now() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def _atomic_write_json(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.parent / f"{path.name}.{os.getpid()}.{uuid.uuid4().hex[:8]}.tmp"
    tmp.write_text(json.dumps(payload, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    tmp.replace(path)


def _dod_limits(cfg: dict[str, Any]) -> tuple[int, int]:
    review_cfg = cfg.get("code_review", {})
    max_local_raw = review_cfg.get("max_local_review_rounds", 2)
    max_rework_raw = review_cfg.get("max_rework_rounds", 3)
    if isinstance(max_local_raw, bool) or not isinstance(max_local_raw, int) or max_local_raw < 1 or max_local_raw > 2:
        raise ValueError(f"Invalid code_review.max_local_review_rounds (must be 1..2): {max_local_raw!r}")
    if isinstance(max_rework_raw, bool) or not isinstance(max_rework_raw, int) or max_rework_raw < 0:
        raise ValueError(f"Invalid code_review.max_rework_rounds: {max_rework_raw!r}")
    return max_local_raw, max_rework_raw


def _split_criteria(text: str) -> list[str]:
    stripped = DOD_HEADING_PREFIX_RE.sub("", text.strip())
    raw_lines = [ln.strip() for ln in stripped.splitlines() if ln.strip()]
    bullet_items: list[str] = []
    for ln in raw_lines:
        cleaned = re.sub(r"^(?:[-*]|\d+[.)])\s+", "", ln).strip()
        if cleaned and cleaned != ln:
            bullet_items.append(cleaned)
    if bullet_items:
        return bullet_items[:8]
    parts = [
        DOD_HEADING_PREFIX_RE.sub("", seg.strip(" .;:-")).strip()
        for seg in re.split(r"[;\n]+|(?:\.\s+)", stripped)
        if DOD_HEADING_PREFIX_RE.sub("", seg.strip(" .;:-")).strip()
    ]
    return parts[:8]


def is_concrete_criterion(item: str) -> bool:
    cleaned = DOD_HEADING_PREFIX_RE.sub("", item.strip()).strip(" .;:-")
    if len(cleaned) < 10 or len(cleaned.split()) < 2:
        return False
    if PLACEHOLDER_CRITERION_RE.search(cleaned):
        return False
    if VAGUE_ONLY_RE.search(cleaned):
        return False
    return CONCRETE_OUTCOME_RE.search(cleaned) is not None


def has_concrete_criteria_list(items: list[str]) -> bool:
    clean_items = [str(c).strip() for c in items if str(c).strip()]
    if not clean_items:
        return False
    return all(is_concrete_criterion(c) for c in clean_items)


def _default_verification_commands(*, is_readonly: bool, max_local: int = 2) -> list[str]:
    if is_readonly:
        return ["read-only evidence verification against cited files/commands"]
    return [
        "sf-gates zero-comments",
        "sf-gates pii-phi",
        "sf-gates static-suite",
        f"fresh read-only independent code review (max_local_review_rounds={max_local})",
    ]


def evaluate_dod(
    *,
    prompt: str = "",
    dod_text: str | None = None,
    criteria: list[str] | None = None,
    verification_commands: list[str] | None = None,
    is_readonly: bool = False,
    lock_refined: bool = False,
    config_path: str | Path | None = None,
) -> dict[str, Any]:
    cfg = load_config(config_path)
    max_local, max_rework = _dod_limits(cfg)
    dod_cfg = cfg.get("definition_of_done", {})
    explicit_lock = bool(dod_cfg.get("explicit_lock_immediately", True))
    vague_needs_refinement = bool(dod_cfg.get("vague_requires_refinement", True))

    clean_criteria = [str(c).strip() for c in (criteria or []) if str(c).strip()]
    clean_cmds = [str(c).strip() for c in (verification_commands or []) if str(c).strip()]
    raw = (dod_text if dod_text is not None else "").strip()

    if clean_criteria:
        if has_concrete_criteria_list(clean_criteria):
            source = "refined" if lock_refined else "explicit"
            status = "locked" if (explicit_lock or lock_refined) else "ready"
            final_criteria = clean_criteria[:8]
        else:
            source = "vague"
            status = "needs_refinement" if vague_needs_refinement else "ready"
            final_criteria = clean_criteria[:8]
    elif raw:
        candidate_items = _split_criteria(raw)
        if has_concrete_criteria_list(candidate_items):
            source = "refined" if lock_refined else "explicit"
            status = "locked" if (explicit_lock or lock_refined) else "ready"
            final_criteria = candidate_items[:8]
        else:
            source = "vague"
            status = "needs_refinement" if vague_needs_refinement else "ready"
            final_criteria = [
                f"Refine goal ({raw[:120]}) into concrete, testable acceptance criteria before mutating files",
                "Pass deterministic gates and bounded review within configured round caps",
            ]
    else:
        combined = prompt.strip()
        cue_tail_match = re.search(
            r"\b(?:definition\s+of\s+done|dod|done\s+when|acceptance\s+criteria)\s*[:\-]\s*(.+)$",
            combined,
            re.IGNORECASE | re.DOTALL,
        )
        prompt_dod_slice = cue_tail_match.group(1).strip() if cue_tail_match else combined
        candidate_prompt_items = _split_criteria(prompt_dod_slice) if EXPLICIT_DOD_CUE_RE.search(combined) else []
        if candidate_prompt_items and has_concrete_criteria_list(candidate_prompt_items):
            source = "explicit"
            status = "locked" if explicit_lock else "ready"
            final_criteria = candidate_prompt_items[:8]
            raw = combined[:240]
        elif is_readonly:
            source = "explicit"
            status = "locked"
            final_criteria = ["Answer read-only query directly with concrete local evidence and zero file mutations (`status=readonly`)"]
            raw = combined[:240]
        else:
            source = "vague"
            status = "needs_refinement" if vague_needs_refinement else "ready"
            snippet = combined[:120] if combined else "unspecified task"
            final_criteria = [
                f"Deliver concrete, testable outcome for: {snippet}",
                "Pass deterministic sf-gates (zero-comments, pii-phi, static-suite) and native tests",
                f"Complete independent read-only review within max_local_review_rounds={max_local}",
            ]
            raw = combined[:240]

    if not clean_cmds:
        clean_cmds = _default_verification_commands(is_readonly=is_readonly, max_local=max_local)

    return {
        "ok": True,
        "source": source,
        "status": status,
        "needs_refinement": status == "needs_refinement",
        "raw_dod": raw[:300],
        "criteria": final_criteria[:8],
        "verification_commands": clean_cmds[:6],
        "max_local_review_rounds": max_local,
        "max_rework_rounds": max_rework,
    }


def resolve_or_persist_dod(
    *,
    prompt: str = "",
    dod_text: str | None = None,
    criteria: list[str] | None = None,
    verification_commands: list[str] | None = None,
    task_id: str | None = None,
    is_readonly: bool = False,
    lock: bool = False,
    config_path: str | Path | None = None,
) -> dict[str, Any]:
    cfg = load_config(config_path)
    evaluated = evaluate_dod(
        prompt=prompt,
        dod_text=dod_text,
        criteria=criteria,
        verification_commands=verification_commands,
        is_readonly=is_readonly,
        lock_refined=lock,
        config_path=config_path,
    )
    if lock and evaluated["status"] != "locked":
        return {
            "ok": False,
            "error": "Cannot lock vague or placeholder Definition of Done; supply concrete, testable --criterion or --dod items first",
            **{k: v for k, v in evaluated.items() if k != "ok"},
        }
    if task_id is not None:
        clean_id = task_id.strip().lower()
        if not SLUG_RE.fullmatch(clean_id):
            return {
                "ok": False,
                "error": "Invalid task_id: must match ^[a-z0-9][a-z0-9_-]{0,79}$",
            }
        dod_root_raw = cfg.get("definition_of_done", {}).get("dod_root", str(resolve_harness_home() / "dod"))
        dod_root = Path(str(dod_root_raw)).expanduser().resolve()
        dod_path = (dod_root / f"{clean_id}.json").resolve()
        if dod_path.parent != dod_root:
            return {"ok": False, "error": "Resolved task_id path escapes dod_root"}
        record = {
            "schema_version": 1,
            "task_id": clean_id,
            "updated_at": _utc_now(),
            **{k: v for k, v in evaluated.items() if k != "ok"},
        }
        _atomic_write_json(dod_path, record)
        evaluated["task_id"] = clean_id
        evaluated["dod_file"] = str(dod_path)
    return evaluated
