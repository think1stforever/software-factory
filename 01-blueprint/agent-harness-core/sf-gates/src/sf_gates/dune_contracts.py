from __future__ import annotations

import hashlib
import math
import os
import re
import stat
import tempfile
from datetime import date
from pathlib import Path
from typing import Any

from sf_gates.common import load_config, resolve_tool_bin, run_cmd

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
}

SOURCE_EXTS = {".py", ".js", ".ts", ".tsx", ".jsx", ".mjs", ".sql", ".sh", ".go", ".rs"}
STRUCTURAL_EXTS = {".py", ".js", ".ts", ".tsx", ".jsx", ".mjs", ".go", ".rs"}
JS_MODULE_EXTS = {".ts", ".tsx", ".js", ".jsx", ".mjs"}
BOM_EXTS = {
    ".py",
    ".js",
    ".ts",
    ".tsx",
    ".jsx",
    ".mjs",
    ".css",
    ".scss",
    ".html",
    ".json",
    ".toml",
    ".yaml",
    ".yml",
    ".md",
    ".mdc",
    ".txt",
    ".sh",
    ".sql",
    ".go",
    ".rs",
}
MOJIBAKE_EXTS = {".md", ".mdc", ".txt", ".json", ".toml", ".py"}
UI_EXTS = {".css", ".scss", ".tsx", ".jsx", ".html"}
UI_MARKUP_EXTS = {".tsx", ".jsx", ".html"}

TICKET_RE = re.compile(r"^(?:AB" + chr(35) + r"\d+|[A-Z][A-Z0-9]{1,9}-\d+|GH-\d+)$")
ISO_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")

SUPPRESSION_RE = re.compile(
    r"(?:" + chr(35) + r"|//|/\*|--).*?\b(noqa|type:\s*ignore|pyright:\s*ignore|eslint-disable(?:-next-line|-line)?|nolint)\b"
    r"|(?:" + chr(35) + r"|//|/\*|--).*?(@ts-ignore|@ts-expect-error)\b"
)
TODO_RE = re.compile(
    r"(?:" + chr(35) + r"|//|/\*|--).*?\b(TODO|FIXME|HACK|XXX)\b(?:\s*\(((?:AB" + chr(35) + r"\d+|[A-Z][A-Z0-9]{1,9}-\d+|GH-\d+))\))?"
)
SYMBOL_DEF_RE = re.compile(
    r"^\s*(?:export\s+)?(?:default\s+)?(?:async\s+)?(?:def|class|function|func|fn)\s+([A-Za-z_][A-Za-z0-9_]*)"
    r"|^\s*(?:export\s+)?(?:const|let|var)\s+([A-Za-z_$][A-Za-z0-9_$]*)\s*="
)

ENV_WRITE_RE = re.compile(
    r"""\bos\.environ\s*\[\s*['"]([^'"]+)['"]\s*\]\s*=(?!=)"""
    r"""|\bos\.environ\.setdefault\s*\(\s*['"]([^'"]+)['"]"""
    r"""|\bos\.putenv\s*\(\s*['"]([^'"]+)['"]"""
)
LOCAL_STORAGE_WRITE_RE = re.compile(
    r"""\blocalStorage\.setItem\s*\(\s*['"]([^'"]+)['"]"""
)
SESSION_STORAGE_WRITE_RE = re.compile(
    r"""\bsessionStorage\.setItem\s*\(\s*['"]([^'"]+)['"]"""
)
BARREL_RE = re.compile(
    r"""^\s*export\s+\*\s+(?:as\s+[A-Za-z_$][A-Za-z0-9_$]*\s+)?from\s+['"]([^'"]+)['"]""",
    re.MULTILINE,
)
DISPATCH_BRANCH_RE = re.compile(r"^\s*(?:elif\b|case\s+[^:]+:)")
IMPORT_LINE_RE = re.compile(
    r"^(?:import\b|from\s+[\w.]+\s+import\b|export\s+.*\bfrom\b|use\s+[\w:]+;|(?:const|let|var)\s+.*=\s*require\()"
)
PUNCT_ONLY_RE = re.compile(r"^[\{\}\(\)\[\];,:]+$")

UTF8_BOM = b"\xef\xbb\xbf"
MOJIBAKE_BYTE_MARKERS = (
    b"\xc3\xa2\xc2\x80",
    b"\xc3\x83\xc2\xa2\xc3\xa2\xe2\x80\x9a\xc2\xac",
    b"\xc3\x83\xc2\x83",
)
MOJIBAKE_TEXT_MARKERS = (
    "\u00c3\u00a2\u00e2\u0082\u00ac",
    "\u00c3\u0192",
    "\u00e2\u20ac\u201d",
    "\u00e2\u20ac\u201c",
    "\u00e2\u20ac\u2122",
    "\u00e2\u20ac\u0153",
    "\u00e2\u20ac\u009d",
    "\u00e2\u20ac\u00a2",
)

NIGHTGLASS_RE = re.compile(r"\b(feTurbulence|fractalNoise)\b", re.IGNORECASE)
PURPLE_INDIGO_GRADIENT_RE = re.compile(
    r"(?:(?:linear|radial|conic)-gradient\([^)]*(?:purple|indigo|violet|" + chr(35) + r"(?:6366f1|8b5cf6|a855f7|7c3aed|4f46e5|667eea|764ba2))[^)]*\))"
    r"|\b(?:from|via|to)-(?:purple|indigo|violet)-\d{2,3}\b",
    re.IGNORECASE,
)
BG_HEX_RE = re.compile(
    r"(?:background(?:-color)?|--[\w-]*bg[\w-]*|bg-\[)\s*[:=]?\s*" + chr(35) + r"([0-9a-fA-F]{6}|[0-9a-fA-F]{3})\b",
    re.IGNORECASE,
)
BG_RGB_RE = re.compile(
    r"(?:background(?:-color)?|--[\w-]*bg[\w-]*)\s*[:=]\s*rgba?\(\s*(\d{1,3})\s*,\s*(\d{1,3})\s*,\s*(\d{1,3})",
    re.IGNORECASE,
)
INTERACTIVE_TAG_RE = re.compile(
    r"<(button|input|a)\b((?:=>|[^>])*?)(/?)>",
    re.IGNORECASE | re.DOTALL,
)
DRIVEABLE_ATTR_RE = re.compile(
    r"\b(?:data-action-id|data-testid|aria-label|aria-labelledby)\s*=",
    re.IGNORECASE,
)
HIDDEN_INPUT_RE = re.compile(r"""\btype\s*=\s*['"]hidden['"]""", re.IGNORECASE)
TAG_STRIP_RE = re.compile(r"<[^>]+>", re.DOTALL)

CREAM_REF_RGB = (244, 241, 234)
CREAM_MAX_DISTANCE = 18.0
CREAM_MIN_LUMINANCE = 220.0


def _normalize_rel_path(path: Path, base: Path | None) -> str:
    if base is not None:
        try:
            return path.resolve().relative_to(base.resolve()).as_posix()
        except ValueError:
            pass
    return path.as_posix()


def _is_test_path(rel_path: str) -> bool:
    parts = [p.lower() for p in Path(rel_path).parts]
    if any(p in {"tests", "__tests__", "test"} for p in parts[:-1]):
        return True
    name = parts[-1] if parts else ""
    if name.startswith("test_") and name.endswith(".py"):
        return True
    if name.endswith("_test.py") or name.endswith("_test.go") or name.endswith("_test.rs"):
        return True
    if ".test." in name or ".spec." in name:
        return True
    return False


def _is_within_root(resolved: Path, base_root: Path | None) -> bool:
    if base_root is None:
        return True
    try:
        resolved.relative_to(base_root)
        return True
    except ValueError:
        return False


def _collect_files(
    paths: list[str | Path],
    exts: set[str],
    *,
    skip_tests: bool = False,
    base_root: Path | None = None,
) -> list[Path]:
    collected: list[Path] = []
    seen: set[Path] = set()
    resolved_base = base_root.resolve() if base_root is not None else None
    for raw in paths:
        target = Path(raw).expanduser()
        if target.is_symlink() or not target.exists():
            continue
        if target.is_file():
            resolved = target.resolve()
            if not _is_within_root(resolved, resolved_base):
                continue
            if resolved.suffix.lower() in exts and resolved not in seen:
                seen.add(resolved)
                collected.append(resolved)
        elif target.is_dir():
            dir_root = resolved_base if resolved_base is not None else target.resolve()
            for walk_root, dirs, files in os.walk(target, followlinks=False):
                walk_path = Path(walk_root)
                dirs[:] = sorted(
                    d
                    for d in dirs
                    if d not in SKIP_DIRS and not (walk_path / d).is_symlink()
                )
                for fname in sorted(files):
                    child = walk_path / fname
                    if child.is_symlink() or not child.is_file():
                        continue
                    if child.suffix.lower() not in exts:
                        continue
                    rel_to_target = child.relative_to(target)
                    if any(part in SKIP_DIRS for part in rel_to_target.parts):
                        continue
                    if skip_tests and _is_test_path(rel_to_target.as_posix()):
                        continue
                    resolved = child.resolve()
                    if not _is_within_root(resolved, dir_root):
                        continue
                    if resolved not in seen:
                        seen.add(resolved)
                        collected.append(resolved)
    return collected


def validate_ticketed_allowlist(
    allowlist: list[dict[str, Any]] | None,
) -> tuple[dict[str, dict[str, str]], list[str]]:
    if not allowlist:
        return {}, []
    valid: dict[str, dict[str, str]] = {}
    errors: list[str] = []
    today = date.today()
    for idx, entry in enumerate(allowlist):
        if not isinstance(entry, dict):
            errors.append(f"allowlist[{idx}]: entry must be a mapping")
            continue
        raw_path = entry.get("path")
        raw_ticket = entry.get("ticket")
        raw_reason = entry.get("reason")
        raw_expires = entry.get("expires_on")
        entry_errors: list[str] = []
        norm_path = ""
        if not isinstance(raw_path, str) or not raw_path.strip():
            entry_errors.append(f"allowlist[{idx}]: missing non-empty 'path'")
        else:
            cleaned = raw_path.strip().replace("\\", "/")
            if "*" in cleaned or "?" in cleaned or "[" in cleaned:
                entry_errors.append(f"allowlist[{idx}]: wildcard path '{cleaned}' is forbidden")
            elif cleaned.startswith("/") or ".." in cleaned.split("/"):
                entry_errors.append(f"allowlist[{idx}]: path '{cleaned}' must be a safe relative posix path")
            else:
                norm_path = cleaned.lstrip("./")
                if not norm_path:
                    entry_errors.append(f"allowlist[{idx}]: path '{cleaned}' resolves to empty")
        ticket = ""
        if not isinstance(raw_ticket, str) or not TICKET_RE.match(raw_ticket.strip()):
            entry_errors.append(
                f"allowlist[{idx}]: invalid or missing ticket '{raw_ticket}' (expected AB" + chr(35) + "123, PROJ-123, or GH-123)"
            )
        else:
            ticket = raw_ticket.strip()
        reason = ""
        if not isinstance(raw_reason, str) or not raw_reason.strip():
            entry_errors.append(f"allowlist[{idx}]: missing non-empty 'reason'")
        else:
            reason = raw_reason.strip()
        expires_str = ""
        if raw_expires is not None and raw_expires != "":
            if not isinstance(raw_expires, str) or not ISO_DATE_RE.match(raw_expires.strip()):
                entry_errors.append(f"allowlist[{idx}]: invalid 'expires_on' date '{raw_expires}' (expected YYYY-MM-DD)")
            else:
                expires_str = raw_expires.strip()
                try:
                    parsed = date.fromisoformat(expires_str)
                except ValueError:
                    entry_errors.append(f"allowlist[{idx}]: invalid calendar date '{expires_str}'")
                else:
                    if parsed < today:
                        entry_errors.append(
                            f"allowlist[{idx}]: exemption for '{norm_path or raw_path}' ({ticket}) expired on {expires_str}"
                        )
        if entry_errors:
            errors.extend(entry_errors)
            continue
        record: dict[str, str] = {
            "path": norm_path,
            "ticket": ticket,
            "reason": reason,
        }
        if expires_str:
            record["expires_on"] = expires_str
        valid[norm_path] = record
    return valid, errors


def _nearest_symbol(lines: list[str], line_idx: int) -> str:
    for probe in range(line_idx, max(-1, line_idx - 25), -1):
        match = SYMBOL_DEF_RE.match(lines[probe])
        if match:
            return match.group(1) or match.group(2) or "<module>"
    return "<module>"


def scan_suppressions_and_unticketed_todos(
    paths: list[str | Path],
    *,
    repo_dir: str | Path | None = None,
    allowlist: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    valid_allowlist, allowlist_errors = validate_ticketed_allowlist(allowlist)
    violations: list[dict[str, Any]] = []
    for err in allowlist_errors:
        violations.append(
            {
                "severity": "MUST_REFACTOR",
                "rule": "ticketed_allowlist",
                "kind": "invalid_allowlist_entry",
                "message": err,
                "remediation": "Fix or remove the invalid/expired allowlist entry with a valid ticket and reason.",
            }
        )
    base = Path(repo_dir).expanduser().resolve() if repo_dir is not None else None
    targets = _collect_files(paths, SOURCE_EXTS, skip_tests=True, base_root=base)
    files_scanned = 0
    for target in targets:
        rel_path = _normalize_rel_path(target, base)
        if rel_path in valid_allowlist:
            continue
        try:
            content = target.read_text(encoding="utf-8")
        except UnicodeDecodeError:
            continue
        files_scanned += 1
        lines = content.splitlines()
        comment_segments: list[tuple[int, str]] = []
        if target.suffix.lower() == ".py":
            import io as _io
            import tokenize as _tokenize

            try:
                for tok in _tokenize.generate_tokens(_io.StringIO(content).readline):
                    if tok.type == _tokenize.COMMENT:
                        comment_segments.append((tok.start[0], tok.string))
            except _tokenize.TokenError:
                comment_segments = [(i + 1, ln) for i, ln in enumerate(lines) if ln.lstrip().startswith(chr(35))]
        else:
            for i, ln in enumerate(lines):
                stripped_ln = ln.lstrip()
                if stripped_ln.startswith(("//", "/*", "*", "--", chr(35))):
                    comment_segments.append((i + 1, ln))
                else:
                    unquoted = re.sub(r"""(['"])(?:\\.|(?!\1).)*\1""", "", ln)
                    if "//" in unquoted or "/*" in unquoted or ("--" in unquoted and target.suffix.lower() == ".sql"):
                        comment_segments.append((i + 1, unquoted))
        for line_no, seg_text in comment_segments:
            idx = max(0, line_no - 1)
            sup_match = SUPPRESSION_RE.search(seg_text)
            if sup_match:
                directive = sup_match.group(1) or sup_match.group(2) or "suppression"
                symbol = _nearest_symbol(lines, idx)
                violations.append(
                    {
                        "severity": "MUST_REFACTOR",
                        "rule": "suppression_ban",
                        "kind": directive,
                        "file": rel_path,
                        "line": line_no,
                        "symbol": symbol,
                        "remediation": (
                            f"Refactor symbol '{symbol}' at {rel_path}:{line_no} to fix the underlying "
                            f"structural or type issue instead of suppressing with '{directive}'."
                        ),
                    }
                )
            todo_match = TODO_RE.search(seg_text)
            if todo_match and not todo_match.group(2):
                token = todo_match.group(1)
                violations.append(
                    {
                        "severity": "MUST_REFACTOR",
                        "rule": "unticketed_todo",
                        "kind": token,
                        "file": rel_path,
                        "line": line_no,
                        "remediation": (
                            f"Attach a ticket tag such as '{token}(AB" + chr(35) + f"12345)' or '{token}(GH-123)' "
                            f"at {rel_path}:{line_no}, or resolve and remove the {token}."
                        ),
                    }
                )
    return {
        "ok": len(violations) == 0,
        "files_scanned": files_scanned,
        "violation_count": len(violations),
        "violations": violations,
        "allowlist_errors": allowlist_errors,
    }


def _normalize_code_line(line: str) -> str | None:
    stripped = line.strip()
    if not stripped:
        return None
    if IMPORT_LINE_RE.match(stripped):
        return None
    if PUNCT_ONLY_RE.match(stripped):
        return None
    return re.sub(r"\s+", " ", stripped)


def check_dune_structural_rules(
    repo_dir: str | Path,
    *,
    allowlist: list[dict[str, Any]] | None = None,
    duplicate_window_lines: int = 10,
    god_file_max_lines: int = 1200,
) -> dict[str, Any]:
    root = Path(repo_dir).expanduser().resolve()
    valid_allowlist, allowlist_errors = validate_ticketed_allowlist(allowlist)
    violations: list[dict[str, Any]] = []
    for err in allowlist_errors:
        violations.append(
            {
                "rule": "ticketed_allowlist",
                "kind": "invalid_allowlist_entry",
                "message": err,
                "remediation": "Fix or remove the invalid/expired allowlist entry with a valid ticket and reason.",
            }
        )
    source_files = _collect_files([root], STRUCTURAL_EXTS, skip_tests=True, base_root=root)
    state_writers: dict[tuple[str, str], set[str]] = {}
    window_hashes: dict[str, list[tuple[str, int, int]]] = {}
    for target in source_files:
        rel_path = _normalize_rel_path(target, root)
        allowlisted = rel_path in valid_allowlist
        try:
            content = target.read_text(encoding="utf-8")
        except UnicodeDecodeError:
            continue
        lines = content.splitlines()
        for line in lines:
            for m in ENV_WRITE_RE.finditer(line):
                key = m.group(1) or m.group(2) or m.group(3)
                if key:
                    state_writers.setdefault(("env", key), set()).add(rel_path)
            for m in LOCAL_STORAGE_WRITE_RE.finditer(line):
                state_writers.setdefault(("localStorage", m.group(1)), set()).add(rel_path)
            for m in SESSION_STORAGE_WRITE_RE.finditer(line):
                state_writers.setdefault(("sessionStorage", m.group(1)), set()).add(rel_path)
        if not allowlisted and target.suffix.lower() in JS_MODULE_EXTS and not target.name.endswith(".d.ts"):
            for m in BARREL_RE.finditer(content):
                line_no = content.count("\n", 0, m.start()) + 1
                target_mod = m.group(1)
                violations.append(
                    {
                        "rule": "rule4a_barrel_reexport_ban",
                        "kind": "barrel_reexport",
                        "file": rel_path,
                        "line": line_no,
                        "target": target_mod,
                        "remediation": (
                            f"Remove wildcard barrel re-export from '{target_mod}' in {rel_path}:{line_no}; "
                            "import directly from the owning module instead."
                        ),
                    }
                )
        if not allowlisted and len(lines) > god_file_max_lines:
            violations.append(
                {
                    "rule": "rule4b_god_file_sprawl",
                    "kind": "god_file",
                    "file": rel_path,
                    "line_count": len(lines),
                    "max_lines": god_file_max_lines,
                    "remediation": (
                        f"Split {rel_path} ({len(lines)} lines > {god_file_max_lines}) into "
                        "cohesive directory-per-feature modules with auto-discovery."
                    ),
                }
            )
        branch_count = sum(1 for line in lines if DISPATCH_BRANCH_RE.match(line))
        if not allowlisted and branch_count >= 15:
            violations.append(
                {
                    "rule": "rule4b_switch_sprawl",
                    "kind": "switch_sprawl",
                    "file": rel_path,
                    "branch_count": branch_count,
                    "remediation": (
                        f"Replace the {branch_count}-branch dispatch in {rel_path} with "
                        "directory-per-feature auto-discovery."
                    ),
                }
            )
        if not allowlisted and duplicate_window_lines > 0:
            normalized: list[tuple[int, str]] = []
            for idx, line in enumerate(lines, 1):
                norm = _normalize_code_line(line)
                if norm is not None:
                    normalized.append((idx, norm))
            if len(normalized) >= duplicate_window_lines:
                for i in range(len(normalized) - duplicate_window_lines + 1):
                    chunk = normalized[i : i + duplicate_window_lines]
                    block_text = "\n".join(item[1] for item in chunk)
                    digest = hashlib.sha256(block_text.encode("utf-8")).hexdigest()
                    window_hashes.setdefault(digest, []).append((rel_path, chunk[0][0], chunk[-1][0]))
    for (store, key), writers in sorted(state_writers.items()):
        unexempt_writers = sorted(w for w in writers if w not in valid_allowlist)
        if len(unexempt_writers) >= 2:
            violations.append(
                {
                    "rule": "rule3_one_writer_per_state_key",
                    "kind": "multi_writer_state_collision",
                    "store": store,
                    "key": key,
                    "files": unexempt_writers,
                    "remediation": (
                        f"Consolidate writes to {store} key '{key}' across {', '.join(unexempt_writers)} "
                        "behind a single owner module and import its setter."
                    ),
                }
            )
    reported_pairs: set[tuple[str, str]] = set()
    for digest, occurrences in sorted(window_hashes.items()):
        by_file: dict[str, tuple[int, int]] = {}
        for rel_path, start_line, end_line in occurrences:
            if rel_path not in by_file:
                by_file[rel_path] = (start_line, end_line)
        if len(by_file) < 2:
            continue
        files_sorted = sorted(by_file.keys())
        pair = (files_sorted[0], files_sorted[1])
        if pair in reported_pairs:
            continue
        reported_pairs.add(pair)
        start_a = by_file[pair[0]][0]
        start_b = by_file[pair[1]][0]
        violations.append(
            {
                "rule": "rule4c_cross_file_duplicate",
                "kind": "duplicate_code_block",
                "files": list(pair),
                "lines": {pair[0]: start_a, pair[1]: start_b},
                "window_lines": duplicate_window_lines,
                "hash": digest[:12],
                "remediation": (
                    f"Extract duplicated {duplicate_window_lines}-line block shared by "
                    f"{pair[0]}:{start_a} and {pair[1]}:{start_b} into a shared helper module."
                ),
            }
        )
    return {
        "ok": len(violations) == 0,
        "files_scanned": len(source_files),
        "violation_count": len(violations),
        "violations": violations,
        "allowlist_errors": allowlist_errors,
    }


def _has_mojibake(raw_bytes: bytes, text: str) -> bool:
    if any(marker in raw_bytes for marker in MOJIBAKE_BYTE_MARKERS):
        return True
    if any(marker in text for marker in MOJIBAKE_TEXT_MARKERS):
        return True
    return False


def _repair_mojibake_text(text: str) -> tuple[str, bool]:
    current = text
    repaired = False
    for _ in range(3):
        if not _has_mojibake(current.encode("utf-8"), current):
            break
        candidate = None
        for codec in ("cp1252", "latin-1"):
            try:
                candidate = current.encode(codec).decode("utf-8")
                break
            except (UnicodeEncodeError, UnicodeDecodeError):
                continue
        if candidate is None or candidate == current:
            break
        current = candidate
        repaired = True
    return current, repaired


def _atomic_write_bytes(target: Path, data: bytes) -> None:
    orig_mode = stat.S_IMODE(target.stat().st_mode) if target.exists() else None
    fd, tmp_name = tempfile.mkstemp(dir=str(target.parent), prefix=".dune_fix_")
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(data)
        if orig_mode is not None:
            os.chmod(tmp_name, orig_mode)
        os.replace(tmp_name, target)
    except Exception:
        if os.path.exists(tmp_name):
            os.unlink(tmp_name)
        raise


def check_mojibake_and_exec_bits(
    repo_dir: str | Path,
    *,
    fix_mojibake: bool = False,
) -> dict[str, Any]:
    root = Path(repo_dir).expanduser().resolve()
    violations: list[dict[str, Any]] = []
    fixed_files: list[str] = []
    targets = _collect_files([root], BOM_EXTS, skip_tests=False, base_root=root)
    files_scanned = 0
    for target in targets:
        if target.is_symlink() or not _is_within_root(target.resolve(), root):
            continue
        rel_path = _normalize_rel_path(target, root)
        raw = target.read_bytes()
        files_scanned += 1
        has_bom = raw.startswith(UTF8_BOM)
        body_bytes = raw[len(UTF8_BOM) :] if has_bom else raw
        try:
            text = body_bytes.decode("utf-8")
        except UnicodeDecodeError:
            continue
        check_moji = target.suffix.lower() in MOJIBAKE_EXTS
        has_moji = check_moji and _has_mojibake(body_bytes, text)
        if fix_mojibake and (has_bom or has_moji):
            new_text = text
            moji_repaired = False
            if has_moji:
                new_text, moji_repaired = _repair_mojibake_text(text)
            if has_bom or moji_repaired:
                _atomic_write_bytes(target, new_text.encode("utf-8"))
                fixed_files.append(rel_path)
            if has_moji and _has_mojibake(new_text.encode("utf-8"), new_text):
                violations.append(
                    {
                        "rule": "mojibake_encoding",
                        "kind": "mojibake",
                        "file": rel_path,
                        "remediation": f"Manually repair unrecoverable mojibake sequences in {rel_path}.",
                    }
                )
        else:
            if has_bom:
                violations.append(
                    {
                        "rule": "utf8_bom_ban",
                        "kind": "utf8_bom",
                        "file": rel_path,
                        "remediation": f"Strip UTF-8 BOM from {rel_path} (or run with fix_mojibake=True).",
                    }
                )
            if has_moji:
                violations.append(
                    {
                        "rule": "mojibake_encoding",
                        "kind": "mojibake",
                        "file": rel_path,
                        "remediation": f"Repair CP1252-double-encoded UTF-8 mojibake in {rel_path} (or run with fix_mojibake=True).",
                    }
                )
    git_bin = resolve_tool_bin("git")
    rc_git, out_git, _ = run_cmd([git_bin, "rev-parse", "--is-inside-work-tree"], cwd=root)
    if rc_git == 0 and out_git.strip() == "true":
        rc_ls, out_ls, _ = run_cmd([git_bin, "ls-files", "-s", "*.sh"], cwd=root)
        if rc_ls == 0:
            for line in out_ls.splitlines():
                if not line.strip() or "\t" not in line:
                    continue
                meta, rel_sh = line.split("\t", 1)
                parts = meta.split()
                if not parts:
                    continue
                mode = parts[0]
                if mode != "100755":
                    violations.append(
                        {
                            "rule": "exec_bit_100755",
                            "kind": "non_executable_shell_script",
                            "file": rel_sh,
                            "mode": mode,
                            "expected_mode": "100755",
                            "remediation": f"Set executable bit on {rel_sh} via 'git update-index --chmod=+x {rel_sh}'.",
                        }
                    )
    return {
        "ok": len(violations) == 0,
        "files_scanned": files_scanned,
        "violation_count": len(violations),
        "violations": violations,
        "fixed_files": fixed_files,
    }


def _hex_to_rgb(hex_val: str) -> tuple[int, int, int]:
    if len(hex_val) == 3:
        hex_val = "".join(ch * 2 for ch in hex_val)
    return (int(hex_val[0:2], 16), int(hex_val[2:4], 16), int(hex_val[4:6], 16))


def _is_near_cream(rgb: tuple[int, int, int]) -> bool:
    r, g, b = rgb
    dist = math.sqrt(
        (r - CREAM_REF_RGB[0]) ** 2
        + (g - CREAM_REF_RGB[1]) ** 2
        + (b - CREAM_REF_RGB[2]) ** 2
    )
    luminance = 0.2126 * r + 0.7152 * g + 0.0722 * b
    return dist <= CREAM_MAX_DISTANCE and luminance >= CREAM_MIN_LUMINANCE


def run_ui_contract(
    paths: list[str | Path],
    *,
    repo_dir: str | Path | None = None,
) -> dict[str, Any]:
    base = Path(repo_dir).expanduser().resolve() if repo_dir is not None else None
    effective_paths: list[str | Path] = list(paths) if paths else ([base] if base is not None else [Path.cwd()])
    targets = _collect_files(effective_paths, UI_EXTS, skip_tests=False, base_root=base)
    violations: list[dict[str, Any]] = []
    files_scanned = 0
    for target in targets:
        rel_path = _normalize_rel_path(target, base)
        try:
            content = target.read_text(encoding="utf-8")
        except UnicodeDecodeError:
            continue
        files_scanned += 1
        for m in NIGHTGLASS_RE.finditer(content):
            line_no = content.count("\n", 0, m.start()) + 1
            violations.append(
                {
                    "rule": "ui_nightglass_ban",
                    "kind": "nightglass_noise",
                    "file": rel_path,
                    "line": line_no,
                    "token": m.group(1),
                    "remediation": f"Remove SVG noise filter '{m.group(1)}' at {rel_path}:{line_no}.",
                }
            )
        for m in PURPLE_INDIGO_GRADIENT_RE.finditer(content):
            line_no = content.count("\n", 0, m.start()) + 1
            violations.append(
                {
                    "rule": "ui_generic_gradient_ban",
                    "kind": "generic_purple_indigo_gradient",
                    "file": rel_path,
                    "line": line_no,
                    "remediation": f"Replace generic purple/indigo gradient default at {rel_path}:{line_no} with an intentional palette.",
                }
            )
        for m in BG_HEX_RE.finditer(content):
            rgb = _hex_to_rgb(m.group(1))
            if _is_near_cream(rgb):
                line_no = content.count("\n", 0, m.start()) + 1
                violations.append(
                    {
                        "rule": "ui_cream_bg_ban",
                        "kind": "near_cream_background",
                        "file": rel_path,
                        "line": line_no,
                        "color": chr(35) + m.group(1),
                        "remediation": f"Replace near-cream background {chr(35)}{m.group(1)} at {rel_path}:{line_no} with an explicit design token.",
                    }
                )
        for m in BG_RGB_RE.finditer(content):
            rgb = (int(m.group(1)), int(m.group(2)), int(m.group(3)))
            if _is_near_cream(rgb):
                line_no = content.count("\n", 0, m.start()) + 1
                violations.append(
                    {
                        "rule": "ui_cream_bg_ban",
                        "kind": "near_cream_background",
                        "file": rel_path,
                        "line": line_no,
                        "color": f"rgb({rgb[0]}, {rgb[1]}, {rgb[2]})",
                        "remediation": f"Replace near-cream background rgb{rgb} at {rel_path}:{line_no} with an explicit design token.",
                    }
                )
        if target.suffix.lower() in UI_MARKUP_EXTS:
            for m in INTERACTIVE_TAG_RE.finditer(content):
                tag = m.group(1).lower()
                attrs = m.group(2)
                self_closing = bool(m.group(3))
                if tag == "input" and HIDDEN_INPUT_RE.search(attrs):
                    continue
                if DRIVEABLE_ATTR_RE.search(attrs):
                    continue
                has_accessible_text = False
                if tag in {"button", "a"} and not self_closing:
                    close_re = re.compile(rf"</{tag}\s*>", re.IGNORECASE)
                    close_m = close_re.search(content, m.end())
                    if close_m:
                        inner = TAG_STRIP_RE.sub("", content[m.end() : close_m.start()]).strip()
                        if inner:
                            has_accessible_text = True
                if not has_accessible_text:
                    line_no = content.count("\n", 0, m.start()) + 1
                    violations.append(
                        {
                            "rule": "ui_interactive_driveability",
                            "kind": "unlabeled_interactive_element",
                            "file": rel_path,
                            "line": line_no,
                            "tag": tag,
                            "remediation": (
                                f"Add accessible label text or a data-action-id / data-testid / aria-label "
                                f"attribute to <{tag}> at {rel_path}:{line_no}."
                            ),
                        }
                    )
    return {
        "ok": len(violations) == 0,
        "files_scanned": files_scanned,
        "violation_count": len(violations),
        "violations": violations,
    }


def run_dune_check(
    *,
    repo_dir: str | Path | None = None,
    paths: list[str | Path] | None = None,
    fix_mojibake: bool = False,
    include_ui: bool | None = None,
    config_path: str | Path | None = None,
) -> dict[str, Any]:
    root = Path(repo_dir).expanduser().resolve() if repo_dir is not None else Path.cwd().resolve()
    dune_cfg: dict[str, Any] = {}
    try:
        cfg = load_config(config_path)
        section = cfg.get("dune_contracts")
        if isinstance(section, dict):
            dune_cfg = section
    except FileNotFoundError:
        dune_cfg = {}
    allowlist = dune_cfg.get("allowlist")
    duplicate_window_lines = int(dune_cfg.get("duplicate_window_lines", 10))
    god_file_max_lines = int(dune_cfg.get("god_file_max_lines", 1200))
    if include_ui is None:
        check_ui = bool(dune_cfg.get("include_ui", True))
    else:
        check_ui = bool(include_ui) or bool(dune_cfg.get("include_ui", False))
    scan_paths: list[str | Path] = list(paths) if paths else [root]
    suppressions = scan_suppressions_and_unticketed_todos(
        scan_paths,
        repo_dir=root,
        allowlist=allowlist,
    )
    structural = check_dune_structural_rules(
        root,
        allowlist=allowlist,
        duplicate_window_lines=duplicate_window_lines,
        god_file_max_lines=god_file_max_lines,
    )
    mojibake = check_mojibake_and_exec_bits(root, fix_mojibake=fix_mojibake)
    if check_ui:
        ui = run_ui_contract(scan_paths, repo_dir=root)
    else:
        ui = {
            "ok": True,
            "files_scanned": 0,
            "violation_count": 0,
            "violations": [],
            "skipped": True,
        }
    violations: list[dict[str, Any]] = []
    seen_allowlist_msgs: set[str] = set()
    for section_res in (suppressions, structural, mojibake, ui):
        for item in section_res.get("violations", []):
            if item.get("kind") == "invalid_allowlist_entry":
                msg = str(item.get("message", ""))
                if msg in seen_allowlist_msgs:
                    continue
                seen_allowlist_msgs.add(msg)
            violations.append(item)
    return {
        "ok": len(violations) == 0,
        "violation_count": len(violations),
        "violations": violations,
        "mojibake": mojibake,
        "structural": structural,
        "suppressions": suppressions,
        "ui": ui,
    }
