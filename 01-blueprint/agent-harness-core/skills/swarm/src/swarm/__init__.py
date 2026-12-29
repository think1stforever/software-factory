from __future__ import annotations

import ctypes
import hashlib
import inspect
import json
import os
import platform
import re
import shutil
import subprocess
import sys
import tempfile
import time
import tomllib
from collections.abc import Iterable, Mapping, Sequence
from pathlib import Path
from typing import Any

DEFAULT_MAX_CONCURRENCY = 12
MIN_HIGH_THROUGHPUT_STREAMS = 8
DEFAULT_MAX_STREAMS_CEILING = 16
DEFAULT_BAND_STREAMS: dict[str, int] = {
    "GREEN": 12,
    "YELLOW": 8,
    "ORANGE": 4,
    "RED": 2,
}
DEFAULT_BAND_VERIFY_MODE: dict[str, str] = {
    "GREEN": "full",
    "YELLOW": "diff",
    "ORANGE": "diff",
    "RED": "minimal",
}

ALLOWED_MODEL_THINKING: dict[str, frozenset[str]] = {
    "github-copilot/gemini-4-hydrogen": frozenset({"medium", "high", "xhigh"}),
    "github-copilot/gemini-4-neon": frozenset({"high", "xhigh"}),
    "github-copilot/gpt-6.2-sol": frozenset({"medium", "high", "xhigh"}),
    "github-copilot/gpt-6.1-terra": frozenset({"high"}),
}

DEFAULT_SF_CONFIG_PATH = Path.home() / ".software-factory" / "sf-config.toml"

TIER_PRESETS: dict[str, tuple[str, str]] = {
    "crud_fast": ("github-copilot/gemini-4-hydrogen", "medium"),
    "crud_alt": ("github-copilot/gpt-6.1-terra", "high"),
    "complex_code": ("github-copilot/gemini-4-neon", "high"),
    "complex_alt": ("github-copilot/gpt-6.2-sol", "high"),
    "docs_routine": ("github-copilot/gemini-4-hydrogen", "high"),
    "docs_architecture": ("github-copilot/gemini-4-neon", "xhigh"),
    "scouting_fast": ("github-copilot/gemini-4-hydrogen", "medium"),
    "scouting_deep_cache": ("github-copilot/gpt-6.2-sol", "medium"),
}


def _load_sf_config(config_path: Path | None = None) -> dict[str, Any]:
    target = config_path if config_path is not None else DEFAULT_SF_CONFIG_PATH
    if not target.is_file():
        return {}
    try:
        data = tomllib.loads(target.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def _effective_tier_presets(config_path: Path | None = None) -> dict[str, tuple[str, str]]:
    presets = dict(TIER_PRESETS)
    cfg = _load_sf_config(config_path)
    tiers_cfg = cfg.get("model_routing", {}).get("tiers", {})
    if not isinstance(tiers_cfg, dict):
        return presets
    for tier_name, entry in tiers_cfg.items():
        if not isinstance(entry, dict) or tier_name == "ui_ux_spec_readonly":
            continue
        model = str(entry.get("model", "")).strip()
        thinking = str(entry.get("thinking", "")).strip()
        if model in ALLOWED_MODEL_THINKING and thinking in ALLOWED_MODEL_THINKING[model]:
            presets[str(tier_name)] = (model, thinking)
    for alias, src_tier in (("crud_alt", "crud_fast"), ("complex_alt", "complex_code")):
        entry = tiers_cfg.get(src_tier)
        if isinstance(entry, dict):
            alt_m = str(entry.get("alt_model", "")).strip()
            alt_t = str(entry.get("alt_thinking", "")).strip()
            if alt_m in ALLOWED_MODEL_THINKING and alt_t in ALLOWED_MODEL_THINKING[alt_m]:
                presets[alias] = (alt_m, alt_t)
    return presets

ALLOWED_VERIFIER_MODELS = frozenset(
    {
        "github-copilot/gemini-4-hydrogen",
        "github-copilot/gemini-4-neon",
        "github-copilot/gpt-6.2-sol",
    }
)
ALLOWED_VERIFIER_THINKING = frozenset({"high", "xhigh"})

DEFAULT_WORKER_MODEL = "github-copilot/gemini-4-neon"
DEFAULT_WORKER_THINKING = "high"
DEFAULT_VERIFIER_MODEL = "github-copilot/gemini-4-hydrogen"
DEFAULT_VERIFIER_THINKING = "high"

VALID_WORKSPACES = frozenset({"inherit", "branch"})
VALID_ROLES = frozenset({"worker", "verifier"})


def _validate_model_roster(model: str, thinking: str) -> None:
    allowed_thinking = ALLOWED_MODEL_THINKING.get(model)
    if allowed_thinking is None:
        allowed_models = ", ".join(sorted(ALLOWED_MODEL_THINKING))
        raise ValueError(
            f"Disallowed model {model!r}. Allowed models: {allowed_models}."
        )
    if thinking not in allowed_thinking:
        allowed_levels = ", ".join(sorted(allowed_thinking))
        raise ValueError(
            f"Disallowed thinking {thinking!r} for {model!r}. "
            f"Allowed thinking: {allowed_levels}."
        )


def _validate_verifier_roster(model: str, thinking: str) -> None:
    _validate_model_roster(model, thinking)
    if model not in ALLOWED_VERIFIER_MODELS:
        allowed_models = ", ".join(sorted(ALLOWED_VERIFIER_MODELS))
        raise ValueError(
            f"Disallowed verifier model {model!r}. Allowed verifier models: {allowed_models}."
        )
    if thinking not in ALLOWED_VERIFIER_THINKING:
        allowed_levels = ", ".join(sorted(ALLOWED_VERIFIER_THINKING))
        raise ValueError(
            f"Disallowed verifier thinking {thinking!r}. Allowed verifier thinking: {allowed_levels}."
        )


def _slugify(value: str) -> str:
    slug = re.sub(r"[^a-zA-Z0-9._-]+", "-", value.strip()).strip("-.")
    if not slug:
        raise ValueError(f"Invalid worker name for worktree: {value!r}")
    return slug


def _format_bullets(items: Sequence[str], empty_label: str) -> str:
    cleaned = [str(item).strip() for item in items if str(item).strip()]
    if not cleaned:
        return f"- {empty_label}"
    return "\n".join(f"- {item}" for item in cleaned)


def _resolve_git_bin() -> str:
    exe_name = "git.exe" if os.name == "nt" else "git"
    local_git = Path.home() / ".local" / "bin" / exe_name
    if local_git.is_file() and (os.name == "nt" or os.access(local_git, os.X_OK)):
        return str(local_git)
    found = shutil.which("git")
    if found:
        return found
    return "git"


def _run_git(repo_root: Path, args: Sequence[str]) -> str:
    proc = subprocess.run(
        [_resolve_git_bin(), "-C", str(repo_root), *args],
        check=False,
        capture_output=True,
        text=True,
    )
    if proc.returncode != 0:
        detail = (proc.stderr or proc.stdout).strip()
        raise RuntimeError(
            f"git {' '.join(args)} failed (exit {proc.returncode}): {detail}"
        )
    return proc.stdout.strip()


def _resolve_sf_gates_bin() -> str | None:
    exe_name = "sf-gates.exe" if os.name == "nt" else "sf-gates"
    local_bin = Path.home() / ".local" / "bin" / exe_name
    if local_bin.is_file() and (os.name == "nt" or os.access(local_bin, os.X_OK)):
        return str(local_bin)
    found = shutil.which("sf-gates")
    return found


def _read_os_ram_usage_pct() -> tuple[float, float, float]:
    sys_name = platform.system().lower()
    if sys_name == "darwin":
        try:
            mem_proc = subprocess.run(
                ["sysctl", "-n", "hw.memsize"],
                check=False,
                capture_output=True,
                text=True,
                timeout=3,
            )
            vm_proc = subprocess.run(
                ["vm_stat"],
                check=False,
                capture_output=True,
                text=True,
                timeout=3,
            )
            if mem_proc.returncode == 0 and vm_proc.returncode == 0:
                total_bytes = int(mem_proc.stdout.strip())
                page_size = 4096
                m_page = re.search(r"page size of (\d+) bytes", vm_proc.stdout)
                if m_page:
                    page_size = int(m_page.group(1))
                pages: dict[str, int] = {}
                for line in vm_proc.stdout.splitlines():
                    if ":" not in line:
                        continue
                    k, v = line.split(":", 1)
                    digits = re.sub(r"[^0-9]", "", v)
                    if digits:
                        pages[k.strip().lower()] = int(digits)
                free_pages = (
                    pages.get("pages free", 0)
                    + pages.get("pages inactive", 0)
                    + pages.get("pages speculative", 0)
                    + pages.get("pages purgeable", 0)
                )
                avail_bytes = min(total_bytes, free_pages * page_size)
                used_pct = max(0.0, min(100.0, ((total_bytes - avail_bytes) / total_bytes) * 100.0))
                gib = 1024.0 ** 3
                return round(used_pct, 1), round(avail_bytes / gib, 2), round(total_bytes / gib, 2)
        except Exception:
            pass
    elif os.name == "nt":
        try:
            class _MemoryStatusEx(ctypes.Structure):
                _fields_ = [
                    ("dwLength", ctypes.c_ulong),
                    ("dwMemoryLoad", ctypes.c_ulong),
                    ("ullTotalPhys", ctypes.c_ulonglong),
                    ("ullAvailPhys", ctypes.c_ulonglong),
                    ("ullTotalPageFile", ctypes.c_ulonglong),
                    ("ullAvailPageFile", ctypes.c_ulonglong),
                    ("ullTotalVirtual", ctypes.c_ulonglong),
                    ("ullAvailVirtual", ctypes.c_ulonglong),
                    ("ullAvailExtendedVirtual", ctypes.c_ulonglong),
                ]

            stat = _MemoryStatusEx()
            stat.dwLength = ctypes.sizeof(_MemoryStatusEx)
            if ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(stat)):
                gib = 1024.0 ** 3
                return (
                    round(float(stat.dwMemoryLoad), 1),
                    round(stat.ullAvailPhys / gib, 2),
                    round(stat.ullTotalPhys / gib, 2),
                )
        except Exception:
            pass
    else:
        meminfo = Path("/proc/meminfo")
        if meminfo.is_file():
            try:
                kv: dict[str, int] = {}
                for line in meminfo.read_text(encoding="utf-8").splitlines():
                    parts = line.split(":")
                    if len(parts) == 2:
                        num = re.findall(r"\d+", parts[1])
                        if num:
                            kv[parts[0].strip()] = int(num[0])
                total_kb = kv.get("MemTotal", 0)
                avail_kb = kv.get("MemAvailable", kv.get("MemFree", 0))
                if total_kb > 0:
                    used_pct = max(0.0, min(100.0, ((total_kb - avail_kb) / total_kb) * 100.0))
                    gib_kb = 1024.0 ** 2
                    return round(used_pct, 1), round(avail_kb / gib_kb, 2), round(total_kb / gib_kb, 2)
            except Exception:
                pass
    return 40.0, 16.0, 32.0


def _classify_ram_band(used_pct: float) -> str:
    if used_pct >= 88.0:
        return "RED"
    if used_pct >= 78.0:
        return "ORANGE"
    if used_pct >= 65.0:
        return "YELLOW"
    return "GREEN"


def _band_limits_from_config(cfg: Mapping[str, Any]) -> tuple[dict[str, int], int, bool]:
    gov_cfg = cfg.get("resource_governor")
    if not isinstance(gov_cfg, Mapping):
        gov_cfg = {}
    exec_cfg = cfg.get("execution")
    if not isinstance(exec_cfg, Mapping):
        exec_cfg = {}

    band_streams = dict(DEFAULT_BAND_STREAMS)
    bands_map = gov_cfg.get("bands")
    if isinstance(bands_map, Mapping):
        for band_key in ("GREEN", "YELLOW", "ORANGE", "RED"):
            entry = bands_map.get(band_key) or bands_map.get(band_key.lower())
            if isinstance(entry, Mapping) and isinstance(entry.get("streams"), int):
                band_streams[band_key] = max(1, int(entry["streams"]))
            elif isinstance(entry, int):
                band_streams[band_key] = max(1, int(entry))
    for band_key in ("GREEN", "YELLOW", "ORANGE", "RED"):
        direct_key = f"{band_key.lower()}_streams"
        if isinstance(gov_cfg.get(direct_key), int):
            band_streams[band_key] = max(1, int(gov_cfg[direct_key]))

    max_streams = DEFAULT_MAX_STREAMS_CEILING
    for raw_max in (gov_cfg.get("max_streams"), exec_cfg.get("max_streams")):
        if isinstance(raw_max, int) and raw_max >= 1:
            max_streams = int(raw_max)
            break

    auto_cleanup = bool(gov_cfg.get("auto_cleanup_always", True))
    return band_streams, max_streams, auto_cleanup


def _try_sf_gates_memory_governor(
    *,
    run_cleanup: bool,
    dry_run: bool,
) -> dict[str, Any] | None:
    sf_bin = _resolve_sf_gates_bin()
    if not sf_bin:
        return None
    cmd = [sf_bin, "memory-governor"]
    if dry_run:
        cmd.append("--dry-run")
    elif not run_cleanup:
        cmd.append("--no-cleanup")
    try:
        proc = subprocess.run(
            cmd,
            check=False,
            capture_output=True,
            text=True,
            timeout=15,
        )
    except Exception:
        return None
    if proc.returncode != 0:
        return None
    raw = (proc.stdout or "").strip()
    if not raw:
        return None
    try:
        parsed = json.loads(raw)
    except Exception:
        return None
    return parsed if isinstance(parsed, dict) else None


def normalize_governor_budget(
    gov_payload: Mapping[str, Any],
    *,
    requested_max: int | None = None,
    config_path: Path | None = None,
    effective_cleanup: bool = False,
    dry_run: bool = False,
) -> dict[str, Any]:
    if requested_max is not None and requested_max < 1:
        raise ValueError("requested_max must be >= 1 when provided")
    cfg = _load_sf_config(config_path)
    band_streams, max_streams, _ = _band_limits_from_config(cfg)
    raw_band = str(gov_payload.get("band") or "GREEN").strip().upper()
    band = raw_band if raw_band in band_streams else "GREEN"
    raw_rec = gov_payload.get("recommended_streams")
    raw_eff = gov_payload.get("effective_max_concurrency")
    if isinstance(raw_rec, int) and raw_rec >= 1:
        recommended = max(1, int(raw_rec))
    elif isinstance(raw_eff, int) and raw_eff >= 1:
        recommended = max(1, int(raw_eff))
    else:
        recommended = band_streams[band]
    verify_mode = str(
        gov_payload.get("verify_mode") or DEFAULT_BAND_VERIFY_MODE.get(band, "diff")
    )
    raw_projects = gov_payload.get("active_projects")
    active_projects = list(raw_projects) if isinstance(raw_projects, list) else []
    cleanup_summary = (
        dict(gov_payload["cleanup"])
        if isinstance(gov_payload.get("cleanup"), Mapping)
        else {"ran": effective_cleanup, "dry_run": dry_run, "reclaimed_mb": 0}
    )
    if requested_max is None:
        if isinstance(raw_eff, int) and raw_eff >= 1:
            effective_max = int(raw_eff)
        else:
            effective_max = recommended
    elif band in ("ORANGE", "RED"):
        effective_max = min(int(requested_max), band_streams[band])
    else:
        effective_max = min(int(requested_max), max(max_streams, recommended))
    banner = str(gov_payload.get("banner") or "").strip()
    if not banner:
        banner = (
            f"Band={band} | recommended_streams={recommended} | "
            f"effective_max_concurrency={effective_max} | verify_mode={verify_mode}"
        )
    normalized = dict(gov_payload)
    normalized.update(
        {
            "band": band,
            "recommended_streams": recommended,
            "effective_max_concurrency": effective_max,
            "verify_mode": verify_mode,
            "active_projects": active_projects,
            "banner": banner,
            "cleanup": cleanup_summary,
        }
    )
    return normalized


def resolve_stream_budget(
    *,
    requested_max: int | None = None,
    config_path: Path | None = None,
    run_cleanup: bool = True,
    dry_run: bool = False,
) -> dict[str, Any]:
    if requested_max is not None and requested_max < 1:
        raise ValueError("requested_max must be >= 1 when provided")

    cfg = _load_sf_config(config_path)
    band_streams, max_streams, auto_cleanup_always = _band_limits_from_config(cfg)
    effective_cleanup = bool(run_cleanup and auto_cleanup_always and not dry_run)

    gov_payload = _try_sf_gates_memory_governor(
        run_cleanup=effective_cleanup,
        dry_run=dry_run,
    )

    if gov_payload is not None:
        return normalize_governor_budget(
            gov_payload,
            requested_max=requested_max,
            config_path=config_path,
            effective_cleanup=effective_cleanup,
            dry_run=dry_run,
        )

    used_pct, avail_gib, total_gib = _read_os_ram_usage_pct()
    band = _classify_ram_band(used_pct)
    recommended = band_streams[band]
    verify_mode = DEFAULT_BAND_VERIFY_MODE.get(band, "diff")
    cleanup_summary = {
        "ran": False,
        "dry_run": dry_run,
        "reclaimed_mb": 0,
        "source": "stdlib_fallback",
        "ram_used_pct": used_pct,
        "ram_avail_gib": avail_gib,
        "ram_total_gib": total_gib,
    }
    if requested_max is None:
        effective_max = recommended
    elif band in ("ORANGE", "RED"):
        effective_max = min(int(requested_max), band_streams[band])
    else:
        effective_max = min(int(requested_max), max(max_streams, recommended))
    banner = (
        f"Band={band} | recommended_streams={recommended} | "
        f"effective_max_concurrency={effective_max} | verify_mode={verify_mode}"
    )
    return {
        "band": band,
        "recommended_streams": recommended,
        "effective_max_concurrency": effective_max,
        "verify_mode": verify_mode,
        "active_projects": [],
        "banner": banner,
        "cleanup": cleanup_summary,
    }


def build_worker_prompt(
    name: str,
    brief: str,
    *,
    owned_paths: Sequence[str] = (),
    off_limits: Sequence[str] = (),
    checks: Sequence[str] = (),
    topic: str = "main",
    role: str = "worker",
    resource_context: str | None = None,
) -> str:
    if not name or not name.strip():
        raise ValueError("name must be a non-empty string")
    if not brief or not brief.strip():
        raise ValueError("brief must be a non-empty string")
    if role not in VALID_ROLES:
        raise ValueError(
            f"Invalid role {role!r}. Expected one of: {', '.join(sorted(VALID_ROLES))}."
        )

    owned_block = _format_bullets(owned_paths, "None explicitly assigned; confirm scope on board before editing.")
    off_limits_block = _format_bullets(off_limits, "None beyond other workers' owned paths.")
    checks_block = _format_bullets(checks, "Run targeted tests and linters for your touched files.")

    if role == "verifier":
        role_rules = (
            "Role: Read-only verifier.\n"
            "- Never edit, create, or delete product files.\n"
            "- Inspect worker changes, run verification checks, and report concrete defects with file/line evidence.\n"
            "- Post findings to rlm.board (topic={topic!r}) citing the relevant board seq numbers, and send a direct "
            "agent_message.send(..., receiver_role='sibling', receiver_name=<author>) wakeup doorbell only to the responsible author.\n"
            "- Post `[done] <verdict>` to rlm.board and notify the parent via agent_message.send(..., receiver_role='parent') when verification completes."
        ).format(topic=topic)
    else:
        role_rules = (
            "Role: Implementation worker.\n"
            "- Stay strictly inside Owned Paths and never modify Off-Limits paths.\n"
            "- Zero comments whatsoever in code files (.py, .sql, .js, .ts, .html, .css, .tf, .sh, etc.): no #, --, //, /* */, docstrings, or commented-out code.\n"
            "- Anti-black-hole rule: land compiling stubs for shared entrypoints early so peers are unblocked.\n"
            "- Use rlm.board.claim(key=...) / release(key=...) before taking shared pool items.\n"
            "- Post concise `[checkpoint] <status>` and `[done] <summary>` milestones to rlm.board (topic={topic!r}) citing seq numbers; never paste full diffs.\n"
            "- Use agent_message.send(...) strictly as a targeted wakeup doorbell for the intended recipient (never broadcast CC), and send final completion to receiver_role='parent'."
        ).format(topic=topic)

    prompt = (
        f"Swarm Agent: {name.strip()} ({role})\n"
        f"Board Topic: {topic}\n\n"
        f"Task Brief:\n{brief.strip()}\n\n"
        f"Owned Paths:\n{owned_block}\n\n"
        f"Off-Limits Paths:\n{off_limits_block}\n\n"
        f"Verification Checks:\n{checks_block}\n\n"
        f"Swarm Protocol:\n{role_rules}"
    )
    cleaned_ctx = str(resource_context).strip() if resource_context is not None else ""
    if cleaned_ctx:
        prompt = f"{prompt}\n\nResource Context:\n{cleaned_ctx}"
    return prompt


def plan_swarm(
    tasks: Sequence[Mapping[str, Any]],
    *,
    repo_root: str | Path | None = None,
    workspace: str = "inherit",
    include_verifier: bool | None = None,
    worker_model: str = DEFAULT_WORKER_MODEL,
    worker_thinking: str = DEFAULT_WORKER_THINKING,
    verifier_model: str = DEFAULT_VERIFIER_MODEL,
    verifier_thinking: str = DEFAULT_VERIFIER_THINKING,
    resource_context: str | None = None,
) -> list[dict[str, Any]]:
    if not tasks:
        raise ValueError("tasks must contain at least one worker specification")
    if workspace not in VALID_WORKSPACES:
        raise ValueError(
            f"Invalid workspace {workspace!r}. Expected one of: {', '.join(sorted(VALID_WORKSPACES))}."
        )

    _validate_model_roster(worker_model, worker_thinking)
    _validate_verifier_roster(verifier_model, verifier_thinking)

    if include_verifier is None:
        should_include_verifier = len(tasks) >= 3
    else:
        should_include_verifier = bool(include_verifier)

    base_cwd = str(Path(repo_root).resolve()) if repo_root is not None else None
    seen_names: set[str] = set()
    specs: list[dict[str, Any]] = []
    worker_summaries: list[str] = []
    all_checks: list[str] = []

    for task in tasks:
        name = str(task.get("name", "")).strip()
        brief = str(task.get("brief", "")).strip()
        if not name:
            raise ValueError("Each task must include a non-empty 'name'")
        if not brief:
            raise ValueError(f"Task {name!r} must include a non-empty 'brief'")
        if name in seen_names:
            raise ValueError(f"Duplicate worker name: {name!r}")
        seen_names.add(name)

        role = str(task.get("role", "worker"))
        effective_presets = _effective_tier_presets()
        tier = task.get("tier")
        if tier is not None:
            tier_key = str(tier).strip()
            if tier_key not in effective_presets:
                valid_tiers = ", ".join(sorted(effective_presets))
                raise ValueError(
                    f"Unknown tier {tier!r} for task {name!r}. Valid tiers: {valid_tiers}."
                )
            tier_model, tier_thinking = effective_presets[tier_key]
        else:
            tier_model = worker_model
            tier_thinking = worker_thinking

        model = str(task.get("model", tier_model))
        thinking = str(task.get("thinking", tier_thinking))
        if role == "verifier":
            _validate_verifier_roster(model, thinking)
        else:
            _validate_model_roster(model, thinking)

        owned_paths = tuple(task.get("owned_paths", ()) or ())
        off_limits = tuple(task.get("off_limits", ()) or ())
        checks = tuple(task.get("checks", ()) or ())
        topic = str(task.get("topic", "main"))

        task_cwd = task.get("cwd")
        if task_cwd is not None:
            resolved_cwd: str | None = str(Path(task_cwd).resolve())
        elif workspace == "branch" and base_cwd is not None:
            raise ValueError(
                f"workspace='branch' requires per-task 'cwd' (from create_worktrees) for task {name!r}"
            )
        else:
            resolved_cwd = base_cwd

        prompt = build_worker_prompt(
            name,
            brief,
            owned_paths=owned_paths,
            off_limits=off_limits,
            checks=checks,
            topic=topic,
            role=role,
            resource_context=resource_context,
        )

        spec: dict[str, Any] = {
            "name": name,
            "prompt": prompt,
            "model": model,
            "thinking": thinking,
        }
        if resolved_cwd is not None:
            spec["cwd"] = resolved_cwd
        specs.append(spec)

        owned_label = ", ".join(owned_paths) if owned_paths else "unspecified"
        worker_summaries.append(f"{name}: {owned_label}")
        all_checks.extend(checks)

    if should_include_verifier:
        verifier_name = "verifier"
        if verifier_name in seen_names:
            raise ValueError("Task list already defines 'verifier'; set include_verifier=False or rename the task.")
        verifier_brief = (
            "Verify outputs from swarm workers as their `[checkpoint]` and `[done]` posts land on the board. "
            "Report defects directly to authors with concrete file/line evidence.\n"
            "Workers and owned paths:\n"
            + "\n".join(f"- {summary}" for summary in worker_summaries)
        )
        verifier_prompt = build_worker_prompt(
            verifier_name,
            verifier_brief,
            owned_paths=(),
            off_limits=("All product files (read-only verification only)",),
            checks=tuple(dict.fromkeys(all_checks)),
            topic="main",
            role="verifier",
            resource_context=resource_context,
        )
        verifier_spec: dict[str, Any] = {
            "name": verifier_name,
            "prompt": verifier_prompt,
            "model": verifier_model,
            "thinking": verifier_thinking,
        }
        if base_cwd is not None:
            verifier_spec["cwd"] = base_cwd
        specs.append(verifier_spec)

    return specs


def plan_wave_streams(
    tasks: Sequence[Mapping[str, Any]],
    *,
    board_topic: str = "swarm",
    requested_max_concurrency: int | None = None,
    config_path: Path | None = None,
    run_cleanup: bool = True,
    dry_run: bool = False,
    repo_root: str | Path | None = None,
    workspace: str = "inherit",
    include_verifier: bool | None = None,
    worker_model: str = DEFAULT_WORKER_MODEL,
    worker_thinking: str = DEFAULT_WORKER_THINKING,
    verifier_model: str = DEFAULT_VERIFIER_MODEL,
    verifier_thinking: str = DEFAULT_VERIFIER_THINKING,
    precomputed_budget: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    if precomputed_budget is not None:
        budget = normalize_governor_budget(
            precomputed_budget,
            requested_max=requested_max_concurrency,
            config_path=config_path,
            dry_run=dry_run,
        )
    else:
        budget = resolve_stream_budget(
            requested_max=requested_max_concurrency,
            config_path=config_path,
            run_cleanup=run_cleanup,
            dry_run=dry_run,
        )
    normalized_tasks: list[dict[str, Any]] = []
    for task in tasks:
        item = dict(task)
        if "topic" not in item or not str(item.get("topic") or "").strip():
            item["topic"] = board_topic
        normalized_tasks.append(item)
    specs = plan_swarm(
        normalized_tasks,
        repo_root=repo_root,
        workspace=workspace,
        include_verifier=include_verifier,
        worker_model=worker_model,
        worker_thinking=worker_thinking,
        verifier_model=verifier_model,
        verifier_thinking=verifier_thinking,
        resource_context=str(budget.get("banner") or ""),
    )
    return {
        "specs": specs,
        "max_concurrency": int(budget["effective_max_concurrency"]),
        "resource_budget": budget,
    }


async def execute_wave_streams(
    tasks: Sequence[Mapping[str, Any]],
    *,
    spawn_many_fn: Any,
    collect_fn: Any = None,
    collect_timeout_ms: int = 600_000,
    effort_max_total_spawns: int | None = None,
    board_topic: str = "swarm",
    requested_max_concurrency: int | None = None,
    config_path: Path | None = None,
    run_cleanup: bool = True,
    dry_run: bool = False,
    repo_root: str | Path | None = None,
    workspace: str = "inherit",
    allow_overlapping_lanes: bool = False,
    include_verifier: bool | None = None,
    worker_model: str = DEFAULT_WORKER_MODEL,
    worker_thinking: str = DEFAULT_WORKER_THINKING,
    verifier_model: str = DEFAULT_VERIFIER_MODEL,
    verifier_thinking: str = DEFAULT_VERIFIER_THINKING,
) -> dict[str, Any]:
    if not callable(spawn_many_fn):
        raise ValueError("spawn_many_fn must be callable")
    if collect_fn is not None and not callable(collect_fn):
        raise ValueError("collect_fn must be callable when provided")

    lane_check = validate_disjoint_lanes(tasks)
    if not lane_check["ok"]:
        if not (allow_overlapping_lanes and workspace == "branch"):
            raise ValueError(
                f"Overlapping write lanes detected ({len(lane_check['collisions'])} collision(s)): "
                f"{lane_check['collisions']}"
            )

    budget = resolve_stream_budget(
        requested_max=requested_max_concurrency,
        config_path=config_path,
        run_cleanup=run_cleanup,
        dry_run=dry_run,
    )
    verify_mode = str(budget.get("verify_mode") or "full")

    prepared_tasks: list[dict[str, Any]] = []
    for task in tasks:
        item = dict(task)
        if verify_mode == "diff":
            existing_checks = [str(c) for c in (item.get("checks") or ())]
            if not any("verify-diff" in c for c in existing_checks):
                existing_checks.append("sf-gates verify-diff")
            item["checks"] = existing_checks
        prepared_tasks.append(item)

    plan = plan_wave_streams(
        prepared_tasks,
        board_topic=board_topic,
        requested_max_concurrency=requested_max_concurrency,
        config_path=config_path,
        run_cleanup=False,
        dry_run=dry_run,
        repo_root=repo_root,
        workspace=workspace,
        include_verifier=include_verifier,
        worker_model=worker_model,
        worker_thinking=worker_thinking,
        verifier_model=verifier_model,
        verifier_thinking=verifier_thinking,
        precomputed_budget=budget,
    )

    specs = list(plan["specs"])
    k = max(1, int(plan["max_concurrency"]))

    if effort_max_total_spawns is not None and len(specs) > effort_max_total_spawns:
        raise ValueError(
            f"Wave spec count {len(specs)} exceeds effort budget max_total_spawns={effort_max_total_spawns}"
        )

    if len(specs) > k and collect_fn is None:
        raise ValueError(
            "collect_fn is required when len(specs) > max_concurrency to bound live child occupancy"
        )

    terminal_statuses = {"completed", "done", "error", "failed", "cancelled"}

    def _is_row_settled(row: Any) -> bool:
        if isinstance(row, Mapping):
            settled_val = row.get("settled") if "settled" in row else None
            status_val = row.get("status")
        else:
            settled_val = getattr(row, "settled", None)
            status_val = getattr(row, "status", None)
        norm_status = str(status_val).strip().lower() if status_val is not None else ""
        if settled_val is False or norm_status == "running":
            return False
        if settled_val is True:
            return True
        if norm_status in terminal_statuses:
            return True
        return False

    handle_list: list[Any] = []
    batches_executed = 0
    for start in range(0, len(specs), k):
        batch = specs[start : start + k]
        batches_executed += 1
        result = spawn_many_fn(batch, max_concurrency=k)
        batch_handles = list(await result if inspect.isawaitable(result) else result)
        handle_list.extend(batch_handles)
        has_more_batches = (start + k) < len(specs)
        if has_more_batches or collect_fn is not None:
            settled_raw = collect_fn(batch_handles, timeout_ms=collect_timeout_ms)
            settled_rows = list(
                (await settled_raw if inspect.isawaitable(settled_raw) else settled_raw) or ()
            )
            if len(settled_rows) != len(batch_handles) or not all(
                _is_row_settled(row) for row in settled_rows
            ):
                raise RuntimeError(
                    "Wave batch did not settle before timeout; refusing to admit additional children over live concurrency cap"
                )

    return {
        "handles": handle_list,
        "max_concurrency": k,
        "admitted_count": len(handle_list),
        "batches_executed": batches_executed,
        "verify_mode": verify_mode,
        "resource_budget": dict(plan["resource_budget"]),
        "specs": specs,
    }


def create_worktrees(
    repo_root: str | Path,
    names: Sequence[str],
    *,
    base_ref: str = "HEAD",
    root_dir: str | Path | None = None,
) -> dict[str, dict[str, str]]:
    repo_path = Path(repo_root).resolve()
    if not names:
        raise ValueError("names must contain at least one worker name")

    if root_dir is not None:
        target_root = Path(root_dir).resolve()
    else:
        default_wt = tempfile.gettempdir()
        cfg_wt = str(_load_sf_config().get("execution", {}).get("worktree_root", default_wt)).strip() or default_wt
        if os.name == "nt" and cfg_wt == "/tmp":
            cfg_wt = default_wt
        repo_hash = hashlib.sha256(str(repo_path).encode("utf-8")).hexdigest()[:8]
        target_root = Path(cfg_wt).resolve() / f"sf-swarm-{_slugify(repo_path.name)}-{repo_hash}" 
    target_root.mkdir(parents=True, exist_ok=True)

    created: dict[str, dict[str, str]] = {}
    try:
        for raw_name in names:
            name = raw_name.strip()
            if not name:
                raise ValueError("Worktree names must be non-empty")
            if name in created:
                raise ValueError(f"Duplicate worktree name: {name!r}")
            slug = _slugify(name)
            branch = f"swarm/{slug}"
            worktree_path = target_root / slug
            _run_git(
                repo_path,
                ["worktree", "add", "-b", branch, str(worktree_path), base_ref],
            )
            created[name] = {
                "path": str(worktree_path),
                "branch": branch,
            }
    except Exception:
        if created:
            try:
                cleanup_worktrees(repo_path, created, delete_branches=True)
            except Exception:
                pass
        raise

    return created


def cleanup_worktrees(
    repo_root: str | Path,
    worktrees: Mapping[str, Mapping[str, str]],
    *,
    delete_branches: bool = False,
) -> list[str]:
    repo_path = Path(repo_root).resolve()
    removed: list[str] = []

    for name, info in worktrees.items():
        worktree_path = info.get("path")
        branch = info.get("branch")
        if worktree_path:
            _run_git(repo_path, ["worktree", "remove", "--force", str(worktree_path)])
            removed.append(name)
        if delete_branches and branch:
            _run_git(repo_path, ["branch", "-D", str(branch)])

    _run_git(repo_path, ["worktree", "prune"])
    return removed


def _read_attr_or_key(obj: Any, *names: str, default: Any = None) -> Any:
    for attr in names:
        if isinstance(obj, Mapping) and attr in obj and obj[attr] is not None:
            return obj[attr]
        if hasattr(obj, attr):
            val = getattr(obj, attr)
            if val is not None:
                return val
    return default


def format_board_status(
    board_read_result: Mapping[str, Any] | None,
    subagents: Iterable[Any],
) -> str:
    posts = list((board_read_result or {}).get("posts") or [])
    latest_seq = (board_read_result or {}).get("latest_seq", 0)

    latest_by_sender: dict[str, Mapping[str, Any]] = {}
    for post in posts:
        sender = str(
            post.get("sender")
            or post.get("session_name")
            or post.get("author")
            or post.get("key")
            or ""
        ).strip()
        if sender:
            latest_by_sender[sender] = post

    rows: list[tuple[str, str, str, str]] = []
    for agent in subagents:
        name = str(
            _read_attr_or_key(agent, "session_name", "name", "rlm_child_id", default="unknown")
        )
        status = str(_read_attr_or_key(agent, "status", default="unknown"))
        post = latest_by_sender.get(name)
        if post is not None:
            seq_label = f"#{post.get('seq', '?')}"
            raw_msg = str(post.get("message", "")).replace("\n", " ").strip()
            note = raw_msg[:80] + ("..." if len(raw_msg) > 80 else "")
        else:
            seq_label = "-"
            progress = _read_attr_or_key(
                agent,
                "latest_progress_note",
                "progress_note",
                "answer_preview",
                "error",
                default="",
            )
            raw_note = str(progress).replace("\n", " ").strip()
            note = (raw_note[:80] + ("..." if len(raw_note) > 80 else "")) if raw_note else "-"
        rows.append((name, status, seq_label, note))

    lines = [
        f"Swarm Status (board latest_seq={latest_seq}, posts={len(posts)}, agents={len(rows)})",
        "AGENT | STATUS | SEQ | LATEST",
        "------|--------|-----|-------",
    ]
    if not rows:
        lines.append("(no subagents) | - | - | -")
    else:
        for name, status, seq_label, note in rows:
            lines.append(f"{name} | {status} | {seq_label} | {note}")
    return "\n".join(lines)


def watchdog_instruction(topic: str = "main", max_alerts: int = 3) -> str:
    if not topic or not topic.strip():
        raise ValueError("topic must be a non-empty string")
    if max_alerts < 1:
        raise ValueError("max_alerts must be >= 1")
    return (
        f"Swarm stall watchdog check on board topic {topic!r}: "
        f"1) Read `await rlm.board.read(topic={topic!r}, since_seq=0, limit=100)` and `await rlm.list_subagents()`. "
        f"2) If all workers have posted `[done]` or settled, delete this watchdog heartbeat immediately and finish shutdown. "
        f"3) If any running worker has made no board or progress update since the last check, send one concise targeted nudge via "
        f"`agent_message.send(..., receiver_role='child', receiver_name=<worker>)` (maximum {max_alerts} stall nudges per worker). "
        f"4) If a worker exceeds {max_alerts} stall nudges without progress, escalate to the user or reassign its claimed work."
    )


def _normalize_lane_path(raw: str) -> Path:
    cleaned = str(raw).strip()
    if not cleaned:
        raise ValueError("write_paths entries must be non-empty strings")
    return Path(os.path.normpath(cleaned))


def _paths_collide(path_a: Path, path_b: Path) -> bool:
    if path_a == path_b:
        return True
    return path_a in path_b.parents or path_b in path_a.parents


def validate_disjoint_lanes(lanes: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    if not lanes:
        return {"ok": True, "lane_count": 0, "collisions": []}

    parsed_lanes: list[tuple[str, list[Path]]] = []
    seen_names: set[str] = set()
    for idx, lane in enumerate(lanes):
        if not isinstance(lane, Mapping):
            raise ValueError(f"lane at index {idx} must be a mapping")
        name = str(lane.get("name") or f"lane-{idx + 1}").strip()
        if name in seen_names:
            raise ValueError(f"Duplicate lane name: {name!r}")
        seen_names.add(name)
        raw_paths = lane.get("write_paths")
        if raw_paths is None:
            raw_paths = lane.get("owned_paths", ())
        norm_paths = [_normalize_lane_path(p) for p in (raw_paths or ())]
        parsed_lanes.append((name, norm_paths))

    collisions: list[dict[str, str]] = []
    for i in range(len(parsed_lanes)):
        name_a, paths_a = parsed_lanes[i]
        for j in range(i + 1, len(parsed_lanes)):
            name_b, paths_b = parsed_lanes[j]
            for pa in paths_a:
                for pb in paths_b:
                    if _paths_collide(pa, pb):
                        collisions.append(
                            {
                                "lane_a": name_a,
                                "path_a": str(pa),
                                "lane_b": name_b,
                                "path_b": str(pb),
                                "reason": "exact_overlap" if pa == pb else "nested_parent_child_overlap",
                            }
                        )

    return {
        "ok": len(collisions) == 0,
        "lane_count": len(parsed_lanes),
        "collisions": collisions,
    }


def _git_rev_parse(worktree_path: Path, ref: str) -> str | None:
    proc = subprocess.run(
        [_resolve_git_bin(), "-C", str(worktree_path), "rev-parse", "--verify", f"{ref}^{{commit}}"],
        check=False,
        capture_output=True,
        text=True,
    )
    if proc.returncode != 0:
        return None
    sha = (proc.stdout or "").strip()
    return sha or None


def _resolve_candidate_base_commit(
    worktree_path: Path,
    *,
    explicit_base: str | None,
    candidate_base: str | None,
    common_merge_base: str | None,
    dirty_working_tree: bool,
) -> str | None:
    if candidate_base:
        return _git_rev_parse(worktree_path, candidate_base)
    if explicit_base:
        return _git_rev_parse(worktree_path, explicit_base)
    if common_merge_base:
        resolved_common = _git_rev_parse(worktree_path, common_merge_base)
        if resolved_common:
            return resolved_common
    if not dirty_working_tree:
        parent_sha = _git_rev_parse(worktree_path, "HEAD~1")
        if parent_sha:
            return parent_sha
    return _git_rev_parse(worktree_path, "HEAD")


def _path_within_owned(rel_path: str, owned_paths: Sequence[str]) -> bool:
    norm_rel = _normalize_lane_path(rel_path)
    for raw_owned in owned_paths:
        norm_owned = _normalize_lane_path(raw_owned)
        if norm_rel == norm_owned or norm_owned in norm_rel.parents:
            return True
    return False


def _git_candidate_diff_stats(
    worktree_path: Path,
    *,
    explicit_base: str | None = None,
    candidate_base: str | None = None,
    common_merge_base: str | None = None,
    owned_paths: Sequence[str] | None = None,
) -> dict[str, Any]:
    git_bin = _resolve_git_bin()
    status_proc = subprocess.run(
        [git_bin, "-C", str(worktree_path), "status", "--porcelain=v1", "-uall"],
        check=False,
        capture_output=True,
        text=True,
    )
    if status_proc.returncode != 0:
        return {
            "git_ok": False,
            "base_commit": None,
            "diff_lines": 0,
            "untracked_files": [],
            "git_error": (status_proc.stderr or f"git status failed ({status_proc.returncode})").strip()[:200],
        }

    status_lines = [line for line in status_proc.stdout.splitlines() if line]
    dirty_working_tree = bool(status_lines)
    untracked_files: list[str] = []
    for line in status_lines:
        if line.startswith("?? ") and len(line) > 3:
            untracked_files.append(line[3:].strip())

    clean_owned = [str(p).strip() for p in (owned_paths or []) if str(p).strip()]
    if clean_owned:
        for rel in untracked_files:
            if not _path_within_owned(rel, clean_owned):
                return {
                    "git_ok": False,
                    "base_commit": None,
                    "diff_lines": 0,
                    "untracked_files": untracked_files,
                    "git_error": f"untracked file outside owned_paths: {rel}",
                }

    base_commit = _resolve_candidate_base_commit(
        worktree_path,
        explicit_base=explicit_base,
        candidate_base=candidate_base,
        common_merge_base=common_merge_base,
        dirty_working_tree=dirty_working_tree,
    )
    if not base_commit:
        return {
            "git_ok": False,
            "base_commit": None,
            "diff_lines": 0,
            "untracked_files": untracked_files,
            "git_error": "unable to resolve base_commit",
        }

    diff_proc = subprocess.run(
        [git_bin, "-C", str(worktree_path), "diff", "--numstat", base_commit],
        check=False,
        capture_output=True,
        text=True,
    )
    if diff_proc.returncode != 0:
        return {
            "git_ok": False,
            "base_commit": base_commit,
            "diff_lines": 0,
            "untracked_files": untracked_files,
            "git_error": (diff_proc.stderr or f"git diff failed ({diff_proc.returncode})").strip()[:200],
        }

    total = 0
    for line in diff_proc.stdout.splitlines():
        parts = line.split("	")
        if len(parts) >= 2:
            for val in parts[:2]:
                if val.isdigit():
                    total += int(val)

    for rel in untracked_files:
        file_path = worktree_path / rel
        if file_path.is_file():
            try:
                content = file_path.read_text(encoding="utf-8", errors="replace")
                line_count = len(content.splitlines())
                total += max(1, line_count) if content else 1
            except OSError:
                return {
                    "git_ok": False,
                    "base_commit": base_commit,
                    "diff_lines": total,
                    "untracked_files": untracked_files,
                    "git_error": f"unable to read untracked file: {rel}",
                }

    return {
        "git_ok": True,
        "base_commit": base_commit,
        "diff_lines": total,
        "untracked_files": untracked_files,
        "git_error": "",
    }


def _find_common_merge_base(worktree_paths: Sequence[Path]) -> str | None:
    if len(worktree_paths) < 2:
        return None
    git_bin = _resolve_git_bin()
    head_shas: list[str] = []
    for wt in worktree_paths:
        sha = _git_rev_parse(wt, "HEAD")
        if not sha:
            return None
        head_shas.append(sha)
    if len(set(head_shas)) < 2:
        return None
    proc = subprocess.run(
        [git_bin, "-C", str(worktree_paths[0]), "merge-base", "--octopus", *head_shas],
        check=False,
        capture_output=True,
        text=True,
    )
    if proc.returncode != 0:
        return None
    sha = (proc.stdout or "").strip()
    return sha or None


def score_best_of_n(
    candidates: Sequence[Mapping[str, Any]],
    *,
    eval_commands: Sequence[str],
    base_ref: str | None = None,
    timeout_s: float = 120.0,
) -> dict[str, Any]:
    if not candidates:
        raise ValueError("candidates must contain at least one entry")
    clean_cmds = [str(cmd).strip() for cmd in eval_commands if str(cmd).strip()]
    if not clean_cmds:
        raise ValueError("eval_commands must contain at least one non-empty command")
    if timeout_s <= 0:
        raise ValueError("timeout_s must be positive")

    parsed_candidates: list[tuple[str, Path, Mapping[str, Any]]] = []
    for idx, cand in enumerate(candidates):
        if not isinstance(cand, Mapping):
            raise ValueError(f"candidate at index {idx} must be a mapping")
        name = str(cand.get("name") or f"candidate-{idx + 1}").strip()
        raw_wt = cand.get("worktree_path") or cand.get("cwd") or cand.get("path")
        if not raw_wt:
            raise ValueError(f"candidate {name!r} missing worktree_path")
        wt_path = Path(str(raw_wt)).expanduser().resolve()
        if not wt_path.is_dir():
            raise ValueError(f"candidate {name!r} worktree_path does not exist: {wt_path}")
        parsed_candidates.append((name, wt_path, cand))

    common_merge_base = (
        None
        if base_ref
        else _find_common_merge_base([wt_path for _, wt_path, _ in parsed_candidates])
    )

    results: list[dict[str, Any]] = []
    for name, wt_path, cand in parsed_candidates:
        started = time.monotonic()
        cmd_results: list[dict[str, Any]] = []
        pass_count = 0
        for cmd in clean_cmds:
            cmd_start = time.monotonic()
            try:
                proc = subprocess.run(
                    cmd,
                    shell=True,
                    cwd=str(wt_path),
                    capture_output=True,
                    text=True,
                    timeout=timeout_s,
                    check=False,
                )
                exit_code = int(proc.returncode)
                timed_out = False
            except subprocess.TimeoutExpired:
                exit_code = 124
                timed_out = True
            cmd_dur = round(time.monotonic() - cmd_start, 6)
            passed = exit_code == 0 and not timed_out
            if passed:
                pass_count += 1
            cmd_results.append(
                {
                    "command": cmd,
                    "exit_code": exit_code,
                    "passed": passed,
                    "timed_out": timed_out,
                    "duration_s": cmd_dur,
                }
            )
        total_duration = round(time.monotonic() - started, 6)
        raw_cand_base = cand.get("base_commit")
        cand_base = str(raw_cand_base).strip() if isinstance(raw_cand_base, str) and raw_cand_base.strip() else None
        raw_owned = cand.get("owned_paths")
        owned_paths = list(raw_owned) if isinstance(raw_owned, (list, tuple)) else None
        git_stats = _git_candidate_diff_stats(
            wt_path,
            explicit_base=base_ref,
            candidate_base=cand_base,
            common_merge_base=common_merge_base,
            owned_paths=owned_paths,
        )
        all_passed = pass_count == len(clean_cmds) and bool(git_stats["git_ok"])
        results.append(
            {
                "name": name,
                "worktree_path": str(wt_path),
                "pass_count": pass_count,
                "total_commands": len(clean_cmds),
                "all_passed": all_passed,
                "git_ok": bool(git_stats["git_ok"]),
                "git_error": git_stats["git_error"],
                "base_commit": git_stats["base_commit"],
                "diff_lines": int(git_stats["diff_lines"]),
                "untracked_files": list(git_stats["untracked_files"]),
                "duration_s": total_duration,
                "commands": cmd_results,
            }
        )

    passing = [item for item in results if item["all_passed"] and item["git_ok"]]
    passing.sort(key=lambda item: (item["diff_lines"], item["duration_s"], item["name"]))
    winner = passing[0]["name"] if passing else None

    return {
        "ok": winner is not None,
        "winner": winner,
        "candidate_count": len(results),
        "passing_count": len(passing),
        "results": results,
    }


__all__ = [
    "ALLOWED_MODEL_THINKING",
    "ALLOWED_VERIFIER_MODELS",
    "ALLOWED_VERIFIER_THINKING",
    "DEFAULT_MAX_CONCURRENCY",
    "DEFAULT_VERIFIER_MODEL",
    "DEFAULT_VERIFIER_THINKING",
    "DEFAULT_WORKER_MODEL",
    "DEFAULT_WORKER_THINKING",
    "MIN_HIGH_THROUGHPUT_STREAMS",
    "TIER_PRESETS",
    "build_worker_prompt",
    "cleanup_worktrees",
    "create_worktrees",
    "execute_wave_streams",
    "format_board_status",
    "normalize_governor_budget",
    "plan_swarm",
    "plan_wave_streams",
    "resolve_stream_budget",
    "score_best_of_n",
    "validate_disjoint_lanes",
    "watchdog_instruction",
]
