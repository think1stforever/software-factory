from __future__ import annotations

import json
import plistlib
import py_compile
import re
import shutil
import sys
import tomllib
from pathlib import Path
from typing import Any

import yaml

from sf_gates.common import resolve_tool_bin, run_cmd

SKIP_DIRS = {".git", ".venv", "venv", "__pycache__", "node_modules", ".pytest_cache", ".ruff_cache", ".uv-cache", "dist", "build"}


def _gather_targets(repo_dir: Path | None, paths: list[str | Path]) -> list[Path]:
    roots = [Path(p).expanduser() for p in paths] if paths else ([repo_dir] if repo_dir else [Path.cwd()])
    files: list[Path] = []
    for root in roots:
        if not root.exists():
            continue
        if root.is_file():
            files.append(root)
        else:
            for child in sorted(root.rglob("*")):
                if any(part in SKIP_DIRS for part in child.parts):
                    continue
                if child.is_file():
                    files.append(child)
    return files


def run_static_suite(
    *,
    repo_dir: str | Path | None = None,
    paths: list[str | Path] | None = None,
) -> dict[str, Any]:
    repo = Path(repo_dir).expanduser().resolve() if repo_dir else None
    files = _gather_targets(repo, paths or [])
    checks: list[dict[str, Any]] = []
    failures: list[str] = []

    py_files = [f for f in files if f.suffix.lower() == ".py"]
    json_files = [f for f in files if f.suffix.lower() == ".json"]
    toml_files = [f for f in files if f.suffix.lower() == ".toml"]
    yaml_files = [f for f in files if f.suffix.lower() in {".yaml", ".yml"}]
    tf_files = [f for f in files if f.suffix.lower() == ".tf"]
    go_files = [f for f in files if f.suffix.lower() == ".go"]

    if py_files:
        py_errors: list[str] = []
        for f in py_files:
            try:
                py_compile.compile(str(f), doraise=True)
            except py_compile.PyCompileError as exc:
                py_errors.append(f"{f}: {exc.msg}")
        checks.append({"tool": "py_compile", "files": len(py_files), "ok": len(py_errors) == 0})
        failures.extend(py_errors)

        ruff_candidate = resolve_tool_bin("ruff")
        ruff_bin = ruff_candidate if Path(ruff_candidate).is_file() else shutil.which("ruff")
        if ruff_bin:
            rc, out, err = run_cmd([ruff_bin, "check", *[str(f) for f in py_files]])
            checks.append({"tool": "ruff", "files": len(py_files), "ok": rc == 0})
            if rc != 0:
                failures.append((out or err).strip()[:300])

    if json_files:
        json_errors: list[str] = []
        for f in json_files:
            try:
                json.loads(f.read_text(encoding="utf-8"))
            except Exception as exc:
                json_errors.append(f"{f}: {exc}")
        checks.append({"tool": "json_parse", "files": len(json_files), "ok": len(json_errors) == 0})
        failures.extend(json_errors)

    if toml_files:
        toml_errors: list[str] = []
        for f in toml_files:
            try:
                tomllib.loads(f.read_text(encoding="utf-8"))
            except Exception as exc:
                toml_errors.append(f"{f}: {exc}")
        checks.append({"tool": "toml_parse", "files": len(toml_files), "ok": len(toml_errors) == 0})
        failures.extend(toml_errors)

    if yaml_files:
        yaml_errors: list[str] = []
        for f in yaml_files:
            try:
                list(yaml.safe_load_all(f.read_text(encoding="utf-8")))
            except Exception as exc:
                yaml_errors.append(f"{f}: {exc}")
        checks.append({"tool": "yaml_parse", "files": len(yaml_files), "ok": len(yaml_errors) == 0})
        failures.extend(yaml_errors)

    if go_files and repo and (repo / "go.mod").exists():
        go_bin = shutil.which("go")
        if go_bin:
            rc, out, err = run_cmd([go_bin, "vet", "./..."], cwd=repo)
            checks.append({"tool": "go_vet", "files": len(go_files), "ok": rc == 0})
            if rc != 0:
                failures.append((out or err).strip()[:300])

    if tf_files:
        tf_bin = shutil.which("terraform")
        if tf_bin:
            target = str(repo) if repo else str(tf_files[0].parent)
            rc, out, err = run_cmd([tf_bin, "fmt", "-check", "-recursive", target])
            checks.append({"tool": "terraform_fmt", "files": len(tf_files), "ok": rc == 0})
            if rc != 0:
                failures.append((out or err).strip()[:300])

    laptop_infra_errors: list[str] = []

    def _is_test_or_gate_path(p: Path) -> bool:
        lower_parts = {part.lower() for part in p.parts}
        if lower_parts & {"tests", "test", "fixtures", "sf_gates"}:
            return True
        return p.name.startswith("test_")

    def _is_scheduled_launchd_plist(pf: Path) -> bool:
        try:
            raw = pf.read_bytes()
        except OSError:
            return False
        try:
            parsed = plistlib.loads(raw)
        except Exception:
            return False
        if not isinstance(parsed, dict):
            return False
        has_label = bool(parsed.get("Label"))
        has_prog = bool(parsed.get("ProgramArguments") or parsed.get("Program"))
        has_sched = any(
            k in parsed and parsed[k] is not None and parsed[k] is not False
            for k in ("StartInterval", "StartCalendarInterval", "KeepAlive", "RunAtLoad")
        )
        return has_label and has_prog and has_sched

    for pf in files:
        if pf.suffix.lower() != ".plist":
            continue
        if _is_test_or_gate_path(pf):
            continue
        if _is_scheduled_launchd_plist(pf):
            laptop_infra_errors.append(
                f"{pf}: laptop-tethered launchd plist is forbidden for shared/team automation"
            )

    shell_or_make_exts = {".sh", ".zsh", ".bash", ".ps1"}
    launchctl_install_re = re.compile(
        r"(?:^|\s)(?:launchctl\s+(?:bootstrap|load)\b|crontab\s+(?!-l\b)(?:-[ru]\b|\S)|\bcrontab\s*$)",
        re.IGNORECASE | re.MULTILINE,
    )
    user_home_re = re.compile(r"/Users/[A-Za-z0-9._-]+/")

    for f in files:
        if _is_test_or_gate_path(f):
            continue
        ext = f.suffix.lower()
        is_makefile = f.name == "Makefile" or f.name.startswith("Makefile.")
        if ext not in shell_or_make_exts and not is_makefile and ext not in {".yml", ".yaml", ".py"}:
            continue
        try:
            text = f.read_text(encoding="utf-8", errors="ignore")
        except OSError:
            continue

        if ext in shell_or_make_exts or is_makefile:
            active_lines = [
                ln for ln in text.splitlines()
                if ln.strip() and not ln.strip().startswith("#") and not re.match(r"^echo\b", ln.strip(), re.IGNORECASE)
            ]
            active_text = "\n".join(active_lines)
            if launchctl_install_re.search(active_text):
                laptop_infra_errors.append(
                    f"{f}: invokes launchctl bootstrap/load or crontab (use Snowflake Tasks, SPCS, GitHub Actions, or Azure)"
                )
            elif any(tok in f.name.lower() for tok in ("sync", "deploy", "cron", "schedule", "daemon")) and user_home_re.search(active_text):
                laptop_infra_errors.append(f"{f}: hardcoded /Users/<user>/ path in scheduled/sync/deploy script")
        elif ext in {".yml", ".yaml"} and ".github" in f.parts and "workflows" in f.parts:
            try:
                parsed_wf = yaml.safe_load(text)
            except yaml.YAMLError:
                parsed_wf = None
            on_cfg = None
            if isinstance(parsed_wf, dict):
                on_cfg = parsed_wf.get("on") if "on" in parsed_wf else parsed_wf.get(True)
            if isinstance(on_cfg, dict) and "schedule" in on_cfg and user_home_re.search(text):
                laptop_infra_errors.append(f"{f}: hardcoded /Users/<user>/ path in scheduled GitHub workflow")
        elif ext == ".py" and f.name.lower().startswith("sync_"):
            for line in text.splitlines():
                stripped = line.strip()
                if not stripped or stripped.startswith("#"):
                    continue
                if user_home_re.search(stripped) and "environ.get" not in stripped and "getenv" not in stripped:
                    laptop_infra_errors.append(f"{f}: hardcoded /Users/<user>/ path in sync script")
                    break

    checks.append({"tool": "zero_laptop_tethered_infra", "files": len(files), "ok": len(laptop_infra_errors) == 0})
    failures.extend(laptop_infra_errors)

    return {
        "ok": len(failures) == 0,
        "python_executable": sys.executable,
        "files_inspected": len(files),
        "checks": checks,
        "failures": failures[:15],
    }
