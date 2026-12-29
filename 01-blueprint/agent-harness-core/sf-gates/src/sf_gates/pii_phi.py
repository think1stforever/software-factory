from __future__ import annotations

import re
import sys
from pathlib import Path
from typing import Any

MAX_FINDINGS = 25

SKIP_DIRS = {
    ".git",
    ".venv",
    "venv",
    "__pycache__",
    "node_modules",
    ".pytest_cache",
    "dist",
    "build",
    ".mypy_cache",
    ".ruff_cache",
    "backups",
    "index",
}

PATTERNS: list[tuple[str, re.Pattern[str], str]] = [
    ("ssn", re.compile(r"\b\d{3}-\d{2}-\d{4}\b"), "[REDACTED_SSN]"),
    ("mrn", re.compile(r"\b(?:MRN|Medical\s+Record\s+Number)\s*[:=#]?\s*[A-Z0-9-]{6,14}\b", re.IGNORECASE), "[REDACTED_MRN]"),
    ("email", re.compile(r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b"), "[REDACTED_EMAIL]"),
    ("phone", re.compile(r"(?<!\d)(?:\+?1[\s.-]?)?(?:\(\d{3}\)|\d{3})[\s.-]\d{3}[\s.-]\d{4}(?!\d)"), "[REDACTED_PHONE]"),
    ("bearer_token", re.compile(r"\bBearer\s+[A-Za-z0-9._\-]{16,}\b", re.IGNORECASE), "Bearer [REDACTED_TOKEN]"),
    ("jwt_or_pat", re.compile(r"\beyJ[A-Za-z0-9_\-]{10,}\.[A-Za-z0-9_\-]{10,}\.[A-Za-z0-9_\-]{10,}\b"), "[REDACTED_JWT]"),
    ("github_pat", re.compile(r"\b(?:ghp|gho|ghu|ghs|ghr)_[A-Za-z0-9]{20,}\b|\bgithub_pat_[A-Za-z0-9_]{20,}\b"), "[REDACTED_GH_TOKEN]"),
    ("aws_access_key", re.compile(r"\b(?:AKIA|ASIA)[0-9A-Z]{16}\b"), "[REDACTED_AWS_KEY]"),
    ("azure_conn_secret", re.compile(r"AccountKey=[A-Za-z0-9+/=]{20,}"), "AccountKey=[REDACTED_AZURE_KEY]"),
    ("snowflake_pat_value", re.compile(r"(?i)(?:snowflake[_-]?token|programmatic_access_token)\s*[:=]\s*['\"]?[A-Za-z0-9._\-/+=]{20,}['\"]?"), "[REDACTED_SNOWFLAKE_PAT]"),
]


def scan_text(text: str, source_label: str) -> list[dict[str, Any]]:
    findings: list[dict[str, Any]] = []
    for line_no, line in enumerate(text.splitlines(), 1):
        for kind, pattern, _ in PATTERNS:
            for match in pattern.finditer(line):
                findings.append(
                    {
                        "source": source_label,
                        "kind": kind,
                        "line": line_no,
                        "col": match.start(),
                    }
                )
    return findings


def scrub_text(text: str) -> tuple[str, int]:
    scrubbed = text
    replacements = 0
    for _, pattern, replacement in PATTERNS:
        scrubbed, count = pattern.subn(replacement, scrubbed)
        replacements += count
    return scrubbed, replacements


def _collect_pii_targets(paths: list[str | Path]) -> list[Path]:
    targets: list[Path] = []
    for raw_path in paths:
        p = Path(raw_path).expanduser()
        if not p.exists():
            continue
        if p.is_file():
            targets.append(p)
        elif p.is_dir():
            for child in sorted(p.rglob("*")):
                rel_parts = child.relative_to(p).parts
                if any(part in SKIP_DIRS for part in rel_parts):
                    continue
                if child.is_file():
                    targets.append(child)
    return targets


def run_pii_phi(
    paths: list[str | Path],
    *,
    scrub: bool = False,
    stdin_text: str | None = None,
) -> dict[str, Any]:
    findings: list[dict[str, Any]] = []
    files_scanned = 0
    files_scrubbed = 0
    total_replacements = 0
    scrubbed_stdout: str | None = None

    if not paths:
        raw = stdin_text if stdin_text is not None else sys.stdin.read()
        findings.extend(scan_text(raw, "<stdin>"))
        if scrub:
            scrubbed_stdout, count = scrub_text(raw)
            total_replacements += count
        return {
            "ok": True if scrub else len(findings) == 0,
            "files_scanned": 0,
            "finding_count": len(findings),
            "findings": findings[:MAX_FINDINGS],
            "scrubbed": scrub,
            "replacements": total_replacements,
            "scrubbed_text": scrubbed_stdout,
        }

    for target in _collect_pii_targets(paths):
        try:
            content = target.read_text(encoding="utf-8")
        except UnicodeDecodeError:
            continue
        files_scanned += 1
        file_findings = scan_text(content, str(target))
        findings.extend(file_findings)
        if scrub and file_findings:
            new_content, count = scrub_text(content)
            target.write_text(new_content, encoding="utf-8")
            files_scrubbed += 1
            total_replacements += count

    return {
        "ok": True if scrub else len(findings) == 0,
        "files_scanned": files_scanned,
        "finding_count": len(findings),
        "findings": findings[:MAX_FINDINGS],
        "scrubbed": scrub,
        "files_scrubbed": files_scrubbed,
        "replacements": total_replacements,
    }
