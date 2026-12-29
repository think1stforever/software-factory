from __future__ import annotations

import argparse
import fnmatch
import importlib
import os
import re
import tomllib
from pathlib import Path
from typing import Any

from sf_gates.common import HOME_DIR, load_config, resolve_harness_home, resolve_tool_bin, run_cmd, run_cmd_bytes

DEFAULT_ALLOWED_MARKDOWN_GLOBS = [
    "README.md",
    "CHANGELOG.md",
    "CONTRIBUTING.md",
    "LICENSE.md",
    "AGENTS.md",
    "CLAUDE.md",
    "SKILL.md",
    "**/SKILL.md",
    "docs/adr/*.md",
    "ADR/*.md",
    "wiki/**/*.md",
    "references/**/*.md",
    "prompts/**/*.md",
]

CODE_SPAN_RE = re.compile(r"`([^`\n]+)`")
SF_GATES_CMD_RE = re.compile(r"\bsf-gates\s+([a-z][a-z0-9-]+)\b")
CONFIG_SECTION_RE = re.compile(r"`\[([a-zA-Z0-9_.-]+)\]`")


def _make_violation(file_path: str, rule: str, detail: str, line: int = 1) -> dict[str, Any]:
    return {
        "file": file_path,
        "line": line,
        "rule": rule,
        "detail": detail,
    }


def _normalize_git_rel_path(raw: str) -> str:
    if os.name == "nt":
        return raw.replace("\\", "/")
    return raw


def _load_optional_config(config_path: str | Path | None) -> dict[str, Any]:
    try:
        return load_config(config_path)
    except (FileNotFoundError, OSError, tomllib.TOMLDecodeError):
        return {}


def _discover_live_cli_subcommands(
    known_subcommands: list[str] | None,
) -> tuple[list[str], str | None]:
    if known_subcommands is not None:
        cleaned = sorted({cmd.strip() for cmd in known_subcommands if cmd and cmd.strip()})
        if not cleaned:
            return [], "Provided known_subcommands list is empty"
        return cleaned, None

    discovered: set[str] = set()
    try:
        cli_mod = importlib.import_module("sf_gates.cli")
        build_parser = getattr(cli_mod, "build_parser", None)
        if not callable(build_parser):
            return [], "sf_gates.cli.build_parser is missing or not callable"
        parser = build_parser()
        for action in getattr(parser, "_actions", []):
            if isinstance(action, argparse._SubParsersAction) and isinstance(action.choices, dict):
                discovered.update(str(k) for k in action.choices.keys())
    except Exception as exc:
        return [], f"Failed to load live sf_gates.cli parser: {exc}"

    if not discovered:
        return [], "Live sf_gates.cli.build_parser() exposed zero subcommands"

    return sorted(discovered), None


def _matches_any_glob(rel_posix: str, globs: list[str]) -> bool:
    rel_clean = rel_posix.lstrip("./")
    for pattern in globs:
        pat = pattern.strip()
        if not pat:
            continue
        if fnmatch.fnmatch(rel_clean, pat):
            return True
        if pat.startswith("**/") and fnmatch.fnmatch(rel_clean, pat[3:]):
            return True
        if "/**/" in pat:
            prefix, suffix = pat.split("/**/", 1)
            if rel_clean.startswith(f"{prefix}/") and fnmatch.fnmatch(rel_clean[len(prefix) + 1 :], suffix):
                return True
        if pat.endswith("/**/*.md"):
            prefix = pat[: -len("/**/*.md")]
            if rel_clean.startswith(f"{prefix}/") and rel_clean.endswith(".md"):
                return True
    return False


def _git_is_repo(git_bin: str, repo_dir: Path) -> bool:
    rc, out, _ = run_cmd([git_bin, "rev-parse", "--is-inside-work-tree"], cwd=repo_dir, timeout=15)
    return rc == 0 and out.strip().lower() == "true"


def _decode_git_path_token(raw: bytes | str) -> str:
    if isinstance(raw, str):
        return _normalize_git_rel_path(raw)
    if os.name == "nt":
        decoded = raw.decode("utf-8", errors="surrogateescape")
    else:
        decoded = os.fsdecode(raw)
    return _normalize_git_rel_path(decoded)


def _decode_git_error_bytes(err: bytes, out: bytes, rc: int) -> str:
    raw = err or out
    text = raw.decode("utf-8", errors="replace").strip()
    return text or f"exit {rc}"


def _parse_porcelain_v1_z_new_markdown(stdout: bytes | str) -> set[str]:
    found: set[str] = set()
    tokens: list[bytes | str] = stdout.split(b"\x00") if isinstance(stdout, bytes) else stdout.split("\x00")
    i = 0
    n = len(tokens)
    while i < n:
        entry = tokens[i]
        i += 1
        if not entry or len(entry) < 4:
            continue
        if isinstance(entry, bytes):
            header = entry[:3].decode("ascii", errors="replace")
            path_a = _decode_git_path_token(entry[3:])
        else:
            header = entry[:3]
            path_a = _decode_git_path_token(entry[3:])
        x = header[0]
        y = header[1]
        code = header[:2]
        if x in ("R", "C") or y in ("R", "C"):
            if i < n:
                i += 1
            if (x == "C" or y == "C" or x == "R" or y == "R") and path_a.lower().endswith(".md"):
                found.add(path_a)
        elif (code == "??" or "A" in code) and path_a.lower().endswith(".md"):
            found.add(path_a)
    return found


def _collect_new_markdown_files(
    repo_dir: Path,
    base_ref: str | None,
) -> tuple[list[str], list[dict[str, Any]]]:
    git_bin = resolve_tool_bin("git")
    errors: list[dict[str, Any]] = []
    if not _git_is_repo(git_bin, repo_dir):
        if base_ref:
            errors.append(
                _make_violation(
                    str(repo_dir),
                    "git_diff_failed",
                    f"Cannot evaluate --base-ref '{base_ref}': '{repo_dir}' is not a git work tree",
                    1,
                )
            )
        return [], errors

    found: set[str] = set()
    rc_status, status_out, status_err = run_cmd_bytes(
        [git_bin, "status", "--porcelain=v1", "-z", "-uall"],
        cwd=repo_dir,
        timeout=30,
    )
    if rc_status != 0:
        errors.append(
            _make_violation(
                str(repo_dir),
                "git_status_failed",
                f"git status failed: {_decode_git_error_bytes(status_err, status_out, rc_status)}",
                1,
            )
        )
        return [], errors
    found.update(_parse_porcelain_v1_z_new_markdown(status_out))

    if base_ref is not None:
        ref_clean = base_ref.strip()
        if not ref_clean or ref_clean.startswith("-"):
            errors.append(
                _make_violation(
                    str(repo_dir),
                    "git_diff_failed",
                    f"Invalid --base-ref '{base_ref}': commit ref could not be resolved",
                    1,
                )
            )
            return sorted(found), errors
        rc_ref, ref_out, ref_err = run_cmd(
            [git_bin, "rev-parse", "--verify", "--quiet", f"{ref_clean}^{{commit}}"],
            cwd=repo_dir,
            timeout=15,
        )
        resolved_sha = ref_out.strip()
        if rc_ref != 0 or not resolved_sha:
            errors.append(
                _make_violation(
                    str(repo_dir),
                    "git_diff_failed",
                    f"Invalid --base-ref '{base_ref}': {(ref_err or ref_out).strip() or 'commit ref could not be resolved'}",
                    1,
                )
            )
            return sorted(found), errors
        rc_diff, diff_out, diff_err = run_cmd_bytes(
            [git_bin, "diff", "--name-only", "--diff-filter=A", "-z", resolved_sha, "--"],
            cwd=repo_dir,
            timeout=30,
        )
        if rc_diff != 0:
            errors.append(
                _make_violation(
                    str(repo_dir),
                    "git_diff_failed",
                    f"git diff failed for --base-ref '{base_ref}': {_decode_git_error_bytes(diff_err, diff_out, rc_diff)}",
                    1,
                )
            )
            return sorted(found), errors
        for raw_path in diff_out.split(b"\x00"):
            if not raw_path:
                continue
            rel_path = _decode_git_path_token(raw_path)
            if rel_path.lower().endswith(".md"):
                found.add(rel_path)

    return sorted(found), errors


def _collect_parity_markdown_files(repo_dir: Path | None, harness_home: str | Path | None) -> list[Path]:
    targets: list[Path] = []
    if harness_home is not None:
        base = Path(harness_home).expanduser().resolve()
        agents_md = base / "AGENTS.md"
        if agents_md.is_file():
            targets.append(agents_md)
        skills_dir = base / "skills"
        if skills_dir.is_dir():
            targets.extend(sorted(skills_dir.glob("*/SKILL.md")))
    elif repo_dir is not None:
        agents_md = repo_dir / "AGENTS.md"
        if agents_md.is_file():
            targets.append(agents_md)
        skills_dir = repo_dir / "skills"
        if skills_dir.is_dir():
            targets.extend(sorted(skills_dir.glob("*/SKILL.md")))
    else:
        default_home = resolve_harness_home()
        agents_md = default_home / "AGENTS.md"
        if agents_md.is_file():
            targets.append(agents_md)
        skills_dir = default_home / "skills"
        if skills_dir.is_dir():
            targets.extend(sorted(skills_dir.glob("*/SKILL.md")))

    deduped: list[Path] = []
    seen: set[Path] = set()
    for path in targets:
        resolved = path.resolve()
        if resolved not in seen:
            seen.add(resolved)
            deduped.append(path)
    return deduped


def _check_markdown_parity(
    md_path: Path,
    known_cmds: set[str],
    config_keys: set[str],
) -> list[dict[str, Any]]:
    violations: list[dict[str, Any]] = []
    try:
        content = md_path.read_text(encoding="utf-8")
    except OSError as exc:
        violations.append(_make_violation(str(md_path), "read_error", str(exc), 1))
        return violations

    for lineno, line in enumerate(content.splitlines(), start=1):
        for span_match in CODE_SPAN_RE.finditer(line):
            span = span_match.group(1)
            for cmd_match in SF_GATES_CMD_RE.finditer(span):
                subcmd = cmd_match.group(1)
                if subcmd not in known_cmds:
                    violations.append(
                        _make_violation(
                            str(md_path),
                            "stale_cli_reference",
                            f"Unknown sf-gates subcommand '{subcmd}' in code span `{span}`",
                            lineno,
                        )
                    )

        if config_keys and "sf-config.toml" in line:
            for sec_match in CONFIG_SECTION_RE.finditer(line):
                section_name = sec_match.group(1)
                top_key = section_name.split(".", 1)[0]
                if top_key not in config_keys:
                    violations.append(
                        _make_violation(
                            str(md_path),
                            "stale_config_section",
                            f"Unknown sf-config.toml section '[{section_name}]'",
                            lineno,
                        )
                    )

    return violations


def run_doc_sprawl(
    *,
    repo_dir: str | Path | None = None,
    base_ref: str | None = None,
    allow_md: list[str] | None = None,
    check_cli_parity: bool = True,
    harness_home: str | Path | None = None,
    config_path: str | Path | None = None,
    known_subcommands: list[str] | None = None,
) -> dict[str, Any]:
    resolved_repo = Path(repo_dir).expanduser().resolve() if repo_dir else None
    cfg = _load_optional_config(config_path)

    allowed_globs = list(DEFAULT_ALLOWED_MARKDOWN_GLOBS)
    doc_cfg = cfg.get("doc_sprawl")
    if isinstance(doc_cfg, dict):
        extra_globs = doc_cfg.get("allowed_markdown_globs")
        if isinstance(extra_globs, list):
            allowed_globs.extend(str(item) for item in extra_globs if isinstance(item, str) and item.strip())
    if allow_md:
        allowed_globs.extend(str(item) for item in allow_md if isinstance(item, str) and item.strip())

    violations: list[dict[str, Any]] = []
    checked_markdown_files: list[str] = []

    if resolved_repo is not None and resolved_repo.is_dir():
        new_md_files, diff_errors = _collect_new_markdown_files(resolved_repo, base_ref)
        violations.extend(diff_errors)
        checked_markdown_files.extend(new_md_files)
        for rel_md in new_md_files:
            if not _matches_any_glob(rel_md, allowed_globs):
                violations.append(
                    _make_violation(
                        rel_md,
                        "unsolicited_markdown",
                        f"Newly added or untracked markdown file '{rel_md}' is not in allowed markdown globs",
                        1,
                    )
                )

    sorted_cmds, discovery_error = _discover_live_cli_subcommands(known_subcommands)
    if check_cli_parity:
        if discovery_error:
            violations.append(
                _make_violation(
                    "sf_gates.cli",
                    "cli_parser_load_failed",
                    discovery_error,
                    1,
                )
            )
        else:
            known_set = set(sorted_cmds)
            config_keys = {str(k) for k in cfg.keys()} if isinstance(cfg, dict) else set()
            parity_files = _collect_parity_markdown_files(resolved_repo, harness_home)
            for md_path in parity_files:
                checked_markdown_files.append(str(md_path))
                violations.extend(_check_markdown_parity(md_path, known_set, config_keys))

    return {
        "ok": len(violations) == 0,
        "violation_count": len(violations),
        "violations": violations,
        "checked_markdown_files": checked_markdown_files,
        "known_subcommands": sorted_cmds,
    }
