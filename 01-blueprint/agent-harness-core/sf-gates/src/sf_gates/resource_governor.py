from __future__ import annotations

import ctypes
import json
import os
import re
import signal
import subprocess
import sys
import tempfile
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from sf_gates.common import HOME_DIR, load_config, resolve_harness_home, resolve_tool_bin, run_cmd

DEFAULT_SETTINGS: dict[str, Any] = {
    "green_threshold_pct": 35.0,
    "yellow_threshold_pct": 20.0,
    "orange_threshold_pct": 12.0,
    "red_swap_mib": 2048.0,
    "green_streams": 12,
    "yellow_streams": 8,
    "orange_streams": 4,
    "red_streams": 2,
    "max_streams": 16,
    "auto_cleanup": True,
    "idle_worker_ttl_minutes": 30.0,
    "sibling_parent_ttl_minutes": 60.0,
    "stale_worktree_minutes": 180.0,
    "trim_app_min_rss_mib": 512.0,
}

SYSTEM_EXCLUDE_PREFIXES = (
    "/system/",
    "/usr/libexec/",
    "/usr/sbin/",
    "/sbin/",
    "c:\\windows\\",
)

SECURITY_EXCLUDE_TOKENS = (
    "jamf",
    "nessus",
    "xprotect",
    "crowdstrike",
    "falcon",
    "endpointsecurity",
    "sentinelone",
    "defender",
    "msmpeng",
    "tanium",
    "carbonblack",
)

SAFE_ORPHAN_CMD_TOKENS = (
    "python",
    "node",
    "uv",
    "npx",
    "tsx",
    "mcp",
    "bash",
    "sh",
    "zsh",
    "agent-harness",
    "playwright",
    "chromium",
    "chrome",
    "ruff",
    "pytest",
    "go",
    "cargo",
)

APP_GROUP_PATTERNS: list[tuple[str, tuple[str, ...]]] = [
    ("Google Chrome", ("google chrome", "chrome helper", "chrome.exe")),
    ("Microsoft Teams", ("microsoft teams", "ms-teams", "teams.exe", "msteams")),
    ("VS Code", ("visual studio code", "code helper", "code.exe", "electron")),
    ("Docker", ("docker", "com.docker", "vpnkit", "colima", "orbstack")),
    ("Slack", ("slack", "slack.exe")),
    ("Firefox", ("firefox", "firefox.exe")),
    ("Safari", ("safari", "webkit")),
    ("Zoom", ("zoom.us", "zoom.exe")),
    ("Cursor", ("cursor", "cursor.exe")),
    ("Antigravity", ("antigravity",)),
    ("Node.js", ("node", "node.exe")),
    ("Python", ("python", "python3", "python.exe")),
]

TRIMMABLE_APP_GROUPS = {
    "Google Chrome",
    "Microsoft Teams",
    "Slack",
    "Firefox",
    "Zoom",
}

SUBAGENT_PATH_RE = re.compile(r"session-artifacts[/\\]([^/\\]+)[/\\]sub-[^/\\]+")
PAGE_SIZE_RE = re.compile(r"page size of (\d+) bytes")
VM_STAT_LINE_RE = re.compile(r'^"?([^":]+)"?:\s+(\d+)\.?$')
SWAP_USED_RE = re.compile(r"used\s*=\s*([0-9.]+)\s*([KMGTP])?", re.IGNORECASE)
SWAP_TOTAL_RE = re.compile(r"total\s*=\s*([0-9.]+)\s*([KMGTP])?", re.IGNORECASE)
MEMINFO_LINE_RE = re.compile(r"^([A-Za-z0-9_()]+):\s+(\d+)\s*kB")
PRESSURE_FREE_RE = re.compile(r"System-wide memory free percentage:\s*(\d+)%")
PS_LSTART_RE = re.compile(
    r"^\s*(\d+)\s+(\d+)\s+(\d+)\s+([A-Z][a-z]{2}\s+[A-Z][a-z]{2}\s+\d{1,2}\s+\d{2}:\d{2}:\d{2}\s+\d{4})\s+(.*)$"
)
WORKER_ACTIVE_SESSION_ENV_RE = re.compile(
    r"HARNESS_AGENT_INTERNAL_DAEMON_WORKER_ACTIVE_SESSION_ID=([^\s]+)"
)
WORKER_SESSION_CLAIM_PATTERNS = (
    WORKER_ACTIVE_SESSION_ENV_RE,
    re.compile(r"\bHARNESS_AGENT_SESSION_ID=([^\s]+)"),
    re.compile(r"\bHARNESS_AGENT_INTERNAL_SESSION_LEASE_OWNER_ID=([^\s]+)"),
    re.compile(r"(?:^|\s)--(?:active-session-id|session-id)(?:=|\s+)([^\s]+)"),
)


@dataclass(frozen=True)
class ProcessInfo:
    pid: int
    ppid: int
    rss_mib: float
    command: str
    args: str
    start_id: str = ""
    ppid_known: bool = True
    args_known: bool = True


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


def _load_governor_settings(config_path: str | Path | None = None) -> dict[str, Any]:
    settings = dict(DEFAULT_SETTINGS)
    try:
        cfg = load_config(config_path)
    except Exception:
        cfg = {}
    section = cfg.get("resource_governor") if isinstance(cfg, dict) else None
    if isinstance(section, dict):
        for key, value in section.items():
            if key in settings:
                settings[key] = value
    return settings


def _resolve_default_worktree_root(config_path: str | Path | None = None) -> Path:
    raw_root = ""
    try:
        cfg = load_config(config_path)
    except Exception:
        cfg = {}
    execution = cfg.get("execution") if isinstance(cfg, dict) else None
    if isinstance(execution, dict):
        raw_root = str(execution.get("worktree_root") or "").strip()
    if not raw_root:
        return Path(tempfile.gettempdir())
    if os.name == "nt" and raw_root in {"/tmp", "/tmp/"}:
        return Path(tempfile.gettempdir())
    return Path(raw_root).expanduser()


def _unit_to_mib(value: float, unit: str | None) -> float:
    suffix = (unit or "M").upper()
    if suffix == "K":
        return value / 1024.0
    if suffix == "M":
        return value
    if suffix == "G":
        return value * 1024.0
    if suffix == "T":
        return value * 1024.0 * 1024.0
    return value


def parse_macos_memory_snapshot(
    total_bytes: int,
    vm_stat_text: str,
    swap_usage_text: str = "",
    memory_pressure_text: str = "",
) -> dict[str, Any]:
    page_size = 16384
    page_match = PAGE_SIZE_RE.search(vm_stat_text)
    if page_match:
        page_size = int(page_match.group(1))

    pages: dict[str, int] = {}
    for raw_line in vm_stat_text.splitlines():
        line = raw_line.strip()
        match = VM_STAT_LINE_RE.match(line)
        if match:
            pages[match.group(1).strip().lower()] = int(match.group(2))

    free_pages = pages.get("pages free", 0)
    inactive_pages = pages.get("pages inactive", 0)
    speculative_pages = pages.get("pages speculative", 0)
    purgeable_pages = pages.get("pages purgeable", 0)
    headroom_bytes = (free_pages + inactive_pages + speculative_pages + purgeable_pages) * page_size
    if total_bytes > 0:
        headroom_bytes = min(headroom_bytes, total_bytes)
        free_headroom_pct = (headroom_bytes / total_bytes) * 100.0
    else:
        free_headroom_pct = 0.0

    pressure_pct: float | None = None
    if memory_pressure_text:
        pressure_match = PRESSURE_FREE_RE.search(memory_pressure_text)
        if pressure_match:
            pressure_pct = float(pressure_match.group(1))

    swap_used_mib = 0.0
    swap_total_mib = 0.0
    used_match = SWAP_USED_RE.search(swap_usage_text)
    if used_match:
        swap_used_mib = _unit_to_mib(float(used_match.group(1)), used_match.group(2))
    total_match = SWAP_TOTAL_RE.search(swap_usage_text)
    if total_match:
        swap_total_mib = _unit_to_mib(float(total_match.group(1)), total_match.group(2))

    gib = 1024.0 ** 3
    return {
        "platform": "darwin",
        "total_bytes": int(total_bytes),
        "headroom_bytes": int(headroom_bytes),
        "total_gib": round(total_bytes / gib, 2),
        "free_gib": round(headroom_bytes / gib, 2),
        "free_headroom_pct": round(free_headroom_pct, 2),
        "swap_used_mib": round(swap_used_mib, 2),
        "swap_total_mib": round(swap_total_mib, 2),
        "memory_pressure_free_pct": pressure_pct,
    }


def parse_windows_memory_status(
    total_phys: int,
    avail_phys: int,
    total_pagefile: int = 0,
    avail_pagefile: int = 0,
) -> dict[str, Any]:
    total_bytes = max(0, int(total_phys))
    headroom_bytes = max(0, min(int(avail_phys), total_bytes)) if total_bytes > 0 else 0
    free_headroom_pct = (headroom_bytes / total_bytes) * 100.0 if total_bytes > 0 else 0.0
    used_phys = max(0, total_bytes - headroom_bytes)
    used_pagefile = max(0, int(total_pagefile) - int(avail_pagefile))
    swap_used_bytes = max(0, used_pagefile - used_phys)
    swap_total_bytes = max(0, int(total_pagefile) - total_bytes)
    gib = 1024.0 ** 3
    mib = 1024.0 ** 2
    return {
        "platform": "win32",
        "total_bytes": total_bytes,
        "headroom_bytes": headroom_bytes,
        "total_gib": round(total_bytes / gib, 2),
        "free_gib": round(headroom_bytes / gib, 2),
        "free_headroom_pct": round(free_headroom_pct, 2),
        "swap_used_mib": round(swap_used_bytes / mib, 2),
        "swap_total_mib": round(swap_total_bytes / mib, 2),
        "memory_pressure_free_pct": None,
    }


def parse_linux_meminfo(meminfo_text: str) -> dict[str, Any]:
    values_kb: dict[str, int] = {}
    for line in meminfo_text.splitlines():
        match = MEMINFO_LINE_RE.match(line.strip())
        if match:
            values_kb[match.group(1)] = int(match.group(2))

    total_kb = values_kb.get("MemTotal", 0)
    avail_kb = values_kb.get("MemAvailable")
    if avail_kb is None:
        avail_kb = (
            values_kb.get("MemFree", 0)
            + values_kb.get("Buffers", 0)
            + values_kb.get("Cached", 0)
            + values_kb.get("SReclaimable", 0)
        )
    swap_total_kb = values_kb.get("SwapTotal", 0)
    swap_free_kb = values_kb.get("SwapFree", 0)
    swap_used_kb = max(0, swap_total_kb - swap_free_kb)

    total_bytes = total_kb * 1024
    headroom_bytes = min(avail_kb * 1024, total_bytes) if total_bytes > 0 else 0
    free_headroom_pct = (headroom_bytes / total_bytes) * 100.0 if total_bytes > 0 else 0.0
    gib = 1024.0 ** 3
    return {
        "platform": "linux",
        "total_bytes": total_bytes,
        "headroom_bytes": headroom_bytes,
        "total_gib": round(total_bytes / gib, 2),
        "free_gib": round(headroom_bytes / gib, 2),
        "free_headroom_pct": round(free_headroom_pct, 2),
        "swap_used_mib": round(swap_used_kb / 1024.0, 2),
        "swap_total_mib": round(swap_total_kb / 1024.0, 2),
        "memory_pressure_free_pct": None,
    }


def collect_os_memory() -> dict[str, Any]:
    if sys.platform == "darwin":
        rc_total, out_total, _ = run_cmd(["sysctl", "-n", "hw.memsize"], timeout=5)
        rc_vm, out_vm, _ = run_cmd(["vm_stat"], timeout=5)
        rc_swap, out_swap, _ = run_cmd(["sysctl", "vm.swapusage"], timeout=5)
        total_bytes = int(out_total.strip()) if rc_total == 0 and out_total.strip().isdigit() else 0
        return parse_macos_memory_snapshot(
            total_bytes=total_bytes,
            vm_stat_text=out_vm if rc_vm == 0 else "",
            swap_usage_text=out_swap if rc_swap == 0 else "",
        )
    if os.name == "nt":
        status = _MemoryStatusEx()
        status.dwLength = ctypes.sizeof(_MemoryStatusEx)
        kernel32 = getattr(ctypes, "windll").kernel32
        ok = bool(kernel32.GlobalMemoryStatusEx(ctypes.byref(status)))
        if not ok:
            return parse_windows_memory_status(0, 0, 0, 0)
        return parse_windows_memory_status(
            total_phys=int(status.ullTotalPhys),
            avail_phys=int(status.ullAvailPhys),
            total_pagefile=int(status.ullTotalPageFile),
            avail_pagefile=int(status.ullAvailPageFile),
        )
    meminfo_path = Path("/proc/meminfo")
    if meminfo_path.is_file():
        return parse_linux_meminfo(meminfo_path.read_text(encoding="utf-8", errors="replace"))
    return {
        "platform": sys.platform,
        "total_bytes": 0,
        "headroom_bytes": 0,
        "total_gib": 0.0,
        "free_gib": 0.0,
        "free_headroom_pct": 0.0,
        "swap_used_mib": 0.0,
        "swap_total_mib": 0.0,
        "memory_pressure_free_pct": None,
    }


def classify_memory_band(
    free_headroom_pct: float,
    swap_used_mib: float,
    settings: dict[str, Any] | None = None,
) -> dict[str, Any]:
    cfg = dict(DEFAULT_SETTINGS)
    if settings:
        cfg.update(settings)
    max_streams = max(1, int(cfg["max_streams"]))
    red_swap = float(cfg["red_swap_mib"])
    orange_thr = float(cfg["orange_threshold_pct"])
    yellow_thr = float(cfg["yellow_threshold_pct"])
    green_thr = float(cfg["green_threshold_pct"])

    if free_headroom_pct < orange_thr or swap_used_mib >= red_swap:
        return {
            "band": "RED",
            "recommended_streams": min(max_streams, int(cfg["red_streams"])),
            "max_streams": max_streams,
            "verify_mode": "verify_diff_serialized",
            "pause_background_indexing": True,
        }
    if free_headroom_pct < yellow_thr:
        return {
            "band": "ORANGE",
            "recommended_streams": min(max_streams, int(cfg["orange_streams"])),
            "max_streams": max_streams,
            "verify_mode": "verify_diff_only",
            "pause_background_indexing": False,
        }
    if free_headroom_pct < green_thr:
        return {
            "band": "YELLOW",
            "recommended_streams": min(max_streams, int(cfg["yellow_streams"])),
            "max_streams": max_streams,
            "verify_mode": "standard",
            "pause_background_indexing": False,
        }
    return {
        "band": "GREEN",
        "recommended_streams": min(max_streams, int(cfg["green_streams"])),
        "max_streams": max_streams,
        "verify_mode": "standard",
        "pause_background_indexing": False,
    }


def parse_ps_output(ps_text: str) -> dict[int, ProcessInfo]:
    processes: dict[int, ProcessInfo] = {}
    for raw_line in ps_text.splitlines():
        line = raw_line.strip()
        if not line:
            continue
        lstart_match = PS_LSTART_RE.match(line)
        if lstart_match:
            pid = int(lstart_match.group(1))
            ppid = int(lstart_match.group(2))
            rss_kb = float(lstart_match.group(3))
            lstart_str = " ".join(lstart_match.group(4).split())
            args = lstart_match.group(5).strip()
            cmd = args.split()[0] if args else ""
            processes[pid] = ProcessInfo(
                pid=pid,
                ppid=ppid,
                rss_mib=round(rss_kb / 1024.0, 2),
                command=cmd,
                args=args,
                start_id=f"ps:{lstart_str}",
            )
            continue
        parts = line.split(None, 3)
        if len(parts) < 4:
            continue
        try:
            pid = int(parts[0])
            ppid = int(parts[1])
            rss_kb = float(parts[2])
        except ValueError:
            continue
        args = parts[3].strip()
        cmd = args.split()[0] if args else ""
        processes[pid] = ProcessInfo(
            pid=pid,
            ppid=ppid,
            rss_mib=round(rss_kb / 1024.0, 2),
            command=cmd,
            args=args,
            start_id="",
        )
    return processes


def parse_windows_cim_processes(json_text: str) -> dict[int, ProcessInfo]:
    stripped = json_text.strip()
    if not stripped:
        return {}
    try:
        parsed = json.loads(stripped)
    except json.JSONDecodeError:
        return {}
    rows = [parsed] if isinstance(parsed, dict) else (parsed if isinstance(parsed, list) else [])
    processes: dict[int, ProcessInfo] = {}
    for row in rows:
        if not isinstance(row, dict):
            continue
        pid_raw = row.get("ProcessId")
        ppid_raw = row.get("ParentProcessId")
        if pid_raw is None:
            continue
        try:
            pid = int(pid_raw)
        except (TypeError, ValueError):
            continue
        if pid <= 0:
            continue
        ppid_known = isinstance(ppid_raw, int) and not isinstance(ppid_raw, bool)
        if not ppid_known and isinstance(ppid_raw, str) and ppid_raw.strip().isdigit():
            ppid_known = True
        try:
            ppid = int(ppid_raw) if ppid_known else 0
        except (TypeError, ValueError):
            ppid_known = False
            ppid = 0
        ws_raw = row.get("WorkingSetSize")
        try:
            rss_mib = round(float(ws_raw or 0) / (1024.0 * 1024.0), 2)
        except (TypeError, ValueError):
            rss_mib = 0.0
        name = str(row.get("Name") or "").strip()
        cmd_line = str(row.get("CommandLine") or "").strip()
        args_known = bool(cmd_line)
        args = cmd_line or name
        creation_raw = row.get("CreationDate")
        start_id = str(creation_raw).strip() if creation_raw is not None else ""
        processes[pid] = ProcessInfo(
            pid=pid,
            ppid=ppid,
            rss_mib=rss_mib,
            command=name or (args.split()[0] if args else ""),
            args=args,
            start_id=start_id,
            ppid_known=ppid_known,
            args_known=args_known,
        )
    return processes


def parse_tasklist_csv(csv_text: str) -> dict[int, ProcessInfo]:
    processes: dict[int, ProcessInfo] = {}
    for raw_line in csv_text.splitlines():
        line = raw_line.strip()
        if not line or not line.startswith('"'):
            continue
        fields = [part.strip().strip('"') for part in line.split('","')]
        if len(fields) < 5:
            continue
        image_name = fields[0]
        try:
            pid = int(fields[1])
        except ValueError:
            continue
        mem_digits = re.sub(r"[^0-9]", "", fields[4])
        rss_kb = float(mem_digits) if mem_digits else 0.0
        processes[pid] = ProcessInfo(
            pid=pid,
            ppid=0,
            rss_mib=round(rss_kb / 1024.0, 2),
            command=image_name,
            args=image_name,
            start_id="",
            ppid_known=False,
            args_known=False,
        )
    return processes


def _is_genealogy_critical_process(proc: ProcessInfo) -> bool:
    if _is_daemon_supervisor(proc) or _is_harness_worker_process(proc):
        return True
    lowered = f"{proc.command} {proc.args}".lower()
    return (
        "agent-harness" in lowered
        or "python" in lowered
        or "node" in lowered
        or "mcp" in lowered
    )


_OS_ROOT_PIDS = {0, 1, 4}


def _is_ancestor_chain_complete(
    start_pid: int,
    processes: dict[int, ProcessInfo],
    *,
    require_root_present: bool,
) -> bool:
    current = start_pid
    seen: set[int] = set()
    guard = 0
    while current not in _OS_ROOT_PIDS and guard < 64:
        if current in seen:
            return False
        seen.add(current)
        proc = processes.get(current)
        if proc is None:
            if require_root_present or current == start_pid:
                return False
            break
        if not proc.ppid_known or not proc.args_known or not proc.start_id.strip():
            return False
        next_pid = proc.ppid
        if next_pid in _OS_ROOT_PIDS:
            break
        if next_pid <= 0:
            return False
        if next_pid not in processes:
            if require_root_present:
                return False
            break
        current = next_pid
        guard += 1
    return True


def _has_complete_genealogy(
    processes: dict[int, ProcessInfo],
    *,
    require_caller: bool = False,
    require_critical_ancestors_present: bool | None = None,
) -> bool:
    if not processes:
        return not require_caller
    strict_critical = (
        require_caller
        if require_critical_ancestors_present is None
        else require_critical_ancestors_present
    )
    my_pid = os.getpid()
    if require_caller:
        if my_pid not in processes:
            return False
        if not _is_ancestor_chain_complete(my_pid, processes, require_root_present=True):
            return False
    elif my_pid in processes:
        if not _is_ancestor_chain_complete(my_pid, processes, require_root_present=strict_critical):
            return False
    has_any_known_ppid = False
    for proc in processes.values():
        if proc.ppid_known and proc.ppid > 0:
            has_any_known_ppid = True
        if _is_genealogy_critical_process(proc):
            if not proc.ppid_known or not proc.args_known or not proc.start_id.strip():
                return False
            if not _is_ancestor_chain_complete(
                proc.pid,
                processes,
                require_root_present=strict_critical,
            ):
                return False
    return has_any_known_ppid


def _list_live_processes_with_status() -> tuple[dict[int, ProcessInfo], bool]:
    if os.name == "nt":
        ps_cmd = (
            "Get-CimInstance Win32_Process | "
            "Select-Object ProcessId,ParentProcessId,WorkingSetSize,Name,CommandLine,CreationDate | "
            "ConvertTo-Json -Compress"
        )
        rc, out, _ = run_cmd(
            ["powershell", "-NoProfile", "-NonInteractive", "-Command", ps_cmd],
            timeout=15,
        )
        if rc == 0:
            cim_procs = parse_windows_cim_processes(out)
            if cim_procs:
                return cim_procs, _has_complete_genealogy(cim_procs, require_caller=True)
        rc_tl, out_tl, _ = run_cmd(["tasklist", "/FO", "CSV", "/NH"], timeout=10)
        return (parse_tasklist_csv(out_tl) if rc_tl == 0 else {}), False
    env = dict(os.environ)
    env["TZ"] = "UTC"
    env["LC_ALL"] = "C"
    try:
        proc = subprocess.run(
            ["ps", "ax", "-o", "pid=,ppid=,rss=,lstart=,args="],
            capture_output=True,
            text=True,
            timeout=10,
            check=False,
            env=env,
        )
    except (OSError, subprocess.SubprocessError):
        return {}, False
    if proc.returncode != 0:
        return {}, False
    parsed = parse_ps_output(proc.stdout)
    return parsed, _has_complete_genealogy(parsed, require_caller=True)


def list_live_processes() -> dict[int, ProcessInfo]:
    processes, _ = _list_live_processes_with_status()
    return processes


def _build_children_map(processes: dict[int, ProcessInfo]) -> dict[int, list[int]]:
    children: dict[int, list[int]] = {}
    for proc in processes.values():
        children.setdefault(proc.ppid, []).append(proc.pid)
    return children


def _collect_descendants(root_pid: int, children_map: dict[int, list[int]]) -> set[int]:
    visited: set[int] = set()
    stack = [root_pid]
    while stack:
        current = stack.pop()
        if current in visited:
            continue
        visited.add(current)
        for child_pid in children_map.get(current, []):
            if child_pid not in visited:
                stack.append(child_pid)
    return visited


def _collect_ancestors(start_pid: int, processes: dict[int, ProcessInfo]) -> set[int]:
    ancestors: set[int] = set()
    current = start_pid
    guard = 0
    while current > 1 and current not in ancestors and guard < 64:
        ancestors.add(current)
        proc = processes.get(current)
        if not proc:
            break
        current = proc.ppid
        guard += 1
    return ancestors


def _read_tail_jsonl(path: Path, max_bytes: int = 131072) -> list[dict[str, Any]]:
    try:
        size = path.stat().st_size
        with path.open("rb") as handle:
            if size > max_bytes:
                handle.seek(size - max_bytes)
                handle.readline()
            data = handle.read().decode("utf-8", errors="replace")
    except OSError:
        return []
    records: list[dict[str, Any]] = []
    for line in data.splitlines():
        stripped = line.strip()
        if not stripped:
            continue
        try:
            parsed = json.loads(stripped)
        except json.JSONDecodeError:
            continue
        if isinstance(parsed, dict):
            records.append(parsed)
    return records


def _extract_parent_session_id(session_path: str) -> str | None:
    if not session_path:
        return None
    match = SUBAGENT_PATH_RE.search(session_path)
    if match:
        return match.group(1)
    return None


def _read_recovery_state(rec_path: Path) -> dict[str, Any] | None:
    if rec_path.is_symlink() or not rec_path.is_file():
        return None
    try:
        mtime = rec_path.stat().st_mtime
    except OSError:
        return None
    entries = _read_tail_jsonl(rec_path)
    busy = False
    session_id = ""
    session_file = ""
    steering: list[Any] = []
    follow_up: list[Any] = []
    for item in entries:
        if "busy" in item:
            busy = bool(item.get("busy"))
        if item.get("sessionId"):
            session_id = str(item["sessionId"])
        if item.get("sessionFile"):
            session_file = str(item["sessionFile"])
        if item.get("type") == "queue_snapshot":
            raw_s = item.get("steering")
            raw_f = item.get("follow_up")
            steering = raw_s if isinstance(raw_s, list) else []
            follow_up = raw_f if isinstance(raw_f, list) else []
    return {
        "mtime": mtime,
        "busy": busy,
        "session_id": session_id,
        "session_file": session_file,
        "steering": steering,
        "follow_up": follow_up,
    }


def _is_daemon_supervisor(proc: ProcessInfo) -> bool:
    lowered = f"{proc.command} {proc.args}".lower()
    is_harness = "agent-harness" in lowered or "agent-harness.exe" in lowered
    if not is_harness:
        return False
    tokens = lowered.split()
    has_worker = "worker" in tokens or "--worker" in tokens
    if has_worker:
        return False
    return (
        "--mode daemon" in lowered
        or "--daemon-socket" in lowered
        or "daemon" in tokens
        or "supervisor" in lowered
    )


def _is_harness_worker_process(proc: ProcessInfo) -> bool:
    if _is_daemon_supervisor(proc):
        return False
    lowered = f"{proc.command} {proc.args}".lower()
    return "agent-harness" in lowered and "worker" in proc.args.lower()


def _is_trusted_canonical_path(path: Path, trusted_root: Path) -> bool:
    try:
        root_real = Path(os.path.realpath(str(trusted_root)))
        if not root_real.is_dir() or trusted_root.is_symlink():
            return False
        current = path
        while True:
            if current.is_symlink():
                return False
            if current == trusted_root or current == root_real:
                break
            parent = current.parent
            if parent == current:
                break
            current = parent
        target_real = Path(os.path.realpath(str(path)))
        return target_real == root_real or root_real in target_real.parents
    except OSError:
        return False


def _extract_meta_activity_flags(meta: dict[str, Any]) -> bool:
    if bool(meta.get("busy")) or bool(meta.get("streaming")) or bool(meta.get("activeLease")):
        return True
    if bool(meta.get("clientAttached")) or bool(meta.get("attached")):
        return True
    attached_clients = meta.get("attachedClients")
    if isinstance(attached_clients, int) and attached_clients > 0:
        return True
    if isinstance(attached_clients, list) and len(attached_clients) > 0:
        return True
    clients = meta.get("clients")
    if isinstance(clients, list) and len(clients) > 0:
        return True
    lease = meta.get("lease")
    if isinstance(lease, dict) and (lease.get("active") or lease.get("holder") or lease.get("clientId")):
        return True
    return False


def _matches_process_start_id(
    record_start_id: str,
    proc: ProcessInfo,
    *,
    allow_empty_proc_start_id: bool = False,
) -> bool:
    expected = record_start_id.strip()
    actual = proc.start_id.strip()
    if not expected or not actual:
        return False
    return expected == actual


def _extract_worker_session_claims(ps_eww_output: str) -> list[str]:
    claims: list[str] = []
    seen: set[str] = set()
    for pattern in WORKER_SESSION_CLAIM_PATTERNS:
        for match in pattern.finditer(ps_eww_output):
            val = match.group(1).strip()
            if val and val not in seen:
                seen.add(val)
                claims.append(val)
    return claims


def _discover_posix_worker_env_map(
    processes: dict[int, ProcessInfo],
) -> tuple[dict[str, list[int]], dict[int, str]]:
    if os.name == "nt":
        return {}, {}
    candidate_pids = [pid for pid, proc in processes.items() if _is_harness_worker_process(proc)]
    if not candidate_pids:
        return {}, {}
    by_session: dict[str, list[int]] = {}
    by_pid: dict[int, str] = {}
    for pid in candidate_pids:
        try:
            rc, out, _ = run_cmd(["ps", "eww", "-p", str(pid)], timeout=5)
        except (OSError, subprocess.SubprocessError):
            continue
        if rc != 0 or not out:
            continue
        claims = _extract_worker_session_claims(out)
        if not claims:
            continue
        for active_id in claims:
            by_session.setdefault(active_id, []).append(pid)
        if len(claims) == 1:
            by_pid[pid] = claims[0]
        else:
            by_pid[pid] = ""
    return by_session, by_pid


def _correlate_orphan_owner_pids(
    worker_dirs: list[Path],
    trusted_root: Path,
    processes: dict[int, ProcessInfo],
    known_active_ids: set[str],
) -> dict[str, tuple[int, str]]:
    owner_by_active_id: dict[str, tuple[float, int, str]] = {}
    sorted_ids = sorted(known_active_ids, key=len, reverse=True)
    for folder in worker_dirs:
        if not _is_trusted_canonical_path(folder, trusted_root):
            continue
        for orphan_file in folder.glob("*.orphans.jsonl"):
            if not _is_trusted_canonical_path(orphan_file, trusted_root):
                continue
            try:
                file_mtime = orphan_file.stat().st_mtime
            except OSError:
                continue
            stem = orphan_file.name[: -len(".orphans.jsonl")]
            matched_active_id = ""
            for candidate_id in sorted_ids:
                if stem == candidate_id or stem.startswith(f"{candidate_id}-") or stem.startswith(f"{candidate_id}."):
                    matched_active_id = candidate_id
                    break
            if not matched_active_id:
                matched_active_id = stem.split("-", 1)[0] if "-" in stem else stem
            if not matched_active_id:
                continue
            for item in _read_tail_jsonl(orphan_file):
                owner_val = item.get("ownerPid")
                owner_start = str(item.get("ownerProcessStartId") or "").strip()
                if not isinstance(owner_val, int) or owner_val <= 1 or not owner_start:
                    continue
                owner_proc = processes.get(owner_val)
                if owner_proc is None or not _is_harness_worker_process(owner_proc):
                    continue
                if owner_proc.start_id.strip() != owner_start:
                    continue
                existing = owner_by_active_id.get(matched_active_id)
                if existing is None or file_mtime >= existing[0]:
                    owner_by_active_id[matched_active_id] = (file_mtime, owner_val, owner_start)
    return {
        active_id: (pid, owner_start)
        for active_id, (_, pid, owner_start) in owner_by_active_id.items()
    }


def _parse_worker_records(
    harness_home: Path,
    now_ts: float,
    processes: dict[int, ProcessInfo] | None = None,
    *,
    allow_posix_env_probe: bool = False,
    posix_env_probe_fn: Any | None = None,
) -> list[dict[str, Any]]:
    daemon_dir = harness_home / "daemon-workers"
    if daemon_dir.is_symlink() or not daemon_dir.is_dir():
        return []

    worker_dirs: list[Path] = [daemon_dir]
    for entry in daemon_dir.iterdir():
        if not entry.is_symlink() and entry.is_dir() and _is_trusted_canonical_path(entry, daemon_dir):
            worker_dirs.append(entry)

    by_active_id: dict[str, dict[str, Any]] = {}
    for folder in worker_dirs:
        for meta_path in folder.glob("*.json"):
            if meta_path.name.endswith(".jsonl") or not _is_trusted_canonical_path(meta_path, daemon_dir):
                continue
            try:
                meta = json.loads(meta_path.read_text(encoding="utf-8", errors="replace"))
                meta_mtime = meta_path.stat().st_mtime
            except (OSError, json.JSONDecodeError):
                continue
            if not isinstance(meta, dict):
                continue
            active_id = str(meta.get("rootActiveSessionId") or meta.get("workerId") or meta_path.stem)
            create_cmd = meta.get("createCommand") if isinstance(meta.get("createCommand"), dict) else {}
            session_file = str(meta.get("sessionFile") or create_cmd.get("sessionPath") or "")
            cwd = str(create_cmd.get("cwd") or "")
            pid_val = meta.get("pid")
            pid = int(pid_val) if isinstance(pid_val, int) and pid_val > 0 else None
            role_val = str(meta.get("role") or "").strip().lower()
            by_active_id[active_id] = {
                "active_session_id": active_id,
                "session_id": str(meta.get("rootSessionId") or ""),
                "pid": pid,
                "process_start_id": str(meta.get("processStartId") or "").strip(),
                "role": role_val,
                "cwd": cwd,
                "session_file": session_file,
                "parent_session_id": _extract_parent_session_id(session_file),
                "busy": _extract_meta_activity_flags(meta),
                "steering": [],
                "follow_up": [],
                "mtime": meta_mtime,
                "meta_path": str(meta_path),
                "recovery_path": str(meta.get("recoveryJournalPath") or ""),
                "orphan_path": str(meta.get("orphanProcessJournalPath") or ""),
                "ambiguous_identity": False,
                "ambiguous_pids": [],
            }

        for rec_path in folder.glob("*.recovery.jsonl"):
            if not _is_trusted_canonical_path(rec_path, daemon_dir):
                continue
            active_id = rec_path.name[: -len(".recovery.jsonl")]
            rec_state = _read_recovery_state(rec_path)
            if rec_state is None:
                continue
            record = by_active_id.get(active_id)
            if record is None:
                record = {
                    "active_session_id": active_id,
                    "session_id": rec_state["session_id"],
                    "pid": None,
                    "process_start_id": "",
                    "role": "",
                    "cwd": "",
                    "session_file": rec_state["session_file"],
                    "parent_session_id": _extract_parent_session_id(rec_state["session_file"]),
                    "busy": rec_state["busy"],
                    "steering": rec_state["steering"],
                    "follow_up": rec_state["follow_up"],
                    "mtime": rec_state["mtime"],
                    "meta_path": "",
                    "recovery_path": str(rec_path),
                    "orphan_path": "",
                    "ambiguous_identity": False,
                    "ambiguous_pids": [],
                }
                by_active_id[active_id] = record
            else:
                record["busy"] = bool(record["busy"]) or bool(rec_state["busy"])
                if rec_state["session_id"]:
                    record["session_id"] = rec_state["session_id"]
                if rec_state["session_file"]:
                    record["session_file"] = rec_state["session_file"]
                    record["parent_session_id"] = _extract_parent_session_id(rec_state["session_file"])
                record["steering"] = rec_state["steering"]
                record["follow_up"] = rec_state["follow_up"]
                record["mtime"] = max(float(record["mtime"]), float(rec_state["mtime"]))
                record["recovery_path"] = str(rec_path)

    live_procs = processes or {}
    env_by_session: dict[str, list[int]] = {}
    env_by_pid: dict[int, str] = {}
    if live_procs and (allow_posix_env_probe or posix_env_probe_fn is not None):
        probe_fn = posix_env_probe_fn if posix_env_probe_fn is not None else _discover_posix_worker_env_map
        env_by_session, env_by_pid = probe_fn(live_procs)

    orphan_owners: dict[str, tuple[int, str]] = {}
    if live_procs and by_active_id:
        orphan_owners = _correlate_orphan_owner_pids(
            worker_dirs,
            daemon_dir,
            live_procs,
            set(by_active_id.keys()),
        )

    pid_session_claims: dict[int, set[str]] = {}
    for sid, pids in env_by_session.items():
        for p in pids:
            pid_session_claims.setdefault(p, set()).add(sid)
    conflicting_claim_pids = {
        p for p, sids in pid_session_claims.items() if len(sids) > 1
    } | {
        p for p, sid in env_by_pid.items() if not sid
    }
    conflicting_claim_sessions: set[str] = set()
    for p in conflicting_claim_pids:
        conflicting_claim_sessions.update(pid_session_claims.get(p, set()))

    duplicate_env_sessions = {
        sid for sid, pids in env_by_session.items() if len(set(pids)) > 1
    }
    ambiguous_env_sessions = duplicate_env_sessions | conflicting_claim_sessions

    for active_id, record in by_active_id.items():
        ambiguous_pids: set[int] = set()
        env_pids = list(dict.fromkeys(env_by_session.get(active_id, [])))
        if active_id in ambiguous_env_sessions:
            record["ambiguous_identity"] = True
            ambiguous_pids.update(env_pids)

        orphan_match = orphan_owners.get(active_id)
        if record["pid"] is not None:
            rec_pid = int(record["pid"])
            if rec_pid in conflicting_claim_pids:
                record["ambiguous_identity"] = True
                ambiguous_pids.add(rec_pid)
            live_env_sid = env_by_pid.get(rec_pid)
            if live_env_sid and live_env_sid != active_id:
                record["ambiguous_identity"] = True
                ambiguous_pids.add(rec_pid)
            if len(env_pids) == 1 and env_pids[0] != rec_pid:
                record["ambiguous_identity"] = True
                ambiguous_pids.add(rec_pid)
                ambiguous_pids.add(env_pids[0])
        else:
            if len(env_pids) == 1:
                env_pid = env_pids[0]
                if env_pid in conflicting_claim_pids:
                    record["ambiguous_identity"] = True
                    ambiguous_pids.add(env_pid)
                elif orphan_match is not None and orphan_match[0] != env_pid:
                    record["ambiguous_identity"] = True
                    ambiguous_pids.add(env_pid)
                    ambiguous_pids.add(orphan_match[0])
                elif not record["ambiguous_identity"] and env_pid in live_procs:
                    record["pid"] = env_pid
                    if not record["process_start_id"]:
                        record["process_start_id"] = live_procs[env_pid].start_id
            elif orphan_match is not None and not record["ambiguous_identity"]:
                orphan_pid, orphan_start = orphan_match
                if orphan_pid in conflicting_claim_pids:
                    record["ambiguous_identity"] = True
                    ambiguous_pids.add(orphan_pid)
                else:
                    live_env_sid = env_by_pid.get(orphan_pid)
                    if live_env_sid and live_env_sid != active_id:
                        record["ambiguous_identity"] = True
                        ambiguous_pids.add(orphan_pid)
                    elif orphan_pid in live_procs:
                        record["pid"] = orphan_pid
                        record["process_start_id"] = orphan_start

        if record["pid"] is not None and record["ambiguous_identity"]:
            ambiguous_pids.add(int(record["pid"]))
        record["ambiguous_pids"] = sorted(ambiguous_pids)

    for amb_sid in ambiguous_env_sessions:
        if amb_sid not in by_active_id:
            amb_pids = sorted(set(env_by_session.get(amb_sid, [])))
            by_active_id[amb_sid] = {
                "active_session_id": amb_sid,
                "session_id": "",
                "pid": amb_pids[0] if amb_pids else None,
                "process_start_id": live_procs[amb_pids[0]].start_id if amb_pids and amb_pids[0] in live_procs else "",
                "role": "",
                "cwd": "",
                "session_file": "",
                "parent_session_id": None,
                "busy": False,
                "steering": [],
                "follow_up": [],
                "mtime": now_ts,
                "meta_path": "",
                "recovery_path": "",
                "orphan_path": "",
                "ambiguous_identity": True,
                "ambiguous_pids": amb_pids,
            }

    pid_claims: dict[int, list[dict[str, Any]]] = {}
    for record in by_active_id.values():
        if record["pid"] is not None:
            pid_claims.setdefault(int(record["pid"]), []).append(record)
    for claimed_pid, claimants in pid_claims.items():
        if len(claimants) > 1:
            for claimant in claimants:
                claimant["ambiguous_identity"] = True
                merged = set(claimant.get("ambiguous_pids") or [])
                merged.add(claimed_pid)
                claimant["ambiguous_pids"] = sorted(merged)

    workers: list[dict[str, Any]] = []
    for record in by_active_id.values():
        age_minutes = max(0.0, (now_ts - float(record["mtime"])) / 60.0)
        record["age_minutes"] = round(age_minutes, 2)
        workers.append(record)
    return workers


def _discover_orphan_entries(harness_home: Path) -> list[dict[str, Any]]:
    daemon_dir = harness_home / "daemon-workers"
    if daemon_dir.is_symlink() or not daemon_dir.is_dir():
        return []
    worker_dirs = [daemon_dir] + [
        p
        for p in daemon_dir.iterdir()
        if not p.is_symlink() and p.is_dir() and _is_trusted_canonical_path(p, daemon_dir)
    ]
    latest_by_pid: dict[int, dict[str, Any]] = {}
    for folder in worker_dirs:
        for orphan_file in folder.glob("*.orphans.jsonl"):
            if not _is_trusted_canonical_path(orphan_file, daemon_dir):
                continue
            for item in _read_tail_jsonl(orphan_file):
                pid_val = item.get("pid")
                owner_val = item.get("ownerPid")
                if not isinstance(pid_val, int) or pid_val <= 1:
                    continue
                owner_pid = int(owner_val) if isinstance(owner_val, int) else 0
                latest_by_pid[pid_val] = {
                    "pid": pid_val,
                    "owner_pid": owner_pid,
                    "owner_process_start_id": str(item.get("ownerProcessStartId") or "").strip(),
                    "process_start_id": str(item.get("processStartId") or "").strip(),
                    "active": bool(item.get("active", False)),
                    "source": str(orphan_file),
                }
    return [entry for entry in latest_by_pid.values() if entry["active"]]


def _is_safe_orphan_process(proc: ProcessInfo) -> bool:
    lowered = f"{proc.command} {proc.args}".lower()
    if _is_daemon_supervisor(proc):
        return False
    if any(lowered.startswith(prefix) for prefix in SYSTEM_EXCLUDE_PREFIXES):
        return False
    if any(token in lowered for token in SECURITY_EXCLUDE_TOKENS):
        return False
    return any(token in lowered for token in SAFE_ORPHAN_CMD_TOKENS)


def _send_sigterm(pid: int) -> bool:
    if pid <= 1:
        return False
    try:
        os.kill(pid, signal.SIGTERM)
        return True
    except (ProcessLookupError, PermissionError, OSError):
        return False


def _classify_app_group(proc: ProcessInfo) -> str | None:
    lowered_cmd = proc.command.lower()
    lowered_args = proc.args.lower()
    combined = f"{lowered_cmd} {lowered_args}"
    if any(lowered_cmd.startswith(prefix) or lowered_args.startswith(prefix) for prefix in SYSTEM_EXCLUDE_PREFIXES):
        return None
    if any(token in combined for token in SECURITY_EXCLUDE_TOKENS):
        return None
    for group_name, tokens in APP_GROUP_PATTERNS:
        if any(token in combined for token in tokens):
            return group_name
    base = Path(proc.command).name if proc.command else ""
    return base or None


def _compute_top_consumers(
    processes: dict[int, ProcessInfo],
    sacred_pids: set[int],
    limit: int = 8,
) -> list[dict[str, Any]]:
    grouped: dict[str, dict[str, Any]] = {}
    for pid, proc in processes.items():
        if pid in sacred_pids or _is_daemon_supervisor(proc):
            continue
        group = _classify_app_group(proc)
        if not group:
            continue
        bucket = grouped.setdefault(
            group,
            {"app": group, "rss_mib": 0.0, "process_count": 0, "pids": [], "trimmable": group in TRIMMABLE_APP_GROUPS},
        )
        bucket["rss_mib"] += proc.rss_mib
        bucket["process_count"] += 1
        bucket["pids"].append(pid)
    ranked = sorted(grouped.values(), key=lambda row: row["rss_mib"], reverse=True)
    results: list[dict[str, Any]] = []
    for row in ranked[:limit]:
        results.append(
            {
                "app": row["app"],
                "rss_mib": round(row["rss_mib"], 2),
                "process_count": row["process_count"],
                "trimmable": row["trimmable"],
                "pids": row["pids"][:25],
            }
        )
    return results


def _canonicalize_active_cwds(active_cwds: set[str]) -> list[Path]:
    canonical: list[Path] = []
    seen: set[str] = set()
    for raw in active_cwds:
        if not raw:
            continue
        try:
            real_str = os.path.realpath(str(Path(raw).expanduser()))
            if real_str not in seen:
                seen.add(real_str)
                canonical.append(Path(real_str))
        except OSError:
            continue
    return canonical


def _paths_overlap(target: Path, other: Path) -> bool:
    if other == target or target in other.parents:
        return True
    if other != other.parent and other in target.parents:
        return True
    return False


def _is_path_in_active_cwds(target: Path, canonical_cwds: list[Path]) -> bool:
    try:
        resolved_target = Path(os.path.realpath(str(target)))
    except OSError:
        return True
    for active in canonical_cwds:
        if _paths_overlap(resolved_target, active):
            return True
    return False


def _collect_live_process_cwds() -> tuple[set[str], bool]:
    cwds: set[str] = set()
    try:
        cwds.add(os.path.realpath(os.getcwd()))
        cwds.add(os.path.realpath(str(Path.cwd())))
    except OSError:
        return cwds, False
    if os.name == "nt":
        return cwds, False
    caller_pid = os.getpid()
    current_uid = os.getuid() if hasattr(os, "getuid") else None
    if sys.platform.startswith("linux"):
        proc_root = Path("/proc")
        if not proc_root.is_dir():
            return cwds, False
        caller_seen = False
        try:
            entries = list(proc_root.iterdir())
        except OSError:
            return cwds, False
        for entry in entries:
            if not entry.name.isdigit():
                continue
            pid_num = int(entry.name)
            try:
                st = entry.stat()
            except OSError:
                continue
            if current_uid is not None and st.st_uid != current_uid:
                continue
            cwd_link = entry / "cwd"
            try:
                target = os.readlink(str(cwd_link))
            except FileNotFoundError:
                continue
            except PermissionError:
                if entry.exists():
                    return cwds, False
                continue
            except OSError:
                if entry.exists():
                    return cwds, False
                continue
            if not target:
                return cwds, False
            try:
                cwds.add(os.path.realpath(target))
            except OSError:
                cwds.add(target)
            if pid_num == caller_pid:
                caller_seen = True
        return cwds, caller_seen
    lsof_bin = resolve_tool_bin("lsof")
    lsof_cmd = [lsof_bin]
    if current_uid is not None:
        lsof_cmd.extend(["-u", str(current_uid)])
    lsof_cmd.extend(["-a", "-d", "cwd", "-Fn"])
    try:
        rc, out, _ = run_cmd(lsof_cmd, timeout=10)
    except (OSError, subprocess.SubprocessError):
        return cwds, False
    if rc != 0 or not out:
        return cwds, False
    parsed_pid: int | None = None
    caller_seen = False
    found_any = False
    for line in out.splitlines():
        if line.startswith("p") and line[1:].isdigit():
            parsed_pid = int(line[1:])
        elif line.startswith("n") and len(line) > 1:
            raw_path = line[1:].strip()
            if raw_path:
                found_any = True
                try:
                    cwds.add(os.path.realpath(raw_path))
                except OSError:
                    cwds.add(raw_path)
                if parsed_pid == caller_pid:
                    caller_seen = True
    return cwds, bool(found_any and caller_seen)


def _has_active_worktree_lease(lane_dir: Path, git_bin: str) -> bool:
    for marker_name in (".sf-lease", ".lock", ".sf-lock"):
        marker = lane_dir / marker_name
        if marker.exists() or marker.is_symlink():
            return True
    try:
        for child in lane_dir.iterdir():
            if child.name.endswith(".lock") or child.name.endswith(".sf-lease"):
                return True
    except OSError:
        return True
    rc_gd, out_gd, _ = run_cmd(
        [git_bin, "-C", str(lane_dir), "rev-parse", "--git-dir"],
        timeout=10,
    )
    if rc_gd != 0 or not out_gd.strip():
        return True
    git_dir_path = Path(out_gd.strip())
    if not git_dir_path.is_absolute():
        git_dir_path = Path(os.path.realpath(str(lane_dir / git_dir_path)))
    for lock_name in ("index.lock", "HEAD.lock", "locked"):
        lock_file = git_dir_path / lock_name
        if lock_file.exists() or lock_file.is_symlink():
            return True
    return False


def _is_registered_linked_worktree(parent_repo: Path, lane_dir: Path, git_bin: str) -> bool:
    rc_list, out_list, _ = run_cmd(
        [git_bin, "-C", str(parent_repo), "worktree", "list", "--porcelain"],
        timeout=10,
    )
    if rc_list != 0 or not out_list:
        return False
    try:
        target_real = os.path.realpath(str(lane_dir))
        parent_real = os.path.realpath(str(parent_repo))
    except OSError:
        return False
    if target_real == parent_real:
        return False
    for line in out_list.splitlines():
        if line.startswith("worktree "):
            listed_raw = line[len("worktree ") :].strip()
            if not listed_raw:
                continue
            try:
                if os.path.realpath(listed_raw) == target_real:
                    return True
            except OSError:
                continue
    return False


def _prune_stale_worktrees(
    worktree_root: Path,
    stale_worktree_minutes: float,
    now_ts: float,
    dry_run: bool,
    active_cwds: set[str],
    *,
    live_cwd_fn: Any | None = None,
) -> list[dict[str, Any]]:
    pruned: list[dict[str, Any]] = []
    if worktree_root.is_symlink() or not worktree_root.is_dir():
        return pruned
    cwd_collector = live_cwd_fn if live_cwd_fn is not None else _collect_live_process_cwds
    live_cwds, cwd_check_complete = cwd_collector()
    if not cwd_check_complete:
        return pruned
    git_bin = resolve_tool_bin("git")
    cutoff_seconds = stale_worktree_minutes * 60.0
    combined_cwds = set(active_cwds) | set(live_cwds)
    try:
        combined_cwds.add(os.path.realpath(os.getcwd()))
        combined_cwds.add(os.path.realpath(str(Path.cwd())))
    except OSError:
        return pruned
    canonical_cwds = _canonicalize_active_cwds(combined_cwds)

    for entry in sorted(worktree_root.glob("sf-swarm-*")):
        if entry.is_symlink() or not entry.is_dir():
            continue
        entry_git = entry / ".git"
        if entry_git.exists() or entry_git.is_symlink():
            lane_dirs = [entry]
            is_container = False
        else:
            lane_dirs = [
                child
                for child in sorted(entry.iterdir())
                if not child.is_symlink() and child.is_dir()
            ]
            is_container = True

        for lane_dir in lane_dirs:
            if lane_dir.is_symlink() or not lane_dir.is_dir():
                continue
            git_marker = lane_dir / ".git"
            if git_marker.is_symlink() or not git_marker.is_file():
                continue
            try:
                age_seconds = now_ts - lane_dir.stat().st_mtime
            except OSError:
                continue
            if age_seconds < cutoff_seconds:
                continue
            if _is_path_in_active_cwds(lane_dir, canonical_cwds):
                continue
            if _has_active_worktree_lease(lane_dir, git_bin):
                continue
            rc_status, out_status, _ = run_cmd(
                [git_bin, "-C", str(lane_dir), "status", "--porcelain=v1", "-z", "-uall"],
                timeout=10,
            )
            if rc_status != 0 or out_status != "":
                continue
            rc_common, out_common, _ = run_cmd(
                [git_bin, "-C", str(lane_dir), "rev-parse", "--git-common-dir"],
                timeout=10,
            )
            if rc_common != 0 or not out_common.strip():
                continue
            repo_root = Path(out_common.strip())
            if not repo_root.is_absolute():
                repo_root = Path(os.path.realpath(str(lane_dir / repo_root)))
            parent_repo = repo_root.parent if repo_root.name == ".git" else repo_root
            if not parent_repo.is_dir():
                continue
            if not _is_registered_linked_worktree(parent_repo, lane_dir, git_bin):
                continue
            if dry_run:
                pruned.append(
                    {
                        "path": str(lane_dir),
                        "age_minutes": round(age_seconds / 60.0, 2),
                        "removed": False,
                    }
                )
                continue
            fresh_cwds, fresh_cwd_ok = cwd_collector()
            if not fresh_cwd_ok:
                continue
            recheck_cwds = set(active_cwds) | set(fresh_cwds)
            try:
                recheck_cwds.add(os.path.realpath(os.getcwd()))
                recheck_cwds.add(os.path.realpath(str(Path.cwd())))
            except OSError:
                continue
            if _is_path_in_active_cwds(lane_dir, _canonicalize_active_cwds(recheck_cwds)):
                continue
            if _has_active_worktree_lease(lane_dir, git_bin):
                continue
            lane_real = os.path.realpath(str(lane_dir))
            rc_remove, _, _ = run_cmd(
                [git_bin, "-C", str(parent_repo), "worktree", "remove", lane_real],
                timeout=15,
            )
            if rc_remove == 0 and not lane_dir.exists():
                pruned.append(
                    {
                        "path": str(lane_dir),
                        "age_minutes": round(age_seconds / 60.0, 2),
                        "removed": True,
                    }
                )

        if is_container and not dry_run and entry.is_dir() and not entry.is_symlink():
            if not _is_path_in_active_cwds(entry, canonical_cwds):
                try:
                    if not any(entry.iterdir()):
                        entry.rmdir()
                except OSError:
                    pass
    return pruned


def format_resource_context_banner(report: dict[str, Any]) -> str:
    band = str(report.get("band", "UNKNOWN"))
    mem = report.get("memory") if isinstance(report.get("memory"), dict) else {}
    free_gib = float(mem.get("free_gib", 0.0))
    total_gib = float(mem.get("total_gib", 0.0))
    pct = float(mem.get("free_headroom_pct", 0.0))
    streams = int(report.get("recommended_streams", 0))
    active_projects = report.get("active_projects")
    active_count = len(active_projects) if isinstance(active_projects, list) else 0
    cleanup = report.get("cleanup") if isinstance(report.get("cleanup"), dict) else {}
    reclaimed = float(cleanup.get("estimated_reclaimed_mib", 0.0))
    banner = (
        f"[Resource Governor: {band} | {free_gib:.1f}/{total_gib:.1f} GiB headroom ({pct:.1f}%) "
        f"| stream_budget={streams} | active_projects={active_count} | reclaimed={reclaimed:.0f} MiB]"
    )
    return banner[:349]


def _has_active_session_lease_file(harness_home: Path, active_id: str, session_id: str) -> bool:
    lease_roots = [
        harness_home / "daemon-workers",
        harness_home / "daemon",
        harness_home / "leases",
    ]
    ids = {val for val in (active_id, session_id) if val}
    if not ids:
        return True
    for root in lease_roots:
        if not root.exists() or root.is_symlink() or not root.is_dir():
            continue
        for candidate_name in ("*.lease", "*.lease.json", "*.attached", "*.client.json"):
            try:
                matches = list(root.rglob(candidate_name))
            except OSError:
                return True
            for lease_path in matches:
                if lease_path.is_symlink():
                    return True
                stem_match = any(ident in lease_path.name for ident in ids)
                if not stem_match:
                    continue
                if lease_path.suffix == ".json":
                    try:
                        payload = json.loads(lease_path.read_text(encoding="utf-8", errors="replace"))
                    except (OSError, json.JSONDecodeError):
                        return True
                    if not isinstance(payload, dict):
                        return True
                    if payload.get("active", True) or payload.get("attached", False):
                        return True
                else:
                    return True
    return False


def _recheck_worker_idle_before_signal(
    worker: dict[str, Any],
    effective_idle_ttl: float,
    harness_home: Path,
) -> bool:
    now_check = time.time()
    daemon_dir = harness_home / "daemon-workers"
    expected_start = str(worker.get("process_start_id") or "").strip()
    if not expected_start:
        return False
    rec_path_str = str(worker.get("recovery_path") or "")
    meta_path_str = str(worker.get("meta_path") or "")
    if not meta_path_str:
        return False

    if rec_path_str:
        rec_path = Path(rec_path_str)
        if not _is_trusted_canonical_path(rec_path, daemon_dir) or not rec_path.is_file():
            return False
        rec_state = _read_recovery_state(rec_path)
        if rec_state is None:
            return False
        if rec_state["busy"] or rec_state["steering"] or rec_state["follow_up"]:
            return False
        age_min = max(0.0, (now_check - float(rec_state["mtime"])) / 60.0)
        if age_min < effective_idle_ttl:
            return False

    if meta_path_str:
        meta_path = Path(meta_path_str)
        if not _is_trusted_canonical_path(meta_path, daemon_dir) or not meta_path.is_file():
            return False
        try:
            meta = json.loads(meta_path.read_text(encoding="utf-8", errors="replace"))
            meta_mtime = meta_path.stat().st_mtime
        except (OSError, json.JSONDecodeError):
            return False
        if not isinstance(meta, dict):
            return False
        if meta.get("pid") != worker.get("pid"):
            return False
        role_val = str(meta.get("role") or "").strip().lower()
        if role_val and role_val != "worker":
            return False
        current_start = str(meta.get("processStartId") or "").strip()
        if not current_start or expected_start != current_start:
            return False
        if _extract_meta_activity_flags(meta):
            return False
        if not rec_path_str:
            age_min = max(0.0, (now_check - meta_mtime) / 60.0)
            if age_min < effective_idle_ttl:
                return False

    if _has_active_session_lease_file(
        harness_home,
        str(worker.get("active_session_id") or ""),
        str(worker.get("session_id") or ""),
    ):
        return False
    return True


def _is_descendant_of(
    pid: int,
    root_pid: int,
    processes: dict[int, ProcessInfo],
) -> bool:
    if pid == root_pid:
        return True
    current = pid
    seen: set[int] = set()
    guard = 0
    while current > 1 and current not in seen and guard < 64:
        seen.add(current)
        proc = processes.get(current)
        if proc is None or not proc.ppid_known:
            return False
        if proc.ppid == root_pid:
            return True
        current = proc.ppid
        guard += 1
    return False


def _is_owner_dead_or_replaced(
    owner_pid: int,
    owner_start_id: str,
    processes: dict[int, ProcessInfo],
) -> bool:
    if owner_pid <= 1:
        return False
    owner_proc = processes.get(owner_pid)
    if owner_proc is None:
        return True
    if owner_start_id.strip() and owner_proc.start_id.strip():
        return owner_proc.start_id.strip() != owner_start_id.strip()
    return False


def _recheck_orphan_before_signal(
    entry: dict[str, Any],
    processes: dict[int, ProcessInfo],
    harness_home: Path,
    *,
    expected_start_id: str,
) -> bool:
    daemon_dir = harness_home / "daemon-workers"
    source_str = str(entry.get("source") or "")
    if not source_str:
        return False
    source_path = Path(source_str)
    if not _is_trusted_canonical_path(source_path, daemon_dir) or not source_path.is_file():
        return False
    latest_active: bool | None = None
    latest_owner = int(entry.get("owner_pid") or 0)
    latest_owner_start = str(entry.get("owner_process_start_id") or "").strip()
    latest_start_id = str(entry.get("process_start_id") or "").strip()
    for item in _read_tail_jsonl(source_path):
        if item.get("pid") == entry["pid"]:
            latest_active = bool(item.get("active", False))
            owner_val = item.get("ownerPid")
            if isinstance(owner_val, int):
                latest_owner = owner_val
            if item.get("ownerProcessStartId"):
                latest_owner_start = str(item.get("ownerProcessStartId") or "").strip()
            if item.get("processStartId"):
                latest_start_id = str(item.get("processStartId") or "").strip()
    if latest_active is not True:
        return False
    if not latest_start_id or not expected_start_id.strip():
        return False
    if latest_start_id != expected_start_id.strip():
        return False
    if not _is_owner_dead_or_replaced(latest_owner, latest_owner_start, processes):
        return False
    orphan_pid = entry["pid"]
    proc = processes.get(orphan_pid)
    if proc is None or not _is_safe_orphan_process(proc):
        return False
    return _matches_process_start_id(latest_start_id, proc)


def _collect_caller_chain(processes: dict[int, ProcessInfo]) -> set[int]:
    children_map = _build_children_map(processes)
    caller_pids: set[int] = {os.getpid(), os.getppid()}
    kernel_owner_env = os.environ.get("HARNESS_AGENT_KERNEL_OWNER_PID", "").strip()
    if kernel_owner_env.isdigit():
        caller_pids.add(int(kernel_owner_env))
    caller_chain: set[int] = set()
    for pid in list(caller_pids):
        caller_chain.update(_collect_ancestors(pid, processes))
        caller_chain.update(_collect_descendants(pid, children_map))
    return caller_chain


def run_memory_governor(
    *,
    config_path: str | Path | None = None,
    harness_home: str | Path | None = None,
    auto_cleanup: bool = True,
    dry_run: bool = False,
    idle_ttl_minutes: float | None = None,
    trim_apps: bool = False,
    protected_session_ids: set[str] | list[str] | None = None,
    worktree_root: str | Path | None = None,
    memory_override: dict[str, Any] | None = None,
    processes_override: dict[int, ProcessInfo] | None = None,
    signal_fn: Any | None = None,
    recheck_fn: Any | None = None,
    fresh_processes_fn: Any | None = None,
    live_cwd_fn: Any | None = None,
    posix_env_probe_fn: Any | None = None,
) -> dict[str, Any]:
    now_ts = time.time()
    settings = _load_governor_settings(config_path)
    effective_idle_ttl = (
        float(idle_ttl_minutes)
        if idle_ttl_minutes is not None
        else float(settings["idle_worker_ttl_minutes"])
    )
    sibling_parent_ttl = float(settings["sibling_parent_ttl_minutes"])
    stale_worktree_minutes = float(settings["stale_worktree_minutes"])
    resolved_harness_home = resolve_harness_home(harness_home)
    resolved_worktree_root = (
        Path(worktree_root).expanduser()
        if worktree_root is not None
        else _resolve_default_worktree_root(config_path)
    )
    protected_ids = set(protected_session_ids or [])

    memory = dict(memory_override) if memory_override is not None else collect_os_memory()
    band_info = classify_memory_band(
        free_headroom_pct=float(memory.get("free_headroom_pct", 0.0)),
        swap_used_mib=float(memory.get("swap_used_mib", 0.0)),
        settings=settings,
    )
    using_override = processes_override is not None
    if using_override:
        processes = dict(processes_override)
        genealogy_complete = _has_complete_genealogy(processes, require_caller=False)
    else:
        processes, genealogy_complete = _list_live_processes_with_status()
    children_map = _build_children_map(processes)
    send_signal = signal_fn if signal_fn is not None else _send_sigterm

    caller_chain = _collect_caller_chain(processes)
    caller_active_session = os.environ.get("HARNESS_AGENT_INTERNAL_DAEMON_WORKER_ACTIVE_SESSION_ID", "").strip()

    workers = _parse_worker_records(
        resolved_harness_home,
        now_ts,
        processes=processes,
        allow_posix_env_probe=not using_override,
        posix_env_probe_fn=posix_env_probe_fn,
    )
    active_root_sessions: set[str] = set()
    for worker in workers:
        if worker["parent_session_id"] is None:
            if worker["busy"] or worker["age_minutes"] < sibling_parent_ttl or worker.get("ambiguous_identity"):
                if worker["session_id"]:
                    active_root_sessions.add(worker["session_id"])

    sacred_pids: set[int] = set(caller_chain)
    for pid, proc in processes.items():
        if _is_daemon_supervisor(proc):
            sacred_pids.add(pid)

    active_projects: list[dict[str, Any]] = []
    reap_candidates: list[dict[str, Any]] = []
    active_cwds: set[str] = set()
    has_unresolved_sacred_worker = False

    for worker in workers:
        if worker["cwd"]:
            active_cwds.add(worker["cwd"])
        worker_pid = worker["pid"]
        worker_proc = processes.get(worker_pid) if worker_pid is not None else None
        worker_role = str(worker.get("role") or "").strip().lower()
        worker_role_ok = (not worker_role) or worker_role == "worker"
        worker_identity_valid = (
            worker_proc is not None
            and worker_role_ok
            and _is_harness_worker_process(worker_proc)
            and _matches_process_start_id(
                str(worker.get("process_start_id") or ""),
                worker_proc,
            )
        )
        tree_pids = (
            _collect_descendants(worker_pid, children_map)
            if worker_pid is not None and worker_identity_valid
            else set()
        )
        tree_rss = round(sum(processes[p].rss_mib for p in tree_pids if p in processes), 2)
        mcp_children = sum(
            1
            for p in tree_pids
            if p != worker_pid and p in processes and "mcp" in processes[p].args.lower()
        )
        parent_sid = worker["parent_session_id"]
        is_caller_tree = (
            (worker_pid is not None and worker_pid in caller_chain)
            or (caller_active_session != "" and worker["active_session_id"] == caller_active_session)
            or bool(tree_pids & caller_chain)
        )
        is_busy_or_recent = bool(worker["busy"]) or float(worker["age_minutes"]) < effective_idle_ttl
        is_child_of_active_root = parent_sid is not None and parent_sid in active_root_sessions
        is_explicitly_protected = (
            (worker["session_id"] in protected_ids)
            or (worker["active_session_id"] in protected_ids)
            or bool(worker["steering"])
            or bool(worker["follow_up"])
        )
        is_ambiguous = bool(worker.get("ambiguous_identity"))
        is_sacred = (
            is_caller_tree
            or is_busy_or_recent
            or is_child_of_active_root
            or is_explicitly_protected
            or is_ambiguous
        )

        if is_sacred:
            sacred_pids.update(tree_pids)
            for amb_pid in worker.get("ambiguous_pids") or []:
                if amb_pid in processes:
                    sacred_pids.update(_collect_descendants(amb_pid, children_map))
            if worker_pid is None or is_ambiguous:
                has_unresolved_sacred_worker = True
            if worker_identity_valid or worker["busy"] or worker["age_minutes"] < effective_idle_ttl or is_ambiguous:
                active_projects.append(
                    {
                        "active_session_id": worker["active_session_id"],
                        "session_id": worker["session_id"],
                        "cwd": worker["cwd"],
                        "busy": bool(worker["busy"]),
                        "age_minutes": worker["age_minutes"],
                        "rss_mib": tree_rss,
                        "mcp_child_count": mcp_children,
                        "ambiguous_identity": is_ambiguous,
                    }
                )
        elif worker_pid is not None and worker_identity_valid:
            meta_path_raw = str(worker.get("meta_path") or "").strip()
            has_live_registration = (
                bool(meta_path_raw)
                and _is_trusted_canonical_path(Path(meta_path_raw), resolved_harness_home / "daemon-workers")
                and Path(meta_path_raw).is_file()
            )
            if (
                has_live_registration
                and not worker["busy"]
                and not worker["steering"]
                and not worker["follow_up"]
                and worker["age_minutes"] >= effective_idle_ttl
            ):
                initial_start_ids = {
                    p: processes[p].start_id.strip()
                    for p in tree_pids
                    if p in processes
                }
                reap_candidates.append(
                    {
                        "worker": worker,
                        "tree_pids": tree_pids,
                        "tree_rss": tree_rss,
                        "initial_start_ids": initial_start_ids,
                    }
                )

    if has_unresolved_sacred_worker:
        known_worker_pids = {
            w["pid"]
            for w in workers
            if w["pid"] is not None and w["pid"] in processes and not w.get("ambiguous_identity")
        }
        for pid, proc in processes.items():
            if _is_harness_worker_process(proc) and pid not in known_worker_pids:
                sacred_pids.update(_collect_descendants(pid, children_map))

    reclaimed_worker_trees: list[dict[str, Any]] = []
    reclaimed_orphans: list[dict[str, Any]] = []
    pruned_worktrees: list[dict[str, Any]] = []
    trimmed_apps: list[dict[str, Any]] = []
    estimated_reclaimed_mib = 0.0
    signaling_allowed = genealogy_complete
    worktree_pruning_allowed = genealogy_complete

    def _get_fresh_snapshot() -> tuple[dict[int, ProcessInfo], bool]:
        if fresh_processes_fn is not None:
            fresh = dict(fresh_processes_fn())
            return fresh, _has_complete_genealogy(
                fresh,
                require_caller=not using_override,
                require_critical_ancestors_present=not using_override,
            )
        if using_override:
            return dict(processes), genealogy_complete
        return _list_live_processes_with_status()

    if auto_cleanup:
        if signaling_allowed:
            for candidate in reap_candidates:
                worker = candidate["worker"]
                worker_pid = worker["pid"]
                if recheck_fn is not None:
                    if not bool(recheck_fn("worker", worker)):
                        continue
                if not _recheck_worker_idle_before_signal(worker, effective_idle_ttl, resolved_harness_home):
                    continue
                fresh_procs, fresh_ok = _get_fresh_snapshot()
                if not fresh_ok:
                    continue
                fresh_caller_chain = _collect_caller_chain(fresh_procs)
                if worker_pid in fresh_caller_chain:
                    continue
                fresh_worker = fresh_procs.get(worker_pid)
                expected_worker_start = str(worker.get("process_start_id") or "").strip()
                if (
                    fresh_worker is None
                    or not _is_harness_worker_process(fresh_worker)
                    or not _matches_process_start_id(expected_worker_start, fresh_worker)
                ):
                    continue
                fresh_children_map = _build_children_map(fresh_procs)
                fresh_tree_pids = _collect_descendants(worker_pid, fresh_children_map)
                if fresh_tree_pids & fresh_caller_chain:
                    continue
                tree_pids = candidate["tree_pids"]
                initial_start_ids = candidate["initial_start_ids"]
                ordered_pids = [p for p in tree_pids if p != worker_pid and p not in sacred_pids]
                if worker_pid not in sacred_pids:
                    ordered_pids.append(worker_pid)
                verified_pids: list[int] = []
                for pid in ordered_pids:
                    if pid in fresh_caller_chain:
                        continue
                    initial_start = str(initial_start_ids.get(pid) or "").strip()
                    if not initial_start:
                        continue
                    fresh_proc = fresh_procs.get(pid)
                    if fresh_proc is None or _is_daemon_supervisor(fresh_proc):
                        continue
                    if not _matches_process_start_id(initial_start, fresh_proc):
                        continue
                    if pid != worker_pid and not _is_descendant_of(pid, worker_pid, fresh_procs):
                        continue
                    verified_pids.append(pid)
                if worker_pid not in verified_pids:
                    continue
                signaled: list[int] = []
                for pid in verified_pids:
                    if dry_run:
                        signaled.append(pid)
                    elif send_signal(pid):
                        signaled.append(pid)
                if signaled:
                    reclaimed_rss = round(
                        sum(fresh_procs[p].rss_mib for p in signaled if p in fresh_procs),
                        2,
                    )
                    estimated_reclaimed_mib += reclaimed_rss
                    reclaimed_worker_trees.append(
                        {
                            "active_session_id": worker["active_session_id"],
                            "session_id": worker["session_id"],
                            "worker_pid": worker_pid,
                            "signaled_pids": signaled,
                            "rss_mib": reclaimed_rss,
                            "age_minutes": worker["age_minutes"],
                            "dry_run": dry_run,
                        }
                    )

            orphan_entries = _discover_orphan_entries(resolved_harness_home)
            already_signaled = {
                pid
                for tree in reclaimed_worker_trees
                for pid in tree["signaled_pids"]
            }
            for entry in orphan_entries:
                orphan_pid = entry["pid"]
                owner_pid = entry["owner_pid"]
                owner_start_id = str(entry.get("owner_process_start_id") or "").strip()
                expected_orphan_start = str(entry.get("process_start_id") or "").strip()
                if orphan_pid in sacred_pids or orphan_pid in already_signaled:
                    continue
                if not expected_orphan_start:
                    continue
                if not _is_owner_dead_or_replaced(owner_pid, owner_start_id, processes):
                    continue
                proc = processes.get(orphan_pid)
                if proc is None or not _is_safe_orphan_process(proc):
                    continue
                if not _matches_process_start_id(expected_orphan_start, proc):
                    continue
                if recheck_fn is not None:
                    if not bool(recheck_fn("orphan", entry)):
                        continue
                fresh_procs, fresh_ok = _get_fresh_snapshot()
                if not fresh_ok:
                    continue
                fresh_caller_chain = _collect_caller_chain(fresh_procs)
                if orphan_pid in fresh_caller_chain:
                    continue
                if not _recheck_orphan_before_signal(
                    entry,
                    fresh_procs,
                    resolved_harness_home,
                    expected_start_id=proc.start_id.strip(),
                ):
                    continue
                fresh_orphan = fresh_procs.get(orphan_pid)
                if fresh_orphan is None:
                    continue
                ok = True if dry_run else bool(send_signal(orphan_pid))
                if ok:
                    estimated_reclaimed_mib += fresh_orphan.rss_mib
                    reclaimed_orphans.append(
                        {
                            "pid": orphan_pid,
                            "owner_pid": owner_pid,
                            "command": fresh_orphan.command,
                            "rss_mib": fresh_orphan.rss_mib,
                            "dry_run": dry_run,
                        }
                    )

        if worktree_pruning_allowed:
            pruned_worktrees = _prune_stale_worktrees(
                worktree_root=resolved_worktree_root,
                stale_worktree_minutes=stale_worktree_minutes,
                now_ts=now_ts,
                dry_run=dry_run,
                active_cwds=active_cwds,
                live_cwd_fn=live_cwd_fn,
            )

    top_consumers = _compute_top_consumers(processes, sacred_pids)

    if trim_apps and signaling_allowed:
        min_rss = float(settings["trim_app_min_rss_mib"])
        for consumer in top_consumers:
            if not consumer["trimmable"] or consumer["rss_mib"] < min_rss:
                continue
            signaled_app_pids: list[int] = []
            for pid in consumer["pids"]:
                if pid in sacred_pids:
                    continue
                if dry_run:
                    signaled_app_pids.append(pid)
                elif send_signal(pid):
                    signaled_app_pids.append(pid)
            if signaled_app_pids:
                estimated_reclaimed_mib += consumer["rss_mib"]
                trimmed_apps.append(
                    {
                        "app": consumer["app"],
                        "signaled_pids": signaled_app_pids,
                        "rss_mib": consumer["rss_mib"],
                        "dry_run": dry_run,
                    }
                )

    report: dict[str, Any] = {
        "ok": True,
        "band": band_info["band"],
        "recommended_streams": band_info["recommended_streams"],
        "max_streams": band_info["max_streams"],
        "verify_mode": band_info["verify_mode"],
        "pause_background_indexing": band_info["pause_background_indexing"],
        "genealogy_complete": genealogy_complete,
        "memory": memory,
        "active_projects": active_projects,
        "top_consumers": top_consumers,
        "cleanup": {
            "auto_cleanup": auto_cleanup,
            "dry_run": dry_run,
            "signaling_allowed": signaling_allowed,
            "worktree_pruning_allowed": worktree_pruning_allowed,
            "idle_worker_ttl_minutes": effective_idle_ttl,
            "reclaimed_worker_trees": reclaimed_worker_trees,
            "reclaimed_orphans": reclaimed_orphans,
            "pruned_worktrees": pruned_worktrees,
            "trimmed_apps": trimmed_apps,
            "estimated_reclaimed_mib": round(estimated_reclaimed_mib, 2),
        },
    }
    report["context_banner"] = format_resource_context_banner(report)
    return report
