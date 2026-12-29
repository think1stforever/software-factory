from __future__ import annotations

import json
import os
import re
from pathlib import Path
from typing import Any

import yaml

from sf_gates.common import HOME_DIR, load_config, resolve_harness_home
from sf_gates.model_policy import forbidden_model_ids, model_id
from sf_gates.preflight import validate_pr_copilot_convergence_policy

DEFAULT_SF_HARNESS_HOME = HOME_DIR / ".harness" / "agent"
DEFAULT_BUNDLED_SKILLS_DIR = HOME_DIR / ".local" / "share" / "agent-harness" / "skills"
RETIRED_MODEL_RE = re.compile(r"\b(gpt-6\.1-sol|gpt-5\.6-luna|gpt-6-astra|claude-haiku-5\.5)\b", re.IGNORECASE)
FORBIDDING_LINE_RE = re.compile(
    r"\b(?:never|forbid(?:den|s|ding)?|retired|avoid(?:s|ed|ing)?|traps?|ban(?:s|ned|ning)?|do\s+\**not|don['’]t)\b",
    re.IGNORECASE,
)
LUNA_MODEL_RE = re.compile(r"\bgpt-6[- ]luna\b", re.IGNORECASE)
AGENT_MODEL_CUE_RE = re.compile(
    r"\b(?:agentic|agents?|workers?|reviewers?|implement(?:ation|er)?|routing|delegate|spawn|"
    r"use|recommend(?:ed|ation)?|preferred|selectors?|allowed|default)\b",
    re.IGNORECASE,
)
HISTORICAL_POC_RE = re.compile(
    r"\b(?:poc|proof of concept|historically|historical (?:use|note|reference|record|example)|"
    r"retrospective|previously|formerly|static (?:transcript )?scoring)\b|\bhistorical:",
    re.IGNORECASE,
)
CARBON_IMPL_CONTRADICTION_RE = re.compile(
    r"\bgemini-4-carbon\b[^\n]*(?:fix|implement|pr review|architectural changes)",
    re.IGNORECASE,
)
REPO_COMMENT_CONFLICT_RE = re.compile(
    r"(TODO\(AB#|eslint-disable|@ts-expect-error|//nolint|#\s*noqa)",
    re.IGNORECASE,
)
SKILL_XML_WRAPPER_BYTES = 160
EPHEMERAL_SCAR_RE = re.compile(
    r"(?:\bsub-[0-9a-f]{8}\b|/(?:tmp/sf-(?!wt-\.\.\.)[A-Za-z0-9_-]{3,}(?:\.[A-Za-z0-9_-]+)*|var/folders/[A-Za-z0-9_./-]+))",
    re.IGNORECASE,
)
FILE_LINE_SCAR_RE = re.compile(r"\b[A-Za-z0-9_.-]+\.py:\d{2,5}\b")
NARROW_BUG_PHRASE_RE = re.compile(
    r"(?:\bworkaround for bug\b|\bhotfix for commit\b|\bon line \d+\b)",
    re.IGNORECASE,
)
SHA40_RE = re.compile(r"\b[0-9a-f]{40}\b")
POTETO_PROMOTION_LADDER = [
    "api_or_type_refactor",
    "deterministic_sf_gate",
    "on_demand_skill_reference",
    "turn0_memory_last_resort",
]
MAX_TURN0_BYTES = 24000


def _retired_model_hits(source: str, text: str, *, check_luna: bool = False) -> list[dict[str, str]]:
    hits = []
    for line in text.splitlines():
        if FORBIDDING_LINE_RE.search(line):
            continue
        hits.extend({"file": source, "selector": match.group(1)} for match in RETIRED_MODEL_RE.finditer(line))
        if check_luna and AGENT_MODEL_CUE_RE.search(line) and not HISTORICAL_POC_RE.search(line):
            hits.extend({"file": source, "selector": match.group()} for match in LUNA_MODEL_RE.finditer(line))
    return hits


def _forbidden_allowlist_errors(cfg: dict[str, Any]) -> list[str]:
    model_cfg = cfg.get("model_routing", {})
    review_cfg = cfg.get("code_review", {})
    forbidden = forbidden_model_ids(model_cfg)
    allowlists = (
        ("model_routing.allowed_workers", model_cfg.get("allowed_workers", [])),
        ("code_review.allowed_reviewers", review_cfg.get("allowed_reviewers", [])),
    )
    selectors = [(path, entry.get("model", "")) for path, entries in allowlists for entry in entries]
    selectors.extend(
        (f"model_routing.tiers.{tier}.{field}", entry.get(field, ""))
        for tier, entry in model_cfg.get("tiers", {}).items()
        for field in ("model", "alt_model")
    )
    selectors.extend(
        (f"code_review.{field}", review_cfg.get(field, ""))
        for field in ("default_reviewer_model", "pre_merge_pr_reviewer_model", "cross_family_pr_reviewer_model")
    )
    selectors.extend(
        (f"code_review.overrides_by_domain.{domain}.model", entry.get("model", ""))
        for domain, entry in review_cfg.get("overrides_by_domain", {}).items()
    )
    return [f"{path} contains forbidden model: {selector}" for path, selector in selectors if model_id(selector) in forbidden]


def _tokenize_words(text: str) -> set[str]:
    return {w for w in re.findall(r"[a-z0-9_]{4,}", text.lower())}


def _jaccard(a: set[str], b: set[str]) -> float:
    if not a or not b:
        return 0.0
    return len(a & b) / len(a | b)


def _parse_skill_frontmatter(skill_md: Path, text: str) -> tuple[str, str, bool]:
    name = skill_md.parent.name
    description = ""
    disable_model_invocation = False
    if text.startswith("---\n"):
        end_idx = text.find("\n---", 4)
        if end_idx != -1:
            try:
                fm = yaml.safe_load(text[4:end_idx])
                if isinstance(fm, dict):
                    name = str(fm.get("name", name))
                    description = str(fm.get("description", ""))
                    disable_model_invocation = bool(fm.get("disable-model-invocation", False))
            except Exception:
                pass
    return name, description, disable_model_invocation


def _load_disabled_skill_rules(harness_home: Path) -> tuple[set[str], set[str]]:
    disabled_names: set[str] = set()
    disabled_bundled: set[str] = set()
    settings_path = harness_home / "settings.json"
    if not settings_path.exists():
        return disabled_names, disabled_bundled
    try:
        data = json.loads(settings_path.read_text(encoding="utf-8"))
    except Exception:
        return disabled_names, disabled_bundled
    if not isinstance(data, dict):
        return disabled_names, disabled_bundled
    skills_cfg = data.get("skills")
    if isinstance(skills_cfg, list):
        for item in skills_cfg:
            if isinstance(item, str) and item.startswith("-") and len(item) > 1:
                disabled_names.add(item[1:].strip())
    bundled_cfg = data.get("bundledSkills")
    if isinstance(bundled_cfg, dict):
        for key, val in bundled_cfg.items():
            if val is False:
                disabled_bundled.add(str(key))
    return disabled_names, disabled_bundled


def _skill_frontmatter_xml_bytes(skill_md: Path, name: str, description: str) -> int:
    payload = f"{name}{description}{skill_md}"
    return len(payload.encode("utf-8")) + SKILL_XML_WRAPPER_BYTES


def _load_global_memories(harness_home: Path) -> list[dict[str, Any]]:
    candidates = [
        harness_home / "harness" / "harness_state.json",
        harness_home / "harness_state.json",
    ]
    memories: list[dict[str, Any]] = []
    seen_ids: set[str] = set()
    for path in candidates:
        if not path.exists():
            continue
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except Exception:
            continue
        mem_map = data.get("entries", {}).get("memory", {})
        if isinstance(mem_map, dict):
            for mem_id, entry in mem_map.items():
                if mem_id not in seen_ids and isinstance(entry, dict):
                    seen_ids.add(mem_id)
                    memories.append(entry)
    return memories


def detect_overfitted_rules(
    entries: list[dict[str, Any]],
    skill_files: list[tuple[Path, str]] | None = None,
) -> list[dict[str, str]]:
    hits: list[dict[str, str]] = []
    for entry in entries:
        if not isinstance(entry, dict):
            continue
        scope = str(entry.get("scope", "global")).lower()
        if scope and scope != "global":
            continue
        mem_id = str(entry.get("id", "unknown"))
        mem_path = str(entry.get("path", "")).lower()
        if mem_path.startswith("projects/") and "/decisions" in mem_path:
            continue
        mem_text = f"{entry.get('title', '')}\n{entry.get('content', '')}"
        source = f"memory:{mem_id}"
        eph_match = EPHEMERAL_SCAR_RE.search(mem_text)
        if eph_match:
            hits.append(
                {
                    "source": source,
                    "signal": "ephemeral_scar",
                    "match": eph_match.group(0),
                }
            )
        line_match = FILE_LINE_SCAR_RE.search(mem_text)
        if line_match and NARROW_BUG_PHRASE_RE.search(mem_text):
            hits.append(
                {
                    "source": source,
                    "signal": "file_line_bug_scar",
                    "match": line_match.group(0),
                }
            )
        if mem_path.startswith("preferences/") or mem_path.startswith("policy/"):
            sha_match = SHA40_RE.search(mem_text)
            if sha_match:
                hits.append(
                    {
                        "source": source,
                        "signal": "commit_sha_scar",
                        "match": sha_match.group(0),
                    }
                )

    for skill_path, text in skill_files or []:
        source = str(skill_path)
        eph_match = EPHEMERAL_SCAR_RE.search(text)
        if eph_match:
            hits.append(
                {
                    "source": source,
                    "signal": "ephemeral_scar",
                    "match": eph_match.group(0),
                }
            )
        line_match = FILE_LINE_SCAR_RE.search(text)
        if line_match and NARROW_BUG_PHRASE_RE.search(text):
            hits.append(
                {
                    "source": source,
                    "signal": "file_line_bug_scar",
                    "match": line_match.group(0),
                }
            )
        sha_match = SHA40_RE.search(text)
        if sha_match:
            hits.append(
                {
                    "source": source,
                    "signal": "commit_sha_scar",
                    "match": sha_match.group(0),
                }
            )
    return hits


def run_harness_audit(
    *,
    harness_home: str | Path | None = None,
    bundled_skills_dir: str | Path | None = None,
    config_path: str | Path | None = None,
    repo_dir: str | Path | None = None,
    strict_overfitting: bool = False,
) -> dict[str, Any]:
    home = resolve_harness_home(harness_home)
    cfg_path = Path(config_path).expanduser() if config_path else (home / "sf-config.toml")
    if bundled_skills_dir is not None:
        bundled_dir: Path | None = Path(bundled_skills_dir).expanduser()
    elif harness_home is None and os.environ.get("SF_HARNESS_HOME") is None and DEFAULT_BUNDLED_SKILLS_DIR.is_dir():
        bundled_dir = DEFAULT_BUNDLED_SKILLS_DIR
    else:
        bundled_dir = None

    errors: list[str] = []
    warnings: list[str] = []

    agents_md_path = home / "AGENTS.md"
    agents_text = agents_md_path.read_text(encoding="utf-8") if agents_md_path.exists() else ""
    agents_bytes = len(agents_text.encode("utf-8"))

    cfg: dict[str, Any] = {}
    try:
        cfg = load_config(cfg_path)
        allowlist_errors = _forbidden_allowlist_errors(cfg)
        errors.extend(allowlist_errors)
        max_local = cfg.get("code_review", {}).get("max_local_review_rounds", 2)
        if isinstance(max_local, bool) or not isinstance(max_local, int) or max_local < 1 or max_local > 2:
            errors.append(f"code_review.max_local_review_rounds must be 1..2, got {max_local!r}")
            allowlist_errors.append("invalid max_local_review_rounds")
        copilot_errors = validate_pr_copilot_convergence_policy(cfg, config_path=cfg_path)
        if copilot_errors:
            errors.extend(copilot_errors)
            allowlist_errors.extend(copilot_errors)
        config_ok = cfg.get("schema_version") in (1, 3) and not allowlist_errors
    except Exception as exc:
        config_ok = False
        errors.append(f"sf-config.toml invalid: {exc}")

    skills_bytes = 0
    skills_count = 0
    inactive_skills_count = 0
    disabled_names, disabled_bundled = _load_disabled_skill_rules(home)
    retired_hits = _retired_model_hits(str(agents_md_path), agents_text, check_luna=True)
    contradictions: list[dict[str, str]] = []

    if agents_text:
        for line_no, line in enumerate(agents_text.splitlines(), 1):
            if FORBIDDING_LINE_RE.search(line):
                continue
            if CARBON_IMPL_CONTRADICTION_RE.search(line):
                contradictions.append(
                    {
                        "file": str(agents_md_path),
                        "line": str(line_no),
                        "issue": "gemini-4-carbon permitted in implementation/review rule",
                    }
                )

    skill_roots: list[Path] = []
    if bundled_dir is not None and bundled_dir.exists():
        skill_roots.append(bundled_dir)
    user_skills_dir = home / "skills"
    if user_skills_dir.exists():
        skill_roots.append(user_skills_dir)

    seen_skill_names: set[str] = set()
    scanned_skill_files: list[tuple[Path, str]] = []
    for is_bundled, sroot in [(sroot == bundled_dir, sroot) for sroot in skill_roots]:
        for skill_md in sorted(sroot.glob("*/SKILL.md")):
            text = skill_md.read_text(encoding="utf-8")
            scanned_skill_files.append((skill_md, text))
            retired_hits.extend(_retired_model_hits(str(skill_md), text, check_luna=True))
            dir_name = skill_md.parent.name
            if dir_name in seen_skill_names:
                continue
            seen_skill_names.add(dir_name)
            parsed_name, description, disable_model_invocation = _parse_skill_frontmatter(skill_md, text)
            is_disabled = (
                disable_model_invocation
                or dir_name in disabled_names
                or parsed_name in disabled_names
                or (is_bundled and (dir_name in disabled_bundled or parsed_name in disabled_bundled))
            )
            if is_disabled:
                inactive_skills_count += 1
                continue
            skills_count += 1
            skills_bytes += _skill_frontmatter_xml_bytes(skill_md, parsed_name, description)

    memories = _load_global_memories(home)
    agents_tokens = _tokenize_words(agents_text)
    intentional_preference_memories: list[str] = []
    redundant_duplicate_memories: list[str] = []
    mem_token_pairs: list[tuple[str, set[str]]] = []

    for entry in memories:
        mem_id = str(entry.get("id", "unknown"))
        mem_path = str(entry.get("path", "")).lower()
        mem_text = f"{entry.get('title', '')}\n{entry.get('content', '')}"
        mem_tokens = _tokenize_words(mem_text)
        mem_token_pairs.append((mem_id, mem_tokens))
        overlap = len(mem_tokens & agents_tokens) / len(mem_tokens) if mem_tokens else 0.0
        if overlap >= 0.45 or _jaccard(mem_tokens, agents_tokens) >= 0.12:
            if mem_path.startswith("preferences/"):
                intentional_preference_memories.append(mem_id)
            else:
                redundant_duplicate_memories.append(mem_id)
        retired_hits.extend(_retired_model_hits(f"memory:{mem_id}", mem_text, check_luna=True))

    for idx_a in range(len(mem_token_pairs)):
        id_a, tok_a = mem_token_pairs[idx_a]
        for idx_b in range(idx_a + 1, len(mem_token_pairs)):
            id_b, tok_b = mem_token_pairs[idx_b]
            if _jaccard(tok_a, tok_b) >= 0.45:
                if id_b not in redundant_duplicate_memories:
                    redundant_duplicate_memories.append(id_b)

    repo_conflicts: list[dict[str, str]] = []
    if repo_dir is not None:
        repo_agents = Path(repo_dir).expanduser() / "AGENTS.md"
        if repo_agents.exists():
            repo_text = repo_agents.read_text(encoding="utf-8")
            if repo_agents.resolve() != agents_md_path.resolve():
                retired_hits.extend(_retired_model_hits(str(repo_agents), repo_text, check_luna=True))
            for line_no, line in enumerate(repo_text.splitlines(), 1):
                low = line.lower()
                if any(ban in low for ban in ("never", "forbid", "ban", "0 comments", "zero comments")):
                    continue
                m = REPO_COMMENT_CONFLICT_RE.search(line)
                if m:
                    repo_conflicts.append(
                        {
                            "file": str(repo_agents),
                            "line": str(line_no),
                            "match": m.group(1),
                        }
                    )

    turn0_bytes = agents_bytes + skills_bytes
    turn0_est_tokens = turn0_bytes // 4
    if turn0_bytes > MAX_TURN0_BYTES:
        warnings.append(f"Turn-0 prompt bytes ({turn0_bytes}) exceeds budget ({MAX_TURN0_BYTES})")

    if retired_hits:
        errors.append(f"Found {len(retired_hits)} retired model selector reference(s)")
    if contradictions:
        errors.append(f"Found {len(contradictions)} policy contradiction(s)")
    if repo_conflicts:
        errors.append(f"Found {len(repo_conflicts)} repo AGENTS.md zero-comment conflict(s)")
    if redundant_duplicate_memories:
        warnings.append(
            f"Found {len(redundant_duplicate_memories)} redundant duplicate global memory(ies)"
        )

    overfitted_hits = detect_overfitted_rules(memories, scanned_skill_files)
    hygiene_cfg = cfg.get("harness_hygiene", {}) if isinstance(cfg, dict) else {}
    strict_from_cfg = bool(hygiene_cfg.get("strict_anti_overfitting", False)) if isinstance(hygiene_cfg, dict) else False
    if overfitted_hits:
        warnings.append(f"Found {len(overfitted_hits)} potentially overfitted rule(s)")
        if strict_overfitting or strict_from_cfg:
            errors.append(f"Found {len(overfitted_hits)} overfitted rule(s) in strict mode")

    return {
        "ok": len(errors) == 0,
        "config_ok": config_ok,
        "turn0_budget": {
            "agents_md_bytes": agents_bytes,
            "skills_count": skills_count,
            "inactive_skills_count": inactive_skills_count,
            "skills_bytes": skills_bytes,
            "total_bytes": turn0_bytes,
            "est_tokens": turn0_est_tokens,
        },
        "global_memory_count": len(memories),
        "intentional_preference_memories": intentional_preference_memories[:15],
        "duplicate_memories": redundant_duplicate_memories[:15],
        "retired_model_hits": retired_hits[:10],
        "contradictions": contradictions[:10],
        "repo_conflicts": repo_conflicts[:10],
        "overfitted_rules": overfitted_hits[:15],
        "poteto_promotion_ladder": list(POTETO_PROMOTION_LADDER),
        "errors": errors,
        "warnings": warnings,
    }
