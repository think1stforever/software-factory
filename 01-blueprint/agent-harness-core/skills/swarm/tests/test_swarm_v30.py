from __future__ import annotations

import asyncio
import importlib.util
import json
import subprocess
from pathlib import Path
from types import SimpleNamespace

import pytest

import swarm


def test_v30_concurrency_constants() -> None:
    assert swarm.DEFAULT_MAX_CONCURRENCY == 12
    assert swarm.MIN_HIGH_THROUGHPUT_STREAMS == 8
    assert "DEFAULT_MAX_CONCURRENCY" in swarm.__all__
    assert "MIN_HIGH_THROUGHPUT_STREAMS" in swarm.__all__
    assert "resolve_stream_budget" in swarm.__all__
    assert "plan_wave_streams" in swarm.__all__


@pytest.mark.parametrize(
    ("band", "expected_streams", "verify_mode"),
    [
        ("GREEN", 12, "full"),
        ("YELLOW", 8, "diff"),
        ("ORANGE", 4, "diff"),
        ("RED", 2, "minimal"),
    ],
)
def test_resolve_stream_budget_bands_and_requested_max(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    band: str,
    expected_streams: int,
    verify_mode: str,
) -> None:
    cfg_path = tmp_path / "sf-config.toml"
    cfg_path.write_text(
        "[resource_governor]\n"
        "enabled = true\n"
        "auto_cleanup_always = true\n"
        "max_streams = 16\n"
        "[resource_governor.bands]\n"
        "GREEN = 12\n"
        "YELLOW = 8\n"
        "ORANGE = 4\n"
        "RED = 2\n",
        encoding="utf-8",
    )

    payload = {
        "band": band,
        "recommended_streams": expected_streams,
        "verify_mode": verify_mode,
        "active_projects": ["proj-a"],
        "banner": f"Band={band} streams={expected_streams}",
        "cleanup": {"ran": True, "reclaimed_mb": 42},
    }

    monkeypatch.setattr(swarm, "_try_sf_gates_memory_governor", lambda **kwargs: payload)

    default_budget = swarm.resolve_stream_budget(config_path=cfg_path)
    assert default_budget["band"] == band
    assert default_budget["recommended_streams"] == expected_streams
    assert default_budget["effective_max_concurrency"] == expected_streams
    assert default_budget["verify_mode"] == verify_mode
    assert default_budget["active_projects"] == ["proj-a"]
    assert default_budget["banner"] == f"Band={band} streams={expected_streams}"
    assert default_budget["cleanup"]["reclaimed_mb"] == 42

    scaled_budget = swarm.resolve_stream_budget(requested_max=16, config_path=cfg_path)
    if band in ("GREEN", "YELLOW"):
        assert scaled_budget["effective_max_concurrency"] == 16
    else:
        assert scaled_budget["effective_max_concurrency"] == expected_streams

    capped_budget = swarm.resolve_stream_budget(requested_max=24, config_path=cfg_path)
    if band in ("GREEN", "YELLOW"):
        assert capped_budget["effective_max_concurrency"] == 16
    else:
        assert capped_budget["effective_max_concurrency"] == expected_streams


def test_resolve_stream_budget_stdlib_fallback(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    cfg_path = tmp_path / "missing-sf-config.toml"
    monkeypatch.setattr(swarm, "_try_sf_gates_memory_governor", lambda **kwargs: None)
    monkeypatch.setattr(swarm, "_read_os_ram_usage_pct", lambda: (52.5, 24.0, 48.0))

    budget = swarm.resolve_stream_budget(config_path=cfg_path, dry_run=True)
    assert budget["band"] == "GREEN"
    assert budget["recommended_streams"] == 12
    assert budget["effective_max_concurrency"] == 12
    assert budget["verify_mode"] == "full"
    assert budget["cleanup"]["source"] == "stdlib_fallback"
    assert budget["cleanup"]["dry_run"] is True
    assert "Band=GREEN" in budget["banner"]


def test_resolve_stream_budget_cli_flags(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    captured_cmds: list[list[str]] = []

    def fake_run(cmd: list[str], **kwargs: object) -> SimpleNamespace:
        captured_cmds.append(list(cmd))
        return SimpleNamespace(
            returncode=0,
            stdout=json.dumps({"band": "YELLOW", "recommended_streams": 8, "verify_mode": "diff"}),
            stderr="",
        )

    monkeypatch.setattr(swarm, "_resolve_sf_gates_bin", lambda: str(tmp_path / "sf-gates"))
    monkeypatch.setattr(subprocess, "run", fake_run)

    swarm.resolve_stream_budget(config_path=tmp_path / "none.toml", dry_run=True)
    swarm.resolve_stream_budget(config_path=tmp_path / "none.toml", run_cleanup=False)
    swarm.resolve_stream_budget(config_path=tmp_path / "none.toml", run_cleanup=True, dry_run=False)

    assert captured_cmds[0][-2:] == ["memory-governor", "--dry-run"]
    assert captured_cmds[1][-2:] == ["memory-governor", "--no-cleanup"]
    assert captured_cmds[2][-1] == "memory-governor"


def test_build_worker_prompt_resource_context_backwards_compatible() -> None:
    base_prompt = swarm.build_worker_prompt("w1", "Implement feature", owned_paths=["src/a.py"])
    none_prompt = swarm.build_worker_prompt(
        "w1", "Implement feature", owned_paths=["src/a.py"], resource_context=None
    )
    empty_prompt = swarm.build_worker_prompt(
        "w1", "Implement feature", owned_paths=["src/a.py"], resource_context="   "
    )
    assert base_prompt == none_prompt == empty_prompt
    assert "Resource Context:" not in base_prompt

    with_ctx = swarm.build_worker_prompt(
        "w1",
        "Implement feature",
        owned_paths=["src/a.py"],
        resource_context="Band=GREEN | streams=12",
    )
    assert with_ctx == base_prompt + "\n\nResource Context:\nBand=GREEN | streams=12"


def test_plan_wave_streams_12_parallel_workers(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    monkeypatch.setattr(
        swarm,
        "_try_sf_gates_memory_governor",
        lambda **kwargs: {
            "band": "GREEN",
            "recommended_streams": 12,
            "verify_mode": "full",
            "active_projects": ["sf-v30"],
            "banner": "Band=GREEN | streams=12 | verify_mode=full",
            "cleanup": {"ran": True, "reclaimed_mb": 10},
        },
    )
    tasks = [
        {"name": f"worker-{i}", "brief": f"Implement slice {i}", "owned_paths": [f"src/mod_{i}.py"]}
        for i in range(1, 13)
    ]
    plan = swarm.plan_wave_streams(
        tasks,
        board_topic="v30-wave",
        config_path=tmp_path / "missing.toml",
        include_verifier=False,
    )
    assert plan["max_concurrency"] == 12
    assert len(plan["specs"]) == 12
    assert plan["resource_budget"]["band"] == "GREEN"
    for spec in plan["specs"]:
        assert "Board Topic: v30-wave" in spec["prompt"]
        assert "Resource Context:\nBand=GREEN | streams=12 | verify_mode=full" in spec["prompt"]


def test_wave_ops_resource_governor_and_prompt_compatibility(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    wave_ops_file = Path.home() / ".software-factory" / "machines" / "bmad-gsd-wave" / "nodes" / "wave_ops.py"
    spec = importlib.util.spec_from_file_location("wave_ops_v30_test", wave_ops_file)
    assert spec is not None and spec.loader is not None
    wave_ops = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(wave_ops)

    base = wave_ops.render_wave_worker_prompt(
        user_prompt_verbatim="Ship feature",
        definition_of_done={"criteria": ["tests pass"]},
        specialist_lenses=[{"lens": "edge_cases_simplicity", "focus": "keep it lean"}],
        pr_copilot_convergence={"enabled": True},
    )
    assert "Resource Governor:" not in base

    enriched = wave_ops.render_wave_worker_prompt(
        user_prompt_verbatim="Ship feature",
        definition_of_done={"criteria": ["tests pass"]},
        specialist_lenses=[{"lens": "edge_cases_simplicity", "focus": "keep it lean"}],
        pr_copilot_convergence={"enabled": True},
        resource_context={"band": "GREEN", "recommended_streams": 12},
    )
    assert "Resource Governor:" in enriched
    assert '"recommended_streams": 12' in enriched

    monkeypatch.setattr(wave_ops, "_load_sf_config_data", lambda: {})
    assert wave_ops._collect_resource_governor_context(str(tmp_path)) == {}

    fake_bin = tmp_path / "sf-gates"
    fake_bin.write_text("", encoding="utf-8")
    monkeypatch.setattr(wave_ops, "SF_GATES_BIN", str(fake_bin))
    monkeypatch.setattr(
        wave_ops,
        "_load_sf_config_data",
        lambda: {"resource_governor": {"enabled": True}},
    )
    monkeypatch.setattr(
        wave_ops,
        "_run",
        lambda cmd, cwd=None, check=False: SimpleNamespace(
            returncode=0,
            stdout=json.dumps({"band": "YELLOW", "recommended_streams": 8}),
            stderr="",
        ),
    )
    ctx = wave_ops._collect_resource_governor_context(str(tmp_path))
    assert ctx["band"] == "YELLOW"
    assert ctx["recommended_streams"] == 8
    assert ctx["effective_max_concurrency"] == 8
    assert ctx["verify_mode"] == "diff"

    real_governor_payload = {
        "ok": True,
        "band": "RED",
        "reason": "memory_pressure_free_pct=8.0 < 12.0",
        "recommended_streams": 2,
        "verify_mode": "targeted",
        "genealogy_complete": True,
        "memory": {"platform": "darwin", "total_gib": 64.0, "free_gib": 4.0},
        "active_projects": {"protected_session_count": 1, "active_session_ids": ["s1"]},
        "cleanup": {"auto_cleanup": True, "dry_run": True, "reclaimed_worker_trees": []},
        "advisories": [],
        "banner": "[Resource Governor: RED | Streams: 2 | Verify: targeted]",
    }
    cli_calls: list[list[str]] = []

    def fake_init_run(cmd, cwd=None, check=False):
        cli_calls.append(list(cmd))
        if len(cmd) >= 2 and cmd[1] == "memory-governor":
            return SimpleNamespace(returncode=0, stdout=json.dumps(real_governor_payload), stderr="")
        return SimpleNamespace(returncode=0, stdout="a" * 40 + "\n", stderr="")

    repo_dir = tmp_path / "repo"
    repo_dir.mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(wave_ops, "_run", fake_init_run)
    monkeypatch.setattr(
        swarm,
        "resolve_stream_budget",
        lambda **kwargs: (_ for _ in ()).throw(AssertionError("should not re-snapshot governor")),
    )
    init_res = wave_ops.init_wave(
        {
            "repo_dir": str(repo_dir),
            "task_brief": "Implement wave slice",
            "definition_of_done": {
                "status": "locked",
                "criteria": ["pytest tests/test_swarm_v30.py passes with 0 failures"],
            },
        }
    )
    saved_state = json.loads(Path(init_res["ctx"]["state_file"]).read_text(encoding="utf-8"))
    assert saved_state["resource_band"] == "RED"
    assert saved_state["stream_budget"] == 2
    assert saved_state["verify_mode"] == "targeted"
    assert saved_state["wave_stream_plan"] is not None
    assert saved_state["wave_stream_plan"]["max_concurrency"] == 2
    assert saved_state["wave_stream_plan"]["spec_count"] == 1
    gov_cli_invocations = [c for c in cli_calls if len(c) >= 2 and c[1] == "memory-governor"]
    assert len(gov_cli_invocations) == 1


@pytest.mark.parametrize(
    ("band", "expected_streams", "verify_mode", "requested_max", "expected_admitted_concurrency"),
    [
        ("GREEN", 12, "full", None, 12),
        ("YELLOW", 8, "diff", None, 8),
        ("ORANGE", 4, "diff", None, 4),
        ("RED", 2, "minimal", None, 2),
        ("GREEN", 12, "full", 16, 16),
    ],
)
def test_execute_wave_streams_bounded_concurrency_and_verify_mode(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    band: str,
    expected_streams: int,
    verify_mode: str,
    requested_max: int | None,
    expected_admitted_concurrency: int,
) -> None:
    cfg_path = tmp_path / "sf-config.toml"
    cfg_path.write_text(
        "[resource_governor]\n"
        "enabled = true\n"
        "auto_cleanup_always = true\n"
        "max_streams = 16\n"
        "[resource_governor.bands]\n"
        "GREEN = 12\n"
        "YELLOW = 8\n"
        "ORANGE = 4\n"
        "RED = 2\n",
        encoding="utf-8",
    )
    monkeypatch.setattr(
        swarm,
        "_try_sf_gates_memory_governor",
        lambda **kwargs: {
            "band": band,
            "recommended_streams": expected_streams,
            "verify_mode": verify_mode,
            "active_projects": ["sf-v30"],
            "banner": f"Band={band} | streams={expected_streams} | verify_mode={verify_mode}",
            "cleanup": {"ran": True, "reclaimed_mb": 12},
        },
    )

    tasks = [
        {"name": f"stream-{i}", "brief": f"Work slice {i}", "owned_paths": [f"src/slice_{i}.py"]}
        for i in range(1, 17)
    ]

    live_children: set[str] = set()
    recorded: dict[str, int] = {"max_concurrency": 0, "peak_live_children": 0, "collect_calls": 0}

    async def fake_spawn_many(specs: list[dict[str, object]], *, max_concurrency: int) -> list[dict[str, object]]:
        recorded["max_concurrency"] = max_concurrency
        handles: list[dict[str, object]] = []
        for spec in specs:
            name = str(spec["name"])
            live_children.add(name)
            if len(live_children) > recorded["peak_live_children"]:
                recorded["peak_live_children"] = len(live_children)
            handles.append({"name": name, "status": "running"})
        return handles

    async def fake_collect(handles: list[dict[str, object]], *, timeout_ms: int = 600_000) -> list[dict[str, object]]:
        recorded["collect_calls"] += 1
        await asyncio.sleep(0)
        for h in handles:
            live_children.discard(str(h["name"]))
        return [{"name": h["name"], "status": "completed"} for h in handles]

    res = asyncio.run(
        swarm.execute_wave_streams(
            tasks,
            spawn_many_fn=fake_spawn_many,
            collect_fn=fake_collect,
            board_topic="wave-exec",
            requested_max_concurrency=requested_max,
            config_path=cfg_path,
            include_verifier=False,
        )
    )

    assert "execute_wave_streams" in swarm.__all__
    assert res["max_concurrency"] == expected_admitted_concurrency
    assert recorded["max_concurrency"] == expected_admitted_concurrency
    assert recorded["peak_live_children"] <= expected_admitted_concurrency
    assert recorded["peak_live_children"] == expected_admitted_concurrency
    assert len(live_children) == 0
    assert res["admitted_count"] == 16
    assert len(res["handles"]) == 16
    assert res["verify_mode"] == verify_mode
    if verify_mode == "diff":
        assert all("sf-gates verify-diff" in spec["prompt"] for spec in res["specs"])
    else:
        assert all("sf-gates verify-diff" not in spec["prompt"] for spec in res["specs"])


def test_execute_wave_streams_requires_collect_fn_and_effort_budget(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    cfg_path = tmp_path / "sf-config.toml"
    cfg_path.write_text(
        "[resource_governor]\n"
        "enabled = true\n"
        "max_streams = 16\n"
        "[resource_governor.bands]\n"
        "RED = 2\n",
        encoding="utf-8",
    )
    monkeypatch.setattr(
        swarm,
        "_try_sf_gates_memory_governor",
        lambda **kwargs: {
            "band": "RED",
            "recommended_streams": 2,
            "verify_mode": "minimal",
            "active_projects": [],
            "banner": "Band=RED | streams=2",
            "cleanup": {"ran": True},
        },
    )
    tasks = [
        {"name": f"t-{i}", "brief": f"Slice {i}", "owned_paths": [f"src/f_{i}.py"]}
        for i in range(1, 5)
    ]

    with pytest.raises(ValueError, match="collect_fn is required"):
        asyncio.run(
            swarm.execute_wave_streams(
                tasks,
                spawn_many_fn=lambda specs, max_concurrency: specs,
                config_path=cfg_path,
                include_verifier=False,
            )
        )

    with pytest.raises(ValueError, match="exceeds effort budget"):
        asyncio.run(
            swarm.execute_wave_streams(
                tasks,
                spawn_many_fn=lambda specs, max_concurrency: specs,
                collect_fn=lambda handles, timeout_ms=0: handles,
                effort_max_total_spawns=3,
                config_path=cfg_path,
                include_verifier=False,
            )
        )


def test_execute_wave_streams_single_budget_snapshot_under_green_to_orange_flip(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    snapshots = iter(
        [
            {
                "band": "GREEN",
                "recommended_streams": 12,
                "verify_mode": "full",
                "active_projects": [],
                "banner": "Band=GREEN | streams=12",
                "cleanup": {"ran": True},
            },
            {
                "band": "ORANGE",
                "recommended_streams": 4,
                "verify_mode": "diff",
                "active_projects": [],
                "banner": "Band=ORANGE | streams=4",
                "cleanup": {"ran": True},
            },
        ]
    )
    calls = {"count": 0}

    def flipping_governor(**kwargs: object) -> dict[str, object]:
        calls["count"] += 1
        return next(snapshots)

    monkeypatch.setattr(swarm, "_try_sf_gates_memory_governor", flipping_governor)

    tasks = [
        {"name": f"s-{i}", "brief": f"Task {i}", "owned_paths": [f"src/m_{i}.py"]}
        for i in range(1, 5)
    ]

    res = asyncio.run(
        swarm.execute_wave_streams(
            tasks,
            spawn_many_fn=lambda specs, max_concurrency: [{"name": s["name"]} for s in specs],
            config_path=tmp_path / "missing.toml",
            include_verifier=False,
        )
    )

    assert calls["count"] == 1
    assert res["resource_budget"]["band"] == "GREEN"
    assert res["verify_mode"] == "full"
    assert res["max_concurrency"] == 12
    assert all("sf-gates verify-diff" not in spec["prompt"] for spec in res["specs"])


def test_execute_wave_streams_enforces_disjoint_lanes(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    monkeypatch.setattr(
        swarm,
        "_try_sf_gates_memory_governor",
        lambda **kwargs: {
            "band": "GREEN",
            "recommended_streams": 12,
            "verify_mode": "full",
            "active_projects": [],
            "banner": "Band=GREEN | streams=12",
            "cleanup": {"ran": False},
        },
    )
    overlapping_tasks = [
        {"name": "w1", "brief": "Edit a", "owned_paths": ["src/shared.py"]},
        {"name": "w2", "brief": "Edit b", "owned_paths": ["src/shared.py"]},
    ]

    with pytest.raises(ValueError, match="Overlapping write lanes"):
        asyncio.run(
            swarm.execute_wave_streams(
                overlapping_tasks,
                spawn_many_fn=lambda specs, max_concurrency: specs,
                config_path=tmp_path / "missing.toml",
                include_verifier=False,
            )
        )

    allowed_res = asyncio.run(
        swarm.execute_wave_streams(
            overlapping_tasks,
            spawn_many_fn=lambda specs, max_concurrency: [{"name": s["name"]} for s in specs],
            config_path=tmp_path / "missing.toml",
            workspace="branch",
            allow_overlapping_lanes=True,
            include_verifier=False,
        )
    )
    assert allowed_res["admitted_count"] == 2


def test_r3_execute_wave_streams_refuses_next_batch_when_unsettled(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    cfg_path = tmp_path / "sf-config.toml"
    cfg_path.write_text(
        "[resource_governor]\n"
        "enabled = true\n"
        "max_streams = 16\n"
        "[resource_governor.bands]\n"
        "RED = 2\n",
        encoding="utf-8",
    )
    monkeypatch.setattr(
        swarm,
        "_try_sf_gates_memory_governor",
        lambda **kwargs: {
            "band": "RED",
            "recommended_streams": 2,
            "verify_mode": "minimal",
            "active_projects": [],
            "banner": "Band=RED | streams=2",
            "cleanup": {"ran": True},
        },
    )
    tasks = [
        {"name": f"u-{i}", "brief": f"Slice {i}", "owned_paths": [f"src/u_{i}.py"]}
        for i in range(1, 7)
    ]
    spawned_batches: list[int] = []

    async def fake_spawn(specs: list[dict[str, object]], *, max_concurrency: int) -> list[dict[str, object]]:
        spawned_batches.append(len(specs))
        return [{"name": str(s["name"]), "status": "running", "settled": False} for s in specs]

    async def fake_collect_timeout(handles: list[dict[str, object]], *, timeout_ms: int = 600_000) -> list[dict[str, object]]:
        return [{"name": h["name"], "status": "running", "settled": False} for h in handles]

    with pytest.raises(RuntimeError, match="did not settle before timeout"):
        asyncio.run(
            swarm.execute_wave_streams(
                tasks,
                spawn_many_fn=fake_spawn,
                collect_fn=fake_collect_timeout,
                config_path=cfg_path,
                include_verifier=False,
            )
        )
    assert spawned_batches == [2]
