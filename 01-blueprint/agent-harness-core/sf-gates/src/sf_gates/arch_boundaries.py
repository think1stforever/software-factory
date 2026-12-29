from __future__ import annotations

import ast
import fnmatch
import re
import tomllib
from pathlib import Path
from typing import Any

from sf_gates.common import load_config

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

PYTHON_EXTS = {".py"}
JS_EXTS = {".js", ".jsx", ".ts", ".tsx"}
GO_EXTS = {".go"}
ALL_SUPPORTED_EXTS = PYTHON_EXTS | JS_EXTS | GO_EXTS

ALLOWED_SECTION_KEYS = frozenset(
    {
        "enabled",
        "enabled_in_waves",
        "rules",
        "forbidden_readonly_imports",
        "forbidden_pure_imports",
        "forbidden_renderer_imports",
    }
)

ALLOWED_RULE_KEYS = frozenset({"name", "from_glob", "forbid_imports"})

PURE_FORBIDDEN_IMPORTS = {
    "subprocess",
    "socket",
    "http.client",
    "urllib.request",
    "httpx",
    "requests",
    "child_process",
    "os/exec",
    "net/http",
}

PURE_FORBIDDEN_CALLS = {
    "shutil.rmtree",
    "os.system",
    "subprocess.run",
    "subprocess.Popen",
    "subprocess.call",
    "subprocess.check_call",
    "subprocess.check_output",
}

READONLY_FORBIDDEN_COMMANDS = (
    "gh pr merge",
    "git push",
    "git reset --hard",
    "DROP TABLE",
    "TRUNCATE TABLE",
)

READONLY_FORBIDDEN_CALLS = {
    "shutil.rmtree",
    "shutil.move",
    "shutil.copy",
    "shutil.copy2",
    "shutil.copyfile",
    "shutil.copytree",
    "os.remove",
    "os.unlink",
    "os.rmdir",
    "os.removedirs",
    "os.rename",
    "os.replace",
    "os.makedirs",
    "os.mkdir",
    "os.chmod",
    "os.chown",
    "os.symlink",
    "os.link",
    "os.truncate",
    "os.utime",
    "os.open",
    "os.system",
    "tempfile.NamedTemporaryFile",
    "tempfile.TemporaryFile",
    "tempfile.mkstemp",
    "tempfile.mkdtemp",
    "pathlib.Path.write_text",
    "pathlib.Path.write_bytes",
    "pathlib.Path.mkdir",
    "pathlib.Path.rmdir",
    "pathlib.Path.unlink",
    "pathlib.Path.rename",
    "pathlib.Path.replace",
    "pathlib.Path.symlink_to",
    "pathlib.Path.hardlink_to",
    "pathlib.Path.chmod",
    "pathlib.Path.touch",
}

UNAMBIGUOUS_PATH_MUTATION_METHODS = frozenset(
    {
        "write_text",
        "write_bytes",
        "mkdir",
        "rmdir",
        "unlink",
        "symlink_to",
        "hardlink_to",
        "chmod",
        "touch",
    }
)

AMBIGUOUS_PATH_MUTATION_METHODS = frozenset({"rename", "replace"})

STDLIB_FILE_OPEN_CALLS = frozenset(
    {
        "open",
        "builtins.open",
        "io.open",
        "codecs.open",
    }
)

PATH_CONSTRUCTOR_NAMES = frozenset(
    {
        "Path",
        "PosixPath",
        "WindowsPath",
        "PurePath",
        "PurePosixPath",
        "PureWindowsPath",
        "pathlib.Path",
        "pathlib.PosixPath",
        "pathlib.WindowsPath",
        "pathlib.PurePath",
        "pathlib.PurePosixPath",
        "pathlib.PureWindowsPath",
    }
)

PATH_RETURNING_METHODS = frozenset(
    {
        "resolve",
        "expanduser",
        "absolute",
        "with_name",
        "with_suffix",
        "with_stem",
        "joinpath",
        "cwd",
        "home",
    }
)

PATH_RETURNING_ATTRS = frozenset({"parent"})

WRITE_OPEN_MODE_CHARS = frozenset({"w", "a", "x", "+"})

RENDERER_FORBIDDEN_IMPORTS = {
    "fs",
    "node:fs",
    "child_process",
    "node:child_process",
    "electron.ipcMain",
}

SF_GATES_FOUNDATION_MODULES = {"common", "model_policy"}
SF_GATES_LEAF_MODULES = {
    "zero_comments",
    "pii_phi",
    "sql_contract",
    "opal_contract",
    "ontology",
    "wiki_lint",
    "arch_boundaries",
    "doc_sprawl",
    "state_laws",
}

JS_IMPORT_FROM_RE = re.compile(
    r"""(?:import|export)\s+(?:[^'"]*?\s+from\s+)?['"]([^'"]+)['"]""",
    re.MULTILINE,
)
JS_REQUIRE_RE = re.compile(
    r"""\brequire\s*\(\s*['"]([^'"]+)['"]\s*\)""",
    re.MULTILINE,
)
JS_DYNAMIC_IMPORT_RE = re.compile(
    r"""\bimport\s*\(\s*['"]([^'"]+)['"]\s*\)""",
    re.MULTILINE,
)
JS_ELECTRON_IPC_MAIN_RE = re.compile(
    r"""\bimport\s*\{[^}]*\bipcMain\b[^}]*\}\s*from\s*['"]electron['"]|\belectron\.ipcMain\b""",
    re.MULTILINE,
)
GO_SINGLE_IMPORT_RE = re.compile(r"""^\s*import\s+(?:[A-Za-z0-9_.]+\s+)?["]([^"]+)["]""", re.MULTILINE)
GO_BLOCK_IMPORT_RE = re.compile(r"""\bimport\s*\(([^)]*)\)""", re.DOTALL)
GO_SPEC_RE = re.compile(r"""^\s*(?:[A-Za-z0-9_.]+\s+)?["]([^"]+)["]""", re.MULTILINE)


def _make_violation(file_path: Path, line: int, rule: str, detail: str) -> dict[str, Any]:
    return {
        "file": str(file_path),
        "line": int(line),
        "rule": rule,
        "detail": detail,
    }


def _posix_rel(path: Path, base: Path | None) -> str:
    if base is not None:
        try:
            return path.resolve().relative_to(base.resolve()).as_posix()
        except ValueError:
            pass
    return path.as_posix()


def _detect_roles(path: Path, rel_posix: str) -> list[str]:
    roles: list[str] = []
    name = path.name.lower()
    parts = [p.lower() for p in Path(rel_posix).parts[:-1]]
    if "tests" in parts or "test" in parts or name.startswith("test_") or name.endswith("_test.py"):
        return roles

    if (
        name.endswith("_pure.py")
        or name.endswith(".pure.py")
        or name.endswith(".pure.ts")
        or name.endswith(".pure.tsx")
        or name.endswith(".pure.js")
        or name.endswith(".pure.jsx")
        or name.endswith("_pure.go")
        or "pure" in parts
        or "domain" in parts
    ):
        roles.append("pure")

    if (
        name.endswith("_ro.py")
        or name.endswith(".readonly.py")
        or name.endswith("_audit.py")
        or name == "reviewer.py"
        or "readonly" in parts
    ):
        roles.append("readonly")

    if (
        name.endswith(".renderer.ts")
        or name.endswith(".renderer.tsx")
        or name.endswith(".renderer.js")
        or name.endswith(".renderer.jsx")
        or name.endswith(".client.ts")
        or name.endswith(".client.tsx")
        or name.endswith(".client.js")
        or name.endswith(".client.jsx")
    ):
        roles.append("renderer")

    return roles


def _validate_string_list_field(
    source_path: Path,
    section: dict[str, Any],
    field_name: str,
    merged: dict[str, Any],
    config_violations: list[dict[str, Any]],
) -> None:
    if field_name not in section:
        return
    values = section.get(field_name)
    if not isinstance(values, list) or not all(isinstance(item, str) for item in values):
        config_violations.append(
            _make_violation(
                source_path,
                1,
                "invalid_arch_config",
                f"{field_name} must be a list of strings",
            )
        )
        return
    for item in values:
        if item.strip():
            merged[field_name].append(item.strip())


def _validate_and_merge_section(
    source_path: Path,
    section: Any,
    merged: dict[str, Any],
    config_violations: list[dict[str, Any]],
) -> None:
    if not isinstance(section, dict):
        config_violations.append(
            _make_violation(
                source_path,
                1,
                "invalid_arch_config",
                "architecture_boundaries section must be a TOML table",
            )
        )
        return

    unknown_keys = sorted(set(section.keys()) - ALLOWED_SECTION_KEYS)
    if unknown_keys:
        config_violations.append(
            _make_violation(
                source_path,
                1,
                "invalid_arch_config",
                f"Unknown key(s) in architecture_boundaries config: {', '.join(unknown_keys)}",
            )
        )

    for bool_key in ("enabled", "enabled_in_waves"):
        if bool_key in section and not isinstance(section.get(bool_key), bool):
            config_violations.append(
                _make_violation(
                    source_path,
                    1,
                    "invalid_arch_config",
                    f"architecture_boundaries.{bool_key} must be a boolean",
                )
            )

    if "rules" in section:
        rules = section.get("rules")
        if not isinstance(rules, list):
            config_violations.append(
                _make_violation(
                    source_path,
                    1,
                    "invalid_arch_config",
                    "architecture_boundaries.rules must be a list of rule tables",
                )
            )
        else:
            for idx, item in enumerate(rules):
                if not isinstance(item, dict):
                    config_violations.append(
                        _make_violation(
                            source_path,
                            1,
                            "invalid_arch_config",
                            f"Invalid rule entry at index {idx}: must be a table",
                        )
                    )
                    continue
                unknown_rule_keys = sorted(set(item.keys()) - ALLOWED_RULE_KEYS)
                if unknown_rule_keys:
                    config_violations.append(
                        _make_violation(
                            source_path,
                            1,
                            "invalid_arch_config",
                            f"Unknown key(s) in rule entry at index {idx}: {', '.join(unknown_rule_keys)}",
                        )
                    )
                    continue
                if (
                    not isinstance(item.get("from_glob"), str)
                    or not item.get("from_glob", "").strip()
                    or not isinstance(item.get("forbid_imports"), list)
                    or not all(isinstance(f, str) for f in item.get("forbid_imports", []))
                    or ("name" in item and not isinstance(item.get("name"), str))
                ):
                    config_violations.append(
                        _make_violation(
                            source_path,
                            1,
                            "invalid_arch_config",
                            f"Invalid rule entry at index {idx}: requires string 'from_glob' and list[str] 'forbid_imports'",
                        )
                    )
                    continue
                merged["rules"].append(item)

    _validate_string_list_field(source_path, section, "forbidden_readonly_imports", merged, config_violations)
    _validate_string_list_field(source_path, section, "forbidden_pure_imports", merged, config_violations)
    _validate_string_list_field(source_path, section, "forbidden_renderer_imports", merged, config_violations)


def _load_arch_config(
    repo_dir: Path | None,
    config_path: str | Path | None,
) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    merged: dict[str, Any] = {
        "rules": [],
        "forbidden_readonly_imports": [],
        "forbidden_pure_imports": [],
        "forbidden_renderer_imports": [],
    }
    config_violations: list[dict[str, Any]] = []

    if config_path is not None:
        cfg_file = Path(config_path).expanduser()
        if cfg_file.is_file():
            try:
                global_cfg = tomllib.loads(cfg_file.read_text(encoding="utf-8"))
                if "architecture_boundaries" in global_cfg:
                    _validate_and_merge_section(
                        cfg_file,
                        global_cfg.get("architecture_boundaries"),
                        merged,
                        config_violations,
                    )
            except (OSError, tomllib.TOMLDecodeError) as exc:
                config_violations.append(
                    _make_violation(cfg_file, 1, "invalid_arch_config", f"Failed to parse config TOML: {exc}")
                )
        else:
            config_violations.append(
                _make_violation(cfg_file, 1, "invalid_arch_config", f"Config file not found: {cfg_file}")
            )
    else:
        try:
            global_cfg = load_config(None)
            if "architecture_boundaries" in global_cfg:
                _validate_and_merge_section(
                    Path("sf-config.toml"),
                    global_cfg.get("architecture_boundaries"),
                    merged,
                    config_violations,
                )
        except FileNotFoundError:
            pass
        except (OSError, tomllib.TOMLDecodeError) as exc:
            config_violations.append(
                _make_violation(
                    Path("sf-config.toml"),
                    1,
                    "invalid_arch_config",
                    f"Failed to parse sf-config.toml: {exc}",
                )
            )

    if repo_dir is not None:
        local_arch = repo_dir / ".sf-arch.toml"
        if local_arch.is_file():
            try:
                local_data = tomllib.loads(local_arch.read_text(encoding="utf-8"))
                if not isinstance(local_data, dict):
                    config_violations.append(
                        _make_violation(
                            local_arch,
                            1,
                            "invalid_arch_config",
                            ".sf-arch.toml root must be a TOML table",
                        )
                    )
                elif "architecture_boundaries" in local_data:
                    extra_root_keys = sorted(set(local_data.keys()) - {"architecture_boundaries"})
                    if extra_root_keys:
                        config_violations.append(
                            _make_violation(
                                local_arch,
                                1,
                                "invalid_arch_config",
                                f"Unknown root key(s) in .sf-arch.toml: {', '.join(extra_root_keys)}",
                            )
                        )
                    _validate_and_merge_section(
                        local_arch,
                        local_data.get("architecture_boundaries"),
                        merged,
                        config_violations,
                    )
                else:
                    _validate_and_merge_section(local_arch, local_data, merged, config_violations)
            except (OSError, tomllib.TOMLDecodeError) as exc:
                config_violations.append(
                    _make_violation(
                        local_arch,
                        1,
                        "invalid_arch_config",
                        f"Failed to parse .sf-arch.toml: {exc}",
                    )
                )

    return merged, config_violations


def _collect_files(repo_dir: Path | None, paths: list[str | Path] | None) -> list[Path]:
    targets: list[Path] = []
    if paths:
        for raw in paths:
            candidate = Path(raw).expanduser()
            if not candidate.is_absolute() and repo_dir is not None:
                candidate = repo_dir / candidate
            if candidate.is_file():
                if candidate.suffix.lower() in ALL_SUPPORTED_EXTS:
                    targets.append(candidate)
            elif candidate.is_dir():
                for child in sorted(candidate.rglob("*")):
                    if any(part in SKIP_DIRS for part in child.parts):
                        continue
                    if child.is_file() and child.suffix.lower() in ALL_SUPPORTED_EXTS:
                        targets.append(child)
    elif repo_dir is not None and repo_dir.is_dir():
        for child in sorted(repo_dir.rglob("*")):
            if any(part in SKIP_DIRS for part in child.parts):
                continue
            if child.is_file() and child.suffix.lower() in ALL_SUPPORTED_EXTS:
                targets.append(child)

    deduped: list[Path] = []
    seen: set[Path] = set()
    for path in targets:
        resolved = path.resolve()
        if resolved not in seen:
            seen.add(resolved)
            deduped.append(path)
    return deduped


def _import_matches(imported: str, forbidden: str) -> bool:
    imp = imported.strip()
    forb = forbidden.strip()
    if not imp or not forb:
        return False
    if any(ch in forb for ch in ("*", "?", "[")):
        return fnmatch.fnmatch(imp, forb)
    if imp == forb:
        return True
    if imp.startswith(f"{forb}.") or imp.startswith(f"{forb}/"):
        return True
    if forb.endswith(".main.ts") or forb.endswith(".server.ts"):
        return imp.endswith(forb)
    return False


def _dotted_name(node: ast.AST) -> str | None:
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute):
        parent = _dotted_name(node.value)
        if parent:
            return f"{parent}.{node.attr}"
    return None


def _resolve_dotted(raw_name: str | None, alias_map: dict[str, str]) -> str | None:
    if not raw_name:
        return None
    head, *rest = raw_name.split(".")
    resolved = alias_map.get(head, head)
    return ".".join([resolved, *rest]) if rest else resolved


def _annotation_is_path(ann: ast.AST | None, alias_map: dict[str, str]) -> bool:
    if ann is None:
        return False
    if isinstance(ann, ast.Constant) and isinstance(ann.value, str):
        token = ann.value.strip()
        return token in PATH_CONSTRUCTOR_NAMES or token.endswith(".Path") or token == "Path"
    dotted = _resolve_dotted(_dotted_name(ann), alias_map)
    if dotted and dotted in PATH_CONSTRUCTOR_NAMES:
        return True
    if isinstance(ann, ast.BinOp) and isinstance(ann.op, ast.BitOr):
        return _annotation_is_path(ann.left, alias_map) or _annotation_is_path(ann.right, alias_map)
    if isinstance(ann, ast.Subscript):
        if _annotation_is_path(ann.slice, alias_map):
            return True
        if isinstance(ann.slice, ast.Tuple):
            return any(_annotation_is_path(elt, alias_map) for elt in ann.slice.elts)
    return False


def _is_path_expr(expr: ast.AST, path_vars: set[str], alias_map: dict[str, str]) -> bool:
    if isinstance(expr, ast.Name):
        return expr.id in path_vars
    if isinstance(expr, ast.BinOp) and isinstance(expr.op, ast.Div):
        return _is_path_expr(expr.left, path_vars, alias_map)
    if isinstance(expr, ast.Call):
        resolved = _resolve_dotted(_dotted_name(expr.func), alias_map)
        if resolved in PATH_CONSTRUCTOR_NAMES:
            return True
        if isinstance(expr.func, ast.Attribute) and expr.func.attr in PATH_RETURNING_METHODS:
            if _is_path_expr(expr.func.value, path_vars, alias_map):
                return True
            owner = _resolve_dotted(_dotted_name(expr.func.value), alias_map)
            if owner in PATH_CONSTRUCTOR_NAMES:
                return True
    if isinstance(expr, ast.Attribute) and expr.attr in PATH_RETURNING_ATTRS:
        return _is_path_expr(expr.value, path_vars, alias_map)
    return False


def _is_sqlite_readonly_connect(node: ast.Call) -> bool:
    uri_true = False
    for kw in node.keywords:
        if kw.arg == "uri" and isinstance(kw.value, ast.Constant) and kw.value.value is True:
            uri_true = True
    if not uri_true:
        return False
    db_arg: ast.AST | None = None
    if node.args:
        db_arg = node.args[0]
    else:
        for kw in node.keywords:
            if kw.arg == "database":
                db_arg = kw.value
                break
    if isinstance(db_arg, ast.Constant) and isinstance(db_arg.value, str):
        return "mode=ro" in db_arg.value
    return False


def _extract_open_mode(node: ast.Call, positional_idx: int) -> str | None:
    for kw in node.keywords:
        if kw.arg == "mode" and isinstance(kw.value, ast.Constant) and isinstance(kw.value.value, str):
            return kw.value.value
    if len(node.args) > positional_idx:
        arg = node.args[positional_idx]
        if isinstance(arg, ast.Constant) and isinstance(arg.value, str):
            return arg.value
    return None


def _is_write_open_mode(mode: str | None) -> bool:
    if not mode:
        return False
    return any(ch in mode for ch in WRITE_OPEN_MODE_CHARS)


def _collect_scope_path_vars(
    stmts: list[ast.stmt],
    inherited: set[str],
    alias_map: dict[str, str],
) -> set[str]:
    path_vars = set(inherited)
    for stmt in stmts:
        if isinstance(stmt, ast.Assign):
            is_path = _is_path_expr(stmt.value, path_vars, alias_map)
            for target in stmt.targets:
                if isinstance(target, ast.Name):
                    if is_path:
                        path_vars.add(target.id)
                    else:
                        path_vars.discard(target.id)
        elif isinstance(stmt, ast.AnnAssign) and isinstance(stmt.target, ast.Name):
            is_path = _annotation_is_path(stmt.annotation, alias_map) or (
                stmt.value is not None and _is_path_expr(stmt.value, path_vars, alias_map)
            )
            if is_path:
                path_vars.add(stmt.target.id)
            else:
                path_vars.discard(stmt.target.id)
    return path_vars


def _extract_python_imports_and_calls(
    tree: ast.AST,
) -> tuple[
    list[tuple[int, str]],
    list[tuple[int, str]],
    list[tuple[int, str]],
    list[tuple[int, str]],
]:
    imports: list[tuple[int, str]] = []
    alias_map: dict[str, str] = {}
    calls: list[tuple[int, str]] = []
    call_strings: list[tuple[int, str]] = []
    file_mutations: list[tuple[int, str]] = []

    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                imports.append((node.lineno, alias.name))
                local_name = alias.asname or alias.name.split(".")[0]
                alias_map[local_name] = alias.name
        elif isinstance(node, ast.ImportFrom):
            mod = node.module or ""
            if mod:
                imports.append((node.lineno, mod))
            for alias in node.names:
                if alias.name == "*":
                    continue
                full = f"{mod}.{alias.name}" if mod else alias.name
                imports.append((node.lineno, full))
                local_name = alias.asname or alias.name
                alias_map[local_name] = full

    def _visit_expr_calls(expr: ast.AST, path_vars: set[str]) -> None:
        for sub in ast.walk(expr):
            if not isinstance(sub, ast.Call):
                continue
            raw_name = _dotted_name(sub.func)
            full_call = _resolve_dotted(raw_name, alias_map)
            if full_call:
                calls.append((sub.lineno, full_call))

            if full_call in STDLIB_FILE_OPEN_CALLS:
                mode = _extract_open_mode(sub, 1)
                if _is_write_open_mode(mode):
                    file_mutations.append((sub.lineno, f"{full_call}(..., mode={mode!r})"))
            elif full_call == "sqlite3.connect":
                if not _is_sqlite_readonly_connect(sub):
                    file_mutations.append((sub.lineno, "sqlite3.connect(...)"))
            elif isinstance(sub.func, ast.Attribute):
                attr = sub.func.attr
                receiver = sub.func.value
                if attr in UNAMBIGUOUS_PATH_MUTATION_METHODS:
                    file_mutations.append((sub.lineno, f".{attr}(...)"))
                elif attr in AMBIGUOUS_PATH_MUTATION_METHODS:
                    if _is_path_expr(receiver, path_vars, alias_map):
                        file_mutations.append((sub.lineno, f"Path.{attr}(...)"))
                elif attr == "open":
                    if _is_path_expr(receiver, path_vars, alias_map):
                        mode = _extract_open_mode(sub, 0)
                        if _is_write_open_mode(mode):
                            file_mutations.append((sub.lineno, f"Path.open(..., mode={mode!r})"))

            arg_tokens: list[str] = []
            for arg in list(sub.args) + [kw.value for kw in sub.keywords]:
                if isinstance(arg, ast.Constant) and isinstance(arg.value, str):
                    arg_tokens.append(arg.value)
                elif isinstance(arg, (ast.List, ast.Tuple)):
                    parts = [
                        elt.value
                        for elt in arg.elts
                        if isinstance(elt, ast.Constant) and isinstance(elt.value, str)
                    ]
                    if parts:
                        arg_tokens.append(" ".join(parts))
            if arg_tokens:
                call_strings.append((sub.lineno, " ".join(arg_tokens)))

    def _visit_block(stmts: list[ast.stmt], inherited_path_vars: set[str]) -> None:
        path_vars = _collect_scope_path_vars(stmts, inherited_path_vars, alias_map)
        for stmt in stmts:
            if isinstance(stmt, (ast.FunctionDef, ast.AsyncFunctionDef)):
                for dec in stmt.decorator_list:
                    _visit_expr_calls(dec, path_vars)
                fn_path_vars = set(path_vars)
                all_args = [
                    *stmt.args.posonlyargs,
                    *stmt.args.args,
                    *stmt.args.kwonlyargs,
                ]
                if stmt.args.vararg:
                    all_args.append(stmt.args.vararg)
                if stmt.args.kwarg:
                    all_args.append(stmt.args.kwarg)
                for arg in all_args:
                    if _annotation_is_path(arg.annotation, alias_map):
                        fn_path_vars.add(arg.arg)
                    else:
                        fn_path_vars.discard(arg.arg)
                _visit_block(stmt.body, fn_path_vars)
            elif isinstance(stmt, ast.ClassDef):
                for dec in stmt.decorator_list:
                    _visit_expr_calls(dec, path_vars)
                for base in stmt.bases:
                    _visit_expr_calls(base, path_vars)
                _visit_block(stmt.body, path_vars)
            elif isinstance(stmt, (ast.If, ast.While)):
                _visit_expr_calls(stmt.test, path_vars)
                _visit_block(stmt.body, path_vars)
                _visit_block(stmt.orelse, path_vars)
            elif isinstance(stmt, (ast.For, ast.AsyncFor)):
                _visit_expr_calls(stmt.iter, path_vars)
                _visit_block(stmt.body, path_vars)
                _visit_block(stmt.orelse, path_vars)
            elif isinstance(stmt, (ast.With, ast.AsyncWith)):
                for item in stmt.items:
                    _visit_expr_calls(item.context_expr, path_vars)
                _visit_block(stmt.body, path_vars)
            elif isinstance(stmt, ast.Try):
                _visit_block(stmt.body, path_vars)
                for handler in stmt.handlers:
                    _visit_block(handler.body, path_vars)
                _visit_block(stmt.orelse, path_vars)
                _visit_block(stmt.finalbody, path_vars)
            else:
                _visit_expr_calls(stmt, path_vars)

    if isinstance(tree, ast.Module):
        _visit_block(tree.body, set())

    return imports, calls, call_strings, file_mutations


def _line_for_offset(content: str, offset: int) -> int:
    return content.count("\n", 0, offset) + 1


def _extract_js_imports(content: str) -> list[tuple[int, str]]:
    found: list[tuple[int, str]] = []
    for regex in (JS_IMPORT_FROM_RE, JS_REQUIRE_RE, JS_DYNAMIC_IMPORT_RE):
        for match in regex.finditer(content):
            found.append((_line_for_offset(content, match.start()), match.group(1)))
    for match in JS_ELECTRON_IPC_MAIN_RE.finditer(content):
        found.append((_line_for_offset(content, match.start()), "electron.ipcMain"))
    return found


def _extract_go_imports(content: str) -> list[tuple[int, str]]:
    found: list[tuple[int, str]] = []
    for match in GO_SINGLE_IMPORT_RE.finditer(content):
        found.append((_line_for_offset(content, match.start()), match.group(1)))
    for block in GO_BLOCK_IMPORT_RE.finditer(content):
        block_offset = block.start(1)
        for spec in GO_SPEC_RE.finditer(block.group(1)):
            found.append((_line_for_offset(content, block_offset + spec.start()), spec.group(1)))
    return found


def _is_renderer_forbidden_target(target: str) -> bool:
    normalized = target.strip()
    if normalized in RENDERER_FORBIDDEN_IMPORTS:
        return True
    lower = normalized.lower()
    for suffix in (".main", ".main.ts", ".main.tsx", ".main.js", ".server", ".server.ts", ".server.tsx", ".server.js"):
        if lower.endswith(suffix):
            return True
    return False


def _check_sf_gates_layers(
    path: Path,
    imports: list[tuple[int, str]],
) -> list[dict[str, Any]]:
    violations: list[dict[str, Any]] = []
    if path.parent.name != "sf_gates" or path.suffix.lower() != ".py":
        return violations
    stem = path.stem

    if stem in SF_GATES_FOUNDATION_MODULES:
        for lineno, imp in imports:
            if imp == "sf_gates" or imp.startswith("sf_gates."):
                sibling = imp.split(".")[1] if "." in imp else ""
                if sibling and sibling != stem:
                    violations.append(
                        _make_violation(
                            path,
                            lineno,
                            "sf_gates_foundation_layer",
                            f"Foundation module {stem}.py must not import sibling {imp}",
                        )
                    )

    if stem in SF_GATES_LEAF_MODULES:
        for lineno, imp in imports:
            if imp == "sf_gates.cli" or imp.startswith("sf_gates.cli."):
                violations.append(
                    _make_violation(
                        path,
                        lineno,
                        "sf_gates_leaf_no_cli",
                        f"Gate leaf module {stem}.py must not import {imp}",
                    )
                )

    return violations


def _scan_file(
    path: Path,
    repo_dir: Path | None,
    arch_cfg: dict[str, Any],
) -> tuple[list[str], list[dict[str, Any]]]:
    rel_posix = _posix_rel(path, repo_dir)
    roles = _detect_roles(path, rel_posix)
    violations: list[dict[str, Any]] = []

    try:
        content = path.read_text(encoding="utf-8")
    except OSError as exc:
        violations.append(_make_violation(path, 1, "read_error", str(exc)))
        return roles, violations

    suffix = path.suffix.lower()
    imports: list[tuple[int, str]] = []
    calls: list[tuple[int, str]] = []
    call_strings: list[tuple[int, str]] = []
    file_mutations: list[tuple[int, str]] = []

    if suffix in PYTHON_EXTS:
        try:
            tree = ast.parse(content, filename=str(path))
        except SyntaxError as exc:
            violations.append(_make_violation(path, exc.lineno or 1, "syntax_error", str(exc.msg)))
            return roles, violations
        imports, calls, call_strings, file_mutations = _extract_python_imports_and_calls(tree)
    elif suffix in JS_EXTS:
        imports = _extract_js_imports(content)
    elif suffix in GO_EXTS:
        imports = _extract_go_imports(content)

    if "pure" in roles:
        extra_pure_forbidden = set(PURE_FORBIDDEN_IMPORTS) | set(arch_cfg.get("forbidden_pure_imports", []))
        for lineno, imp in imports:
            for forbidden in extra_pure_forbidden:
                if _import_matches(imp, forbidden):
                    violations.append(
                        _make_violation(
                            path,
                            lineno,
                            "pure_role_forbidden_import",
                            f"Pure module must not import {imp}",
                        )
                    )
                    break
        reported_pure_lines: set[int] = set()
        for lineno, call_name in calls:
            if call_name in PURE_FORBIDDEN_CALLS:
                reported_pure_lines.add(lineno)
                violations.append(
                    _make_violation(
                        path,
                        lineno,
                        "pure_role_forbidden_call",
                        f"Pure module must not call {call_name}",
                    )
                )
        for lineno, mut_desc in file_mutations:
            if lineno in reported_pure_lines:
                continue
            violations.append(
                _make_violation(
                    path,
                    lineno,
                    "pure_role_forbidden_call",
                    f"Pure module must not call mutating operation {mut_desc}",
                )
            )

    if "readonly" in roles:
        reported_ro_lines: set[tuple[int, str]] = set()
        for lineno, call_name in calls:
            if call_name in READONLY_FORBIDDEN_CALLS:
                reported_ro_lines.add((lineno, call_name))
                violations.append(
                    _make_violation(
                        path,
                        lineno,
                        "readonly_role_forbidden_call",
                        f"Read-only module must not call {call_name}",
                    )
                )
        for lineno, mut_desc in file_mutations:
            if any(line == lineno for line, _ in reported_ro_lines):
                continue
            violations.append(
                _make_violation(
                    path,
                    lineno,
                    "readonly_role_forbidden_call",
                    f"Read-only module must not call mutating operation {mut_desc}",
                )
            )
        for lineno, text in call_strings:
            lowered = text.lower()
            for cmd in READONLY_FORBIDDEN_COMMANDS:
                if cmd.lower() in lowered:
                    violations.append(
                        _make_violation(
                            path,
                            lineno,
                            "readonly_role_forbidden_command",
                            f"Read-only module must not invoke '{cmd}'",
                        )
                    )
        for lineno, imp in imports:
            for forbidden in arch_cfg.get("forbidden_readonly_imports", []):
                if _import_matches(imp, forbidden):
                    violations.append(
                        _make_violation(
                            path,
                            lineno,
                            "readonly_role_forbidden_import",
                            f"Read-only module must not import {imp}",
                        )
                    )
                    break

    if "renderer" in roles:
        extra_renderer_forbidden = set(arch_cfg.get("forbidden_renderer_imports", []))
        for lineno, imp in imports:
            if _is_renderer_forbidden_target(imp) or any(
                _import_matches(imp, forb) for forb in extra_renderer_forbidden
            ):
                violations.append(
                    _make_violation(
                        path,
                        lineno,
                        "renderer_role_forbidden_import",
                        f"Renderer/client module must not import {imp}",
                    )
                )

    violations.extend(_check_sf_gates_layers(path, imports))

    for rule in arch_cfg.get("rules", []):
        pattern = str(rule.get("from_glob", ""))
        if not pattern:
            continue
        if fnmatch.fnmatch(rel_posix, pattern) or fnmatch.fnmatch(path.name, pattern):
            forbid_list = rule.get("forbid_imports", [])
            rule_name = str(rule.get("name") or f"layer_rule:{pattern}")
            for lineno, imp in imports:
                for forbidden in forbid_list:
                    if _import_matches(imp, str(forbidden)):
                        violations.append(
                            _make_violation(
                                path,
                                lineno,
                                rule_name,
                                f"File matching '{pattern}' must not import '{imp}' (forbids '{forbidden}')",
                            )
                        )
                        break

    return roles, violations


def run_arch_boundaries(
    *,
    repo_dir: str | Path | None = None,
    paths: list[str | Path] | None = None,
    config_path: str | Path | None = None,
) -> dict[str, Any]:
    resolved_repo = Path(repo_dir).expanduser().resolve() if repo_dir else None
    arch_cfg, config_violations = _load_arch_config(resolved_repo, config_path)
    files = _collect_files(resolved_repo, paths)

    violations: list[dict[str, Any]] = list(config_violations)
    role_summary: dict[str, int] = {"pure": 0, "readonly": 0, "renderer": 0}

    for file_path in files:
        roles, file_violations = _scan_file(file_path, resolved_repo, arch_cfg)
        for role in roles:
            role_summary[role] = role_summary.get(role, 0) + 1
        violations.extend(file_violations)

    return {
        "ok": len(violations) == 0,
        "analysis_mode": "static_ast",
        "files_scanned": len(files),
        "violation_count": len(violations),
        "violations": violations,
        "role_summary": role_summary,
    }
