from __future__ import annotations

import os
import plistlib
import shutil
import sys
import tempfile
from pathlib import Path
from typing import Any

from sf_gates.common import HOME_DIR, load_config, resolve_tool_bin, run_cmd

USER_LOCAL_BIN = HOME_DIR / ".local" / "bin"
UV_PYTHON_312 = (
    HOME_DIR
    / ".local"
    / "share"
    / "uv"
    / "python"
    / "cpython-3.12-macos-aarch64-none"
    / "bin"
    / "python3.12"
)
SNOWFLAKE_TOKEN_FILE = Path(
    os.environ.get(
        "SNOWFLAKE_PAT_FILE",
        str(HOME_DIR / "Documents" / "secret things" / "Snowflake-token-secret.txt"),
    )
)


def _resolve_python_ok() -> bool:
    if sys.platform == "darwin":
        if UV_PYTHON_312.exists():
            return True
        if sys.version_info >= (3, 11) and sys.executable and not sys.executable.startswith("/usr/bin/"):
            return Path(sys.executable).is_file()
        return False
    if sys.version_info >= (3, 11) and sys.executable and Path(sys.executable).is_file():
        return True
    py_found = shutil.which("python") or shutil.which("python3")
    return bool(py_found and Path(py_found).is_file())


PR_COPILOT_CONVERGENCE_REQUIRED_KEYS = (
    "enabled",
    "mandatory_on_every_push",
    "require_copilot_review_on_head",
    "require_zero_unresolved_threads",
    "inspect_details_blocks",
    "inspect_top_level_comments",
    "resolve_threads_via_graphql",
    "re_request_copilot_after_push",
    "forbid_pausing_mid_loop",
)


def validate_pr_copilot_convergence_policy(
    cfg: dict[str, Any],
    *,
    config_path: str | Path | None = None,
) -> list[str]:
    from sf_gates.common import DEFAULT_CONFIG_PATH

    target = Path(config_path).expanduser().resolve() if config_path else DEFAULT_CONFIG_PATH.resolve()
    is_live_config = target == DEFAULT_CONFIG_PATH.resolve()
    if "pr_copilot_convergence" not in cfg:
        if is_live_config:
            return ["Missing required [pr_copilot_convergence] section in live sf-config.toml"]
        return []
    copilot_cfg = cfg.get("pr_copilot_convergence")
    if not isinstance(copilot_cfg, dict):
        return ["pr_copilot_convergence must be a TOML table"]
    return [
        f"pr_copilot_convergence.{k} must be true"
        for k in PR_COPILOT_CONVERGENCE_REQUIRED_KEYS
        if copilot_cfg.get(k) is not True
    ]


def run_preflight(
    *,
    repo_dir: str | Path | None = None,
    check_worktree: bool = False,
    dod_file: str | Path | None = None,
    require_locked_dod: bool = False,
    config_path: str | Path | None = None,
) -> dict[str, Any]:
    import json

    errors: list[str] = []
    warnings: list[str] = []
    checks: dict[str, Any] = {}

    try:
        cfg = load_config(config_path)
        checks["config_valid"] = True
        checks["schema_version"] = cfg.get("schema_version")
        max_local = cfg.get("code_review", {}).get("max_local_review_rounds", 2)
        if isinstance(max_local, bool) or not isinstance(max_local, int) or max_local < 1 or max_local > 2:
            errors.append(f"Invalid code_review.max_local_review_rounds (must be 1..2): {max_local!r}")
        else:
            checks["max_local_review_rounds"] = max_local
        copilot_errors = validate_pr_copilot_convergence_policy(cfg, config_path=config_path)
        checks["pr_copilot_convergence_valid"] = len(copilot_errors) == 0
        errors.extend(copilot_errors)
    except Exception as exc:
        cfg = {}
        checks["config_valid"] = False
        errors.append(f"Invalid sf-config.toml: {exc}")

    if dod_file is not None:
        dpath = Path(dod_file).expanduser().resolve()
        if not dpath.is_file():
            checks["dod_locked"] = False
            errors.append(f"DoD file not found: {dpath}")
        else:
            try:
                raw_dod = json.loads(dpath.read_text(encoding="utf-8"))
                dod_obj = raw_dod.get("definition_of_done", raw_dod) if isinstance(raw_dod, dict) else {}
                status_val = str(dod_obj.get("status", "")).strip() if isinstance(dod_obj, dict) else ""
                criteria_val = dod_obj.get("criteria", []) if isinstance(dod_obj, dict) else []
                from sf_gates.dod import has_concrete_criteria_list

                is_locked = (
                    status_val == "locked"
                    and isinstance(criteria_val, list)
                    and has_concrete_criteria_list([str(x) for x in criteria_val])
                )
                checks["dod_locked"] = is_locked
                checks["dod_status"] = status_val
                if require_locked_dod and not is_locked:
                    errors.append(f"DoD at {dpath} is not locked with concrete criteria (status={status_val!r})")
            except Exception as exc:
                checks["dod_locked"] = False
                errors.append(f"Invalid DoD JSON at {dpath}: {exc}")
    elif require_locked_dod:
        checks["dod_locked"] = False
        errors.append("require_locked_dod=True requires --dod-file pointing to a locked DoD or VERIFICATION.json")

    toolchain: dict[str, bool] = {}
    for name in ("uv", "git", "gh"):
        resolved_bin = resolve_tool_bin(name)
        exists = Path(resolved_bin).is_file()
        toolchain[name] = exists
        if not exists:
            errors.append(f"Missing required binary: {resolved_bin}")
    toolchain["python312"] = _resolve_python_ok()
    if not toolchain["python312"]:
        errors.append(f"Missing Python >= 3.11 runtime (expected {UV_PYTHON_312} or active interpreter)")
    checks["toolchain"] = toolchain

    pat_file = Path(
        os.environ.get("SNOWFLAKE_PAT_FILE", str(SNOWFLAKE_TOKEN_FILE))
    ).expanduser()
    checks["snowflake_pat_present"] = pat_file.exists() and pat_file.stat().st_size > 0
    if not checks["snowflake_pat_present"]:
        warnings.append("Snowflake PAT file missing or empty")

    infra_cfg = cfg.get("infrastructure_hygiene", {})
    forbid_daemons = bool(infra_cfg.get("forbid_laptop_team_daemons", True))
    vendor_prefixes = (
        "com.apple.",
        "com.citrix.",
        "com.jamf",
        "com.microsoft.",
        "com.crowdstrike.",
        "com.nexthink.",
        "com.paloaltonetworks.",
        "com.google.",
        "com.rapid7.",
        "com.tenablesecurity.",
    )
    raw_forbidden = infra_cfg.get("forbidden_paths", ["~/Library/LaunchAgents"])
    scan_dirs: list[Path] = []
    for raw_p in raw_forbidden:
        s = str(raw_p)
        if s.startswith("~/"):
            scan_dirs.append(HOME_DIR / s[2:])
        elif s == "~":
            scan_dirs.append(HOME_DIR)
        else:
            scan_dirs.append(Path(s))

    detected_plists: list[str] = []
    detected_paths: list[str] = []
    if forbid_daemons:
        for sdir in scan_dirs:
            if not sdir.is_dir():
                continue
            for p in sorted(sdir.glob("*.plist")):
                lname = p.name.lower()
                if any(lname.startswith(pfx) for pfx in vendor_prefixes):
                    continue
                try:
                    parsed = plistlib.loads(p.read_bytes())
                except Exception:
                    continue
                if not isinstance(parsed, dict):
                    continue
                label = str(parsed.get("Label", "")).lower()
                if any(label.startswith(pfx) for pfx in vendor_prefixes):
                    continue
                has_prog = bool(parsed.get("ProgramArguments") or parsed.get("Program"))
                has_sched = any(
                    k in parsed and parsed[k] is not None and parsed[k] is not False
                    for k in ("StartInterval", "StartCalendarInterval", "KeepAlive", "RunAtLoad")
                )
                if has_prog and has_sched:
                    detected_plists.append(p.name)
                    detected_paths.append(str(p))

    checks["laptop_tethered_launch_agents"] = detected_plists
    if detected_paths:
        warnings.append(
            f"Laptop-tethered LaunchAgents detected: {', '.join(detected_paths)}"
        )

    if repo_dir is not None:
        repo = Path(repo_dir).expanduser().resolve()
        git_bin = resolve_tool_bin("git")
        if not repo.exists():
            errors.append(f"Repo path does not exist: {repo}")
        else:
            rc, out, err = run_cmd([git_bin, "-C", str(repo), "rev-parse", "--is-inside-work-tree"])
            if rc != 0 or out.strip() != "true":
                errors.append(f"Not a git work tree: {repo} ({err.strip()})")
            else:
                _, branch_out, _ = run_cmd([git_bin, "-C", str(repo), "rev-parse", "--abbrev-ref", "HEAD"])
                _, status_out, _ = run_cmd([git_bin, "-C", str(repo), "status", "--porcelain"])
                dirty_lines = [line for line in status_out.splitlines() if line.strip()]
                checks["repo"] = {
                    "path": str(repo),
                    "branch": branch_out.strip(),
                    "clean": len(dirty_lines) == 0,
                    "dirty_count": len(dirty_lines),
                }
                if dirty_lines:
                    warnings.append(f"Working tree has {len(dirty_lines)} uncommitted path(s)")
                if check_worktree:
                    default_wt_root = tempfile.gettempdir()
                    raw_wt_root = str(cfg.get("execution", {}).get("worktree_root", default_wt_root))
                    if os.name == "nt" and raw_wt_root == "/tmp":
                        raw_wt_root = default_wt_root
                    worktree_root = Path(raw_wt_root).expanduser().resolve()
                    temp_root = Path(default_wt_root).resolve()
                    allowed_roots = [worktree_root]
                    if temp_root not in allowed_roots:
                        allowed_roots.append(temp_root)
                    dot_git = repo / ".git"
                    is_linked_wt = dot_git.is_file()
                    under_wt_root = any(root in repo.parents or repo == root for root in allowed_roots)
                    checks["worktree_isolated"] = is_linked_wt and under_wt_root
                    if not checks["worktree_isolated"]:
                        errors.append(
                            f"Repo {repo} is not an isolated linked worktree under {worktree_root}"
                        )

    return {
        "ok": len(errors) == 0,
        "checks": checks,
        "errors": errors,
        "warnings": warnings,
    }
