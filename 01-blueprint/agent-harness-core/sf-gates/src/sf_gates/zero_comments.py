from __future__ import annotations

import ast
import io
import re
import tokenize
from pathlib import Path
from typing import Any

MAX_VIOLATIONS = 25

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

SHEBANG_RE = re.compile(r"^#!/usr/bin/env\s+(bash|sh|python3|uv)\b|^#!/bin/(bash|sh)\b")
GO_DIRECTIVE_RE = re.compile(r"^//go:(build|embed|generate)\b")
YAML_SCHEMA_RE = re.compile(r"^#\s*yaml-language-server:\s*\$schema=")

PYTHON_EXTS = {".py"}
SQL_EXTS = {".sql"}
C_STYLE_EXTS = {".go", ".js", ".jsx", ".ts", ".tsx", ".css"}
JS_FAMILY_EXTS = {".js", ".jsx", ".ts", ".tsx"}
HCL_EXTS = {".tf", ".hcl"}
HASH_EXTS = {".sh", ".bash", ".zsh", ".yaml", ".yml", ".toml"}
SHELL_EXTS = {".sh", ".bash", ".zsh"}
HTML_EXTS = {".html", ".htm"}

ALL_CODE_EXTS = PYTHON_EXTS | SQL_EXTS | C_STYLE_EXTS | HCL_EXTS | HASH_EXTS | HTML_EXTS
TOML_TRIPLE_QUOTES = (chr(34) * 3, chr(39) * 3)
SHELL_COMMENT_PRECEDERS = {"", " ", "\t", "\n", "\r", ";", "&", "|", "(", ")"}


def _preview(text: str) -> str:
    collapsed = " ".join(text.strip().splitlines())
    return collapsed[:80]


def _make_violation(path: Path, line: int, col: int, text: str) -> dict[str, Any]:
    return {
        "file": str(path),
        "line": line,
        "col": col,
        "preview": _preview(text),
    }


def _scan_python(path: Path, content: str) -> list[dict[str, Any]]:
    violations: list[dict[str, Any]] = []
    try:
        tokens = list(tokenize.generate_tokens(io.StringIO(content).readline))
    except tokenize.TokenError as exc:
        violations.append(_make_violation(path, 1, 0, f"tokenize_error: {exc}"))
        return violations

    for tok in tokens:
        if tok.type == tokenize.COMMENT:
            line_no, col_no = tok.start
            if line_no == 1 and col_no == 0 and SHEBANG_RE.match(tok.string):
                continue
            violations.append(_make_violation(path, line_no, col_no, tok.string))

    try:
        tree = ast.parse(content, filename=str(path))
    except SyntaxError as exc:
        violations.append(_make_violation(path, exc.lineno or 1, exc.offset or 0, f"syntax_error: {exc.msg}"))
        return violations

    for node in ast.walk(tree):
        if isinstance(node, (ast.Module, ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            if node.body:
                first = node.body[0]
                if (
                    isinstance(first, ast.Expr)
                    and isinstance(first.value, ast.Constant)
                    and isinstance(first.value.value, str)
                ):
                    violations.append(
                        _make_violation(path, first.lineno, first.col_offset, f"docstring: {first.value.value}")
                    )
    return violations


def _dollar_tag(content: str, idx: int) -> str | None:
    if content[idx] != "$":
        return None
    end = idx + 1
    n = len(content)
    while end < n and (content[end].isalnum() or content[end] == "_"):
        end += 1
    if end < n and content[end] == "$":
        return content[idx : end + 1]
    return None


def _scan_sql(path: Path, content: str) -> list[dict[str, Any]]:
    violations: list[dict[str, Any]] = []
    n = len(content)
    i = 0
    line = 1
    col = 0
    in_single = False
    in_double = False
    dollar_delim: str | None = None

    while i < n:
        ch = content[i]
        nxt = content[i + 1] if i + 1 < n else ""

        if dollar_delim is not None:
            if content.startswith(dollar_delim, i):
                i += len(dollar_delim)
                col += len(dollar_delim)
                dollar_delim = None
                continue
            if ch == "\n":
                line += 1
                col = 0
            else:
                col += 1
            i += 1
            continue

        if in_single:
            if ch == chr(39) and nxt == chr(39):
                i += 2
                col += 2
                continue
            if ch == chr(39):
                in_single = False
            if ch == "\n":
                line += 1
                col = 0
            else:
                col += 1
            i += 1
            continue

        if in_double:
            if ch == chr(34) and nxt == chr(34):
                i += 2
                col += 2
                continue
            if ch == chr(34):
                in_double = False
            if ch == "\n":
                line += 1
                col = 0
            else:
                col += 1
            i += 1
            continue

        if ch == chr(39):
            in_single = True
            i += 1
            col += 1
            continue

        if ch == chr(34):
            in_double = True
            i += 1
            col += 1
            continue

        if ch == "$":
            tag = _dollar_tag(content, i)
            if tag is not None:
                dollar_delim = tag
                i += len(tag)
                col += len(tag)
                continue

        if ch == "-" and nxt == "-":
            start_col = col
            end = content.find("\n", i)
            if end == -1:
                end = n
            violations.append(_make_violation(path, line, start_col, content[i:end]))
            i = end
            continue

        if ch == "/" and nxt == "*":
            start_line = line
            start_col = col
            end = content.find("*/", i + 2)
            if end == -1:
                snippet = content[i:]
                violations.append(_make_violation(path, start_line, start_col, snippet))
                break
            snippet = content[i : end + 2]
            violations.append(_make_violation(path, start_line, start_col, snippet))
            newlines = snippet.count("\n")
            if newlines > 0:
                line += newlines
                col = len(snippet) - snippet.rfind("\n") - 1
            else:
                col += len(snippet)
            i = end + 2
            continue

        if ch == "\n":
            line += 1
            col = 0
        else:
            col += 1
        i += 1

    return violations


def _scan_c_style(
    path: Path,
    content: str,
    allow_go_directives: bool,
    allow_hash_comments: bool,
) -> list[dict[str, Any]]:
    violations: list[dict[str, Any]] = []
    n = len(content)
    i = 0
    line = 1
    col = 0
    ext = path.suffix.lower()
    is_go = ext == ".go"
    is_js_family = ext in JS_FAMILY_EXTS
    quote: str | None = None
    in_regex = False
    prev_non_ws = ""
    template_expr_stack: list[int] = []

    regex_preceders = {
        "",
        "(",
        "[",
        "{",
        ",",
        "=",
        ":",
        ";",
        "!",
        "&",
        "|",
        "?",
        "+",
        "-",
        "*",
        "%",
        "~",
        "^",
        "<",
        ">",
    }

    while i < n:
        ch = content[i]
        nxt = content[i + 1] if i + 1 < n else ""

        if quote is not None:
            if quote == "`" and is_go:
                if ch == "`":
                    quote = None
                    prev_non_ws = ch
                if ch == "\n":
                    line += 1
                    col = 0
                else:
                    col += 1
                i += 1
                continue

            if quote == "`" and is_js_family and ch == "$" and nxt == "{":
                quote = None
                template_expr_stack.append(1)
                prev_non_ws = "{"
                i += 2
                col += 2
                continue

            if ch == "\\" and i + 1 < n:
                if nxt == "\n":
                    line += 1
                    col = 0
                else:
                    col += 2
                i += 2
                continue

            if ch == quote:
                quote = None
                prev_non_ws = ch
            if ch == "\n":
                line += 1
                col = 0
            else:
                col += 1
            i += 1
            continue

        if in_regex:
            if ch == "\\" and i + 1 < n:
                i += 2
                col += 2
                continue
            if ch == "/":
                in_regex = False
                prev_non_ws = "/"
            if ch == "\n":
                in_regex = False
                line += 1
                col = 0
            else:
                col += 1
            i += 1
            continue

        if is_js_family and template_expr_stack:
            if ch == "{":
                template_expr_stack[-1] += 1
                prev_non_ws = "{"
                i += 1
                col += 1
                continue
            if ch == "}":
                template_expr_stack[-1] -= 1
                if template_expr_stack[-1] == 0:
                    template_expr_stack.pop()
                    quote = "`"
                prev_non_ws = "}"
                i += 1
                col += 1
                continue

        if ch in (chr(39), chr(34), "`"):
            quote = ch
            i += 1
            col += 1
            continue

        if ch == "/" and nxt == "/":
            start_col = col
            end = content.find("\n", i)
            if end == -1:
                end = n
            comment_text = content[i:end]
            if not (allow_go_directives and start_col == 0 and GO_DIRECTIVE_RE.match(comment_text)):
                violations.append(_make_violation(path, line, start_col, comment_text))
            i = end
            continue

        if ch == "/" and nxt == "*":
            start_line = line
            start_col = col
            end = content.find("*/", i + 2)
            if end == -1:
                violations.append(_make_violation(path, start_line, start_col, content[i:]))
                break
            snippet = content[i : end + 2]
            violations.append(_make_violation(path, start_line, start_col, snippet))
            newlines = snippet.count("\n")
            if newlines > 0:
                line += newlines
                col = len(snippet) - snippet.rfind("\n") - 1
            else:
                col += len(snippet)
            i = end + 2
            continue

        if allow_hash_comments and ch == "#":
            start_col = col
            end = content.find("\n", i)
            if end == -1:
                end = n
            violations.append(_make_violation(path, line, start_col, content[i:end]))
            i = end
            continue

        if ch == "/" and is_js_family and prev_non_ws in regex_preceders:
            in_regex = True
            i += 1
            col += 1
            continue

        if ch == "\n":
            line += 1
            col = 0
        else:
            if not ch.isspace():
                prev_non_ws = ch
            col += 1
        i += 1

    return violations


def _scan_hash_language(path: Path, content: str, is_yaml: bool) -> list[dict[str, Any]]:
    violations: list[dict[str, Any]] = []
    n = len(content)
    i = 0
    line = 1
    col = 0
    ext = path.suffix.lower()
    is_shell = ext in SHELL_EXTS
    quote: str | None = None
    triple_quote: str | None = None
    shell_param_depth = 0

    while i < n:
        ch = content[i]
        nxt = content[i + 1] if i + 1 < n else ""

        if triple_quote is not None:
            if content.startswith(triple_quote, i):
                triple_quote = None
                i += 3
                col += 3
                continue
            if ch == "\n":
                line += 1
                col = 0
            else:
                col += 1
            i += 1
            continue

        if quote is not None:
            if quote == chr(34) and ch == "\\" and i + 1 < n:
                if nxt == "\n":
                    line += 1
                    col = 0
                else:
                    col += 2
                i += 2
                continue
            if ch == quote:
                quote = None
            if ch == "\n":
                line += 1
                col = 0
            else:
                col += 1
            i += 1
            continue

        if ext == ".toml" and content[i : i + 3] in TOML_TRIPLE_QUOTES:
            triple_quote = content[i : i + 3]
            i += 3
            col += 3
            continue

        if is_shell and ch == "\\" and i + 1 < n:
            if nxt == "\n":
                line += 1
                col = 0
            else:
                col += 2
            i += 2
            continue

        if is_shell and ch == "$" and nxt == "{":
            shell_param_depth += 1
            i += 2
            col += 2
            continue

        if is_shell and shell_param_depth > 0:
            if ch == "{":
                shell_param_depth += 1
            elif ch == "}":
                shell_param_depth -= 1
            if ch == "\n":
                line += 1
                col = 0
            else:
                col += 1
            i += 1
            continue

        if ch in (chr(39), chr(34)):
            quote = ch
            i += 1
            col += 1
            continue

        if ch == "#":
            if is_shell:
                prev_ch = content[i - 1] if i > 0 else ""
                if prev_ch not in SHELL_COMMENT_PRECEDERS:
                    i += 1
                    col += 1
                    continue
            start_col = col
            end = content.find("\n", i)
            if end == -1:
                end = n
            comment_text = content[i:end]
            allowed = False
            if line == 1 and start_col == 0 and SHEBANG_RE.match(comment_text):
                allowed = True
            elif is_yaml and start_col == 0 and YAML_SCHEMA_RE.match(comment_text):
                allowed = True
            if not allowed:
                violations.append(_make_violation(path, line, start_col, comment_text))
            i = end
            continue

        if ch == "\n":
            line += 1
            col = 0
        else:
            col += 1
        i += 1

    return violations


def _scan_html(path: Path, content: str) -> list[dict[str, Any]]:
    violations: list[dict[str, Any]] = []
    i = 0
    n = len(content)
    while i < n:
        idx = content.find("<!--", i)
        if idx == -1:
            break
        end = content.find("-->", idx + 4)
        snippet = content[idx : end + 3] if end != -1 else content[idx:]
        line = content.count("\n", 0, idx) + 1
        last_nl = content.rfind("\n", 0, idx)
        col = idx if last_nl == -1 else idx - last_nl - 1
        violations.append(_make_violation(path, line, col, snippet))
        if end == -1:
            break
        i = end + 3
    return violations


def _should_skip_file(path: Path) -> bool:
    name = path.name
    if name.endswith(".d.ts") or name == "_helpers.tpl":
        return True
    return path.suffix.lower() not in ALL_CODE_EXTS


def _collect_files(paths: list[str | Path]) -> list[Path]:
    collected: list[Path] = []
    for raw in paths:
        p = Path(raw).expanduser()
        if not p.exists():
            continue
        if p.is_file():
            if not _should_skip_file(p):
                collected.append(p)
        elif p.is_dir():
            for child in sorted(p.rglob("*")):
                rel_parts = child.relative_to(p).parts
                if any(part in SKIP_DIRS for part in rel_parts):
                    continue
                if child.is_file() and not _should_skip_file(child):
                    collected.append(child)
    return collected


def scan_file(path: Path) -> list[dict[str, Any]]:
    try:
        content = path.read_text(encoding="utf-8")
    except UnicodeDecodeError:
        return []
    ext = path.suffix.lower()
    if ext in PYTHON_EXTS:
        return _scan_python(path, content)
    if ext in SQL_EXTS:
        return _scan_sql(path, content)
    if ext in C_STYLE_EXTS:
        return _scan_c_style(path, content, allow_go_directives=(ext == ".go"), allow_hash_comments=False)
    if ext in HCL_EXTS:
        return _scan_c_style(path, content, allow_go_directives=False, allow_hash_comments=True)
    if ext in HASH_EXTS:
        return _scan_hash_language(path, content, is_yaml=(ext in {".yaml", ".yml"}))
    if ext in HTML_EXTS:
        return _scan_html(path, content)
    return []


def run_zero_comments(paths: list[str | Path]) -> dict[str, Any]:
    files = _collect_files(paths)
    all_violations: list[dict[str, Any]] = []
    for f in files:
        all_violations.extend(scan_file(f))
    return {
        "ok": len(all_violations) == 0,
        "files_scanned": len(files),
        "violation_count": len(all_violations),
        "violations": all_violations[:MAX_VIOLATIONS],
    }
