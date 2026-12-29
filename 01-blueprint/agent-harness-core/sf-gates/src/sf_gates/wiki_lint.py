from __future__ import annotations

import re
from datetime import date, datetime
from pathlib import Path
from typing import Any

import yaml

MD_LINK_RE = re.compile(r"!?\[[^\]]*\]\(([^)\s]+)(?:\s+\"[^\"]*\")?\)")
AB_LINK_RE = re.compile(r"\bAB#\d+\b")
HEADING_LINE_RE = re.compile(r"^#{1,6}\s+(.+)$")
FENCE_RE = re.compile(r"^\s*(`{3,}|~{3,})")
PLACEHOLDER_RE = re.compile(
    r"^(?:REPLACE_WITH_[A-Z0-9_]+|TBD|TODO|UNKNOWN|N/A|NONE|PLACEHOLDER)$",
    re.IGNORECASE,
)
METADATA_CHECK_FIELDS = (
    "owner",
    "authoritative_record",
    "technical_owner",
    "business_owner",
    "support_owner",
)
RUNBOOK_HINTS = ("runbook", "procedure", "playbook", "sop")


def _strip_fenced_code_blocks(text: str) -> str:
    kept: list[str] = []
    in_fence = False
    fence_char = ""
    fence_len = 0
    for line in text.splitlines():
        m = FENCE_RE.match(line)
        if m:
            marker = m.group(1)
            if not in_fence:
                in_fence = True
                fence_char = marker[0]
                fence_len = len(marker)
                continue
            if marker[0] == fence_char and len(marker) >= fence_len and line.strip() == marker:
                in_fence = False
                fence_char = ""
                fence_len = 0
                continue
        if not in_fence:
            kept.append(line)
    return "\n".join(kept)


def _slugify_heading(heading: str) -> str:
    text = heading.strip().lower()
    text = re.sub(r"`([^`]*)`", r"\1", text)
    text = re.sub(r"\[([^\]]+)\]\([^)]*\)", r"\1", text)
    text = re.sub(r"[^\w\s-]", "", text, flags=re.UNICODE)
    text = text.strip()
    return re.sub(r"\s+", "-", text)


def _extract_frontmatter(text: str) -> tuple[dict[str, Any] | None, str, str | None]:
    if not text.startswith("---\n"):
        return None, text, None
    end_idx = text.find("\n---", 4)
    if end_idx == -1:
        return None, text, "Unterminated YAML frontmatter"
    fm_raw = text[4:end_idx]
    body = text[end_idx + 4 :]
    try:
        parsed = yaml.safe_load(fm_raw)
        if parsed is None:
            parsed = {}
        if not isinstance(parsed, dict):
            return None, body, "Frontmatter must parse to a YAML mapping"
        return parsed, body, None
    except Exception as exc:
        return None, body, f"Invalid YAML frontmatter: {exc}"


def _collect_headings(md_file: Path) -> set[str]:
    raw_text = md_file.read_text(encoding="utf-8")
    _, body, _ = _extract_frontmatter(raw_text)
    stripped = _strip_fenced_code_blocks(body)
    counts: dict[str, int] = {}
    slugs: set[str] = set()
    for line in stripped.splitlines():
        m = HEADING_LINE_RE.match(line)
        if not m:
            continue
        base = _slugify_heading(m.group(1))
        if not base:
            continue
        idx = counts.get(base, 0)
        slug = base if idx == 0 else f"{base}-{idx}"
        counts[base] = idx + 1
        slugs.add(slug)
    return slugs


def _is_invalid_owner_or_placeholder(val: Any) -> bool:
    if not isinstance(val, str):
        return True
    stripped = val.strip()
    if not stripped:
        return True
    if stripped.upper().startswith("REPLACE_WITH_"):
        return True
    return PLACEHOLDER_RE.match(stripped) is not None


def _parse_iso_date(val: Any) -> date | None:
    if isinstance(val, datetime):
        return val.date()
    if isinstance(val, date):
        return val
    if not isinstance(val, str):
        return None
    s = val.strip()
    if not s:
        return None
    if len(s) >= 10 and re.match(r"^\d{4}-\d{2}-\d{2}", s):
        try:
            return date.fromisoformat(s[:10])
        except ValueError:
            return None
    return None


def _is_runbook_doc(md_file: Path, fm: dict[str, Any] | None) -> bool:
    low_path = str(md_file).lower()
    if any(hint in low_path for hint in RUNBOOK_HINTS):
        return True
    if fm:
        doc_type = str(fm.get("type") or fm.get("kind") or fm.get("category") or "").lower()
        if any(hint in doc_type for hint in RUNBOOK_HINTS):
            return True
    return False


def run_wiki_lint(
    *,
    wiki_dir: str | Path | None = None,
    require_ab_link: str | None = None,
) -> dict[str, Any]:
    errors: list[str] = []
    warnings: list[str] = []
    staleness_warnings: list[str] = []
    files_checked = 0

    if require_ab_link is not None:
        if AB_LINK_RE.search(require_ab_link) is None:
            errors.append("Missing required AB#<id> work item reference")

    if wiki_dir is not None:
        root = Path(wiki_dir).expanduser().resolve()
        if not root.exists():
            errors.append(f"Wiki directory not found: {root}")
        else:
            md_files = sorted(root.rglob("*.md"))
            heading_cache: dict[Path, set[str]] = {}
            for md_file in md_files:
                files_checked += 1
                text = md_file.read_text(encoding="utf-8")
                fm, body, fm_err = _extract_frontmatter(text)
                if fm_err:
                    errors.append(f"{md_file.name}: {fm_err}")
                if fm:
                    for field in METADATA_CHECK_FIELDS:
                        if field in fm and _is_invalid_owner_or_placeholder(fm.get(field)):
                            errors.append(
                                f"{md_file.name}: placeholder value not allowed in frontmatter '{field}': {fm.get(field)!r}"
                            )
                    if _is_runbook_doc(md_file, fm):
                        raw_reviewed = fm.get("last_reviewed_at") or fm.get("updated")
                        raw_exec = fm.get("last_executed_verified_at")
                        has_reviewed = bool(raw_reviewed)
                        has_exec_verified = bool(raw_exec)
                        if has_reviewed and not has_exec_verified:
                            msg = f"{md_file.name}: runbook/procedure has review timestamp without last_executed_verified_at"
                            staleness_warnings.append(msg)
                            warnings.append(msg)
                        elif has_reviewed and has_exec_verified:
                            rev_date = _parse_iso_date(raw_reviewed)
                            exec_date = _parse_iso_date(raw_exec)
                            if rev_date is not None and exec_date is not None and exec_date < rev_date:
                                msg = (
                                    f"{md_file.name}: runbook last_executed_verified_at ({exec_date.isoformat()}) "
                                    f"is older than last_reviewed_at ({rev_date.isoformat()})"
                                )
                                staleness_warnings.append(msg)
                                warnings.append(msg)

                stripped_body = _strip_fenced_code_blocks(body)
                if not re.search(r"^#\s+\S+", stripped_body, re.MULTILINE):
                    if not (fm and fm.get("title")):
                        errors.append(f"{md_file.name}: missing top-level '# Heading' or frontmatter title")

                for m in MD_LINK_RE.finditer(stripped_body):
                    raw_target = m.group(1)
                    if raw_target.startswith(("http://", "https://", "mailto:", "tel:")):
                        continue
                    if raw_target.startswith("#"):
                        anchor = raw_target[1:].lower()
                        if md_file not in heading_cache:
                            heading_cache[md_file] = _collect_headings(md_file)
                        if anchor and anchor not in heading_cache[md_file]:
                            errors.append(f"{md_file.name}: broken local anchor #{anchor}")
                        continue
                    rel_part, _, anchor = raw_target.partition("#")
                    resolved = (md_file.parent / rel_part).resolve()
                    if not resolved.exists():
                        errors.append(f"{md_file.name}: broken relative link '{raw_target}'")
                    elif anchor and resolved.is_file() and resolved.suffix.lower() == ".md":
                        if resolved not in heading_cache:
                            heading_cache[resolved] = _collect_headings(resolved)
                        if anchor.lower() not in heading_cache[resolved]:
                            errors.append(f"{md_file.name}: broken anchor '{raw_target}'")

    return {
        "ok": len(errors) == 0,
        "files_checked": files_checked,
        "ab_link_verified": bool(require_ab_link and AB_LINK_RE.search(require_ab_link)),
        "errors": errors[:20],
        "warnings": warnings[:10],
        "staleness_warnings": staleness_warnings[:20],
    }
