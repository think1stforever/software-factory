from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tomllib
from pathlib import Path
from typing import Any

HOME_DIR = Path.home()
MAX_STDOUT_BYTES = 1950


def resolve_harness_home(explicit_home: str | Path | None = None) -> Path:
    if explicit_home is not None:
        return Path(explicit_home).expanduser()
    for env_key in ("SF_HARNESS_HOME", "SF_HARNESS_HOME"):
        env_val = os.environ.get(env_key)
        if env_val:
            return Path(env_val).expanduser()
    neutral_home = HOME_DIR / ".software-factory"
    harness_home = HOME_DIR / ".harness" / "agent"
    if (neutral_home / "sf-config.toml").is_file() and not (harness_home / "sf-config.toml").is_file():
        return neutral_home
    if harness_home.is_dir():
        return harness_home
    if neutral_home.is_dir():
        return neutral_home
    return harness_home


def resolve_config_path(config_path: str | Path | None = None) -> Path:
    if config_path is not None:
        return Path(config_path).expanduser()
    for env_key in ("SF_CONFIG_PATH", "SF_CONFIG_PATH"):
        env_val = os.environ.get(env_key)
        if env_val:
            return Path(env_val).expanduser()
    for candidate in (
        HOME_DIR / ".harness" / "agent" / "sf-config.toml",
        HOME_DIR / ".software-factory" / "sf-config.toml",
        HOME_DIR / ".copilot" / "software-factory" / "sf-config.toml",
    ):
        if candidate.is_file():
            return candidate
    return resolve_harness_home() / "sf-config.toml"


DEFAULT_CONFIG_PATH = resolve_config_path()
_APPLE_CLT_STUBS = {
    "/usr/bin/git",
    "/usr/bin/python3",
    "/usr/bin/python",
    "/usr/bin/clang",
    "/usr/bin/gcc",
    "/usr/bin/make",
}


def resolve_tool_bin(name: str) -> str:
    exe_name = f"{name}.exe" if os.name == "nt" and not name.lower().endswith(".exe") else name
    candidates = [
        HOME_DIR / ".local" / "bin" / exe_name,
        HOME_DIR / ".cargo" / "bin" / exe_name,
    ]
    if os.name == "nt" and exe_name != name:
        candidates.extend(
            [
                HOME_DIR / ".local" / "bin" / name,
                HOME_DIR / ".cargo" / "bin" / name,
            ]
        )
    for candidate in candidates:
        if candidate.is_file():
            return str(candidate)
    found = shutil.which(name)
    if found:
        if sys.platform == "darwin" and found in _APPLE_CLT_STUBS and (HOME_DIR / ".local" / "bin").is_dir():
            return str(HOME_DIR / ".local" / "bin" / name)
        return found
    return str(candidates[0])


def sqlite_ro_uri(path: str | Path) -> str:
    return f"{Path(path).expanduser().resolve().as_uri()}?mode=ro"


def load_config(config_path: str | Path | None = None) -> dict[str, Any]:
    target = resolve_config_path(config_path)
    if not target.exists():
        raise FileNotFoundError(f"Config not found: {target}")
    return tomllib.loads(target.read_text(encoding="utf-8"))


def write_artifact(artifact_dir: str | Path | None, gate_name: str, payload: dict[str, Any]) -> str | None:
    if not artifact_dir:
        return None
    out_dir = Path(artifact_dir).expanduser()
    out_dir.mkdir(parents=True, exist_ok=True)
    out_file = out_dir / f"{gate_name}.json"
    out_file.write_text(json.dumps(payload, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    return str(out_file)


def compact_payload(payload: dict[str, Any], max_bytes: int = MAX_STDOUT_BYTES) -> dict[str, Any]:
    encoded = json.dumps(payload, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
    if len(encoded) <= max_bytes:
        return payload
    trimmed = dict(payload)
    trimmed["truncated"] = True
    list_keys = [k for k, v in trimmed.items() if isinstance(v, list)]
    while len(json.dumps(trimmed, separators=(",", ":"), ensure_ascii=False).encode("utf-8")) > max_bytes:
        reduced = False
        for key in list_keys:
            items = trimmed.get(key)
            if isinstance(items, list) and len(items) > 1:
                trimmed[key] = items[: max(1, len(items) // 2)]
                reduced = True
                break
        if not reduced:
            for key, val in list(trimmed.items()):
                if isinstance(val, str) and len(val) > 120:
                    trimmed[key] = val[:117] + "..."
                    reduced = True
                    break
        if not reduced:
            break
    return trimmed


def emit_result(
    payload: dict[str, Any],
    gate_name: str,
    artifact_dir: str | Path | None = None,
) -> int:
    artifact_path = write_artifact(artifact_dir, gate_name, payload)
    out = dict(payload)
    if artifact_path:
        out["artifact"] = artifact_path
    compact = compact_payload(out)
    sys.stdout.write(json.dumps(compact, separators=(",", ":"), ensure_ascii=False) + "\n")
    return 0 if bool(payload.get("ok")) else 1


def run_cmd(
    argv: list[str],
    cwd: str | Path | None = None,
    timeout: int = 120,
) -> tuple[int, str, str]:
    proc = subprocess.run(
        argv,
        cwd=str(cwd) if cwd else None,
        capture_output=True,
        text=True,
        timeout=timeout,
        check=False,
    )
    return proc.returncode, proc.stdout, proc.stderr


def run_cmd_bytes(
    argv: list[str],
    cwd: str | Path | None = None,
    timeout: int = 120,
) -> tuple[int, bytes, bytes]:
    proc = subprocess.run(
        argv,
        cwd=str(cwd) if cwd else None,
        capture_output=True,
        text=False,
        timeout=timeout,
        check=False,
    )
    return proc.returncode, proc.stdout, proc.stderr
