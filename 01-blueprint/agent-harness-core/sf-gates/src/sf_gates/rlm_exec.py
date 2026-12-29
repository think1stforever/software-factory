from __future__ import annotations

import ast
import contextlib
import io
import json
import os
import re
import tempfile
import time
import traceback
from pathlib import Path
from typing import Any

from sf_gates.common import resolve_harness_home
from sf_gates.pii_phi import run_pii_phi

MAX_SLICE_LINES = 250
MAX_STATE_BYTES = 4 * 1024 * 1024
SECRET_RE = re.compile(
    r"(?:gh[pousr]_[A-Za-z0-9_]{20,}|github_pat_[A-Za-z0-9_]{20,}|sk-[A-Za-z0-9_-]{20,}|Bearer\s+[A-Za-z0-9._-]{20,})"
)


def _state_dir(harness_home: Path) -> Path:
    d = harness_home / "telemetry" / "rlm-sessions"
    d.mkdir(parents=True, exist_ok=True)
    if os.name != "nt":
        try:
            d.chmod(0o700)
        except OSError:
            pass
    return d


def _safe_session_id(session_id: str) -> str:
    raw = (session_id or "").strip()
    if not raw or raw == "default":
        raw = f"pid-{os.getpid()}"
    clean = re.sub(r"[^A-Za-z0-9_.-]+", "-", raw)[:64]
    return clean or f"pid-{os.getpid()}"


def _session_path(harness_home: Path, session_id: str) -> Path:
    return _state_dir(harness_home) / f"{_safe_session_id(session_id)}.json"


def _is_json_safe(val: Any, depth: int = 0) -> bool:
    if depth > 6:
        return False
    if val is None or isinstance(val, (bool, int, float)):
        return True
    if isinstance(val, str):
        if SECRET_RE.search(val):
            return False
        pii_res = run_pii_phi([], scrub=False, stdin_text=val)
        return int(pii_res.get("finding_count", 0)) == 0
    if isinstance(val, list):
        return len(val) <= 5000 and all(_is_json_safe(x, depth + 1) for x in val)
    if isinstance(val, dict):
        return (
            len(val) <= 2000
            and all(isinstance(k, str) and _is_json_safe(v, depth + 1) for k, v in val.items())
        )
    return False


def _load_namespace(state_file: Path) -> dict[str, Any]:
    if not state_file.is_file():
        return {}
    try:
        if state_file.stat().st_size > MAX_STATE_BYTES:
            return {}
        raw = json.loads(state_file.read_text(encoding="utf-8"))
        return raw if isinstance(raw, dict) else {}
    except Exception:
        return {}


def _save_store(state_file: Path, store: dict[str, Any]) -> tuple[list[str], list[str]]:
    persisted: dict[str, Any] = {}
    dropped: list[str] = []
    for k, v in store.items():
        if not isinstance(k, str) or k.startswith("_"):
            continue
        if _is_json_safe(v):
            try:
                encoded = json.dumps(v)
                if len(encoded) <= 1024 * 1024:
                    persisted[k] = v
                else:
                    dropped.append(k)
            except Exception:
                dropped.append(k)
        else:
            dropped.append(k)

    payload = json.dumps(persisted, ensure_ascii=False)
    if len(payload.encode("utf-8")) > MAX_STATE_BYTES:
        return [], sorted(persisted.keys()) + sorted(dropped)

    fd, tmp_name = tempfile.mkstemp(dir=str(state_file.parent), prefix=f".{state_file.name}.", suffix=".tmp")
    tmp_path = Path(tmp_name)
    try:
        if os.name != "nt":
            try:
                os.fchmod(fd, 0o600)
            except OSError:
                pass
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(payload)
        os.replace(tmp_path, state_file)
    except Exception:
        tmp_path.unlink(missing_ok=True)
        raise
    return sorted(persisted.keys()), sorted(dropped)


def _make_helpers(base_cwd: Path, store: dict[str, Any]):
    def read_file(rel_or_abs: str | Path) -> str:
        p = Path(rel_or_abs).expanduser()
        if not p.is_absolute():
            p = base_cwd / p
        return p.read_text(encoding="utf-8", errors="replace")

    def slice_lines(rel_or_abs: str | Path, start: int = 1, end: int = 120) -> str:
        text = read_file(rel_or_abs)
        lines = text.splitlines()
        lo = max(1, int(start))
        hi = min(len(lines), max(lo, min(int(end), lo + MAX_SLICE_LINES - 1)))
        out = [f"{i}: {lines[i - 1]}" for i in range(lo, hi + 1)]
        return "\n".join(out)

    def grep_text(pattern: str, rel_or_abs: str | Path, *, context: int = 1, max_hits: int = 40) -> list[dict[str, Any]]:
        rx = re.compile(pattern)
        lines = read_file(rel_or_abs).splitlines()
        hits: list[dict[str, Any]] = []
        for idx, line in enumerate(lines, 1):
            if rx.search(line):
                lo = max(1, idx - context)
                hi = min(len(lines), idx + context)
                hits.append(
                    {
                        "line": idx,
                        "match": line[:240],
                        "window": [f"{j}: {lines[j - 1][:240]}" for j in range(lo, hi + 1)],
                    }
                )
                if len(hits) >= max_hits:
                    break
        return hits

    def save_var(name: str, value: Any) -> Any:
        store[str(name)] = value
        return value

    return read_file, slice_lines, grep_text, save_var


def run_rlm_exec(
    *,
    code: str | None = None,
    reset: bool = False,
    session_id: str = "",
    cwd: str | Path | None = None,
    max_output_chars: int = 2400,
    harness_home: str | Path | None = None,
) -> dict[str, Any]:
    home = resolve_harness_home(harness_home)
    resolved_sid = _safe_session_id(session_id)
    s_file = _session_path(home, resolved_sid)
    if reset:
        s_file.unlink(missing_ok=True)
        if not code:
            return {"ok": True, "reset": True, "session_id": resolved_sid, "persisted_vars": []}

    store = _load_namespace(s_file)
    if not code or not code.strip():
        return {
            "ok": True,
            "session_id": resolved_sid,
            "persisted_vars": sorted(store.keys()),
        }

    work_cwd = Path(cwd).expanduser().resolve() if cwd else Path.cwd()
    read_file, slice_lines, grep_text, save_var = _make_helpers(work_cwd, store)
    exec_globals: dict[str, Any] = {
        "__builtins__": __builtins__,
        "Path": Path,
        "json": json,
        "re": re,
        "read_file": read_file,
        "slice_lines": slice_lines,
        "grep_text": grep_text,
        "save_var": save_var,
        "STATE": store,
        **store,
    }

    stdout_buf = io.StringIO()
    stderr_buf = io.StringIO()
    t0 = time.monotonic()
    ok = True
    last_expr_repr: str | None = None
    prev_cwd = Path.cwd()
    try:
        if work_cwd.is_dir():
            os.chdir(work_cwd)
        with contextlib.redirect_stdout(stdout_buf), contextlib.redirect_stderr(stderr_buf):
            parsed = ast.parse(code, filename="<rlm_exec>", mode="exec")
            if parsed.body and isinstance(parsed.body[-1], ast.Expr):
                prefix_mod = ast.Module(body=parsed.body[:-1], type_ignores=[])
                last_expr = ast.Expression(body=parsed.body[-1].value)
                if prefix_mod.body:
                    exec(compile(prefix_mod, "<rlm_exec>", "exec"), exec_globals)
                val = eval(compile(last_expr, "<rlm_exec>", "eval"), exec_globals)
                if val is not None:
                    last_expr_repr = repr(val)
            else:
                exec(compile(parsed, "<rlm_exec>", "exec"), exec_globals)
    except Exception:
        ok = False
        stderr_buf.write(traceback.format_exc())
    finally:
        try:
            os.chdir(prev_cwd)
        except OSError:
            pass

    elapsed_ms = round((time.monotonic() - t0) * 1000.0, 1)
    persisted_vars, dropped_vars = _save_store(s_file, store)

    out_str = stdout_buf.getvalue()
    err_str = stderr_buf.getvalue()
    cap = max(256, min(int(max_output_chars), 16000))
    truncated = len(out_str) > cap
    if truncated:
        out_str = out_str[:cap] + f"\n...[truncated {len(stdout_buf.getvalue()) - cap} chars; slice via RLM variable]..."
    if len(err_str) > cap:
        err_str = err_str[:cap] + "\n...[truncated stderr]..."
    if last_expr_repr and len(last_expr_repr) > cap:
        last_expr_repr = last_expr_repr[:cap] + "...[truncated]"

    return {
        "ok": ok,
        "session_id": resolved_sid,
        "elapsed_ms": elapsed_ms,
        "stdout": out_str,
        "stderr": err_str,
        "result": last_expr_repr,
        "stdout_truncated": truncated,
        "persisted_vars": persisted_vars[:60],
        "dropped_vars": dropped_vars[:20],
    }
