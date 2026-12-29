from __future__ import annotations

import json
import os
import subprocess
import time
from pathlib import Path

import pytest

from sf_gates.common import resolve_tool_bin
from sf_gates.resource_governor import (
    ProcessInfo,
    _has_complete_genealogy,
    _is_daemon_supervisor,
    classify_memory_band,
    format_resource_context_banner,
    parse_linux_meminfo,
    parse_macos_memory_snapshot,
    parse_ps_output,
    parse_tasklist_csv,
    parse_windows_cim_processes,
    parse_windows_memory_status,
    run_memory_governor,
)


def _write_worker_files(
    workers_dir: Path,
    *,
    active_id: str,
    session_id: str,
    pid: int,
    cwd: str,
    session_file: str,
    busy: bool,
    age_minutes: float,
    steering: list[str] | None = None,
    follow_up: list[str] | None = None,
    process_start_id: str = "",
) -> tuple[Path, Path]:
    workers_dir.mkdir(parents=True, exist_ok=True)
    meta_path = workers_dir / f"{active_id}.json"
    rec_path = workers_dir / f"{active_id}.recovery.jsonl"
    meta_payload = {
        "version": 2,
        "workerId": active_id,
        "pid": pid,
        "processStartId": process_start_id,
        "rootActiveSessionId": active_id,
        "rootSessionId": session_id,
        "sessionFile": session_file,
        "recoveryJournalPath": str(rec_path),
        "createCommand": {
            "sessionPath": session_file,
            "cwd": cwd,
        },
    }
    meta_path.write_text(json.dumps(meta_payload), encoding="utf-8")
    lines = [
        json.dumps(
            {
                "activeSessionId": active_id,
                "sessionId": session_id,
                "sessionFile": session_file,
                "busy": busy,
                "operation": "turn_end",
            }
        ),
        json.dumps(
            {
                "version": 2,
                "type": "queue_snapshot",
                "active_session_id": active_id,
                "steering": steering or [],
                "follow_up": follow_up or [],
            }
        ),
    ]
    rec_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    ts = time.time() - (age_minutes * 60.0)
    os.utime(meta_path, (ts, ts))
    os.utime(rec_path, (ts, ts))
    return meta_path, rec_path


def test_classify_all_four_memory_bands() -> None:
    green = classify_memory_band(42.5, 256.0)
    assert green["band"] == "GREEN"
    assert green["recommended_streams"] == 12
    assert green["max_streams"] == 16
    assert green["verify_mode"] == "standard"
    assert green["pause_background_indexing"] is False

    yellow = classify_memory_band(27.0, 512.0)
    assert yellow["band"] == "YELLOW"
    assert yellow["recommended_streams"] == 8
    assert yellow["verify_mode"] == "standard"
    assert yellow["pause_background_indexing"] is False

    orange = classify_memory_band(15.0, 512.0)
    assert orange["band"] == "ORANGE"
    assert orange["recommended_streams"] == 4
    assert orange["verify_mode"] == "verify_diff_only"
    assert orange["pause_background_indexing"] is False

    red_low_mem = classify_memory_band(8.5, 100.0)
    assert red_low_mem["band"] == "RED"
    assert red_low_mem["recommended_streams"] == 2
    assert red_low_mem["verify_mode"] == "verify_diff_serialized"
    assert red_low_mem["pause_background_indexing"] is True

    red_high_swap = classify_memory_band(50.0, 2048.0)
    assert red_high_swap["band"] == "RED"
    assert red_high_swap["recommended_streams"] == 2
    assert red_high_swap["verify_mode"] == "verify_diff_serialized"
    assert red_high_swap["pause_background_indexing"] is True


def test_macos_vm_stat_parser() -> None:
    total_64g = 64 * (1024 ** 3)
    vm_stat_sample = (
        "Mach Virtual Memory Statistics: (page size of 16384 bytes)\n"
        "Pages free:                                   500000.\n"
        "Pages active:                                1500000.\n"
        "Pages inactive:                              1000000.\n"
        "Pages speculative:                            100000.\n"
        "Pages purgeable:                              100000.\n"
    )
    swap_sample = "vm.swapusage: total = 2048.00M  used = 512.50M  free = 1535.50M  (encrypted)"
    pressure_sample = "System-wide memory free percentage: 41%"
    parsed = parse_macos_memory_snapshot(total_64g, vm_stat_sample, swap_sample, pressure_sample)
    assert parsed["platform"] == "darwin"
    assert parsed["total_gib"] == 64.0
    expected_headroom_bytes = (500000 + 1000000 + 100000 + 100000) * 16384
    assert parsed["headroom_bytes"] == expected_headroom_bytes
    assert parsed["free_headroom_pct"] == pytest.approx((expected_headroom_bytes / total_64g) * 100.0, abs=0.05)
    assert parsed["swap_used_mib"] == 512.5
    assert parsed["swap_total_mib"] == 2048.0
    assert parsed["memory_pressure_free_pct"] == 41.0


def test_windows_memory_status_parser() -> None:
    gib = 1024 ** 3
    parsed = parse_windows_memory_status(
        total_phys=32 * gib,
        avail_phys=16 * gib,
        total_pagefile=40 * gib,
        avail_pagefile=22 * gib,
    )
    assert parsed["platform"] == "win32"
    assert parsed["total_gib"] == 32.0
    assert parsed["free_gib"] == 16.0
    assert parsed["free_headroom_pct"] == 50.0
    assert parsed["swap_used_mib"] == 2048.0
    assert parsed["swap_total_mib"] == 8192.0


def test_linux_meminfo_and_process_parsers() -> None:
    meminfo = (
        "MemTotal:       33554432 kB\n"
        "MemFree:         4194304 kB\n"
        "MemAvailable:   16777216 kB\n"
        "SwapTotal:       4194304 kB\n"
        "SwapFree:        3145728 kB\n"
    )
    parsed = parse_linux_meminfo(meminfo)
    assert parsed["platform"] == "linux"
    assert parsed["total_gib"] == 32.0
    assert parsed["free_gib"] == 16.0
    assert parsed["free_headroom_pct"] == 50.0
    assert parsed["swap_used_mib"] == 1024.0

    ps_text = "  100   1 102400 /usr/bin/node /usr/bin/node mcp-server.js\n  200 100 51200 python3 kernel.py\n"
    ps_map = parse_ps_output(ps_text)
    assert ps_map[100].rss_mib == 100.0
    assert ps_map[200].ppid == 100

    csv_text = '"python.exe","4321","Console","1","102,400 K"\n'
    win_map = parse_tasklist_csv(csv_text)
    assert win_map[4321].command == "python.exe"
    assert win_map[4321].rss_mib == 100.0


def test_sacred_protection_and_green_band_auto_cleanup(tmp_path: Path) -> None:
    harness_home = tmp_path / ".harness" / "agent"
    workers_dir = harness_home / "daemon-workers" / "cluster1"

    my_pid = os.getpid()
    my_ppid = os.getppid()

    _write_worker_files(
        workers_dir,
        active_id="caller-active",
        session_id="sess-caller",
        pid=my_ppid,
        cwd=str(tmp_path / "caller-proj"),
        session_file=str(harness_home / "sessions" / "sess-caller.jsonl"),
        busy=False,
        age_minutes=90.0,
        process_start_id="ps:Sun Dec 20 00:10:00 2026",
    )
    _write_worker_files(
        workers_dir,
        active_id="busy-root",
        session_id="sess-root-busy",
        pid=20001,
        cwd=str(tmp_path / "busy-proj"),
        session_file=str(harness_home / "sessions" / "sess-root-busy.jsonl"),
        busy=True,
        age_minutes=50.0,
        process_start_id="ps:Sun Dec 20 00:20:00 2026",
    )
    _write_worker_files(
        workers_dir,
        active_id="sub-of-busy",
        session_id="sess-sub-1",
        pid=20010,
        cwd=str(tmp_path / "busy-proj"),
        session_file=str(
            harness_home / "session-artifacts" / "sess-root-busy" / "sub-abc123" / "sess-sub-1.jsonl"
        ),
        busy=False,
        age_minutes=45.0,
        process_start_id="ps:Sun Dec 20 00:21:00 2026",
    )
    _write_worker_files(
        workers_dir,
        active_id="steering-protected",
        session_id="sess-steering",
        pid=20020,
        cwd=str(tmp_path / "steer-proj"),
        session_file=str(harness_home / "sessions" / "sess-steering.jsonl"),
        busy=False,
        age_minutes=75.0,
        steering=["continue"],
        process_start_id="ps:Sun Dec 20 00:22:00 2026",
    )
    _write_worker_files(
        workers_dir,
        active_id="stale-idle-worker",
        session_id="sess-stale",
        pid=30001,
        cwd=str(tmp_path / "stale-proj"),
        session_file=str(harness_home / "sessions" / "sess-stale.jsonl"),
        busy=False,
        age_minutes=65.0,
        process_start_id="ps:Sun Dec 20 01:00:00 2026",
    )

    orphan_file = workers_dir / "dead-worker-uuid.orphans.jsonl"
    orphan_lines = [
        json.dumps(
            {
                "version": 1,
                "pid": 40001,
                "ownerPid": 99999,
                "processStartId": "ps:Sun Dec 20 01:00:10 2026",
                "active": True,
            }
        ),
        json.dumps(
            {
                "version": 1,
                "pid": 40002,
                "ownerPid": 99999,
                "processStartId": "ps:Sun Dec 20 01:00:11 2026",
                "active": True,
            }
        ),
    ]
    orphan_file.write_text("\n".join(orphan_lines) + "\n", encoding="utf-8")

    processes = {
        1: ProcessInfo(1, 0, 10.0, "/sbin/launchd", "/sbin/launchd", "ps:Sun Dec 20 00:00:00 2026"),
        500: ProcessInfo(500, 1, 40.0, "agent-harness", "agent-harness daemon --supervisor", "ps:Sun Dec 20 00:00:01 2026"),
        my_ppid: ProcessInfo(my_ppid, 500, 120.0, "agent-harness", "agent-harness worker caller", "ps:Sun Dec 20 00:10:00 2026"),
        my_pid: ProcessInfo(my_pid, my_ppid, 80.0, "python3", "python3 kernel", "ps:Sun Dec 20 00:10:01 2026"),
        20001: ProcessInfo(20001, 500, 200.0, "agent-harness", "agent-harness worker busy", "ps:Sun Dec 20 00:20:00 2026"),
        20002: ProcessInfo(20002, 20001, 90.0, "node", "node mcp-server", "ps:Sun Dec 20 00:20:01 2026"),
        20010: ProcessInfo(20010, 500, 150.0, "agent-harness", "agent-harness worker sub", "ps:Sun Dec 20 00:21:00 2026"),
        20020: ProcessInfo(20020, 500, 110.0, "agent-harness", "agent-harness worker steer", "ps:Sun Dec 20 00:22:00 2026"),
        30001: ProcessInfo(30001, 500, 180.0, "agent-harness", "agent-harness worker stale", "ps:Sun Dec 20 01:00:00 2026"),
        30002: ProcessInfo(30002, 30001, 120.0, "node", "node stdio-mcp", "ps:Sun Dec 20 01:00:02 2026"),
        30003: ProcessInfo(30003, 30001, 100.0, "python3", "python3 kernel", "ps:Sun Dec 20 01:00:03 2026"),
        40001: ProcessInfo(40001, 1, 60.0, "python3", "python3 orphaned_script.py", "ps:Sun Dec 20 01:00:10 2026"),
        40002: ProcessInfo(40002, 1, 50.0, "/System/Library/CoreServices/Finder", "/System/Library/CoreServices/Finder", "ps:Sun Dec 20 01:00:11 2026"),
        50001: ProcessInfo(50001, 1, 900.0, "Google Chrome", "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome", "ps:Sun Dec 20 00:05:00 2026"),
        50002: ProcessInfo(50002, 1, 300.0, "CrowdStrike", "/Library/CS/falcon", "ps:Sun Dec 20 00:05:01 2026"),
    }

    green_memory = {
        "platform": "darwin",
        "total_bytes": 64 * (1024 ** 3),
        "headroom_bytes": 32 * (1024 ** 3),
        "total_gib": 64.0,
        "free_gib": 32.0,
        "free_headroom_pct": 50.0,
        "swap_used_mib": 128.0,
        "swap_total_mib": 2048.0,
        "memory_pressure_free_pct": 50.0,
    }

    signaled_pids: list[int] = []

    def fake_signal(pid: int) -> bool:
        signaled_pids.append(pid)
        return True

    report = run_memory_governor(
        harness_home=harness_home,
        auto_cleanup=True,
        dry_run=False,
        idle_ttl_minutes=30.0,
        worktree_root=tmp_path / "no-worktrees",
        memory_override=green_memory,
        processes_override=processes,
        signal_fn=fake_signal,
    )

    assert report["band"] == "GREEN"
    assert report["recommended_streams"] == 12
    assert set(signaled_pids) == {30001, 30002, 30003, 40001}
    assert my_pid not in signaled_pids
    assert my_ppid not in signaled_pids
    assert 500 not in signaled_pids
    assert 20001 not in signaled_pids
    assert 20002 not in signaled_pids
    assert 20010 not in signaled_pids
    assert 20020 not in signaled_pids
    assert 40002 not in signaled_pids

    active_ids = {row["active_session_id"] for row in report["active_projects"]}
    assert {"caller-active", "busy-root", "sub-of-busy", "steering-protected"}.issubset(active_ids)
    assert "stale-idle-worker" not in active_ids

    assert len(report["cleanup"]["reclaimed_worker_trees"]) == 1
    assert report["cleanup"]["reclaimed_worker_trees"][0]["worker_pid"] == 30001
    assert len(report["cleanup"]["reclaimed_orphans"]) == 1
    assert report["cleanup"]["reclaimed_orphans"][0]["pid"] == 40001
    assert report["cleanup"]["estimated_reclaimed_mib"] == 460.0

    consumer_apps = [c["app"] for c in report["top_consumers"]]
    assert "Google Chrome" in consumer_apps
    assert all("crowdstrike" not in app.lower() and "falcon" not in app.lower() for app in consumer_apps)


def test_stale_clean_worktree_pruned_and_dirty_preserved(tmp_path: Path) -> None:
    git_bin = resolve_tool_bin("git")
    base_repo = tmp_path / "repo"
    base_repo.mkdir()
    subprocess.run([git_bin, "init", "-b", "main"], cwd=base_repo, check=True, capture_output=True)
    subprocess.run([git_bin, "config", "user.email", "ci-bot-local"], cwd=base_repo, check=True, capture_output=True)
    subprocess.run([git_bin, "config", "user.name", "CI Bot"], cwd=base_repo, check=True, capture_output=True)
    (base_repo / "README.md").write_text("hello\n", encoding="utf-8")
    subprocess.run([git_bin, "add", "README.md"], cwd=base_repo, check=True, capture_output=True)
    subprocess.run([git_bin, "commit", "-m", "init"], cwd=base_repo, check=True, capture_output=True)

    wt_root = tmp_path / "wt_root"
    wt_root.mkdir()
    clean_stale = wt_root / "sf-swarm-clean-stale"
    dirty_stale = wt_root / "sf-swarm-dirty-stale"
    clean_fresh = wt_root / "sf-swarm-clean-fresh"

    subprocess.run([git_bin, "worktree", "add", "-b", "b-clean-stale", str(clean_stale)], cwd=base_repo, check=True, capture_output=True)
    subprocess.run([git_bin, "worktree", "add", "-b", "b-dirty-stale", str(dirty_stale)], cwd=base_repo, check=True, capture_output=True)
    subprocess.run([git_bin, "worktree", "add", "-b", "b-clean-fresh", str(clean_fresh)], cwd=base_repo, check=True, capture_output=True)

    (dirty_stale / "uncommitted.txt").write_text("wip\n", encoding="utf-8")

    old_ts = time.time() - (240 * 60)
    os.utime(clean_stale, (old_ts, old_ts))
    os.utime(dirty_stale, (old_ts, old_ts))

    green_memory = {
        "platform": "darwin",
        "total_bytes": 64 * (1024 ** 3),
        "headroom_bytes": 32 * (1024 ** 3),
        "total_gib": 64.0,
        "free_gib": 32.0,
        "free_headroom_pct": 50.0,
        "swap_used_mib": 0.0,
        "swap_total_mib": 0.0,
        "memory_pressure_free_pct": 50.0,
    }

    report = run_memory_governor(
        harness_home=tmp_path / "empty-harness",
        auto_cleanup=True,
        dry_run=False,
        worktree_root=wt_root,
        memory_override=green_memory,
        processes_override={},
    )

    pruned_paths = {item["path"] for item in report["cleanup"]["pruned_worktrees"]}
    assert str(clean_stale) in pruned_paths
    assert not clean_stale.exists()
    assert dirty_stale.exists()
    assert clean_fresh.exists()


def test_format_resource_context_banner_and_live_smoke(tmp_path: Path) -> None:
    sample_report = {
        "band": "GREEN",
        "recommended_streams": 12,
        "memory": {
            "free_gib": 31.4,
            "total_gib": 64.0,
            "free_headroom_pct": 49.1,
        },
        "active_projects": [{"active_session_id": "a"}, {"active_session_id": "b"}],
        "cleanup": {"estimated_reclaimed_mib": 420.5},
    }
    banner = format_resource_context_banner(sample_report)
    assert len(banner.encode("utf-8")) < 350
    assert "Resource Governor: GREEN" in banner
    assert "31.4/64.0 GiB headroom (49.1%)" in banner
    assert "stream_budget=12" in banner
    assert "active_projects=2" in banner
    assert "reclaimed=420 MiB" in banner

    live_report = run_memory_governor(
        harness_home=tmp_path / "isolated-harness",
        auto_cleanup=True,
        dry_run=True,
        worktree_root=tmp_path / "isolated-wt",
    )
    assert live_report["ok"] is True
    assert live_report["band"] in {"GREEN", "YELLOW", "ORANGE", "RED"}
    assert live_report["memory"]["total_gib"] > 0.0
    assert len(live_report["context_banner"].encode("utf-8")) < 350



def test_pid_reuse_start_id_mismatch_and_symlink_skipped(tmp_path: Path) -> None:
    harness_home = tmp_path / ".harness" / "agent"
    workers_dir = harness_home / "daemon-workers" / "cluster1"

    _write_worker_files(
        workers_dir,
        active_id="reused-editor",
        session_id="sess-reused-editor",
        pid=61001,
        cwd=str(tmp_path / "p1"),
        session_file=str(harness_home / "sessions" / "s1.jsonl"),
        busy=False,
        age_minutes=90.0,
        process_start_id="ps:Sun Dec 20 01:00:00 2026",
    )
    _write_worker_files(
        workers_dir,
        active_id="reused-start-id",
        session_id="sess-reused-start",
        pid=61002,
        cwd=str(tmp_path / "p2"),
        session_file=str(harness_home / "sessions" / "s2.jsonl"),
        busy=False,
        age_minutes=90.0,
        process_start_id="ps:Sun Dec 20 01:00:00 2026",
    )
    _write_worker_files(
        workers_dir,
        active_id="valid-stale-worker",
        session_id="sess-valid-stale",
        pid=61003,
        cwd=str(tmp_path / "p3"),
        session_file=str(harness_home / "sessions" / "s3.jsonl"),
        busy=False,
        age_minutes=90.0,
        process_start_id="ps:Sun Dec 20 01:00:00 2026",
    )

    real_sym_target = tmp_path / "outside.json"
    real_sym_target.write_text(
        json.dumps({"workerId": "sym-worker", "pid": 61004, "rootActiveSessionId": "sym-worker"}),
        encoding="utf-8",
    )
    (workers_dir / "sym-worker.json").symlink_to(real_sym_target)

    orphan_file = workers_dir / "dead-owner-1.orphans.jsonl"
    orphan_file.write_text(
        "\n".join(
            [
                json.dumps(
                    {
                        "version": 1,
                        "pid": 62001,
                        "ownerPid": 99998,
                        "processStartId": "ps:Sun Dec 20 01:00:00 2026",
                        "active": True,
                    }
                ),
                json.dumps(
                    {
                        "version": 1,
                        "pid": 62002,
                        "ownerPid": 99998,
                        "processStartId": "ps:Sun Dec 20 01:00:00 2026",
                        "active": True,
                    }
                ),
            ]
        )
        + "\n",
        encoding="utf-8",
    )

    ps_text = (
        "  500     1  40960 Sun Dec 20 00:00:00 2026 /usr/local/bin/agent-harness --mode daemon\n"
        "61001   500 204800 Sun Dec 20 02:00:00 2026 /Applications/Visual Studio Code.app/Contents/MacOS/Electron\n"
        "61002   500 102400 Sun Dec 20 03:00:00 2026 /usr/local/bin/agent-harness worker\n"
        "61003   500 102400 Sun Dec 20 01:00:00 2026 /usr/local/bin/agent-harness worker\n"
        "61004   500 102400 Sun Dec 20 01:00:00 2026 /usr/local/bin/agent-harness worker\n"
        "62001     1  51200 Sun Dec 20 03:00:00 2026 python3 newer_reused_pid.py\n"
        "62002     1  51200 Sun Dec 20 01:00:00 2026 python3 matching_orphan.py\n"
    )
    processes = parse_ps_output(ps_text)
    assert processes[61003].start_id == "ps:Sun Dec 20 01:00:00 2026"

    signaled: list[int] = []

    def fake_signal(pid: int) -> bool:
        signaled.append(pid)
        return True

    green_memory = {
        "platform": "darwin",
        "total_bytes": 64 * (1024 ** 3),
        "headroom_bytes": 32 * (1024 ** 3),
        "total_gib": 64.0,
        "free_gib": 32.0,
        "free_headroom_pct": 50.0,
        "swap_used_mib": 0.0,
        "swap_total_mib": 0.0,
        "memory_pressure_free_pct": 50.0,
    }

    report = run_memory_governor(
        harness_home=harness_home,
        auto_cleanup=True,
        dry_run=False,
        idle_ttl_minutes=30.0,
        worktree_root=tmp_path / "no-wt",
        memory_override=green_memory,
        processes_override=processes,
        signal_fn=fake_signal,
    )

    assert set(signaled) == {61003, 62002}
    assert 61001 not in signaled
    assert 61002 not in signaled
    assert 61004 not in signaled
    assert 62001 not in signaled
    assert len(report["cleanup"]["reclaimed_worker_trees"]) == 1
    assert len(report["cleanup"]["reclaimed_orphans"]) == 1


def test_busy_after_snapshot_recheck_prevents_signal(tmp_path: Path) -> None:
    harness_home = tmp_path / ".harness" / "agent"
    workers_dir = harness_home / "daemon-workers" / "cluster1"
    _, rec_path = _write_worker_files(
        workers_dir,
        active_id="wakes-up-late",
        session_id="sess-wake",
        pid=63001,
        cwd=str(tmp_path / "proj"),
        session_file=str(harness_home / "sessions" / "sess-wake.jsonl"),
        busy=False,
        age_minutes=90.0,
        process_start_id="ps:Sun Dec 20 01:00:00 2026",
    )

    processes = {
        500: ProcessInfo(500, 1, 40.0, "agent-harness", "agent-harness --mode daemon", "ps:Sun Dec 20 00:00:00 2026"),
        63001: ProcessInfo(63001, 500, 120.0, "agent-harness", "agent-harness worker", "ps:Sun Dec 20 01:00:00 2026"),
    }

    def mutate_to_busy(kind: str, item: dict[str, object]) -> bool:
        if kind == "worker" and item.get("active_session_id") == "wakes-up-late":
            rec_path.write_text(
                json.dumps({"activeSessionId": "wakes-up-late", "busy": True}) + "\n",
                encoding="utf-8",
            )
        return True

    signaled: list[int] = []
    green_memory = {
        "platform": "darwin",
        "total_bytes": 64 * (1024 ** 3),
        "headroom_bytes": 32 * (1024 ** 3),
        "total_gib": 64.0,
        "free_gib": 32.0,
        "free_headroom_pct": 50.0,
        "swap_used_mib": 0.0,
        "swap_total_mib": 0.0,
        "memory_pressure_free_pct": 50.0,
    }

    report = run_memory_governor(
        harness_home=harness_home,
        auto_cleanup=True,
        dry_run=False,
        idle_ttl_minutes=30.0,
        worktree_root=tmp_path / "no-wt",
        memory_override=green_memory,
        processes_override=processes,
        signal_fn=lambda pid: signaled.append(pid) or True,
        recheck_fn=mutate_to_busy,
    )

    assert signaled == []
    assert report["cleanup"]["reclaimed_worker_trees"] == []


def test_windows_cim_genealogy_and_fail_closed_tasklist(tmp_path: Path) -> None:
    my_pid = os.getpid()
    my_ppid = os.getppid()
    cim_payload = json.dumps(
        [
            {
                "ProcessId": 700,
                "ParentProcessId": 4,
                "WorkingSetSize": 52428800,
                "Name": "agent-harness.exe",
                "CommandLine": "C:\\Users\\dev\\.local\\bin\\agent-harness.exe --mode daemon",
                "CreationDate": "20261220010000.000000+000",
            },
            {
                "ProcessId": my_ppid,
                "ParentProcessId": 700,
                "WorkingSetSize": 104857600,
                "Name": "agent-harness.exe",
                "CommandLine": "C:\\Users\\dev\\.local\\bin\\agent-harness.exe worker",
                "CreationDate": "20261220010500.000000+000",
            },
            {
                "ProcessId": my_pid,
                "ParentProcessId": my_ppid,
                "WorkingSetSize": 67108864,
                "Name": "python.exe",
                "CommandLine": "python.exe kernel.py",
                "CreationDate": "20261220010505.000000+000",
            },
            {
                "ProcessId": 71001,
                "ParentProcessId": my_pid,
                "WorkingSetSize": 33554432,
                "Name": "node.exe",
                "CommandLine": "node.exe caller-child-mcp.js",
                "CreationDate": "20261220010510.000000+000",
            },
            {
                "ProcessId": 72001,
                "ParentProcessId": 700,
                "WorkingSetSize": 157286400,
                "Name": "agent-harness.exe",
                "CommandLine": "C:\\Users\\dev\\.local\\bin\\agent-harness.exe worker",
                "CreationDate": "20261220001000.000000+000",
            },
            {
                "ProcessId": 72002,
                "ParentProcessId": 72001,
                "WorkingSetSize": 83886080,
                "Name": "node.exe",
                "CommandLine": "node.exe stale-mcp.js",
                "CreationDate": "20261220001005.000000+000",
            },
        ]
    )
    cim_procs = parse_windows_cim_processes(cim_payload)
    assert _has_complete_genealogy(cim_procs) is True
    assert _is_daemon_supervisor(cim_procs[700]) is True
    assert _is_daemon_supervisor(cim_procs[72001]) is False
    assert cim_procs[72002].ppid == 72001
    assert cim_procs[72001].rss_mib == 150.0

    single_obj = parse_windows_cim_processes(
        json.dumps(
            {
                "ProcessId": 888,
                "ParentProcessId": 4,
                "WorkingSetSize": 10485760,
                "Name": "agent-harness.exe",
                "CommandLine": "agent-harness.exe --daemon-socket pipe",
                "CreationDate": "20261220000000.000000+000",
            }
        )
    )
    assert 888 in single_obj
    assert _is_daemon_supervisor(single_obj[888]) is True

    harness_home = tmp_path / ".harness" / "agent"
    workers_dir = harness_home / "daemon-workers" / "win1"
    _write_worker_files(
        workers_dir,
        active_id="win-stale",
        session_id="sess-win-stale",
        pid=72001,
        cwd="C:\\repo",
        session_file="C:\\sessions\\s.jsonl",
        busy=False,
        age_minutes=90.0,
        process_start_id="20261220001000.000000+000",
    )

    green_memory = {
        "platform": "win32",
        "total_bytes": 64 * (1024 ** 3),
        "headroom_bytes": 32 * (1024 ** 3),
        "total_gib": 64.0,
        "free_gib": 32.0,
        "free_headroom_pct": 50.0,
        "swap_used_mib": 0.0,
        "swap_total_mib": 0.0,
        "memory_pressure_free_pct": None,
    }

    signaled_cim: list[int] = []
    report_cim = run_memory_governor(
        harness_home=harness_home,
        auto_cleanup=True,
        dry_run=False,
        idle_ttl_minutes=30.0,
        worktree_root=tmp_path / "no-wt",
        memory_override=green_memory,
        processes_override=cim_procs,
        signal_fn=lambda pid: signaled_cim.append(pid) or True,
    )
    assert report_cim["genealogy_complete"] is True
    assert set(signaled_cim) == {72001, 72002}
    assert 700 not in signaled_cim
    assert 71001 not in signaled_cim

    tasklist_only = parse_tasklist_csv(
        '"agent-harness.exe","72001","Console","1","150,000 K"\n'
        '"node.exe","72002","Console","1","80,000 K"\n'
    )
    assert _has_complete_genealogy(tasklist_only) is False
    signaled_fallback: list[int] = []
    report_fallback = run_memory_governor(
        harness_home=harness_home,
        auto_cleanup=True,
        dry_run=False,
        idle_ttl_minutes=30.0,
        worktree_root=tmp_path / "no-wt",
        memory_override=green_memory,
        processes_override=tasklist_only,
        signal_fn=lambda pid: signaled_fallback.append(pid) or True,
    )
    assert report_fallback["genealogy_complete"] is False
    assert report_fallback["cleanup"]["signaling_allowed"] is False
    assert signaled_fallback == []
    assert report_fallback["band"] == "GREEN"
    assert report_fallback["recommended_streams"] == 12


def test_nested_swarm_worktree_pruning_and_primary_repo_protection(tmp_path: Path) -> None:
    git_bin = resolve_tool_bin("git")
    base_repo = tmp_path / "primary-source"
    base_repo.mkdir()
    subprocess.run([git_bin, "init", "-b", "main"], cwd=base_repo, check=True, capture_output=True)
    subprocess.run([git_bin, "config", "user.email", "ci-bot-local"], cwd=base_repo, check=True, capture_output=True)
    subprocess.run([git_bin, "config", "user.name", "CI Bot"], cwd=base_repo, check=True, capture_output=True)
    (base_repo / "README.md").write_text("hello\n", encoding="utf-8")
    subprocess.run([git_bin, "add", "README.md"], cwd=base_repo, check=True, capture_output=True)
    subprocess.run([git_bin, "commit", "-m", "init"], cwd=base_repo, check=True, capture_output=True)

    wt_root = tmp_path / "wt_root"
    wt_root.mkdir()
    container = wt_root / "sf-swarm-demo-abc123"
    container.mkdir()
    lane_clean = container / "lane-1"
    subprocess.run(
        [git_bin, "worktree", "add", "-b", "b-nested-clean", str(lane_clean)],
        cwd=base_repo,
        check=True,
        capture_output=True,
    )

    primary_named_swarm = wt_root / "sf-swarm-primary"
    primary_named_swarm.mkdir()
    subprocess.run([git_bin, "init", "-b", "main"], cwd=primary_named_swarm, check=True, capture_output=True)
    subprocess.run([git_bin, "config", "user.email", "ci-bot-local"], cwd=primary_named_swarm, check=True, capture_output=True)
    subprocess.run([git_bin, "config", "user.name", "CI Bot"], cwd=primary_named_swarm, check=True, capture_output=True)
    (primary_named_swarm / "app.py").write_text("x = 1\n", encoding="utf-8")
    subprocess.run([git_bin, "add", "app.py"], cwd=primary_named_swarm, check=True, capture_output=True)
    subprocess.run([git_bin, "commit", "-m", "init"], cwd=primary_named_swarm, check=True, capture_output=True)

    old_ts = time.time() - (240 * 60)
    os.utime(lane_clean, (old_ts, old_ts))
    os.utime(container, (old_ts, old_ts))
    os.utime(primary_named_swarm, (old_ts, old_ts))

    green_memory = {
        "platform": "darwin",
        "total_bytes": 64 * (1024 ** 3),
        "headroom_bytes": 32 * (1024 ** 3),
        "total_gib": 64.0,
        "free_gib": 32.0,
        "free_headroom_pct": 50.0,
        "swap_used_mib": 0.0,
        "swap_total_mib": 0.0,
        "memory_pressure_free_pct": 50.0,
    }

    report = run_memory_governor(
        harness_home=tmp_path / "empty-harness",
        auto_cleanup=True,
        dry_run=False,
        worktree_root=wt_root,
        memory_override=green_memory,
        processes_override={},
    )

    pruned_paths = {item["path"] for item in report["cleanup"]["pruned_worktrees"]}
    assert str(lane_clean) in pruned_paths
    assert str(primary_named_swarm) not in pruned_paths
    assert not lane_clean.exists()
    assert not container.exists()
    assert primary_named_swarm.is_dir()
    assert (primary_named_swarm / ".git").is_dir()


def test_recovery_only_worker_correlation_via_orphan_owner_pid(tmp_path: Path) -> None:
    harness_home = tmp_path / ".harness" / "agent"
    workers_dir = harness_home / "daemon-workers" / "cluster1"
    workers_dir.mkdir(parents=True, exist_ok=True)

    old_ts = time.time() - (90 * 60)

    stale_rec = workers_dir / "rec-stale-id.recovery.jsonl"
    stale_rec.write_text(
        json.dumps({"activeSessionId": "rec-stale-id", "sessionId": "sess-rec-stale", "busy": False}) + "\n",
        encoding="utf-8",
    )
    os.utime(stale_rec, (old_ts, old_ts))
    stale_orphan = workers_dir / "rec-stale-id-uuid1111.orphans.jsonl"
    stale_orphan.write_text(
        json.dumps(
            {
                "version": 1,
                "pid": 81099,
                "ownerPid": 81001,
                "ownerProcessStartId": "ps:Sun Dec 20 01:00:00 2026",
                "active": False,
            }
        )
        + "\n",
        encoding="utf-8",
    )

    busy_rec = workers_dir / "rec-busy-id.recovery.jsonl"
    busy_rec.write_text(
        json.dumps({"activeSessionId": "rec-busy-id", "sessionId": "sess-rec-busy", "busy": True}) + "\n",
        encoding="utf-8",
    )
    os.utime(busy_rec, (old_ts, old_ts))
    busy_orphan = workers_dir / "rec-busy-id-uuid2222.orphans.jsonl"
    busy_orphan.write_text(
        json.dumps(
            {
                "version": 1,
                "pid": 82099,
                "ownerPid": 82001,
                "ownerProcessStartId": "ps:Sun Dec 20 01:00:00 2026",
                "active": False,
            }
        )
        + "\n",
        encoding="utf-8",
    )

    processes = {
        500: ProcessInfo(500, 1, 40.0, "agent-harness", "agent-harness --mode daemon", "ps:Sun Dec 20 00:00:00 2026"),
        81001: ProcessInfo(81001, 500, 150.0, "agent-harness", "agent-harness worker", "ps:Sun Dec 20 01:00:00 2026"),
        81002: ProcessInfo(81002, 81001, 60.0, "node", "node stdio-mcp", "ps:Sun Dec 20 01:00:05 2026"),
        82001: ProcessInfo(82001, 500, 180.0, "agent-harness", "agent-harness worker", "ps:Sun Dec 20 01:00:00 2026"),
        82002: ProcessInfo(82002, 82001, 70.0, "node", "node active-mcp", "ps:Sun Dec 20 01:00:05 2026"),
    }

    green_memory = {
        "platform": "darwin",
        "total_bytes": 64 * (1024 ** 3),
        "headroom_bytes": 32 * (1024 ** 3),
        "total_gib": 64.0,
        "free_gib": 32.0,
        "free_headroom_pct": 50.0,
        "swap_used_mib": 0.0,
        "swap_total_mib": 0.0,
        "memory_pressure_free_pct": 50.0,
    }

    dry_report = run_memory_governor(
        harness_home=harness_home,
        auto_cleanup=True,
        dry_run=True,
        idle_ttl_minutes=30.0,
        worktree_root=tmp_path / "no-wt",
        memory_override=green_memory,
        processes_override=processes,
    )
    assert dry_report["cleanup"]["reclaimed_worker_trees"] == []

    signaled: list[int] = []
    report = run_memory_governor(
        harness_home=harness_home,
        auto_cleanup=True,
        dry_run=False,
        idle_ttl_minutes=30.0,
        worktree_root=tmp_path / "no-wt",
        memory_override=green_memory,
        processes_override=processes,
        signal_fn=lambda pid: signaled.append(pid) or True,
    )

    assert signaled == []
    assert 81001 not in signaled
    assert 81002 not in signaled
    assert 82001 not in signaled
    assert 82002 not in signaled
    active_ids = {row["active_session_id"] for row in report["active_projects"]}
    assert "rec-busy-id" in active_ids

    _write_worker_files(
        workers_dir,
        active_id="rec-stale-id",
        session_id="sess-rec-stale",
        pid=81001,
        cwd=str(tmp_path / "p-stale"),
        session_file=str(harness_home / "sessions" / "s-stale.jsonl"),
        busy=False,
        age_minutes=90.0,
        process_start_id="ps:Sun Dec 20 01:00:00 2026",
    )
    signaled_registered: list[int] = []
    report_registered = run_memory_governor(
        harness_home=harness_home,
        auto_cleanup=True,
        dry_run=False,
        idle_ttl_minutes=30.0,
        worktree_root=tmp_path / "no-wt",
        memory_override=green_memory,
        processes_override=processes,
        signal_fn=lambda pid: signaled_registered.append(pid) or True,
    )
    assert set(signaled_registered) == {81001, 81002}
    assert 82001 not in signaled_registered
    assert 82002 not in signaled_registered
    assert "rec-busy-id" in {row["active_session_id"] for row in report_registered["active_projects"]}


def test_reused_child_pid_missing_meta_and_empty_start_id_fail_closed(tmp_path: Path) -> None:
    harness_home = tmp_path / ".harness" / "agent"
    workers_dir = harness_home / "daemon-workers" / "cluster1"

    _write_worker_files(
        workers_dir,
        active_id="stale-with-reused-child",
        session_id="sess-reused-child",
        pid=91001,
        cwd=str(tmp_path / "p-child"),
        session_file=str(harness_home / "sessions" / "s-child.jsonl"),
        busy=False,
        age_minutes=90.0,
        process_start_id="ps:Sun Dec 20 01:00:00 2026",
    )
    meta_to_delete, _ = _write_worker_files(
        workers_dir,
        active_id="stale-deleted-meta",
        session_id="sess-del-meta",
        pid=92001,
        cwd=str(tmp_path / "p-del"),
        session_file=str(harness_home / "sessions" / "s-del.jsonl"),
        busy=False,
        age_minutes=90.0,
        process_start_id="ps:Sun Dec 20 01:00:00 2026",
    )
    _write_worker_files(
        workers_dir,
        active_id="stale-empty-start",
        session_id="sess-empty-start",
        pid=93001,
        cwd=str(tmp_path / "p-empty"),
        session_file=str(harness_home / "sessions" / "s-empty.jsonl"),
        busy=False,
        age_minutes=90.0,
        process_start_id="",
    )

    initial_procs = {
        500: ProcessInfo(500, 1, 40.0, "agent-harness", "agent-harness --mode daemon", "ps:Sun Dec 20 00:00:00 2026"),
        91001: ProcessInfo(91001, 500, 150.0, "agent-harness", "agent-harness worker", "ps:Sun Dec 20 01:00:00 2026"),
        91002: ProcessInfo(91002, 91001, 60.0, "node", "node mcp-child", "ps:Sun Dec 20 01:00:05 2026"),
        91003: ProcessInfo(91003, 91001, 70.0, "python3", "python3 kernel", "ps:Sun Dec 20 01:00:06 2026"),
        92001: ProcessInfo(92001, 500, 140.0, "agent-harness", "agent-harness worker", "ps:Sun Dec 20 01:00:00 2026"),
        93001: ProcessInfo(93001, 500, 130.0, "agent-harness", "agent-harness worker", "ps:Sun Dec 20 01:00:00 2026"),
    }

    fresh_procs = {
        500: ProcessInfo(500, 1, 40.0, "agent-harness", "agent-harness --mode daemon", "ps:Sun Dec 20 00:00:00 2026"),
        91001: ProcessInfo(91001, 500, 150.0, "agent-harness", "agent-harness worker", "ps:Sun Dec 20 01:00:00 2026"),
        91002: ProcessInfo(
            91002,
            1,
            250.0,
            "/Applications/Visual Studio Code.app/Contents/MacOS/Electron",
            "/Applications/Visual Studio Code.app/Contents/MacOS/Electron --editor",
            "ps:Sun Dec 20 04:00:00 2026",
        ),
        91003: ProcessInfo(91003, 91001, 70.0, "python3", "python3 kernel", "ps:Sun Dec 20 01:00:06 2026"),
        92001: ProcessInfo(92001, 500, 140.0, "agent-harness", "agent-harness worker", "ps:Sun Dec 20 01:00:00 2026"),
        93001: ProcessInfo(93001, 500, 130.0, "agent-harness", "agent-harness worker", "ps:Sun Dec 20 01:00:00 2026"),
    }

    def delete_meta_on_recheck(kind: str, item: dict[str, object]) -> bool:
        if kind == "worker" and item.get("active_session_id") == "stale-deleted-meta":
            if meta_to_delete.exists():
                meta_to_delete.unlink()
        return True

    green_memory = {
        "platform": "darwin",
        "total_bytes": 64 * (1024 ** 3),
        "headroom_bytes": 32 * (1024 ** 3),
        "total_gib": 64.0,
        "free_gib": 32.0,
        "free_headroom_pct": 50.0,
        "swap_used_mib": 0.0,
        "swap_total_mib": 0.0,
        "memory_pressure_free_pct": 50.0,
    }

    signaled: list[int] = []
    report = run_memory_governor(
        harness_home=harness_home,
        auto_cleanup=True,
        dry_run=False,
        idle_ttl_minutes=30.0,
        worktree_root=tmp_path / "no-wt",
        memory_override=green_memory,
        processes_override=initial_procs,
        signal_fn=lambda pid: signaled.append(pid) or True,
        recheck_fn=delete_meta_on_recheck,
        fresh_processes_fn=lambda: fresh_procs,
    )

    assert set(signaled) == {91001, 91003}
    assert 91002 not in signaled
    assert 92001 not in signaled
    assert 93001 not in signaled
    assert len(report["cleanup"]["reclaimed_worker_trees"]) == 1
    assert report["cleanup"]["reclaimed_worker_trees"][0]["worker_pid"] == 91001


def test_partial_windows_cim_disables_signaling_and_worktree_pruning(tmp_path: Path) -> None:
    git_bin = resolve_tool_bin("git")
    base_repo = tmp_path / "repo"
    base_repo.mkdir()
    subprocess.run([git_bin, "init", "-b", "main"], cwd=base_repo, check=True, capture_output=True)
    subprocess.run([git_bin, "config", "user.email", "ci-bot-local"], cwd=base_repo, check=True, capture_output=True)
    subprocess.run([git_bin, "config", "user.name", "CI Bot"], cwd=base_repo, check=True, capture_output=True)
    (base_repo / "README.md").write_text("hello\n", encoding="utf-8")
    subprocess.run([git_bin, "add", "README.md"], cwd=base_repo, check=True, capture_output=True)
    subprocess.run([git_bin, "commit", "-m", "init"], cwd=base_repo, check=True, capture_output=True)

    wt_root = tmp_path / "wt_root"
    wt_root.mkdir()
    stale_wt = wt_root / "sf-swarm-partial-cim"
    subprocess.run([git_bin, "worktree", "add", "-b", "b-partial", str(stale_wt)], cwd=base_repo, check=True, capture_output=True)
    old_ts = time.time() - (240 * 60)
    os.utime(stale_wt, (old_ts, old_ts))

    partial_cim_json = json.dumps(
        [
            {
                "ProcessId": 700,
                "ParentProcessId": 4,
                "WorkingSetSize": 52428800,
                "Name": "agent-harness.exe",
                "CommandLine": "agent-harness.exe --mode daemon",
                "CreationDate": "20261220010000.000000+000",
            },
            {
                "ProcessId": 72001,
                "ParentProcessId": None,
                "WorkingSetSize": 157286400,
                "Name": "agent-harness.exe",
                "CommandLine": "agent-harness.exe worker",
                "CreationDate": None,
            },
        ]
    )
    partial_procs = parse_windows_cim_processes(partial_cim_json)
    assert _has_complete_genealogy(partial_procs) is False

    harness_home = tmp_path / ".harness" / "agent"
    workers_dir = harness_home / "daemon-workers" / "win1"
    _write_worker_files(
        workers_dir,
        active_id="win-partial",
        session_id="sess-win-partial",
        pid=72001,
        cwd="C:\\repo",
        session_file="C:\\sessions\\s.jsonl",
        busy=False,
        age_minutes=90.0,
        process_start_id="20261220001000.000000+000",
    )

    green_memory = {
        "platform": "win32",
        "total_bytes": 64 * (1024 ** 3),
        "headroom_bytes": 32 * (1024 ** 3),
        "total_gib": 64.0,
        "free_gib": 32.0,
        "free_headroom_pct": 50.0,
        "swap_used_mib": 0.0,
        "swap_total_mib": 0.0,
        "memory_pressure_free_pct": None,
    }

    signaled: list[int] = []
    report = run_memory_governor(
        harness_home=harness_home,
        auto_cleanup=True,
        dry_run=False,
        idle_ttl_minutes=30.0,
        worktree_root=wt_root,
        memory_override=green_memory,
        processes_override=partial_procs,
        signal_fn=lambda pid: signaled.append(pid) or True,
        live_cwd_fn=lambda: ({str(tmp_path)}, True),
    )

    assert report["genealogy_complete"] is False
    assert report["cleanup"]["signaling_allowed"] is False
    assert report["cleanup"]["worktree_pruning_allowed"] is False
    assert signaled == []
    assert report["cleanup"]["pruned_worktrees"] == []
    assert stale_wt.exists()


def test_live_caller_cwd_inside_stale_worktree_prevents_pruning(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    git_bin = resolve_tool_bin("git")
    base_repo = tmp_path / "repo"
    base_repo.mkdir()
    subprocess.run([git_bin, "init", "-b", "main"], cwd=base_repo, check=True, capture_output=True)
    subprocess.run([git_bin, "config", "user.email", "ci-bot-local"], cwd=base_repo, check=True, capture_output=True)
    subprocess.run([git_bin, "config", "user.name", "CI Bot"], cwd=base_repo, check=True, capture_output=True)
    (base_repo / "README.md").write_text("hello\n", encoding="utf-8")
    subprocess.run([git_bin, "add", "README.md"], cwd=base_repo, check=True, capture_output=True)
    subprocess.run([git_bin, "commit", "-m", "init"], cwd=base_repo, check=True, capture_output=True)

    wt_root = tmp_path / "wt_root"
    wt_root.mkdir()
    lane_wt = wt_root / "sf-swarm-active-cwd"
    subprocess.run([git_bin, "worktree", "add", "-b", "b-active-cwd", str(lane_wt)], cwd=base_repo, check=True, capture_output=True)
    old_ts = time.time() - (240 * 60)
    os.utime(lane_wt, (old_ts, old_ts))

    monkeypatch.chdir(lane_wt)

    green_memory = {
        "platform": "darwin",
        "total_bytes": 64 * (1024 ** 3),
        "headroom_bytes": 32 * (1024 ** 3),
        "total_gib": 64.0,
        "free_gib": 32.0,
        "free_headroom_pct": 50.0,
        "swap_used_mib": 0.0,
        "swap_total_mib": 0.0,
        "memory_pressure_free_pct": 50.0,
    }

    report = run_memory_governor(
        harness_home=tmp_path / "empty-harness",
        auto_cleanup=True,
        dry_run=False,
        worktree_root=wt_root,
        memory_override=green_memory,
        processes_override={},
    )

    assert report["cleanup"]["pruned_worktrees"] == []
    assert lane_wt.exists()


def test_stale_orphan_owner_pid_conflict_and_duplicate_env_claims_protected(tmp_path: Path) -> None:
    harness_home = tmp_path / ".harness" / "agent"
    workers_dir = harness_home / "daemon-workers" / "cluster1"
    workers_dir.mkdir(parents=True, exist_ok=True)
    old_ts = time.time() - (90 * 60)

    old_rec = workers_dir / "old-idle-session.recovery.jsonl"
    old_rec.write_text(
        json.dumps({"activeSessionId": "old-idle-session", "sessionId": "sess-old-idle", "busy": False}) + "\n",
        encoding="utf-8",
    )
    os.utime(old_rec, (old_ts, old_ts))
    stale_orphan = workers_dir / "old-idle-session-uuid999.orphans.jsonl"
    stale_orphan.write_text(
        json.dumps(
            {
                "version": 1,
                "pid": 85099,
                "ownerPid": 85001,
                "ownerProcessStartId": "ps:Sun Dec 20 00:10:00 2026",
                "active": False,
            }
        )
        + "\n",
        encoding="utf-8",
    )

    _write_worker_files(
        workers_dir,
        active_id="dup-session",
        session_id="sess-dup",
        pid=86001,
        cwd=str(tmp_path / "dup-proj"),
        session_file=str(harness_home / "sessions" / "sess-dup.jsonl"),
        busy=False,
        age_minutes=90.0,
        process_start_id="ps:Sun Dec 20 01:00:00 2026",
    )

    processes = {
        500: ProcessInfo(500, 1, 40.0, "agent-harness", "agent-harness --mode daemon", "ps:Sun Dec 20 00:00:00 2026"),
        85001: ProcessInfo(85001, 500, 150.0, "agent-harness", "agent-harness worker", "ps:Sun Dec 20 03:00:00 2026"),
        85002: ProcessInfo(85002, 85001, 60.0, "node", "node active-mcp", "ps:Sun Dec 20 03:00:05 2026"),
        86001: ProcessInfo(86001, 500, 140.0, "agent-harness", "agent-harness worker", "ps:Sun Dec 20 01:00:00 2026"),
        86002: ProcessInfo(86002, 500, 140.0, "agent-harness", "agent-harness worker", "ps:Sun Dec 20 01:05:00 2026"),
    }

    def fake_env_probe(
        procs: dict[int, ProcessInfo],
    ) -> tuple[dict[str, list[int]], dict[int, str]]:
        by_session = {
            "brand-new-live-session": [85001],
            "dup-session": [86001, 86002],
        }
        by_pid = {
            85001: "brand-new-live-session",
            86001: "dup-session",
            86002: "dup-session",
        }
        return by_session, by_pid

    green_memory = {
        "platform": "darwin",
        "total_bytes": 64 * (1024 ** 3),
        "headroom_bytes": 32 * (1024 ** 3),
        "total_gib": 64.0,
        "free_gib": 32.0,
        "free_headroom_pct": 50.0,
        "swap_used_mib": 0.0,
        "swap_total_mib": 0.0,
        "memory_pressure_free_pct": 50.0,
    }

    signaled: list[int] = []
    report = run_memory_governor(
        harness_home=harness_home,
        auto_cleanup=True,
        dry_run=False,
        idle_ttl_minutes=30.0,
        worktree_root=tmp_path / "no-wt",
        memory_override=green_memory,
        processes_override=processes,
        signal_fn=lambda pid: signaled.append(pid) or True,
        posix_env_probe_fn=fake_env_probe,
    )

    assert signaled == []
    assert 85001 not in signaled
    assert 85002 not in signaled
    assert 86001 not in signaled
    assert 86002 not in signaled
    dup_rows = [r for r in report["active_projects"] if r["active_session_id"] == "dup-session"]
    assert len(dup_rows) == 1
    assert dup_rows[0]["ambiguous_identity"] is True


def test_caller_chain_generic_intermediary_unknown_ppid_fails_closed() -> None:
    my_pid = os.getpid()
    cmd_pid = 40404
    cim_payload = json.dumps(
        [
            {
                "ProcessId": my_pid,
                "ParentProcessId": cmd_pid,
                "WorkingSetSize": 67108864,
                "Name": "python.exe",
                "CommandLine": "python.exe kernel.py",
                "CreationDate": "20261220010505.000000+000",
            },
            {
                "ProcessId": cmd_pid,
                "ParentProcessId": None,
                "WorkingSetSize": 8388608,
                "Name": "cmd.exe",
                "CommandLine": "cmd.exe /c run.bat",
                "CreationDate": "20261220010500.000000+000",
            },
            {
                "ProcessId": 72001,
                "ParentProcessId": 4,
                "WorkingSetSize": 157286400,
                "Name": "agent-harness.exe",
                "CommandLine": "agent-harness.exe worker",
                "CreationDate": "20261220001000.000000+000",
            },
        ]
    )
    procs = parse_windows_cim_processes(cim_payload)
    assert procs[cmd_pid].ppid_known is False
    assert _has_complete_genealogy(procs, require_caller=True) is False
    assert _has_complete_genealogy(procs, require_caller=False) is False


def test_live_cwd_scan_nonzero_lsof_and_unreadable_proc_fail_closed(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from sf_gates import resource_governor as rg

    my_pid = os.getpid()
    monkeypatch.setattr(rg.sys, "platform", "darwin")
    monkeypatch.setattr(
        rg,
        "run_cmd",
        lambda cmd, **kwargs: (1, f"p{my_pid}\nfcwd\nn{tmp_path}\n", "lsof warning"),
    )
    _, complete_nonzero = rg._collect_live_process_cwds()
    assert complete_nonzero is False

    monkeypatch.setattr(
        rg,
        "run_cmd",
        lambda cmd, **kwargs: (0, f"p999999\nfcwd\nn{tmp_path}\n", ""),
    )
    _, complete_missing_caller = rg._collect_live_process_cwds()
    assert complete_missing_caller is False

    monkeypatch.setattr(
        rg,
        "run_cmd",
        lambda cmd, **kwargs: (0, f"p{my_pid}\nfcwd\nn{tmp_path}\n", ""),
    )
    cwds_ok, complete_ok = rg._collect_live_process_cwds()
    assert complete_ok is True
    assert os.path.realpath(str(tmp_path)) in cwds_ok

    fake_proc = tmp_path / "fake_proc"
    caller_dir = fake_proc / str(my_pid)
    other_dir = fake_proc / "999998"
    caller_dir.mkdir(parents=True)
    other_dir.mkdir(parents=True)
    (caller_dir / "cwd").symlink_to(tmp_path)
    (other_dir / "cwd").symlink_to(tmp_path)

    real_path_cls = rg.Path
    real_readlink = rg.os.readlink

    class _FakePath:
        @staticmethod
        def cwd():
            return real_path_cls.cwd()

        def __new__(cls, arg: str):
            if arg == "/proc":
                return fake_proc
            return real_path_cls(arg)

    def _fake_readlink(path_str: str) -> str:
        if path_str == str(other_dir / "cwd"):
            raise PermissionError("EACCES on /proc/999998/cwd")
        return real_readlink(path_str)

    monkeypatch.setattr(rg.sys, "platform", "linux")
    monkeypatch.setattr(rg, "Path", _FakePath)
    monkeypatch.setattr(rg.os, "readlink", _fake_readlink)
    _, complete_linux_eacces = rg._collect_live_process_cwds()
    assert complete_linux_eacces is False


def test_same_pid_competing_ps_eww_session_claims_mark_both_sessions_ambiguous(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from sf_gates import resource_governor as rg

    harness_home = tmp_path / ".harness" / "agent"
    workers_dir = harness_home / "daemon-workers" / "cluster1"
    _write_worker_files(
        workers_dir,
        active_id="sess-old",
        session_id="root-old",
        pid=81001,
        cwd=str(tmp_path / "proj-old"),
        session_file=str(harness_home / "sessions" / "old.jsonl"),
        busy=False,
        age_minutes=90.0,
        process_start_id="ps:Sun Dec 20 01:00:00 2026",
    )
    _write_worker_files(
        workers_dir,
        active_id="sess-new",
        session_id="root-new",
        pid=81099,
        cwd=str(tmp_path / "proj-new"),
        session_file=str(harness_home / "sessions" / "new.jsonl"),
        busy=False,
        age_minutes=90.0,
        process_start_id="ps:Sun Dec 20 01:05:00 2026",
    )

    processes = {
        500: ProcessInfo(500, 1, 40.0, "agent-harness", "agent-harness --mode daemon", "ps:Sun Dec 20 00:00:00 2026"),
        81001: ProcessInfo(81001, 500, 150.0, "agent-harness", "agent-harness worker --session-id sess-old", "ps:Sun Dec 20 01:00:00 2026"),
        81002: ProcessInfo(81002, 81001, 60.0, "node", "node mcp", "ps:Sun Dec 20 01:00:05 2026"),
        81099: ProcessInfo(81099, 500, 140.0, "agent-harness", "agent-harness worker", "ps:Sun Dec 20 01:05:00 2026"),
    }

    def _fake_ps_eww(cmd, **kwargs):
        if cmd[:3] == ["ps", "eww", "-p"] and cmd[3] == "81001":
            return (
                0,
                "81001 ?? S 0:01 agent-harness worker --session-id sess-old "
                "HARNESS_AGENT_INTERNAL_DAEMON_WORKER_ACTIVE_SESSION_ID=sess-new\n",
                "",
            )
        return 0, "", ""

    monkeypatch.setattr(rg, "run_cmd", _fake_ps_eww)
    by_session, by_pid = rg._discover_posix_worker_env_map(processes)
    assert "sess-old" in by_session and 81001 in by_session["sess-old"]
    assert "sess-new" in by_session and 81001 in by_session["sess-new"]
    assert by_pid[81001] == ""

    green_memory = {
        "platform": "darwin",
        "total_bytes": 64 * (1024 ** 3),
        "headroom_bytes": 32 * (1024 ** 3),
        "total_gib": 64.0,
        "free_gib": 32.0,
        "free_headroom_pct": 50.0,
        "swap_used_mib": 0.0,
        "swap_total_mib": 0.0,
        "memory_pressure_free_pct": 50.0,
    }
    signaled: list[int] = []
    report = run_memory_governor(
        harness_home=harness_home,
        auto_cleanup=True,
        dry_run=False,
        idle_ttl_minutes=30.0,
        worktree_root=tmp_path / "no-wt",
        memory_override=green_memory,
        processes_override=processes,
        signal_fn=lambda pid: signaled.append(pid) or True,
        posix_env_probe_fn=rg._discover_posix_worker_env_map,
    )
    assert signaled == []
    ambiguous_ids = {
        row["active_session_id"]
        for row in report["active_projects"]
        if row.get("ambiguous_identity")
    }
    assert "sess-old" in ambiguous_ids
    assert "sess-new" in ambiguous_ids


def test_r4_windows_missing_critical_worker_intermediary_blocks_genealogy() -> None:
    my_pid = os.getpid()
    procs = {
        700: ProcessInfo(700, 4, 20.0, "cmd.exe", "cmd.exe /c run", "cim:20261220010000"),
        my_pid: ProcessInfo(my_pid, 700, 60.0, "python.exe", "python.exe kernel", "cim:20261220010500"),
        88001: ProcessInfo(88001, 654322, 120.0, "agent-harness.exe", "agent-harness.exe worker", "cim:20261220010100"),
    }
    assert _has_complete_genealogy(procs, require_caller=True) is False
    assert _has_complete_genealogy(procs, require_caller=False) is True

    procs_with_chain = dict(procs)
    procs_with_chain[654322] = ProcessInfo(
        654322,
        4,
        30.0,
        "agent-harness.exe",
        "agent-harness.exe daemon",
        "cim:20261220005000",
    )
    assert _has_complete_genealogy(procs_with_chain, require_caller=True) is True
