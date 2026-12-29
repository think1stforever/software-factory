import hashlib
import json
import os
import re
import shutil
import stat
import subprocess
import sys
import tempfile
import tomllib
import uuid
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path

try:
    import fcntl
except ImportError:
    fcntl = None

if os.name == "nt":
    import msvcrt
else:
    msvcrt = None


def _resolve_tool_bin(name: str) -> str:
    exe_name = f"{name}.exe" if os.name == "nt" and not name.lower().endswith(".exe") else name
    home_dir = Path.home()
    for base in (home_dir / ".local" / "bin", home_dir / ".cargo" / "bin"):
        candidate = base / exe_name
        if candidate.is_file():
            return str(candidate)
    found = shutil.which(name)
    if found:
        if sys.platform == "darwin" and found in {"/usr/bin/git", "/usr/bin/python3"} and (home_dir / ".local" / "bin").is_dir():
            return str(home_dir / ".local" / "bin" / name)
        return found
    return str(home_dir / ".local" / "bin" / exe_name)


def _default_harness_home() -> Path:
    for env_key in ("SF_HARNESS_HOME", "SF_HARNESS_HOME"):
        val = os.environ.get(env_key)
        if val:
            return Path(val).expanduser()
    home = Path.home()
    neutral = home / ".software-factory"
    harness = home / ".harness" / "agent"
    if (neutral / "sf-config.toml").is_file() and not (harness / "sf-config.toml").is_file():
        return neutral
    return harness if harness.is_dir() else (neutral if neutral.is_dir() else harness)


GIT_BIN = _resolve_tool_bin("git")
SF_GATES_BIN = _resolve_tool_bin("sf-gates")
SF_CONFIG_PATH = _default_harness_home() / "sf-config.toml"
FEATURE_MAPS_DIR = _default_harness_home() / "company" / "feature-maps"
MACHINE_TOML_PATH = Path(__file__).resolve().parent.parent / "machine.toml"
DEFAULT_FAST_EXECUTOR_MODEL = "github-copilot/gemini-4-hydrogen"
DEFAULT_FAST_EXECUTOR_THINKING = "medium"
DEFAULT_COMPLEX_EXECUTOR_MODEL = "github-copilot/gemini-4-neon"
DEFAULT_COMPLEX_EXECUTOR_THINKING = "high"
DEFAULT_REVIEWER_MODEL = "github-copilot/gemini-4-hydrogen"
DEFAULT_REVIEWER_THINKING = "high"
DEFAULT_STRICT_REVIEWER_MODEL = "github-copilot/gemini-4-neon"
DEFAULT_STRICT_REVIEWER_THINKING = "xhigh"
DEFAULT_MAX_REWORKS = 3
MAX_DIFF_CHARS = 48000
PII_REDACTED_MESSAGE = "[REDACTED: pii-phi gate failed; inspect working tree directly and scrub secrets/PII before re-running gates]"
SAFE_MODEL_RE = re.compile(r"^[a-zA-Z0-9._:/-]{3,128}$")
ALLOWED_THINKING_VALUES = ("medium", "high", "xhigh")
REVIEWER_ROLE_TO_GATE_STATUS = {
    "reviewer": "pass",
    "sql_reviewer": "pass_sql",
    "strict_reviewer": "pass_strict",
    "ui_reviewer": "pass_ui",
}
REVIEWER_ROLE_TO_VERDICT_PORT = {
    "reviewer": "verdict",
    "sql_reviewer": "sql_verdict",
    "strict_reviewer": "strict_verdict",
    "ui_reviewer": "ui_verdict",
}
COMPLEX_TASK_SIGNALS = (
    "state machine",
    "async",
    "concurrency",
    "graphql",
    "opal",
    "snowflake",
    "sql",
    "terraform",
    "rbac",
    "migration",
    "multi-repo",
    "cross-repo",
    "architect",
)


def _utc_now():
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


def _safe_cmd_step(cmd):
    if not cmd or not isinstance(cmd, (list, tuple)):
        return "subprocess"
    exe = Path(str(cmd[0])).name
    if exe == "git":
        allowed_git = {
            "fetch",
            "reset",
            "rev-parse",
            "worktree",
            "diff",
            "merge-base",
            "cat-file",
            "ls-files",
            "remote",
            "status",
        }
        for tok in cmd[1:]:
            s = str(tok)
            if s in allowed_git:
                return f"git {s}"
        return "git"
    if exe == "sf-gates":
        return "sf-gates"
    if re.fullmatch(r"[A-Za-z0-9._-]{1,32}", exe):
        return exe
    return "subprocess"


def _require_int_field(value, field_name, min_value=0):
    if isinstance(value, bool):
        raise RuntimeError(f"invalid integer field: {field_name}")
    if isinstance(value, int):
        out = value
    elif isinstance(value, str) and re.fullmatch(r"[0-9]{1,9}", value.strip()):
        out = int(value.strip())
    else:
        raise RuntimeError(f"invalid integer field: {field_name}")
    if out < min_value:
        raise RuntimeError(f"invalid integer field: {field_name}")
    return out


def _run(cmd, cwd=None, check=True, timeout=None):
    step = _safe_cmd_step(cmd)
    timed_out = False
    launch_errno = None
    proc = None
    try:
        proc = subprocess.run(cmd, cwd=cwd, capture_output=True, text=True, check=False, timeout=timeout)
    except subprocess.TimeoutExpired:
        timed_out = True
    except OSError as exc:
        launch_errno = exc.errno if isinstance(exc.errno, int) else "os_error"
    if timed_out:
        safe_timeout = float(timeout) if isinstance(timeout, (int, float)) and not isinstance(timeout, bool) else 0.0
        raise subprocess.TimeoutExpired(cmd=step, timeout=safe_timeout)
    if launch_errno is not None:
        raise RuntimeError(f"command launch failed (step={step}, errno={launch_errno})")
    if check and proc.returncode != 0:
        raise RuntimeError(f"command failed (step={step}, exit_code={proc.returncode})")
    return proc


def _run_bytes(cmd, cwd=None, check=True, timeout=None):
    step = _safe_cmd_step(cmd)
    timed_out = False
    launch_errno = None
    proc = None
    try:
        proc = subprocess.run(cmd, cwd=cwd, capture_output=True, text=False, check=False, timeout=timeout)
    except subprocess.TimeoutExpired:
        timed_out = True
    except OSError as exc:
        launch_errno = exc.errno if isinstance(exc.errno, int) else "os_error"
    if timed_out:
        safe_timeout = float(timeout) if isinstance(timeout, (int, float)) and not isinstance(timeout, bool) else 0.0
        raise subprocess.TimeoutExpired(cmd=step, timeout=safe_timeout)
    if launch_errno is not None:
        raise RuntimeError(f"command launch failed (step={step}, errno={launch_errno})")
    if check and proc.returncode != 0:
        raise RuntimeError(f"command failed (step={step}, exit_code={proc.returncode})")
    return proc


def _redact_artifact_text(text):
    if not isinstance(text, str) or not text:
        return ""
    scrubbed = text
    secret_patterns = (
        (re.compile(r"(?i)(authorization\s*[:=]\s*bearer\s+)[A-Za-z0-9._\-~+/=]{8,}"), r"\1[REDACTED_SECRET]"),
        (re.compile(r"\b(?:ghp|gho|ghu|ghs|ghr)_[A-Za-z0-9]{20,}\b"), "[REDACTED_SECRET]"),
        (re.compile(r"\bgithub_pat_[A-Za-z0-9_]{20,}\b"), "[REDACTED_SECRET]"),
        (re.compile(r"\bsk-[A-Za-z0-9_\-]{20,}\b"), "[REDACTED_SECRET]"),
        (re.compile(r"\beyJ[A-Za-z0-9_\-]{10,}\.[A-Za-z0-9_\-]{10,}\.[A-Za-z0-9_\-]{10,}\b"), "[REDACTED_SECRET]"),
        (re.compile(r"(?i)\b(api[_-]?key|token|secret|password|pat)\b(\s*[:=]\s*['\"]?)([^\s'\",;]{6,})"), r"\1\2[REDACTED_SECRET]"),
        (re.compile(r"\b[A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,}\b"), "[REDACTED_EMAIL]"),
        (re.compile(r"\b\d{3}-\d{2}-\d{4}\b"), "[REDACTED_SSN]"),
    )
    for pat, repl in secret_patterns:
        scrubbed = pat.sub(repl, scrubbed)
    return scrubbed


def _is_tmp_artifact_path(path):
    resolved = str(Path(path).resolve())
    tmp_root = str(Path(tempfile.gettempdir()).resolve())
    return resolved.startswith("/tmp/") or resolved.startswith("/private/tmp/") or resolved.startswith(tmp_root + os.sep)


def _atomic_write_json(path, payload):
    path = Path(path)
    write_errno = None
    is_tmp = _is_tmp_artifact_path(path)
    try:
        path.parent.mkdir(parents=True, exist_ok=True, mode=0o700 if is_tmp else 0o755)
        if is_tmp:
            os.chmod(path.parent, 0o700)
        tmp = path.parent / f"{path.name}.{os.getpid()}.{uuid.uuid4().hex[:8]}.tmp"
        serialized = json.dumps(payload, indent=2) + "\n"
        if is_tmp:
            fd = os.open(str(tmp), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
            try:
                os.write(fd, serialized.encode("utf-8"))
            finally:
                os.close(fd)
            os.chmod(tmp, 0o600)
        else:
            tmp.write_text(serialized)
        tmp.replace(path)
        if is_tmp:
            os.chmod(path, 0o600)
    except OSError as exc:
        write_errno = exc.errno if isinstance(exc.errno, int) else "os_error"
    if write_errno is not None:
        raise RuntimeError(f"failed to write JSON artifact (errno={write_errno})")


@contextmanager
def _verification_lock(plan_dir):
    plan_path = Path(plan_dir)
    open_errno = None
    handle = None
    try:
        plan_path.mkdir(parents=True, exist_ok=True)
        lock_path = plan_path / ".verification.lock"
        handle = lock_path.open("a+", encoding="utf-8")
    except OSError as exc:
        open_errno = exc.errno if isinstance(exc.errno, int) else "os_error"
    if open_errno is not None:
        raise RuntimeError(f"failed to open verification lock (errno={open_errno})")
    try:
        lock_errno = None
        try:
            if fcntl is not None:
                fcntl.flock(handle.fileno(), fcntl.LOCK_EX)
            elif msvcrt is not None:
                handle.seek(0)
                msvcrt.locking(handle.fileno(), msvcrt.LK_LOCK, 1)
        except OSError as exc:
            lock_errno = exc.errno if isinstance(exc.errno, int) else "os_error"
        if lock_errno is not None:
            raise RuntimeError(f"failed to acquire verification lock (errno={lock_errno})")
        try:
            yield
        finally:
            try:
                if fcntl is not None:
                    fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
                elif msvcrt is not None:
                    handle.seek(0)
                    msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
            except OSError:
                pass
    finally:
        try:
            handle.close()
        except OSError:
            pass


def _loads_json_strict(raw_text, error_msg="invalid JSON payload"):
    bad = False
    parsed = None
    try:
        parsed = json.loads(raw_text)
    except (json.JSONDecodeError, TypeError, UnicodeDecodeError):
        bad = True
    if bad:
        raise RuntimeError(error_msg)
    return parsed


def _safe_stat_mode(path):
    st_errno = None
    mode = None
    try:
        mode = Path(path).stat().st_mode
    except (FileNotFoundError, NotADirectoryError):
        return None
    except OSError as exc:
        st_errno = exc.errno if isinstance(exc.errno, int) else "os_error"
    if st_errno is not None:
        raise RuntimeError(f"filesystem check failed (errno={st_errno})")
    return mode


def _safe_exists(path):
    return _safe_stat_mode(path) is not None


def _safe_is_file(path):
    mode = _safe_stat_mode(path)
    return bool(mode is not None and stat.S_ISREG(mode))


def _safe_is_dir(path):
    mode = _safe_stat_mode(path)
    return bool(mode is not None and stat.S_ISDIR(mode))


def _safe_mkdir(path):
    mkdir_errno = None
    target = Path(path)
    is_tmp = _is_tmp_artifact_path(target)
    try:
        target.mkdir(parents=True, exist_ok=True, mode=0o700 if is_tmp else 0o755)
        if is_tmp:
            os.chmod(target, 0o700)
    except OSError as exc:
        mkdir_errno = exc.errno if isinstance(exc.errno, int) else "os_error"
    if mkdir_errno is not None:
        raise RuntimeError(f"failed to create directory (errno={mkdir_errno})")


def _safe_copy2(src, dst):
    copy_errno = None
    try:
        shutil.copy2(src, dst)
    except OSError as exc:
        copy_errno = exc.errno if isinstance(exc.errno, int) else "os_error"
    if copy_errno is not None:
        raise RuntimeError(f"failed to copy file (errno={copy_errno})")


def _safe_read_bytes(path):
    read_errno = None
    data = None
    try:
        data = Path(path).read_bytes()
    except OSError as exc:
        read_errno = exc.errno if isinstance(exc.errno, int) else "os_error"
    if read_errno is not None:
        raise RuntimeError(f"failed to read file (errno={read_errno})")
    return data


def _read_toml(path):
    p = Path(path)
    missing = False
    read_errno = None
    raw_bytes = None
    try:
        raw_bytes = p.read_bytes()
    except FileNotFoundError:
        missing = True
    except OSError as exc:
        read_errno = exc.errno if isinstance(exc.errno, int) else "os_error"
    if missing:
        return {}
    if read_errno is not None:
        raise RuntimeError(f"failed to read TOML file (errno={read_errno})")
    raw_text = None
    decode_err = False
    try:
        raw_text = raw_bytes.decode("utf-8")
    except UnicodeDecodeError:
        decode_err = True
    raw_bytes = None
    if decode_err:
        raise ValueError("invalid UTF-8 in TOML file")
    toml_err = False
    parsed = None
    try:
        parsed = tomllib.loads(raw_text)
    except tomllib.TOMLDecodeError:
        toml_err = True
    raw_text = None
    if toml_err:
        raise ValueError("invalid TOML file")
    return parsed if isinstance(parsed, dict) else {}


def _read_json(path):
    p = Path(path)
    missing = False
    read_errno = None
    raw_bytes = None
    try:
        raw_bytes = p.read_bytes()
    except FileNotFoundError:
        missing = True
    except OSError as exc:
        read_errno = exc.errno if isinstance(exc.errno, int) else "os_error"
    if missing:
        return {}
    if read_errno is not None:
        raise RuntimeError(f"failed to read JSON file (errno={read_errno})")
    raw_text = None
    decode_err = False
    try:
        raw_text = raw_bytes.decode("utf-8")
    except UnicodeDecodeError:
        decode_err = True
    raw_bytes = None
    if decode_err:
        raise ValueError("invalid UTF-8 in JSON file")
    invalid_json = False
    parsed = None
    try:
        parsed = json.loads(raw_text)
    except json.JSONDecodeError:
        invalid_json = True
    raw_text = None
    if invalid_json:
        raise json.JSONDecodeError("invalid JSON", "", 0)
    return parsed


def _sf_config_path():
    staged_cfg = Path(__file__).resolve().parent.parent / "sf-config.toml"
    if _safe_is_file(staged_cfg):
        return staged_cfg
    override = os.environ.get("SF_CONFIG_PATH") or os.environ.get("SF_CONFIG_PATH")
    if override:
        return Path(override).expanduser().resolve()
    return SF_CONFIG_PATH


def _load_sf_config_data():
    return _read_toml(_sf_config_path())


def _load_compiled_roles(machine_toml_path=None):
    path = Path(machine_toml_path) if machine_toml_path else MACHINE_TOML_PATH
    data = _read_toml(path)
    roles = data.get("roles", {})
    return roles if isinstance(roles, dict) else {}


def _resolve_executor_tiers():
    data = _load_sf_config_data()
    tiers = data.get("model_routing", {}).get("tiers", {})
    crud = tiers.get("crud_fast", {}) if isinstance(tiers, dict) else {}
    complex_cfg = tiers.get("complex_code", {}) if isinstance(tiers, dict) else {}
    fast_model = str(crud.get("model", DEFAULT_FAST_EXECUTOR_MODEL))
    fast_thinking = str(crud.get("thinking", DEFAULT_FAST_EXECUTOR_THINKING))
    complex_model = str(complex_cfg.get("model", DEFAULT_COMPLEX_EXECUTOR_MODEL))
    complex_thinking = str(complex_cfg.get("thinking", DEFAULT_COMPLEX_EXECUTOR_THINKING))
    return (fast_model, fast_thinking), (complex_model, complex_thinking)


def _classify_wave_tier(task_brief, domain="default", plan_dir="", requested_tier="auto"):
    req = str(requested_tier or "auto").strip().lower()
    (fast_model, fast_thinking), (complex_model, complex_thinking) = _resolve_executor_tiers()
    if req in ("fast", "crud_fast", "docs_routine"):
        return "fast", fast_model, fast_thinking
    if req in ("complex", "complex_code"):
        return "complex", complex_model, complex_thinking

    domain_lower = str(domain or "default").strip().lower()
    brief_lower = str(task_brief or "").strip().lower()
    is_complex = (
        domain_lower in ("sql_and_snowflake", "security_and_iac")
        or bool(str(plan_dir or "").strip())
        or any(sig in brief_lower for sig in COMPLEX_TASK_SIGNALS)
    )
    if is_complex:
        return "complex", complex_model, complex_thinking
    return "fast", fast_model, fast_thinking


def _normalize_model_id(model_name):
    raw = str(model_name or "").strip().lower()
    if not raw:
        return ""
    return raw.split("/", 1)[-1]


DEFAULT_FORBIDDEN_MODELS = (
    "github-copilot/gpt-6-luna",
    "github-copilot/gpt-6-astra",
    "github-copilot/gpt-6.1-sol",
    "github-copilot/gpt-5.6-luna",
    "github-copilot/claude-haiku-5.5",
)
DEFAULT_ALLOWED_REVIEWERS = (
    {"model": "github-copilot/gemini-4-hydrogen", "thinking": ["high", "xhigh"]},
    {"model": "github-copilot/gemini-4-neon", "thinking": ["high", "xhigh"]},
    {"model": "github-copilot/gpt-6.2-sol", "thinking": ["high", "xhigh"]},
)


def _is_reviewer_allowed(model_name, thinking, cfg):
    clean_model = str(model_name or "").strip()
    clean_thinking = str(thinking or "").strip()
    if not clean_model or not SAFE_MODEL_RE.fullmatch(clean_model):
        return False
    if clean_thinking not in ALLOWED_THINKING_VALUES:
        return False
    cfg_dict = cfg if isinstance(cfg, dict) else {}
    forbidden_raw = cfg_dict.get("model_routing", {}).get("forbidden_models")
    if not isinstance(forbidden_raw, list) or not forbidden_raw:
        forbidden_raw = list(DEFAULT_FORBIDDEN_MODELS)
    forbidden_full = {str(m).strip().lower() for m in forbidden_raw if str(m).strip()}
    forbidden_ids = {_normalize_model_id(m) for m in forbidden_raw if str(m).strip()}
    clean_id = _normalize_model_id(clean_model)
    if clean_model.lower() in forbidden_full or clean_id in forbidden_ids:
        return False
    cr = cfg_dict.get("code_review", {})
    if "allowed_reviewers" in cr:
        allowed = cr.get("allowed_reviewers")
    else:
        allowed = list(DEFAULT_ALLOWED_REVIEWERS)
    if not isinstance(allowed, list) or len(allowed) == 0:
        return False
    for entry in allowed:
        if not isinstance(entry, dict):
            continue
        entry_model = str(entry.get("model", "")).strip()
        if entry_model.lower() == clean_model.lower() or (
            entry_model and _normalize_model_id(entry_model) == clean_id
        ):
            allowed_thinking = entry.get("thinking")
            if isinstance(allowed_thinking, list) and allowed_thinking:
                return clean_thinking in [str(t) for t in allowed_thinking]
            return True
    return False


def _verify_pinned_roles(state, artifact_dir):
    pinned_path = Path(artifact_dir) / "pinned_roles.json"
    if _safe_is_file(pinned_path):
        pinned = _read_json(pinned_path)
    else:
        pinned = state.get("resolved_roles") if isinstance(state.get("resolved_roles"), dict) else {}
    live_roles = _load_compiled_roles()
    if pinned and live_roles != pinned:
        raise RuntimeError("ROLE_DRIFT_DETECTED: live machine.toml [roles] drifted from pinned run roles")
    pinned_cfg_path = Path(artifact_dir) / "pinned_sf_config.toml"
    live_cfg_path = _sf_config_path()
    if _safe_is_file(pinned_cfg_path) and _safe_is_file(live_cfg_path):
        if _safe_read_bytes(pinned_cfg_path) != _safe_read_bytes(live_cfg_path):
            raise RuntimeError("ROLE_DRIFT_DETECTED: live sf-config.toml drifted from pinned run snapshot")


REVIEWER_ROLE_TO_STATE_ID = {
    "reviewer": "independent-code-review",
    "sql_reviewer": "independent-code-review-sql",
    "strict_reviewer": "independent-code-review-strict",
    "ui_reviewer": "independent-code-review-ui",
}


def _extract_child_model_thinking(child_dir):
    actual_model = ""
    actual_thinking = ""
    actual_child_id = ""
    meta_path = child_dir / "rlm-subagent.json"
    if meta_path.is_file():
        meta = _read_json(meta_path)
        if isinstance(meta, dict):
            actual_child_id = str(meta.get("childId") or meta.get("child_id") or "").strip()
        m_obj = meta.get("model") if isinstance(meta, dict) else None
        if isinstance(m_obj, dict):
            prov = str(m_obj.get("provider", "")).strip()
            mid = str(m_obj.get("modelId") or m_obj.get("id") or "").strip()
            actual_model = f"{prov}/{mid}" if (prov and mid) else mid
        elif isinstance(m_obj, str):
            actual_model = m_obj.strip()
        if isinstance(meta, dict) and meta.get("thinking"):
            actual_thinking = str(meta.get("thinking")).strip()
    for jsonl_file in sorted(child_dir.glob("*.jsonl")):
        try:
            for line in jsonl_file.read_text(encoding="utf-8", errors="replace").splitlines():
                if not line.strip():
                    continue
                row = json.loads(line)
                if not isinstance(row, dict):
                    continue
                rtype = str(row.get("type", "")).strip()
                if rtype == "model_change":
                    prov = str(row.get("provider", "")).strip()
                    mid = str(row.get("modelId") or row.get("model") or "").strip()
                    if mid:
                        actual_model = f"{prov}/{mid}" if (prov and "/" not in mid) else mid
                elif rtype == "thinking_level_change":
                    lvl = str(row.get("thinkingLevel") or row.get("thinking") or "").strip()
                    if lvl:
                        actual_thinking = lvl
        except (OSError, json.JSONDecodeError):
            continue
    return actual_model, actual_thinking, actual_child_id


def _replay_admissions_into_run(run_data, adm_file):
    if not isinstance(run_data, dict) or not adm_file.is_file():
        return run_data
    states = run_data.setdefault("states", {})
    if not isinstance(states, dict):
        return run_data
    try:
        lines = adm_file.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return run_data
    for line in lines:
        if not line.strip():
            continue
        try:
            row = json.loads(line)
        except json.JSONDecodeError:
            continue
        if not isinstance(row, dict) or row.get("kind") != "admission":
            continue
        sid = str(row.get("state", "")).strip()
        inst = row.get("instance")
        if not sid or not isinstance(inst, dict):
            continue
        st = states.setdefault(sid, {"state_id": sid, "entries": [], "entries_used": 0})
        entries = st.setdefault("entries", [])
        e_idx = row.get("entry")
        if not isinstance(e_idx, int) or e_idx < 0:
            continue
        while len(entries) <= e_idx:
            entries.append({"index": len(entries), "status": "running", "instances": []})
        entry_obj = entries[e_idx]
        if row.get("entry_status"):
            entry_obj["status"] = row["entry_status"]
        if isinstance(row.get("entries_used"), int):
            st["entries_used"] = max(int(st.get("entries_used", 0)), row["entries_used"])
        instances = entry_obj.setdefault("instances", [])
        i_idx = inst.get("index", 0)
        replaced = False
        for k, existing in enumerate(instances):
            if isinstance(existing, dict) and existing.get("index") == i_idx:
                instances[k] = inst
                replaced = True
                break
        if not replaced:
            instances.append(inst)
    return run_data


def _resolve_session_artifacts_root(session_artifacts_root=None):
    root_env = str(session_artifacts_root or os.environ.get("SF_SESSION_ARTIFACTS_ROOT") or "").strip()
    return Path(root_env).expanduser() if root_env else (Path.home() / ".software-factory" / "session-artifacts")


def _resolve_owner_artifact_dir(session_artifacts_root=None):
    owner_sid = os.environ.get("SF_FACTORY_OWNER_SESSION", "").strip()
    if not owner_sid:
        raise RuntimeError(
            "settled child identity verification failed: SF_FACTORY_OWNER_SESSION is unset"
        )
    art_root = _resolve_session_artifacts_root(session_artifacts_root=session_artifacts_root)
    if not art_root.is_dir():
        raise RuntimeError(
            f"settled child identity verification failed: missing session-artifacts root {art_root}"
        )
    host_matches = []
    seen_resolved = set()
    direct = art_root / owner_sid
    if (direct / "factory-runs").is_dir():
        r_direct = direct.resolve()
        seen_resolved.add(r_direct)
        host_matches.append(direct)
    for candidate_dir in sorted(art_root.rglob(owner_sid)):
        if (
            candidate_dir.is_dir()
            and candidate_dir.name == owner_sid
            and candidate_dir.parent.name == "session-artifacts"
            and (candidate_dir / "factory-runs").is_dir()
        ):
            r_cand = candidate_dir.resolve()
            if r_cand not in seen_resolved:
                seen_resolved.add(r_cand)
                host_matches.append(candidate_dir)
    if len(host_matches) == 1:
        return host_matches[0]
    if len(host_matches) > 1:
        raise RuntimeError(
            f"settled child identity verification failed: expected exactly 1 owner artifact dir for {owner_sid!r} under {art_root}, found {len(host_matches)}"
        )
    legacy_matches = []
    legacy_seen = set()
    for candidate_jsonl in sorted(art_root.rglob(f"{owner_sid}.jsonl")):
        parent_dir = candidate_jsonl.parent
        if (parent_dir / "factory-runs").is_dir():
            r_parent = parent_dir.resolve()
            if r_parent not in legacy_seen:
                legacy_seen.add(r_parent)
                legacy_matches.append(parent_dir)
    if len(legacy_matches) != 1:
        raise RuntimeError(
            f"settled child identity verification failed: expected exactly 1 owner artifact dir for {owner_sid!r} under {art_root}, found {len(legacy_matches)}"
        )
    return legacy_matches[0]


def _run_matches_execution(run_data, *, artifact_dir=None, wave_id="", state_file=""):
    if not isinstance(run_data, dict):
        return False
    needles = set()
    if artifact_dir:
        needles.add(str(Path(artifact_dir).resolve()))
        needles.add(str(artifact_dir))
    if state_file:
        needles.add(str(Path(state_file).resolve()))
        needles.add(str(state_file))
    if wave_id:
        needles.add(str(wave_id))
    if not needles:
        return False
    blob = json.dumps(
        {
            "machine_params": run_data.get("machine_params"),
            "states": {
                sid: [
                    {
                        "outputs": e.get("outputs"),
                        "inputs": [i.get("inputs") for i in (e.get("instances") or []) if isinstance(i, dict)],
                    }
                    for e in (st.get("entries") or [])
                    if isinstance(e, dict)
                ]
                for sid, st in (run_data.get("states") or {}).items()
                if isinstance(st, dict)
            },
        },
        default=str,
    )
    return any(n in blob for n in needles)


def _match_instance_inputs(inst_inputs, expected_inputs):
    if not expected_inputs:
        return True
    if not isinstance(inst_inputs, dict):
        return False
    for port_name, req_fields in expected_inputs.items():
        port_val = inst_inputs.get(port_name)
        if req_fields is None:
            if port_val is not None:
                return False
            continue
        if isinstance(req_fields, dict):
            if not isinstance(port_val, dict):
                return False
            for k, v in req_fields.items():
                if port_val.get(k) != v:
                    return False
        else:
            if port_val != req_fields:
                return False
    return True


def _verify_settled_child_identity(
    expected_model,
    expected_thinking,
    emitted_port_key,
    emitted_payload,
    *,
    expected_state_id="",
    expected_inputs=None,
    wave_id="",
    state_file="",
    artifact_dir=None,
    session_artifacts_root=None,
):
    if not expected_state_id or not str(expected_state_id).strip():
        raise RuntimeError("settled child identity verification failed: missing expected_state_id")
    state_id = str(expected_state_id).strip()
    exp_m = str(expected_model).strip().lower()
    exp_t = str(expected_thinking).strip().lower()
    base_dir = _resolve_owner_artifact_dir(session_artifacts_root=session_artifacts_root)
    runs_dir = base_dir / "factory-runs"
    if not runs_dir.is_dir():
        raise RuntimeError("settled child identity verification failed: missing factory-runs dir")

    matching_runs = []
    for run_file in sorted(runs_dir.glob("*.json")):
        if run_file.name.endswith(".admissions.jsonl"):
            continue
        run_data = _read_json(run_file)
        if not isinstance(run_data, dict):
            continue
        run_id = str(run_data.get("run_id") or run_file.stem).strip()
        adm_file = runs_dir / f"{run_id}.admissions.jsonl"
        run_data = _replay_admissions_into_run(run_data, adm_file)
        if _run_matches_execution(run_data, artifact_dir=artifact_dir, wave_id=wave_id, state_file=state_file):
            matching_runs.append(run_data)
    if len(matching_runs) != 1:
        raise RuntimeError(
            f"settled child identity verification failed: expected exactly 1 matching FactoryRun in {runs_dir}, found {len(matching_runs)}"
        )
    run_obj = matching_runs[0]
    states_map = run_obj.get("states") if isinstance(run_obj.get("states"), dict) else {}
    state_obj = states_map.get(state_id)
    if not isinstance(state_obj, dict):
        raise RuntimeError(
            f"settled child identity verification failed: state {state_id!r} not found in FactoryRun {run_obj.get('run_id')!r}"
        )
    entries = state_obj.get("entries") if isinstance(state_obj.get("entries"), list) else []
    if not entries:
        raise RuntimeError(
            f"settled child identity verification failed: state {state_id!r} has no entries"
        )
    candidates = []
    for entry in entries:
        if not isinstance(entry, dict) or str(entry.get("status", "")).strip() != "done":
            continue
        instances = entry.get("instances") if isinstance(entry.get("instances"), list) else []
        for inst in instances:
            if not isinstance(inst, dict):
                continue
            if _match_instance_inputs(inst.get("inputs"), expected_inputs):
                candidates.append(inst)
    if len(candidates) != 1:
        raise RuntimeError(
            f"settled child identity verification failed: expected exactly 1 settled instance in {state_id!r} matching bound inputs, found {len(candidates)}"
        )
    inst = candidates[0]
    inst_child_id = str(inst.get("child_id") or "").strip()
    inst_session_dir = str(inst.get("session_dir") or "").strip()
    if not inst_child_id or not inst_session_dir:
        raise RuntimeError(
            f"settled child identity verification failed: instance missing child_id or session_dir in {state_id!r}"
        )
    art_root_resolved = _resolve_session_artifacts_root(session_artifacts_root=session_artifacts_root).resolve()
    child_dir = Path(inst_session_dir).expanduser()
    if not child_dir.is_dir():
        raise RuntimeError(
            f"settled child identity verification failed: missing child session_dir {child_dir}"
        )
    child_dir_resolved = child_dir.resolve()
    if art_root_resolved != child_dir_resolved and art_root_resolved not in child_dir_resolved.parents:
        raise RuntimeError(
            f"settled child identity verification failed: child session_dir {child_dir} is outside session-artifacts root {art_root_resolved}"
        )
    out_path = child_dir / "factory-outputs.json"
    if not out_path.is_file():
        raise RuntimeError(
            f"settled child identity verification failed: missing factory-outputs.json in {child_dir}"
        )
    out_data = _read_json(out_path)
    if not isinstance(out_data, dict) or out_data.get(emitted_port_key) != emitted_payload:
        raise RuntimeError(
            f"settled child identity verification failed: child {inst_child_id!r} factory-outputs.json port {emitted_port_key!r} does not match emitted payload"
        )
    a_model, a_thinking, a_child_id = _extract_child_model_thinking(child_dir)
    if not a_child_id or a_child_id != inst_child_id:
        raise RuntimeError(
            f"settled child identity verification failed: rlm-subagent.json childId {a_child_id!r} != admitted child_id {inst_child_id!r}"
        )
    if a_model.lower() != exp_m or a_thinking.lower() != exp_t:
        raise RuntimeError(
            f"settled child identity mismatch for state={state_id!r} child={inst_child_id!r}: observed ({a_model!r}, {a_thinking!r}) != expected ({expected_model!r}, {expected_thinking!r})"
        )
    return out_data


def _compute_wave_checkpoint_digest(wave_id, attempt_count, head_ref, pinned_base_sha, gate_attempt_id, executed_gates, gate_results):
    gate_statuses = {
        k: {
            "passed": bool(gate_results.get(k, {}).get("passed")) if isinstance(gate_results.get(k), dict) else False,
            "exit_code": gate_results.get(k, {}).get("exit_code") if isinstance(gate_results.get(k), dict) else None,
        }
        for k in sorted(executed_gates)
    }
    canonical = json.dumps(
        {
            "wave_id": str(wave_id),
            "attempt_count": int(attempt_count),
            "head_ref": str(head_ref),
            "pinned_base_sha": str(pinned_base_sha),
            "gate_attempt_id": str(gate_attempt_id),
            "executed_gates": sorted(executed_gates),
            "gate_statuses": gate_statuses,
        },
        sort_keys=True,
        separators=(",", ":"),
    )
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def _assert_compiled_executor_matches(role_name, configured_model, configured_thinking, compiled_roles):
    role_cfg = compiled_roles.get(role_name)
    if not isinstance(role_cfg, dict):
        raise RuntimeError(f"machine.toml missing compiled executor role {role_name!r}")
    compiled_model = str(role_cfg.get("model", "")).strip()
    compiled_thinking = str(role_cfg.get("thinking", "")).strip()
    if (
        compiled_model.lower() != str(configured_model or "").strip().lower()
        or compiled_thinking.lower() != str(configured_thinking or "").strip().lower()
    ):
        raise RuntimeError(
            f"compiled [roles].{role_name} ({compiled_model!r}, thinking={compiled_thinking!r}) disagrees with "
            f"configured sf-config ({configured_model!r}, thinking={configured_thinking!r}); "
            "run sync_wave_roles_from_config() before compiling"
        )
    return compiled_model, compiled_thinking


def _resolve_reviewer(domain):
    data = _load_sf_config_data()
    if not data:
        return DEFAULT_REVIEWER_MODEL, DEFAULT_REVIEWER_THINKING, DEFAULT_MAX_REWORKS
    cr = data.get("code_review", {})
    overrides = cr.get("overrides_by_domain", {})
    selected = overrides.get(domain, {}) if domain and domain != "default" else {}
    model = str(selected.get("model", cr.get("default_reviewer_model", DEFAULT_REVIEWER_MODEL))).strip()
    thinking = str(selected.get("thinking", cr.get("default_reviewer_thinking", DEFAULT_REVIEWER_THINKING))).strip()
    if not _is_reviewer_allowed(model, thinking, data):
        raise ValueError(f"configured reviewer ({model!r}, thinking={thinking!r}) is forbidden or not allowed")
    configured_max = int(cr.get("max_rework_rounds", DEFAULT_MAX_REWORKS))
    max_reworks = min(configured_max, DEFAULT_MAX_REWORKS)
    return model, thinking, max_reworks


def _active_reviewer_role_name(configured_model, configured_thinking, compiled_roles):
    target_model = str(configured_model or "").strip().lower()
    target_thinking = str(configured_thinking or "").strip().lower()
    for role_name in ("reviewer", "sql_reviewer", "strict_reviewer", "ui_reviewer"):
        role_cfg = compiled_roles.get(role_name)
        if not isinstance(role_cfg, dict):
            continue
        role_model = str(role_cfg.get("model", "")).strip().lower()
        role_thinking = str(role_cfg.get("thinking", "")).strip().lower()
        if role_model == target_model and role_thinking == target_thinking:
            return role_name
    raise RuntimeError(
        f"configured reviewer ({configured_model!r}, thinking={configured_thinking!r}) does not match any "
        "compiled reviewer role in machine.toml; run sync_wave_roles_from_config() before compiling"
    )


def _validate_role_values(model, thinking):
    clean_model = str(model or "").strip()
    clean_thinking = str(thinking or "").strip()
    if not SAFE_MODEL_RE.fullmatch(clean_model):
        raise ValueError(f"invalid role model value: {model!r}")
    if clean_thinking not in ALLOWED_THINKING_VALUES:
        raise ValueError(f"invalid role thinking value: {thinking!r}")
    cfg = _load_sf_config_data()
    forbidden = {str(m).strip().lower() for m in cfg.get("model_routing", {}).get("forbidden_models", [])}
    if clean_model.lower() in forbidden:
        raise ValueError(f"forbidden role model: {clean_model!r}")
    return clean_model, clean_thinking


def _replace_role_line(text, role_name, model, thinking):
    clean_model, clean_thinking = _validate_role_values(model, thinking)
    replacement = f'{role_name} = {{ model = "{clean_model}", thinking = "{clean_thinking}" }}'
    lines = text.splitlines(keepends=True)
    in_roles = False
    replaced = 0
    key_pattern = re.compile(rf"^{re.escape(role_name)}\s*=\s*\{{[^}}]*\}}\s*$")
    section_pattern = re.compile(r"^\s*\[[^\]]+\]\s*$")
    new_lines = []
    for line in lines:
        stripped = line.strip()
        if section_pattern.match(stripped):
            in_roles = stripped == "[roles]"
            new_lines.append(line)
            continue
        if in_roles and key_pattern.match(stripped):
            ending = "\n" if line.endswith("\n") else ""
            new_lines.append(replacement + ending)
            replaced += 1
        else:
            new_lines.append(line)
    if replaced != 1:
        raise ValueError(f"expected exactly 1 [roles].{role_name} entry in machine.toml, found {replaced}")
    updated = "".join(new_lines)
    before_parsed = tomllib.loads(text)
    after_parsed = tomllib.loads(updated)
    for section_key in set(before_parsed.keys()) | set(after_parsed.keys()):
        if section_key == "roles":
            continue
        if before_parsed.get(section_key) != after_parsed.get(section_key):
            raise ValueError(f"role sync unexpectedly modified non-roles section {section_key!r}")
    return updated


def sync_wave_roles_from_config(machine_toml_path, domain="default"):
    (fast_model, fast_thinking), (complex_model, complex_thinking) = _resolve_executor_tiers()
    rev_model, rev_thinking, _ = _resolve_reviewer(domain)
    path = Path(machine_toml_path)
    text = path.read_text()
    text = _replace_role_line(text, "fast_executor", fast_model, fast_thinking)
    text = _replace_role_line(text, "executor", complex_model, complex_thinking)
    text = _replace_role_line(text, "reviewer", rev_model, rev_thinking)
    tmp = path.parent / f"{path.name}.{os.getpid()}.{uuid.uuid4().hex[:8]}.tmp"
    tmp.write_text(text)
    tmp.replace(path)
    return {
        "fast_executor": {"model": fast_model, "thinking": fast_thinking},
        "executor": {"model": complex_model, "thinking": complex_thinking},
        "reviewer": {"model": rev_model, "thinking": rev_thinking},
        "path": str(path),
    }


def sync_wave_reviewer_from_config(machine_toml_path, domain="default"):
    synced = sync_wave_roles_from_config(machine_toml_path, domain=domain)
    return {
        "model": synced["reviewer"]["model"],
        "thinking": synced["reviewer"]["thinking"],
        "path": synced["path"],
    }


def _match_feature_map(repo_dir="", domain="", changed_files=None):
    haystack = f"{repo_dir} {domain}".lower()
    files = changed_files or []
    candidate_name = ""
    if "frontend" in haystack or "web-app" in haystack:
        candidate_name = "web-app.md"
    elif "telemetry" in haystack or "observe" in haystack:
        candidate_name = "telemetry-service.md"
    elif "snowflake" in haystack or "sql" in haystack or any(str(f).lower().endswith(".sql") for f in files):
        candidate_name = "warehouse_sql.md"
    if not candidate_name:
        return ""
    return str(FEATURE_MAPS_DIR / candidate_name)


def _split_nul_records(raw_stdout):
    if not raw_stdout:
        return []
    if isinstance(raw_stdout, bytes):
        return [item.decode("utf-8", errors="surrogateescape") for item in raw_stdout.split(b"\x00") if item]
    return [item for item in raw_stdout.split("\x00") if item]


def _resolve_pinned_base_sha(repo_dir, base_ref):
    verify_proc = _run([GIT_BIN, "rev-parse", "--verify", f"{base_ref}^{{commit}}"], cwd=repo_dir, check=False)
    if verify_proc.returncode != 0:
        raise RuntimeError(f"invalid base_ref in git rev-parse (exit_code={verify_proc.returncode})")
    return verify_proc.stdout.strip()


def _format_untracked_preview(repo_dir, untracked_files, remaining_chars):
    chunks = []
    used = 0
    truncated = False
    requires_direct_inspection = False
    non_utf8_files = []
    direct_files = []
    for rel_path in untracked_files:
        file_path = Path(repo_dir) / rel_path
        if file_path.is_symlink() or not file_path.is_file():
            requires_direct_inspection = True
            direct_files.append(rel_path)
            header = f"\ndiff --git a/{rel_path} b/{rel_path}\nnew non-regular file (inspect directly)\n"
        else:
            try:
                raw_bytes = file_path.read_bytes()
            except OSError:
                requires_direct_inspection = True
                direct_files.append(rel_path)
                header = f"\ndiff --git a/{rel_path} b/{rel_path}\nunreadable file (inspect directly)\n"
            else:
                if b"\x00" in raw_bytes[:1024]:
                    requires_direct_inspection = True
                    direct_files.append(rel_path)
                    header = f"\ndiff --git a/{rel_path} b/{rel_path}\nnew file (binary; inspect directly)\n"
                else:
                    try:
                        text = raw_bytes.decode("utf-8", errors="strict")
                    except UnicodeDecodeError:
                        text = raw_bytes.decode("utf-8", errors="replace")
                        requires_direct_inspection = True
                        non_utf8_files.append(rel_path)
                        direct_files.append(rel_path)
                    body = "\n".join(f"+{line}" for line in text.splitlines())
                    header = f"\ndiff --git a/{rel_path} b/{rel_path}\nnew file\n--- /dev/null\n+++ b/{rel_path}\n{body}\n"
        if used + len(header) > remaining_chars:
            avail = max(0, remaining_chars - used)
            if avail > 0:
                chunks.append(header[:avail])
                used += avail
            truncated = True
            break
        chunks.append(header)
        used += len(header)
    return "".join(chunks), truncated, requires_direct_inspection, non_utf8_files, direct_files

STATUS_CODE_RE = re.compile(r"^[ADMTUXB]$|^[RC][0-9]{1,3}$")


def _parse_name_status_z(raw_stdout):
    tokens = _split_nul_records(raw_stdout)
    changed = []
    deleted = set()
    renamed_or_copied = set()
    idx = 0
    while idx < len(tokens):
        status = tokens[idx]
        idx += 1
        if not status:
            continue
        if not STATUS_CODE_RE.fullmatch(status):
            changed.append(status)
            continue
        code = status[0]
        if code in ("R", "C"):
            if idx + 1 >= len(tokens):
                break
            old_path = tokens[idx]
            new_path = tokens[idx + 1]
            idx += 2
            changed.append(new_path)
            renamed_or_copied.add(new_path)
            if old_path != new_path:
                deleted.add(old_path)
        else:
            if idx >= len(tokens):
                break
            path = tokens[idx]
            idx += 1
            changed.append(path)
            if code == "D":
                deleted.add(path)
    return changed, deleted, renamed_or_copied


def _parse_binary_numstat_z(raw_stdout):
    tokens = _split_nul_records(raw_stdout)
    binary_files = []
    idx = 0
    while idx < len(tokens):
        rec = tokens[idx]
        idx += 1
        parts = rec.split("\t", 2)
        if len(parts) < 3:
            continue
        added, deleted, path = parts[0], parts[1], parts[2]
        if path == "":
            if idx + 1 >= len(tokens):
                break
            old_path = tokens[idx]
            new_path = tokens[idx + 1]
            idx += 2
            if added == "-" and deleted == "-":
                if old_path and old_path not in binary_files:
                    binary_files.append(old_path)
                if new_path and new_path not in binary_files:
                    binary_files.append(new_path)
        else:
            if added == "-" and deleted == "-":
                if path and path not in binary_files:
                    binary_files.append(path)
    return binary_files


DIFF_GIT_HEADER_RE = re.compile(r"^diff --git a/(.*?) b/(.*)$")
PII_FALLBACK_PATTERNS = (
    re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}"),
    re.compile(r"\b\d{3}-\d{2}-\d{4}\b"),
    re.compile(r"\b(?:ghp|gho|ghu|ghs|ghr)_[A-Za-z0-9]{20,}\b"),
    re.compile(r"\bAKIA[0-9A-Z]{16}\b"),
    re.compile(r"-----BEGIN (?:RSA |EC |OPENSSH |DSA )?PRIVATE KEY-----"),
)


def _paths_with_hunks_in_diff(diff_text):
    covered = set()
    current_paths = []
    for line in str(diff_text or "").splitlines():
        if line.startswith("diff --git "):
            current_paths = []
            match = DIFF_GIT_HEADER_RE.match(line)
            if match:
                b_path = match.group(2).strip()
                if b_path.startswith('"') and b_path.endswith('"'):
                    b_path = b_path[1:-1]
                current_paths.append(b_path)
        elif line.startswith("+++ b/"):
            p = line[6:].strip()
            if p.startswith('"') and p.endswith('"'):
                p = p[1:-1]
            if p and p not in current_paths:
                current_paths.append(p)
        elif line.startswith("@@ "):
            for p in current_paths:
                covered.add(p)
    return covered


def _old_paths_covered_in_diff(diff_text):
    covered = set()
    binary_old = set()
    current_old = None
    has_hunk = False
    is_binary = False
    is_empty_delete = False
    is_rename = False

    def flush():
        if current_old and not is_binary and (has_hunk or is_empty_delete or is_rename):
            covered.add(current_old)
        if current_old and is_binary:
            binary_old.add(current_old)

    for line in str(diff_text or "").splitlines():
        if line.startswith("diff --git "):
            flush()
            current_old = None
            has_hunk = False
            is_binary = False
            is_empty_delete = False
            is_rename = False
            match = DIFF_GIT_HEADER_RE.match(line)
            if match:
                a_path = match.group(1).strip()
                if a_path.startswith('"') and a_path.endswith('"'):
                    a_path = a_path[1:-1]
                current_old = a_path
        elif line.startswith("--- a/"):
            p = line[6:].strip()
            if p.startswith('"') and p.endswith('"'):
                p = p[1:-1]
            if p:
                current_old = p
        elif line.startswith("rename from "):
            p = line[12:].strip()
            if p.startswith('"') and p.endswith('"'):
                p = p[1:-1]
            if p:
                current_old = p
            is_rename = True
        elif line.startswith("deleted file mode "):
            is_empty_delete = True
        elif line.startswith("Binary files "):
            is_binary = True
        elif line.startswith("@@ "):
            has_hunk = True
    flush()
    return covered, binary_old


def _compute_files_requiring_direct_inspection(
    changed_files,
    deleted_files,
    binary_files,
    renamed_or_copied,
    bounded_diff,
    *,
    untracked_files=None,
    diff_truncated=False,
    non_utf8_patch=False,
    numstat_failed=False,
    extra_direct_files=None,
):
    deleted_set = set(deleted_files or [])
    non_deleted = [p for p in changed_files if p not in deleted_set]
    sorted_deleted = sorted(deleted_set)
    if numstat_failed or non_utf8_patch:
        combined = list(non_deleted)
        for d_path in sorted_deleted:
            if d_path and d_path not in combined:
                combined.append(d_path)
        return combined if combined else (["*"] if changed_files else [])
    binary_set = set(binary_files or [])
    untracked_set = set(untracked_files or [])
    extra_set = set(extra_direct_files or [])
    hunk_covered = _paths_with_hunks_in_diff(bounded_diff)
    old_covered, binary_old = _old_paths_covered_in_diff(bounded_diff)
    missing = []
    for path in non_deleted:
        if path in binary_set or path in extra_set:
            missing.append(path)
        elif path in untracked_set:
            if diff_truncated or f"+++ b/{path}" not in bounded_diff:
                missing.append(path)
        elif path not in hunk_covered:
            missing.append(path)
        elif diff_truncated:
            missing.append(path)
    for d_path in sorted_deleted:
        if not d_path or d_path in missing:
            continue
        if diff_truncated or d_path in binary_set or d_path in binary_old or d_path not in old_covered:
            missing.append(d_path)
    return missing


def _changed_files_and_diff(repo_dir, base_ref):
    pinned_base = _resolve_pinned_base_sha(repo_dir, base_ref)
    ns_proc = _run_bytes([GIT_BIN, "diff", "--name-status", "-z", pinned_base], cwd=repo_dir, check=False)
    if ns_proc.returncode != 0:
        raise RuntimeError(f"git diff --name-status failed (exit_code={ns_proc.returncode})")
    tracked_changed, deleted_files, renamed_or_copied = _parse_name_status_z(ns_proc.stdout)
    numstat_proc = _run_bytes([GIT_BIN, "diff", "--numstat", "-z", pinned_base], cwd=repo_dir, check=False)
    numstat_failed = numstat_proc.returncode != 0
    binary_files = _parse_binary_numstat_z(numstat_proc.stdout) if not numstat_failed else []
    untracked_proc = _run_bytes(
        [GIT_BIN, "ls-files", "--others", "--exclude-standard", "-z"],
        cwd=repo_dir,
        check=False,
    )
    if untracked_proc.returncode != 0:
        raise RuntimeError(f"git ls-files --others failed (exit_code={untracked_proc.returncode})")
    seen = set()
    changed_files = []
    untracked_files = []
    for item in tracked_changed:
        if item not in seen:
            seen.add(item)
            changed_files.append(item)
    for item in _split_nul_records(untracked_proc.stdout):
        if item not in seen:
            seen.add(item)
            changed_files.append(item)
            untracked_files.append(item)

    diff_proc = _run_bytes([GIT_BIN, "diff", pinned_base], cwd=repo_dir, check=False)
    if diff_proc.returncode != 0:
        raise RuntimeError(f"git diff failed (exit_code={diff_proc.returncode})")
    raw_bytes = diff_proc.stdout or b""
    non_utf8_patch = False
    try:
        raw_diff = raw_bytes.decode("utf-8", errors="strict")
    except UnicodeDecodeError:
        raw_diff = raw_bytes.decode("utf-8", errors="replace")
        non_utf8_patch = True
    if not binary_files and "Binary files " in raw_diff:
        binary_files = [f for f in changed_files if f in raw_diff] or ["<binary>"]
    truncated = len(raw_diff) > MAX_DIFF_CHARS
    bounded_diff = raw_diff[:MAX_DIFF_CHARS]
    extra_direct_files = []
    extra_direct = False
    if untracked_files and not truncated:
        remaining = MAX_DIFF_CHARS - len(bounded_diff)
        extra, extra_trunc, extra_direct, untracked_non_utf8, untracked_direct = _format_untracked_preview(
            repo_dir, untracked_files, remaining
        )
        bounded_diff += extra
        if extra_trunc:
            truncated = True
        if untracked_non_utf8:
            non_utf8_patch = True
        if extra_trunc:
            extra_direct_files = list(untracked_files)
        elif extra_direct:
            extra_direct_files = list(untracked_direct) if untracked_direct else list(untracked_files)
    elif untracked_files and truncated:
        truncated = True
        extra_direct = True
        extra_direct_files = list(untracked_files)
    files_requiring_direct = _compute_files_requiring_direct_inspection(
        changed_files,
        deleted_files,
        binary_files,
        renamed_or_copied,
        bounded_diff,
        untracked_files=untracked_files,
        diff_truncated=truncated,
        non_utf8_patch=non_utf8_patch,
        numstat_failed=numstat_failed,
        extra_direct_files=extra_direct_files,
    )
    requires_direct_inspection = bool(
        files_requiring_direct
        or binary_files
        or "Binary files " in raw_diff
        or non_utf8_patch
        or numstat_failed
        or truncated
        or extra_direct
    )
    return (
        changed_files,
        bounded_diff,
        truncated,
        requires_direct_inspection,
        deleted_files,
        binary_files,
        files_requiring_direct,
    )



def _compute_head_ref(repo_dir, base_ref, changed_files=None, deleted_files=None):
    rev_proc = _run([GIT_BIN, "rev-parse", "--short", "HEAD"], cwd=repo_dir, check=False)
    if rev_proc.returncode != 0:
        raise RuntimeError(f"git rev-parse HEAD failed (exit_code={rev_proc.returncode})")
    short_sha = rev_proc.stdout.strip()
    if changed_files is None:
        ch_files, _, _, _, del_files, _, _ = _changed_files_and_diff(repo_dir, base_ref)
        changed_files = ch_files
        if deleted_files is None:
            deleted_files = del_files
    elif deleted_files is None:
        deleted_files = set()
    if not changed_files:
        return short_sha
    hasher = hashlib.sha256()
    hasher.update(short_sha.encode("utf-8"))
    hasher.update(b"\x00")
    for rel_path in sorted(changed_files):
        hasher.update(rel_path.encode("utf-8", errors="surrogateescape"))
        hasher.update(b"\x00")
        file_path = Path(repo_dir) / rel_path
        missing_non_deleted = False
        lstat_errno = None
        st = None
        try:
            st = os.lstat(file_path)
        except FileNotFoundError:
            if rel_path in deleted_files:
                hasher.update(b"DELETED:")
            else:
                missing_non_deleted = True
        except OSError as exc:
            lstat_errno = exc.errno if isinstance(exc.errno, int) else "os_error"
        if missing_non_deleted:
            raise ValueError("unverifiable worktree path (missing non-deleted file)")
        if lstat_errno is not None:
            raise ValueError(f"unverifiable worktree path (lstat error {lstat_errno})")
        if st is not None:
            mode = st.st_mode
            hasher.update(f"MODE:{oct(mode)}:".encode("utf-8"))
            if stat.S_ISLNK(mode):
                hasher.update(b"SYMLINK:")
                readlink_errno = None
                link_target = None
                try:
                    link_target = os.readlink(file_path)
                except OSError as exc:
                    readlink_errno = exc.errno if isinstance(exc.errno, int) else "os_error"
                if readlink_errno is not None:
                    raise ValueError(f"unverifiable worktree symlink (readlink error {readlink_errno})")
                hasher.update(link_target.encode("utf-8", errors="surrogateescape"))
            elif stat.S_ISREG(mode):
                hasher.update(b"FILE:")
                read_errno = None
                try:
                    with file_path.open("rb") as handle:
                        while True:
                            chunk = handle.read(65536)
                            if not chunk:
                                break
                            hasher.update(chunk)
                except OSError as exc:
                    read_errno = exc.errno if isinstance(exc.errno, int) else "os_error"
                if read_errno is not None:
                    raise ValueError(f"unverifiable worktree file (read error {read_errno})")
            else:
                raise ValueError(f"unverifiable worktree special file (mode {oct(mode)})")
        hasher.update(b"\x00")
    return f"{short_sha}-dirty-{hasher.hexdigest()[:12]}"

def _matches_fallback_pii(text):
    content = str(text or "")
    return any(pat.search(content) for pat in PII_FALLBACK_PATTERNS)


def _scan_text_for_pii(text, artifact_dir=None):
    content = str(text or "")
    if not content.strip():
        return False
    if _matches_fallback_pii(content):
        return True
    if not Path(SF_GATES_BIN).exists():
        return True
    base_dir = Path(artifact_dir) if artifact_dir and Path(artifact_dir).is_dir() else None
    fd, tmp_name = tempfile.mkstemp(prefix=".sf-pii-scan-", suffix=".txt", dir=str(base_dir) if base_dir else None)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(content)
        try:
            proc = _run([SF_GATES_BIN, "pii-phi", tmp_name], check=False, timeout=10.0)
        except (OSError, RuntimeError, subprocess.SubprocessError):
            return True
        return proc.returncode != 0
    finally:
        try:
            Path(tmp_name).unlink(missing_ok=True)
        except OSError:
            pass


_DEFAULT_SCAN_TEXT_FOR_PII = _scan_text_for_pii


def _scan_texts_for_pii(texts, artifact_dir=None):
    items = [str(t or "") for t in texts]
    flagged = [False] * len(items)
    non_empty_indices = []
    for idx, content in enumerate(items):
        if not content.strip():
            continue
        if _matches_fallback_pii(content):
            flagged[idx] = True
        else:
            non_empty_indices.append(idx)
    if not non_empty_indices:
        return flagged
    if _scan_text_for_pii is not _DEFAULT_SCAN_TEXT_FOR_PII:
        for idx in non_empty_indices:
            if _scan_text_for_pii(items[idx], artifact_dir=artifact_dir):
                flagged[idx] = True
        return flagged
    if not Path(SF_GATES_BIN).exists():
        for idx in non_empty_indices:
            flagged[idx] = True
        return flagged
    base_dir = Path(artifact_dir) if artifact_dir and Path(artifact_dir).is_dir() else None
    fd, tmp_name = tempfile.mkstemp(prefix=".sf-pii-batch-", suffix=".txt", dir=str(base_dir) if base_dir else None)
    line_to_idx = {}
    lines = []
    for idx in non_empty_indices:
        sanitized_lines = items[idx].splitlines() or [""]
        for seg in sanitized_lines:
            lines.append(seg)
            line_to_idx[len(lines)] = idx
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write("\n".join(lines) + "\n")
        try:
            proc = _run([SF_GATES_BIN, "pii-phi", tmp_name], check=False, timeout=10.0)
        except (OSError, RuntimeError, subprocess.SubprocessError):
            for idx in non_empty_indices:
                flagged[idx] = True
            return flagged
        if proc.returncode != 0:
            matched_any = False
            try:
                parsed = json.loads(proc.stdout or "{}")
            except json.JSONDecodeError:
                parsed = {}
            findings = parsed.get("findings") or parsed.get("violations") or []
            if isinstance(findings, list):
                for finding in findings:
                    if isinstance(finding, dict) and isinstance(finding.get("line"), int):
                        target_idx = line_to_idx.get(finding["line"])
                        if target_idx is not None:
                            flagged[target_idx] = True
                            matched_any = True
            if not matched_any:
                for idx in non_empty_indices:
                    flagged[idx] = True
        return flagged
    finally:
        try:
            Path(tmp_name).unlink(missing_ok=True)
        except OSError:
            pass

def _sanitize_and_redact_payload(obj, artifact_dir=None):
    strings = []

    def _collect(node):
        if isinstance(node, str):
            strings.append(node)
        elif isinstance(node, dict):
            for v in node.values():
                _collect(v)
        elif isinstance(node, list):
            for v in node:
                _collect(v)

    _collect(obj)
    flags = _scan_texts_for_pii(strings, artifact_dir=artifact_dir)
    cursor = [0]
    any_hit = any(flags)

    def _rebuild(node):
        if isinstance(node, str):
            i = cursor[0]
            cursor[0] += 1
            return PII_REDACTED_MESSAGE if flags[i] else node
        if isinstance(node, dict):
            return {k: _rebuild(v) for k, v in node.items()}
        if isinstance(node, list):
            return [_rebuild(v) for v in node]
        return node

    return _rebuild(obj), any_hit


def _sanitize_pii_gate_entry(entry, artifact_dir=None):
    stdout = str(entry.get("stdout", "") or "")
    locations = []
    try:
        parsed = json.loads(stdout)
        if isinstance(parsed, dict):
            for item in parsed.get("findings", []) or parsed.get("violations", []) or []:
                if isinstance(item, dict):
                    src = str(item.get("source") or item.get("file") or item.get("path", "") or "")
                    raw_col = item.get("col")
                    if raw_col is None:
                        raw_col = item.get("column")
                    locations.append(
                        {
                            "source": src,
                            "file": src,
                            "line": item.get("line"),
                            "col": raw_col,
                            "rule": str(item.get("rule") or item.get("kind") or item.get("category", "") or ""),
                        }
                    )
    except json.JSONDecodeError:
        pass
    safe_locs, _ = _sanitize_and_redact_payload(locations, artifact_dir=artifact_dir)
    return {
        "passed": False,
        "exit_code": entry.get("exit_code", 1),
        "redacted": True,
        "locations": safe_locs,
        "remediation": PII_REDACTED_MESSAGE,
    }


def _allowlist_gate_entry(entry, artifact_dir=None):
    if not isinstance(entry, dict):
        return {"passed": False, "exit_code": 1, "redacted": True, "finding_count": 0, "locations": []}
    raw_locs = entry.get("locations")
    safe_locs = []
    if isinstance(raw_locs, list):
        for loc in raw_locs:
            if isinstance(loc, dict):
                safe_locs.append(
                    {
                        "source": str(loc.get("source", "")),
                        "file": str(loc.get("file", "")),
                        "line": loc.get("line"),
                        "col": loc.get("col"),
                        "rule": str(loc.get("rule", "")),
                    }
                )
    if safe_locs:
        safe_locs, _ = _sanitize_and_redact_payload(safe_locs, artifact_dir=artifact_dir)
    failures = entry.get("failures")
    finding_count = len(safe_locs) if safe_locs else (len(failures) if isinstance(failures, list) else 0)
    return {
        "passed": bool(entry.get("passed", False)),
        "exit_code": int(entry.get("exit_code", 0 if entry.get("passed") else 1)),
        "redacted": True,
        "finding_count": finding_count,
        "locations": safe_locs,
    }


def _scrub_gate_results_for_pii(gate_results, artifact_dir=None):
    scrubbed = {}
    for name, entry in gate_results.items():
        if name == "pii-phi" and isinstance(entry, dict) and not entry.get("passed"):
            scrubbed[name] = _sanitize_pii_gate_entry(entry, artifact_dir=artifact_dir)
        else:
            scrubbed[name] = _allowlist_gate_entry(entry, artifact_dir=artifact_dir)
    return scrubbed


def _screen_gate_results_for_pii(gate_results, artifact_dir=None, force_redacted=False):
    if force_redacted:
        return _scrub_gate_results_for_pii(gate_results, artifact_dir=artifact_dir), True
    scrubbed = {}
    any_redacted = False
    for name, entry in gate_results.items():
        if name == "pii-phi" and isinstance(entry, dict) and not entry.get("passed"):
            scrubbed[name] = _sanitize_pii_gate_entry(entry, artifact_dir=artifact_dir)
            any_redacted = True
        elif not isinstance(entry, dict):
            scrubbed[name] = _allowlist_gate_entry(entry, artifact_dir=artifact_dir)
        else:
            cleaned = {
                "passed": bool(entry.get("passed", False)),
                "exit_code": int(entry.get("exit_code", 0 if entry.get("passed") else 1)),
            }
            if "stdout" in entry:
                cleaned["stdout"] = str(entry.get("stdout", "") or "")[:1200]
            if "stderr" in entry:
                cleaned["stderr"] = str(entry.get("stderr", "") or "")[:600]
            if "files_checked" in entry and isinstance(entry["files_checked"], list):
                cleaned["files_checked"] = [str(p) for p in entry["files_checked"]]
            if "locations" in entry and isinstance(entry["locations"], list):
                cleaned["locations"] = [
                    {
                        "source": str(loc.get("source", "")),
                        "file": str(loc.get("file", "")),
                        "line": loc.get("line"),
                        "col": loc.get("col"),
                        "rule": str(loc.get("rule", "")),
                    }
                    for loc in entry["locations"]
                    if isinstance(loc, dict)
                ]
            _, hit = _sanitize_and_redact_payload(entry, artifact_dir=artifact_dir)
            if hit:
                scrubbed[name] = _allowlist_gate_entry(entry, artifact_dir=artifact_dir)
                any_redacted = True
            else:
                scrubbed[name] = cleaned
    return scrubbed, any_redacted


def _sanitize_findings_for_pii(findings, artifact_dir=None):
    sanitized = []
    for item in findings if isinstance(findings, list) else []:
        if not isinstance(item, dict):
            continue
        clean_item = {}
        for key in ("severity", "file", "line", "title", "message"):
            if key in item:
                clean_item[key] = item[key]
        sanitized.append(clean_item)
    redacted, _ = _sanitize_and_redact_payload(sanitized, artifact_dir=artifact_dir)
    return redacted



def _update_plan_verification(plan_dir, expected_gen, expected_scope, status, sf_gates, structured_review, summary, now):
    sf_home = Path(os.environ.get("SOFTWARE_FACTORY_HOME") or (Path.home() / ".copilot" / "software-factory")).expanduser()
    if not sf_home.is_dir() and (Path.home() / ".software-factory" / "runtime").is_dir():
        sf_home = Path.home() / ".software-factory" / "runtime"
    runtime_src = sf_home / "runtime" / "src" if (sf_home / "runtime" / "src").is_dir() else sf_home / "src"
    if str(runtime_src) not in sys.path and runtime_src.is_dir():
        sys.path.insert(0, str(runtime_src))
    from software_factory.workflow import update_verification_state

    payload = update_verification_state(
        Path(plan_dir),
        expected_plan_generation=expected_gen,
        expected_plan_scope_hash=expected_scope,
        status=status,
        sf_gates=sf_gates,
        code_review_verdict=structured_review,
        updated_at=now,
    )
    ver_path = Path(plan_dir) / "VERIFICATION.json"
    with _verification_lock(Path(plan_dir)):
        live = _read_json(ver_path)
        if isinstance(live, dict) and str(live.get("plan_generation", "")) == expected_gen:
            live["last_wave_summary"] = summary
            _atomic_write_json(ver_path, live)
            return live
    return payload

def _run_domain_contract_gate(gate_name, files, repo_dir):
    if not files:
        return None
    failures = []
    checked = []
    for rel_path in files:
        file_path = Path(repo_dir) / rel_path
        if not file_path.exists():
            continue
        checked.append(rel_path)
        proc = _run(
            [
                SF_GATES_BIN,
                gate_name,
                "--file",
                str(file_path),
            ],
            cwd=repo_dir,
            check=False,
        )
        if proc.returncode != 0:
            failures.append(
                {
                    "file": rel_path,
                    "exit_code": proc.returncode,
                    "stdout": proc.stdout.strip()[:600],
                    "stderr": proc.stderr.strip()[:400],
                }
            )
    if not checked:
        return None
    return {
        "passed": len(failures) == 0,
        "exit_code": 0 if not failures else failures[0]["exit_code"],
        "files_checked": checked,
        "failures": failures,
    }


WAVE_SPECIALIST_LENSES = {
    "security_iam_pat": {
        "lens": "security_iam_pat",
        "focus": "Verify least-privilege IAM/RBAC, PAT-only Snowflake auth, zero leaked secrets/PII, and strict path/input validation.",
        "triggers": ("auth", "pat", "token", "secret", "iam", "rbac", "oauth", "security", "terraform", "pii", "phi", "permission"),
    },
    "sql_opal_grain": {
        "lens": "sql_opal_grain",
        "focus": "Verify join grain, aggregation keys, NULL/timezone handling, idempotent MERGE/DDL, and OPAL/Snowflake contract safety.",
        "triggers": ("sql", "snowflake", "opal", "observe", "dbt", "merge", "table", "view", "schema", "query", "warehouse"),
    },
    "pr_copilot_convergence": {
        "lens": "pr_copilot_convergence",
        "focus": "Verify GitHub Copilot reviewed HEAD, 100% of reviewThreads/<details>/top-level comments are fixed or rebutted with evidence, and every thread is resolved via GraphQL.",
        "triggers": ("pr", "pull request", "push", "merge", "github", "copilot", "branch"),
    },
    "edge_cases_simplicity": {
        "lens": "edge_cases_simplicity",
        "focus": "Verify boundary conditions, error paths, concurrency/locking, zero over-engineering, and strict zero-comments compliance.",
        "triggers": (),
    },
}


def _resolve_wave_specialist_lenses(prompt_text, domain="default"):
    lower = f"{prompt_text or ''} {domain or ''}".lower()
    selected = []
    for key in ("security_iam_pat", "sql_opal_grain", "pr_copilot_convergence"):
        spec = WAVE_SPECIALIST_LENSES[key]
        if any(tok in lower for tok in spec["triggers"]):
            selected.append({"lens": spec["lens"], "focus": spec["focus"]})
    edge = WAVE_SPECIALIST_LENSES["edge_cases_simplicity"]
    selected.append({"lens": edge["lens"], "focus": edge["focus"]})
    return selected


def _import_swarm_module():
    swarm_src = str(_default_harness_home() / "skills" / "swarm" / "src")
    if swarm_src not in sys.path and Path(swarm_src).is_dir():
        sys.path.insert(0, swarm_src)
    try:
        import swarm as swarm_mod
        return swarm_mod
    except Exception:
        return None


def _normalize_resource_governor_snapshot(parsed: dict, gov_cfg: dict) -> dict:
    swarm_mod = _import_swarm_module()
    if swarm_mod is not None and hasattr(swarm_mod, "normalize_governor_budget"):
        try:
            return swarm_mod.normalize_governor_budget(parsed, config_path=SF_CONFIG_PATH)
        except Exception:
            pass
    default_bands = {"GREEN": 12, "YELLOW": 8, "ORANGE": 4, "RED": 2}
    default_verify = {"GREEN": "diff", "YELLOW": "diff", "ORANGE": "diff", "RED": "targeted"}
    raw_band = str(parsed.get("band") or "GREEN").strip().upper()
    band = raw_band if raw_band in default_bands else "GREEN"
    raw_rec = parsed.get("recommended_streams")
    raw_eff = parsed.get("effective_max_concurrency")
    if isinstance(raw_rec, int) and raw_rec >= 1:
        recommended = int(raw_rec)
    elif isinstance(raw_eff, int) and raw_eff >= 1:
        recommended = int(raw_eff)
    else:
        recommended = default_bands[band]
    effective_max = int(raw_eff) if isinstance(raw_eff, int) and raw_eff >= 1 else recommended
    verify_mode = str(parsed.get("verify_mode") or default_verify[band])
    banner = str(parsed.get("banner") or "").strip() or (
        f"Band={band} | recommended_streams={recommended} | "
        f"effective_max_concurrency={effective_max} | verify_mode={verify_mode}"
    )
    out = dict(parsed)
    out.update(
        {
            "band": band,
            "recommended_streams": recommended,
            "effective_max_concurrency": effective_max,
            "verify_mode": verify_mode,
            "banner": banner,
        }
    )
    return out


def _collect_resource_governor_context(repo_dir: str) -> dict:
    cfg = _load_sf_config_data()
    gov_cfg = cfg.get("resource_governor")
    if not isinstance(gov_cfg, dict) or gov_cfg.get("enabled") is not True:
        return {}
    if Path(SF_GATES_BIN).exists():
        try:
            proc = _run([SF_GATES_BIN, "memory-governor"], cwd=repo_dir, check=False)
            if proc.returncode == 0:
                raw = (proc.stdout or "").strip()
                if raw:
                    parsed = json.loads(raw)
                    if isinstance(parsed, dict):
                        return _normalize_resource_governor_snapshot(parsed, gov_cfg)
        except Exception:
            pass
    swarm_mod = _import_swarm_module()
    if swarm_mod is not None and hasattr(swarm_mod, "resolve_stream_budget"):
        try:
            budget = swarm_mod.resolve_stream_budget(config_path=SF_CONFIG_PATH)
            if isinstance(budget, dict):
                return budget
        except Exception:
            return {}
    return {}


def plan_wave_stream_execution(
    tasks,
    *,
    repo_dir: str,
    board_topic: str = "wave-streams",
    requested_max_concurrency=None,
    precomputed_budget=None,
    include_verifier=False,
) -> dict:
    swarm_mod = _import_swarm_module()
    if swarm_mod is None or not hasattr(swarm_mod, "plan_wave_streams"):
        raise RuntimeError("swarm skill module is unavailable for wave stream planning")
    budget = precomputed_budget
    if budget is None:
        budget = swarm_mod.resolve_stream_budget(
            requested_max=requested_max_concurrency,
            config_path=SF_CONFIG_PATH,
        )
    return swarm_mod.plan_wave_streams(
        tasks,
        board_topic=board_topic,
        requested_max_concurrency=requested_max_concurrency,
        config_path=SF_CONFIG_PATH,
        repo_root=repo_dir,
        include_verifier=include_verifier,
        precomputed_budget=budget,
    )


async def execute_wave_stream_batch(
    tasks,
    *,
    spawn_many_fn,
    collect_fn=None,
    repo_dir: str,
    board_topic: str = "wave-streams",
    requested_max_concurrency=None,
    effort_max_total_spawns=None,
    include_verifier=False,
) -> dict:
    swarm_mod = _import_swarm_module()
    if swarm_mod is None or not hasattr(swarm_mod, "execute_wave_streams"):
        raise RuntimeError("swarm skill module is unavailable for wave stream execution")
    return await swarm_mod.execute_wave_streams(
        tasks,
        spawn_many_fn=spawn_many_fn,
        collect_fn=collect_fn,
        effort_max_total_spawns=effort_max_total_spawns,
        board_topic=board_topic,
        requested_max_concurrency=requested_max_concurrency,
        config_path=SF_CONFIG_PATH,
        repo_root=repo_dir,
        include_verifier=include_verifier,
    )


def render_wave_worker_prompt(
    *,
    user_prompt_verbatim,
    definition_of_done,
    specialist_lenses,
    pr_copilot_convergence,
    resource_context=None,
):
    criteria = definition_of_done.get("criteria", []) if isinstance(definition_of_done, dict) else []
    lens_lines = [f"- {item['lens']}: {item['focus']}" for item in specialist_lenses]
    criteria_lines = [f"- {c}" for c in criteria]
    lines = [
        "User Prompt (Verbatim):",
        str(user_prompt_verbatim),
        "",
        "Locked Definition of Done:",
        *(criteria_lines or ["- (none)"]),
        "",
        "Specialist Lenses:",
        *(lens_lines or ["- edge_cases_simplicity"]),
        "",
        "PR Copilot Convergence Contract:",
        json.dumps(pr_copilot_convergence, sort_keys=True),
    ]
    if isinstance(resource_context, dict) and resource_context:
        lines.extend(
            [
                "",
                "Resource Governor:",
                json.dumps(resource_context, sort_keys=True),
            ]
        )
    return "\n".join(lines)


def render_wave_reviewer_prompt(
    *,
    user_prompt_verbatim,
    definition_of_done,
    specialist_lenses,
    pr_copilot_convergence,
):
    criteria = definition_of_done.get("criteria", []) if isinstance(definition_of_done, dict) else []
    lens_lines = [f"- {item['lens']}: {item['focus']}" for item in specialist_lenses]
    criteria_lines = [f"- {c}" for c in criteria]
    return "\n".join(
        [
            "Independent Read-Only Review Mandate:",
            "Verify every acceptance criterion and specialist lens against the verbatim user prompt.",
            "",
            "User Prompt (Verbatim):",
            str(user_prompt_verbatim),
            "",
            "Locked Definition of Done:",
            *(criteria_lines or ["- (none)"]),
            "",
            "Specialist Lenses:",
            *(lens_lines or ["- edge_cases_simplicity"]),
            "",
            "PR Copilot Convergence Policy:",
            json.dumps(pr_copilot_convergence, sort_keys=True),
        ]
    )


def init_wave(inputs):
    repo_dir = inputs["repo_dir"]
    plan_dir = inputs.get("plan_dir", "")
    domain = inputs.get("domain", "default")
    base_ref = inputs.get("base_ref", "HEAD")
    task_brief = inputs["task_brief"]
    user_prompt_verbatim = inputs.get("user_prompt_verbatim")
    if not isinstance(user_prompt_verbatim, str) or not user_prompt_verbatim:
        user_prompt_verbatim = task_brief
    requested_tier = inputs.get("tier", "auto")
    pinned_base_sha = _resolve_pinned_base_sha(repo_dir, base_ref)
    wave_id = uuid.uuid4().hex[:8]
    digest = hashlib.sha256(f"{repo_dir}|{plan_dir}|{task_brief}".encode()).hexdigest()[:12]
    tmp_root = Path(tempfile.gettempdir()) if os.name == "nt" else Path("/tmp")
    artifact_dir = (
        str(Path(plan_dir) / "artifacts" / f"wave-{wave_id}")
        if plan_dir
        else str(tmp_root / f"sf-wave-{digest}-{wave_id}")
    )
    _safe_mkdir(artifact_dir)
    (fast_model, fast_thinking), (complex_model, complex_thinking) = _resolve_executor_tiers()
    selected_tier, executor_model, executor_thinking = _classify_wave_tier(
        task_brief, domain=domain, plan_dir=plan_dir, requested_tier=requested_tier
    )
    configured_model, configured_thinking, max_reworks = _resolve_reviewer(domain)
    compiled_roles = _load_compiled_roles()
    _assert_compiled_executor_matches("fast_executor", fast_model, fast_thinking, compiled_roles)
    _assert_compiled_executor_matches("executor", complex_model, complex_thinking, compiled_roles)
    active_role = _active_reviewer_role_name(configured_model, configured_thinking, compiled_roles)
    compiled_role_cfg = compiled_roles[active_role]
    compiled_reviewer_model = str(compiled_role_cfg["model"])
    compiled_reviewer_thinking = str(compiled_role_cfg["thinking"])

    _atomic_write_json(Path(artifact_dir) / "pinned_roles.json", compiled_roles)
    cfg_path = _sf_config_path()
    if _safe_is_file(cfg_path):
        _safe_copy2(cfg_path, Path(artifact_dir) / "pinned_sf_config.toml")

    expected_plan_generation = ""
    expected_plan_scope_hash = ""
    definition_of_done = {}
    if plan_dir:
        ver_path = Path(plan_dir) / "VERIFICATION.json"
        if not _safe_is_file(ver_path):
            raise ValueError("attached plan_dir is missing VERIFICATION.json")
        existing_ver = _read_json(ver_path)
        if not isinstance(existing_ver, dict):
            raise ValueError("attached plan_dir has invalid VERIFICATION.json")
        expected_plan_generation = str(existing_ver.get("plan_generation", "") or "").strip()
        expected_plan_scope_hash = str(existing_ver.get("plan_scope_hash", "") or "").strip()
        if not expected_plan_generation or not expected_plan_scope_hash:
            raise ValueError(
                "attached plan_dir VERIFICATION.json lacks required plan_generation or plan_scope_hash"
            )
        raw_dod = existing_ver.get("definition_of_done")
        if not isinstance(raw_dod, dict):
            raise ValueError(
                "attached plan_dir VERIFICATION.json is missing required definition_of_done object; lock concrete DoD criteria first via workflow --action lock-dod"
            )
        dod_status = str(raw_dod.get("status", "")).strip()
        dod_criteria = raw_dod.get("criteria")
        heading_re = re.compile(
            r"^\s*(?:definition\s+of\s+done|dod|done\s+when|acceptance\s+criteria)\s*[:\-]\s*",
            re.IGNORECASE,
        )
        placeholder_re = re.compile(
            r"^(?:refine\s+goal\s*\(|deliver\s+concrete,\s+testable\s+outcome\s+for:)",
            re.IGNORECASE,
        )
        vague_re = re.compile(
            r"(?:\b(?:make\s+(?:it|things|this)\s+(?:better|good|clean|fast|faster|nice|nicer|smoother|work)|"
            r"clean\s+(?:it|things|this)\s+up|fix\s+(?:things|stuff|loops|issues)|"
            r"improve\s+(?:it|performance|things|quality|ux)|whatever\s+makes\s+sense|as\s+needed|tbd|vague|not\s+sure|"
            r"something\s+good|figure\s+it\s+out|feel\s+smoother|more\s+intuitive|(?:a\s+)?nicer\s+\w+)\b)",
            re.IGNORECASE,
        )
        concrete_re = re.compile(
            r"(?:\b(?:pytest|unittest|test_\w+|sf-gates\s+(?:zero-comments|pii-phi|static-suite|sql-contract|opal-contract|harness-audit|preflight)|"
            r"zero-comments|pii-phi|static-suite|sql-contract|opal-contract)\b"
            r"|\bexit\s+code\s*\d+\b"
            r"|\b\d+\s+(?:comments|errors|findings|failures|violations|tests|passed|bytes|ms|s)\b"
            r"|\bhttp\s+\d{3}\b"
            r"|\bstatus\s*=\s*\S+"
            r"|\b(?:returns?|raises?|rejects?|forbids?|blocks?|accepts?|emits?|writes?|persists?|asserts?|updates?|enforces?|validates?)\s+\S+)"
            r"|\bmust\s+(?:pass|return|raise|reject|forbid|block|emit|write|persist|include|exclude|remain|stay|complete|validate|enforce)\s+\S+",
            re.IGNORECASE,
        )
        clean_items = (
            [heading_re.sub("", str(c).strip()).strip(" .;:-") for c in dod_criteria if str(c).strip()]
            if isinstance(dod_criteria, list)
            else []
        )
        has_valid_criteria = bool(clean_items) and all(
            len(c) >= 10
            and len(c.split()) >= 2
            and not placeholder_re.search(c)
            and not vague_re.search(c)
            and concrete_re.search(c) is not None
            for c in clean_items
        )
        if dod_status != "locked" or not has_valid_criteria:
            raise ValueError(
                f"attached plan_dir VERIFICATION.json requires a locked definition_of_done with concrete criteria (got status={dod_status!r}); lock concrete DoD criteria first via workflow --action lock-dod"
            )
        definition_of_done = raw_dod
    else:
        raw_input_dod = inputs.get("definition_of_done")
        if isinstance(raw_input_dod, str) and raw_input_dod.strip():
            stripped_dod = raw_input_dod.strip()
            if stripped_dod.startswith("{"):
                try:
                    raw_input_dod = json.loads(stripped_dod)
                except json.JSONDecodeError as exc:
                    raise ValueError(f"definition_of_done JSON is invalid: {exc}") from exc
            else:
                raw_input_dod = {"status": "locked", "criteria": [line.strip() for line in stripped_dod.splitlines() if line.strip()]}
        if raw_input_dod not in (None, "", {}):
            if not isinstance(raw_input_dod, dict):
                raise ValueError("definition_of_done must be a locked object with concrete criteria")
            dod_status = str(raw_input_dod.get("status", "")).strip()
            dod_criteria = raw_input_dod.get("criteria")
            heading_re = re.compile(
                r"^\s*(?:definition\s+of\s+done|dod|done\s+when|acceptance\s+criteria)\s*[:\-]\s*",
                re.IGNORECASE,
            )
            placeholder_re = re.compile(
                r"^(?:refine\s+goal\s*\(|deliver\s+concrete,\s+testable\s+outcome\s+for:)",
                re.IGNORECASE,
            )
            vague_re = re.compile(
                r"(?:\b(?:make\s+(?:it|things|this)\s+(?:better|good|clean|fast|faster|nice|nicer|smoother|work)|"
                r"clean\s+(?:it|things|this)\s+up|fix\s+(?:things|stuff|loops|issues)|"
                r"improve\s+(?:it|performance|things|quality|ux)|whatever\s+makes\s+sense|as\s+needed|tbd|vague|not\s+sure|"
                r"something\s+good|figure\s+it\s+out|feel\s+smoother|more\s+intuitive|(?:a\s+)?nicer\s+\w+)\b)",
                re.IGNORECASE,
            )
            concrete_re = re.compile(
                r"(?:\b(?:pytest|unittest|test_\w+|sf-gates\s+(?:zero-comments|pii-phi|static-suite|sql-contract|opal-contract|harness-audit|preflight)|"
                r"zero-comments|pii-phi|static-suite|sql-contract|opal-contract)\b"
                r"|\bexit\s+code\s*\d+\b"
                r"|\b\d+\s+(?:comments|errors|findings|failures|violations|tests|passed|bytes|ms|s)\b"
                r"|\bhttp\s+\d{3}\b"
                r"|\bstatus\s*=\s*\S+"
                r"|\b(?:returns?|raises?|rejects?|forbids?|blocks?|accepts?|emits?|writes?|persists?|asserts?|updates?|enforces?|validates?)\s+\S+)"
                r"|\bmust\s+(?:pass|return|raise|reject|forbid|block|emit|write|persist|include|exclude|remain|stay|complete|validate|enforce)\s+\S+",
                re.IGNORECASE,
            )
            clean_items = (
                [heading_re.sub("", str(c).strip()).strip(" .;:-") for c in dod_criteria if str(c).strip()]
                if isinstance(dod_criteria, list)
                else []
            )
            has_valid_criteria = bool(clean_items) and all(
                len(c) >= 10
                and len(c.split()) >= 2
                and not placeholder_re.search(c)
                and not vague_re.search(c)
                and concrete_re.search(c) is not None
                for c in clean_items
            )
            if dod_status != "locked" or not has_valid_criteria:
                raise ValueError(
                    f"explicit definition_of_done requires status='locked' with concrete criteria (got status={dod_status!r})"
                )
            definition_of_done = dict(raw_input_dod)
        if not definition_of_done:
            definition_of_done = {
                "status": "locked",
                "source": "wave_default",
                "criteria": [
                    f"Implement bounded wave task cleanly: {task_brief.strip()}",
                    "sf-gates zero-comments reports 0 violations",
                    "sf-gates pii-phi reports 0 violations",
                    "sf-gates static-suite passes with exit code 0",
                ],
                "verification_commands": [
                    "sf-gates zero-comments",
                    "sf-gates pii-phi",
                    "sf-gates static-suite",
                ],
            }
    cfg_data = _load_sf_config_data()
    pr_copilot_raw = cfg_data.get("pr_copilot_convergence", {})
    pr_copilot_convergence = (
        dict(pr_copilot_raw)
        if isinstance(pr_copilot_raw, dict) and pr_copilot_raw
        else {
            "enabled": True,
            "mandatory_on_every_push": True,
            "require_copilot_review_on_head": True,
            "require_zero_unresolved_threads": True,
            "inspect_details_blocks": True,
            "inspect_top_level_comments": True,
            "resolve_threads_via_graphql": True,
            "re_request_copilot_after_push": True,
            "forbid_pausing_mid_loop": True,
        }
    )
    specialist_lenses = _resolve_wave_specialist_lenses(user_prompt_verbatim, domain)
    resource_context = _collect_resource_governor_context(repo_dir)
    resource_band = str(resource_context.get("band") or "").strip() if isinstance(resource_context, dict) else ""
    stream_budget = (
        int(resource_context["recommended_streams"])
        if isinstance(resource_context, dict) and isinstance(resource_context.get("recommended_streams"), int)
        else None
    )
    verify_mode = str(resource_context.get("verify_mode") or "").strip() if isinstance(resource_context, dict) else ""
    wave_stream_plan = None
    try:
        wave_stream_plan = plan_wave_stream_execution(
            [
                {
                    "name": f"wave-{wave_id[:8]}",
                    "brief": task_brief or user_prompt_verbatim or "Implement wave",
                    "owned_paths": [repo_dir],
                }
            ],
            repo_dir=repo_dir,
            board_topic=f"wave-{wave_id[:8]}",
            precomputed_budget=resource_context if resource_context else None,
            include_verifier=False,
        )
        if stream_budget is None and isinstance(wave_stream_plan, dict):
            planned_max = wave_stream_plan.get("max_concurrency")
            if isinstance(planned_max, int) and planned_max > 0:
                stream_budget = planned_max
    except Exception:
        wave_stream_plan = None
    worker_prompt_context = render_wave_worker_prompt(
        user_prompt_verbatim=user_prompt_verbatim,
        definition_of_done=definition_of_done,
        specialist_lenses=specialist_lenses,
        pr_copilot_convergence=pr_copilot_convergence,
        resource_context=resource_context if resource_context else None,
    )
    reviewer_prompt_context = render_wave_reviewer_prompt(
        user_prompt_verbatim=user_prompt_verbatim,
        definition_of_done=definition_of_done,
        specialist_lenses=specialist_lenses,
        pr_copilot_convergence=pr_copilot_convergence,
    )
    role_bundle = {
        "user_prompt_verbatim": user_prompt_verbatim,
        "definition_of_done": definition_of_done,
        "specialist_lenses": specialist_lenses,
        "pr_copilot_convergence": pr_copilot_convergence,
    }
    feature_map_path = _match_feature_map(repo_dir, domain)
    state_file = str(Path(artifact_dir) / "wave_state.json")
    _atomic_write_json(
        state_file,
        {
            "wave_id": wave_id,
            "repo_dir": repo_dir,
            "plan_dir": plan_dir,
            "expected_plan_generation": expected_plan_generation,
            "expected_plan_scope_hash": expected_plan_scope_hash,
            "domain": domain,
            "base_ref": base_ref,
            "pinned_base_sha": pinned_base_sha,
            "selected_tier": selected_tier,
            "executor_model": executor_model,
            "executor_thinking": executor_thinking,
            "feature_map_path": feature_map_path,
            "attempt_count": 0,
            "rework_round": 0,
            "max_reworks": max_reworks,
            "configured_reviewer_model": configured_model,
            "configured_reviewer_thinking": configured_thinking,
            "active_reviewer_role": active_role,
            "compiled_reviewer_model": compiled_reviewer_model,
            "compiled_reviewer_thinking": compiled_reviewer_thinking,
            "reviewer_model": compiled_reviewer_model,
            "reviewer_thinking": compiled_reviewer_thinking,
            "resolved_roles": compiled_roles,
            "user_prompt_verbatim": _redact_artifact_text(user_prompt_verbatim),
            "definition_of_done": definition_of_done,
            "specialist_lenses": specialist_lenses,
            "pr_copilot_convergence": pr_copilot_convergence,
            "worker_prompt_context": worker_prompt_context,
            "reviewer_prompt_context": reviewer_prompt_context,
            "role_bundle": role_bundle,
            "resource_band": resource_band,
            "stream_budget": stream_budget,
            "verify_mode": verify_mode,
            "wave_stream_plan": (
                {
                    "max_concurrency": wave_stream_plan.get("max_concurrency"),
                    "board_topic": f"wave-{wave_id[:8]}",
                    "spec_count": len(wave_stream_plan.get("specs") or ()),
                }
                if isinstance(wave_stream_plan, dict)
                else None
            ),
        },
    )
    return {
        "ctx": {
            "wave_id": wave_id,
            "artifact_dir": artifact_dir,
            "state_file": state_file,
            "selected_tier": selected_tier,
            "executor_model": executor_model,
            "executor_thinking": executor_thinking,
            "reviewer_model": compiled_reviewer_model,
            "reviewer_thinking": compiled_reviewer_thinking,
            "compiled_reviewer_model": compiled_reviewer_model,
            "compiled_reviewer_thinking": compiled_reviewer_thinking,
            "pinned_base_sha": pinned_base_sha,
            "feature_map_path": feature_map_path,
            "rework_round": 0,
            "max_reworks": max_reworks,
            "user_prompt_verbatim": user_prompt_verbatim,
            "specialist_lenses": json.dumps(specialist_lenses, sort_keys=True),
            "pr_copilot_convergence": json.dumps(pr_copilot_convergence, sort_keys=True),
            "worker_prompt_context": worker_prompt_context,
            "reviewer_prompt_context": reviewer_prompt_context,
            "role_bundle": role_bundle,
        }
    }

def _select_contract_files(changed_files, deleted_files, repo_dir, ext):
    selected = []
    unverifiable = []
    for rel in changed_files:
        if not str(rel).lower().endswith(ext):
            continue
        if rel in deleted_files:
            continue
        candidate = Path(repo_dir) / rel
        try:
            st = os.lstat(candidate)
        except OSError:
            unverifiable.append(rel)
            continue
        if not stat.S_ISREG(st.st_mode):
            unverifiable.append(rel)
            continue
        selected.append(rel)
    if unverifiable:
        raise ValueError(f"unverifiable non-deleted {ext} contract path(s) (count={len(unverifiable)})")
    return selected


def run_deterministic_gates(inputs):
    ctx = inputs["ctx"]
    repo_dir = inputs["repo_dir"]
    base_ref = inputs.get("base_ref", "HEAD")
    domain = inputs.get("domain", "default")
    has_impl = inputs.get("impl_summary") is not None
    has_fast = inputs.get("fast_summary") is not None
    impl_summary = inputs.get("impl_summary") if has_impl else (inputs.get("fast_summary") or "")
    artifact_dir = ctx["artifact_dir"]
    state_file = ctx["state_file"]
    diag_file = str(Path(artifact_dir) / "wave_gates.json")
    review_bundle_file = str(Path(artifact_dir) / "review_bundle.json")

    state = _read_json(state_file)
    _verify_pinned_roles(state, artifact_dir)
    pinned_base_sha = str(state.get("pinned_base_sha") or ctx.get("pinned_base_sha") or base_ref)
    attempt_count = _require_int_field(state.get("attempt_count", 0), "attempt_count", min_value=0) + 1
    max_reworks = _require_int_field(state.get("max_reworks", DEFAULT_MAX_REWORKS), "max_reworks", min_value=0)
    rework_round = max(0, attempt_count - 1)
    wave_id = str(state.get("wave_id", "")).strip()

    resolved_roles = state.get("resolved_roles") if isinstance(state.get("resolved_roles"), dict) else _load_compiled_roles()
    if has_fast and not has_impl and attempt_count == 1 and str(state.get("selected_tier", "")).strip() == "fast":
        active_exec_role = "fast_executor"
        expected_exec_state = "implement-wave-fast"
        emitted_exec_port = "impl_summary"
        emitted_exec_val = inputs.get("fast_summary")
    else:
        active_exec_role = "executor"
        expected_exec_state = "implement-wave"
        emitted_exec_port = "impl_summary"
        emitted_exec_val = inputs.get("impl_summary") if has_impl else inputs.get("fast_summary")
    exec_cfg = resolved_roles.get(active_exec_role) if isinstance(resolved_roles.get(active_exec_role), dict) else {}
    exec_model = str(exec_cfg.get("model") or state.get("executor_model") or "").strip()
    exec_thinking = str(exec_cfg.get("thinking") or state.get("executor_thinking") or "").strip()
    if attempt_count == 1:
        exec_expected_inputs = {"ctx": {"wave_id": wave_id}, "gate": None}
    else:
        prior_gate_id = str(state.get("prior_gate_attempt_id") or state.get("last_gate_attempt_id") or "").strip()
        if not prior_gate_id:
            raise RuntimeError("settled child identity verification failed: missing prior_gate_attempt_id for rework attempt")
        exec_expected_inputs = {"ctx": {"wave_id": wave_id}, "gate": {"gate_attempt_id": prior_gate_id}}
    _verify_settled_child_identity(
        exec_model,
        exec_thinking,
        emitted_exec_port,
        emitted_exec_val,
        expected_state_id=expected_exec_state,
        expected_inputs=exec_expected_inputs,
        wave_id=wave_id,
        state_file=state_file,
        artifact_dir=artifact_dir,
    )

    state["attempt_count"] = attempt_count
    state["rework_round"] = rework_round
    state["active_executor_role"] = active_exec_role

    (
        changed_files,
        bounded_diff,
        diff_truncated,
        requires_direct_inspection,
        deleted_files,
        binary_files,
        files_requiring_direct,
    ) = _changed_files_and_diff(repo_dir, pinned_base_sha)
    head_ref = _compute_head_ref(
        repo_dir, pinned_base_sha, changed_files=changed_files, deleted_files=deleted_files
    )
    feature_map_path = _match_feature_map(repo_dir, domain, changed_files)

    gate_results = {}
    all_passed = True
    if Path(SF_GATES_BIN).exists():
        sf_cfg = _load_sf_config_data()
        arch_cfg = sf_cfg.get("architecture_boundaries")
        doc_cfg = sf_cfg.get("doc_sprawl")
        has_arch_targets = any(
            str(f).lower().endswith((".py", ".js", ".jsx", ".ts", ".tsx", ".go"))
            for f in changed_files
            if f not in deleted_files
        ) or (Path(repo_dir) / ".sf-arch.toml").is_file()
        has_doc_targets = any(
            str(f).lower().endswith(".md")
            for f in changed_files
            if f not in deleted_files
        )
        verify_diff_cfg = sf_cfg.get("verify_diff")
        resource_band = str(state.get("resource_band") or "").strip()
        stream_budget = state.get("stream_budget")
        verify_mode = str(state.get("verify_mode") or "").strip()
        has_py_targets = any(
            str(f).lower().endswith(".py")
            for f in changed_files
            if f not in deleted_files
        )
        wave_gates = ["pii-phi", "zero-comments", "static-suite"]
        if isinstance(arch_cfg, dict) and arch_cfg.get("enabled_in_waves") is True and has_arch_targets:
            wave_gates.append("arch-boundaries")
        if (
            (isinstance(doc_cfg, dict) and doc_cfg.get("enabled_in_waves") is True)
            or (isinstance(arch_cfg, dict) and arch_cfg.get("enabled_in_waves") is True)
        ) and has_doc_targets:
            wave_gates.append("doc-sprawl")
        if (
            verify_mode in ("diff", "minimal")
            and has_py_targets
            and isinstance(verify_diff_cfg, dict)
            and verify_diff_cfg.get("enabled") is True
        ):
            wave_gates.append("verify-diff")
        for gate_name in wave_gates:
            gate_cmd = [
                SF_GATES_BIN,
                gate_name,
                "--repo-dir",
                repo_dir,
            ]
            if gate_name in ("doc-sprawl", "verify-diff") and pinned_base_sha:
                gate_cmd.extend(["--base-ref", pinned_base_sha])
            proc = _run(
                gate_cmd,
                cwd=repo_dir,
                check=False,
            )
            passed = proc.returncode == 0
            raw_stdout = proc.stdout.strip()
            gate_results[gate_name] = {
                "passed": passed,
                "exit_code": proc.returncode,
                "stdout": raw_stdout if gate_name == "pii-phi" else raw_stdout[:1200],
                "stderr": proc.stderr.strip()[:600],
            }
            if not passed:
                all_passed = False

        sql_files = _select_contract_files(changed_files, deleted_files, repo_dir, ".sql")
        sql_res = _run_domain_contract_gate("sql-contract", sql_files, repo_dir)
        if sql_res is not None:
            gate_results["sql-contract"] = sql_res
            if not sql_res["passed"]:
                all_passed = False

        opal_files = _select_contract_files(changed_files, deleted_files, repo_dir, ".opal")
        opal_res = _run_domain_contract_gate("opal-contract", opal_files, repo_dir)
        if opal_res is not None:
            gate_results["opal-contract"] = opal_res
            if not opal_res["passed"]:
                all_passed = False
    else:
        resource_band = str(state.get("resource_band") or "").strip()
        stream_budget = state.get("stream_budget")
        verify_mode = str(state.get("verify_mode") or "").strip()
        all_passed = False
        gate_results["sf-gates"] = {
            "passed": False,
            "exit_code": 127,
            "stderr": f"missing {SF_GATES_BIN}",
        }

    pii_failed = gate_results.get("pii-phi", {}).get("passed") is False
    diff_pii_hit = False if pii_failed else _scan_text_for_pii(bounded_diff, artifact_dir=artifact_dir)
    summary_source = str(impl_summary)
    summary_pii_hit = False if pii_failed else _scan_text_for_pii(summary_source, artifact_dir=artifact_dir)
    persisted_gates, gates_pii_hit = _screen_gate_results_for_pii(
        gate_results, artifact_dir=artifact_dir, force_redacted=pii_failed
    )
    any_pii_redacted = pii_failed or diff_pii_hit or summary_pii_hit or gates_pii_hit
    diff_redacted = bool(pii_failed or diff_pii_hit)
    persisted_diff = PII_REDACTED_MESSAGE if diff_redacted else bounded_diff
    persisted_summary = PII_REDACTED_MESSAGE if (pii_failed or summary_pii_hit) else summary_source
    if diff_redacted:
        merged_direct = list(files_requiring_direct)
        for p in list(changed_files) + sorted(deleted_files):
            if p and p not in merged_direct:
                merged_direct.append(p)
        files_requiring_direct = merged_direct

    executed_gates = sorted(gate_results.keys())
    gate_sig_payload = json.dumps(
        {
            "wave_id": wave_id,
            "attempt_count": attempt_count,
            "head_ref": head_ref,
            "gates": {k: bool(gate_results[k].get("passed")) for k in executed_gates},
        },
        sort_keys=True,
    )
    gate_digest_short = hashlib.sha256(gate_sig_payload.encode("utf-8")).hexdigest()[:12]
    gate_attempt_id = f"{wave_id}:a{attempt_count}:{head_ref[:16]}:{gate_digest_short}"
    checkpoint_digest = _compute_wave_checkpoint_digest(
        wave_id, attempt_count, head_ref, pinned_base_sha, gate_attempt_id, executed_gates, persisted_gates
    )

    state["feature_map_path"] = feature_map_path
    state["head_ref"] = head_ref
    state["pinned_base_sha"] = pinned_base_sha
    state["prior_gate_attempt_id"] = gate_attempt_id
    state["gate_attempt_id"] = gate_attempt_id
    state["last_gate_attempt_id"] = gate_attempt_id
    state["last_gate_digest"] = checkpoint_digest
    state["executed_gates"] = executed_gates
    state["deleted_files"] = sorted(deleted_files)
    state["resource_band"] = resource_band
    state["stream_budget"] = stream_budget
    state["verify_mode"] = verify_mode
    configured_model = state.get("configured_reviewer_model") or ctx.get("reviewer_model", DEFAULT_REVIEWER_MODEL)
    configured_thinking = state.get("configured_reviewer_thinking") or ctx.get("reviewer_thinking", DEFAULT_REVIEWER_THINKING)
    frozen_roles = state.get("resolved_roles") if isinstance(state.get("resolved_roles"), dict) else _load_compiled_roles()
    active_role = _active_reviewer_role_name(configured_model, configured_thinking, frozen_roles)
    active_role_cfg = frozen_roles.get(active_role) if isinstance(frozen_roles.get(active_role), dict) else {}
    expected_rev_model = str(active_role_cfg.get("model") or configured_model).strip()
    expected_rev_thinking = str(active_role_cfg.get("thinking") or configured_thinking).strip()
    _atomic_write_json(state_file, state)
    _atomic_write_json(
        diag_file,
        {
            "wave_id": wave_id,
            "head_ref": head_ref,
            "pinned_base_sha": pinned_base_sha,
            "attempt_count": attempt_count,
            "gate_attempt_id": gate_attempt_id,
            "checkpoint_digest": checkpoint_digest,
            "executed_gates": executed_gates,
            "rework_round": rework_round,
            "max_reworks": max_reworks,
            "changed_files": changed_files,
            "deleted_files": sorted(deleted_files),
            "binary_files": binary_files,
            "requires_direct_inspection": bool(requires_direct_inspection or diff_pii_hit or files_requiring_direct),
            "files_requiring_direct_inspection": files_requiring_direct,
            "pii_redacted": any_pii_redacted,
            "resource_band": resource_band,
            "stream_budget": stream_budget,
            "verify_mode": verify_mode,
            "gates": persisted_gates,
        },
    )
    _atomic_write_json(
        review_bundle_file,
        {
            "wave_id": wave_id,
            "attempt_count": attempt_count,
            "gate_attempt_id": gate_attempt_id,
            "checkpoint_digest": checkpoint_digest,
            "executed_gates": executed_gates,
            "head_ref": head_ref,
            "base_ref": base_ref,
            "pinned_base_sha": pinned_base_sha,
            "changed_files": changed_files,
            "deleted_files": sorted(deleted_files),
            "binary_files": binary_files,
            "bounded_diff": persisted_diff,
            "diff_truncated": diff_truncated,
            "requires_direct_inspection": bool(requires_direct_inspection or diff_pii_hit or files_requiring_direct),
            "files_requiring_direct_inspection": files_requiring_direct,
            "pii_redacted": any_pii_redacted,
            "gates": persisted_gates,
            "feature_map_path": feature_map_path,
            "impl_summary": persisted_summary,
            "expected_reviewer_model": expected_rev_model,
            "expected_reviewer_thinking": expected_rev_thinking,
            "user_prompt_verbatim": _redact_artifact_text(state.get("user_prompt_verbatim", "")),
            "definition_of_done": state.get("definition_of_done", {}) if isinstance(state.get("definition_of_done"), dict) else {},
            "specialist_lenses": state.get("specialist_lenses", []) if isinstance(state.get("specialist_lenses"), list) else [],
            "pr_copilot_convergence": state.get("pr_copilot_convergence", {}) if isinstance(state.get("pr_copilot_convergence"), dict) else {},
            "reviewer_prompt_context": state.get("reviewer_prompt_context", ""),
        },
    )
    if all_passed:
        status = REVIEWER_ROLE_TO_GATE_STATUS[active_role]
        summary = f"gates passed ({', '.join(gate_results.keys())}; attempt {attempt_count}, rework {rework_round}/{max_reworks})"
    else:
        failed_names = [k for k, v in gate_results.items() if not v.get("passed")]
        if rework_round >= max_reworks:
            status = "exhausted"
            summary = f"gates failed ({', '.join(failed_names)}) and rework budget exhausted ({rework_round}/{max_reworks})"
        else:
            status = "fail"
            summary = f"failed gates: {', '.join(failed_names)} (rework {rework_round}/{max_reworks})"

    return {
        "result": {
            "status": status,
            "diag_file": diag_file,
            "review_bundle_file": review_bundle_file,
            "wave_id": wave_id,
            "attempt_count": attempt_count,
            "head_ref": head_ref,
            "gate_attempt_id": gate_attempt_id,
            "checkpoint_digest": checkpoint_digest,
            "rework_round": rework_round,
            "max_reworks": max_reworks,
            "summary": summary,
        }
    }



def _build_sf_gates_schema(gate_diag, diag_file):
    gates_map = gate_diag.get("gates", {})
    key_map = {
        "zero_comments": "zero-comments",
        "pii_phi": "pii-phi",
        "static_suite": "static-suite",
        "sql_contract": "sql-contract",
        "opal_contract": "opal-contract",
    }
    schema_gates = {}
    for schema_key, cli_name in key_map.items():
        if cli_name in gates_map:
            passed = bool(gates_map[cli_name].get("passed"))
            schema_gates[schema_key] = {
                "status": "passed" if passed else "failed",
                "artifact": diag_file,
            }
        else:
            schema_gates[schema_key] = {"status": "not_run", "artifact": ""}
    return schema_gates


VALID_FINDING_SEVERITIES = frozenset({"blocking", "major", "minor", "info", "nit"})


def _validate_findings_schema(findings):
    if not isinstance(findings, list):
        return False, "findings must be a list"
    for idx, item in enumerate(findings):
        if not isinstance(item, dict):
            return False, f"findings[{idx}] must be an object"
        sev = item.get("severity")
        if not isinstance(sev, str) or sev.strip().lower() not in VALID_FINDING_SEVERITIES:
            return False, f"findings[{idx}] has invalid severity"
        msg = item.get("message") or item.get("title")
        if not isinstance(msg, str) or not msg.strip():
            return False, f"findings[{idx}] missing non-empty message or title"
    return True, "ok"


def _has_adverse_findings(findings):
    ok, _ = _validate_findings_schema(findings)
    if not ok:
        return True
    for item in findings:
        sev = str(item.get("severity", "")).strip().lower()
        if sev in ("blocking", "major"):
            return True
    return False


def _select_active_wave_verdict(inputs, active_role):
    port_names = ("verdict", "sql_verdict", "strict_verdict", "ui_verdict")
    present = [(name, inputs.get(name)) for name in port_names if inputs.get(name) is not None]
    if not present:
        raise RuntimeError("cannot finalize wave: missing active review verdict port")
    if len(present) > 1:
        raise RuntimeError("cannot finalize wave: contradictory review verdict ports supplied")
    port_name, active_verdict = present[0]
    expected_port = REVIEWER_ROLE_TO_VERDICT_PORT.get(active_role, "verdict")
    if active_role and port_name != expected_port:
        raise RuntimeError(
            f"cannot finalize wave: verdict came from port {port_name!r}, expected {expected_port!r}"
        )
    if not isinstance(active_verdict, dict):
        raise RuntimeError("cannot finalize wave: active review verdict port must be a mapping")
    return active_verdict


def finalize_wave(inputs):
    ctx = inputs["ctx"]
    gate = inputs["gate"]
    repo_dir = inputs.get("repo_dir", "")
    base_ref = inputs.get("base_ref", "HEAD")
    plan_dir = inputs.get("plan_dir", "")
    state_file = ctx.get("state_file", "")
    state = _read_json(state_file)
    artifact_dir = Path(ctx["artifact_dir"]).resolve()
    _verify_pinned_roles(state, artifact_dir)

    gate_status = str(gate.get("status", "")).strip()
    if gate_status not in ("pass", "pass_sql", "pass_strict", "pass_ui"):
        raise RuntimeError("cannot finalize wave: gate status is not a passing status")

    active_role = str(state.get("active_reviewer_role", "")).strip()
    if not active_role or REVIEWER_ROLE_TO_GATE_STATUS.get(active_role) != gate_status:
        raise RuntimeError("cannot finalize wave: gate status disagrees with active reviewer role")

    active_verdict = _select_active_wave_verdict(inputs, active_role)
    port_decision = str(active_verdict.get("decision", "")).strip().lower()
    if port_decision != "approve":
        raise RuntimeError("cannot finalize wave: active review port decision is not 'approve'")

    diag_path = Path(gate.get("diag_file", "")).resolve()
    expected_diag_path = (artifact_dir / "wave_gates.json").resolve()
    if diag_path != expected_diag_path:
        raise RuntimeError("cannot finalize wave: diag_file does not match designated wave_gates.json")
    findings_path = Path(active_verdict.get("findings_file", "")).resolve()
    expected_findings_path = (artifact_dir / "wave_review_verdict.json").resolve()
    if findings_path != expected_findings_path:
        raise RuntimeError("cannot finalize wave: findings_file does not match designated wave_review_verdict.json")
    if not diag_path.is_file():
        raise RuntimeError("cannot finalize wave: missing gate diagnostic file")
    if not findings_path.is_file():
        raise RuntimeError("cannot finalize wave: missing review verdict file")

    gate_diag = _read_json(diag_path)
    review_payload = _read_json(findings_path)
    if not isinstance(gate_diag, dict):
        raise RuntimeError("cannot finalize wave: invalid gate diagnostic payload")
    if not isinstance(review_payload, dict):
        raise RuntimeError("cannot finalize wave: invalid review verdict payload")

    expected_wave_id = str(state.get("wave_id", "")).strip()
    expected_attempt = state.get("attempt_count")
    expected_gate_attempt_id = str(state.get("last_gate_attempt_id") or state.get("gate_attempt_id") or "").strip()
    expected_checkpoint_digest = str(state.get("last_gate_digest") or "").strip()
    if not expected_wave_id:
        raise RuntimeError("cannot finalize wave: wave_state missing wave_id")
    if isinstance(expected_attempt, bool) or not isinstance(expected_attempt, int) or expected_attempt < 1:
        raise RuntimeError("cannot finalize wave: wave_state invalid attempt_count")
    if not expected_gate_attempt_id:
        raise RuntimeError("cannot finalize wave: wave_state missing gate_attempt_id")
    if not expected_checkpoint_digest:
        raise RuntimeError("cannot finalize wave: wave_state missing last_gate_digest")

    state_head = str(state.get("head_ref", "")).strip()
    if not state_head:
        raise RuntimeError("cannot finalize wave: wave_state missing required head_ref")
    expected_head = str(gate.get("head_ref", "")).strip()
    diag_head = str(gate_diag.get("head_ref", "")).strip()
    if not expected_head or diag_head != expected_head or state_head != expected_head:
        raise RuntimeError("cannot finalize wave: head_ref mismatch between gate, diag, and state")
    if str(gate.get("wave_id") or "").strip() != expected_wave_id:
        raise RuntimeError("cannot finalize wave: gate port wave_id mismatch with state")
    if gate.get("attempt_count") != expected_attempt:
        raise RuntimeError("cannot finalize wave: gate port attempt_count mismatch with state")
    if str(gate.get("checkpoint_digest") or "").strip() != expected_checkpoint_digest:
        raise RuntimeError("cannot finalize wave: gate port checkpoint_digest mismatch with state")
    if gate_diag.get("attempt_count") != expected_attempt:
        raise RuntimeError("cannot finalize wave: gate diagnostic attempt_count mismatch with state")
    if str(gate_diag.get("wave_id") or "").strip() != expected_wave_id:
        raise RuntimeError("cannot finalize wave: gate diagnostic wave_id mismatch with state")
    if str(gate_diag.get("gate_attempt_id") or "").strip() != expected_gate_attempt_id:
        raise RuntimeError("cannot finalize wave: gate diagnostic gate_attempt_id mismatch with state")
    if str(gate.get("gate_attempt_id") or "").strip() != expected_gate_attempt_id:
        raise RuntimeError("cannot finalize wave: gate port gate_attempt_id mismatch")

    if str(active_verdict.get("wave_id") or "").strip() != expected_wave_id:
        raise RuntimeError("cannot finalize wave: verdict port wave_id mismatch with state")
    if active_verdict.get("attempt_count") != expected_attempt:
        raise RuntimeError("cannot finalize wave: verdict port attempt_count mismatch with state")
    port_gate_attempt_id = str(active_verdict.get("gate_attempt_id") or "").strip()
    payload_gate_attempt_id = str(review_payload.get("gate_attempt_id") or "").strip()
    if port_gate_attempt_id != expected_gate_attempt_id:
        raise RuntimeError("cannot finalize wave: verdict port gate_attempt_id mismatch")
    if payload_gate_attempt_id != expected_gate_attempt_id:
        raise RuntimeError("cannot finalize wave: review payload gate_attempt_id mismatch")
    port_digest = str(active_verdict.get("checkpoint_digest") or "").strip()
    if port_digest != expected_checkpoint_digest:
        raise RuntimeError("cannot finalize wave: verdict port checkpoint_digest mismatch")

    rev_wave_id = str(review_payload.get("wave_id") or "").strip()
    if rev_wave_id != expected_wave_id:
        raise RuntimeError("cannot finalize wave: review payload wave_id mismatch with state")
    rev_attempt = review_payload.get("attempt_count")
    if isinstance(rev_attempt, bool) or not isinstance(rev_attempt, int) or rev_attempt != expected_attempt:
        raise RuntimeError("cannot finalize wave: review payload attempt_count mismatch with state")

    gates_map = gate_diag.get("gates")
    if not isinstance(gates_map, dict) or not gates_map:
        raise RuntimeError("cannot finalize wave: gate diagnostics contain no executed gates")
    pinned_base_sha = str(state.get("pinned_base_sha") or ctx.get("pinned_base_sha") or base_ref)
    executed_gates = gate_diag.get("executed_gates")
    if not isinstance(executed_gates, list) or not executed_gates:
        raise RuntimeError("cannot finalize wave: gate diagnostics missing executed_gates")
    recomputed_digest = _compute_wave_checkpoint_digest(
        expected_wave_id,
        expected_attempt,
        expected_head,
        pinned_base_sha,
        expected_gate_attempt_id,
        executed_gates,
        gates_map,
    )
    diag_digest = str(gate_diag.get("checkpoint_digest") or "").strip()
    rev_digest = str(review_payload.get("checkpoint_digest") or "").strip()
    if recomputed_digest != expected_checkpoint_digest or diag_digest != expected_checkpoint_digest:
        raise RuntimeError(
            "cannot finalize wave: checkpoint_digest mismatch between wave_state.json and wave_gates.json"
        )
    if rev_digest != expected_checkpoint_digest:
        raise RuntimeError("cannot finalize wave: review payload checkpoint_digest mismatch")

    effective_repo = repo_dir or str(state.get("repo_dir", ""))
    if not effective_repo or not Path(effective_repo).is_dir():
        raise RuntimeError("cannot finalize wave: worktree directory does not exist")
    wt_check = _run([GIT_BIN, "rev-parse", "--is-inside-work-tree"], cwd=effective_repo, check=False)
    if wt_check.returncode != 0 or wt_check.stdout.strip().lower() != "true":
        raise RuntimeError("cannot finalize wave: worktree directory is not a valid git worktree")
    live_changed, _, _, _, live_deleted, _, _ = _changed_files_and_diff(effective_repo, pinned_base_sha)
    live_head_ref = _compute_head_ref(
        effective_repo, pinned_base_sha, changed_files=live_changed, deleted_files=live_deleted
    )
    if live_head_ref != expected_head:
        raise RuntimeError("cannot finalize wave: live worktree fingerprint mismatch with gated head_ref")

    required_gates = {"zero-comments", "pii-phi", "static-suite"}
    if _select_contract_files(live_changed, live_deleted, effective_repo, ".sql"):
        required_gates.add("sql-contract")
    if _select_contract_files(live_changed, live_deleted, effective_repo, ".opal"):
        required_gates.add("opal-contract")
    required_gates |= {str(g) for g in executed_gates if str(g).strip()}
    missing_gates = sorted(required_gates - set(gates_map.keys()))
    if missing_gates:
        raise RuntimeError(f"cannot finalize wave: missing required gates (count={len(missing_gates)})")
    for gate_name, gate_entry in gates_map.items():
        if not isinstance(gate_entry, dict) or not gate_entry.get("passed"):
            raise RuntimeError("cannot finalize wave: required gate did not pass")

    verdict_val = str(review_payload.get("verdict", "")).strip().lower()
    if verdict_val not in ("approved", "approve"):
        raise RuntimeError("cannot finalize wave: review verdict is not APPROVED")

    findings = review_payload.get("findings")
    findings_ok, findings_reason = _validate_findings_schema(findings)
    if not findings_ok:
        raise RuntimeError(f"cannot finalize wave: malformed findings ({findings_reason})")
    if _has_adverse_findings(findings):
        raise RuntimeError("cannot finalize wave: review payload must include a findings list with zero blocking/major items")

    port_target = str(active_verdict.get("reviewed_target", "")).strip()
    payload_target = str(review_payload.get("reviewed_target", "")).strip()
    if port_target != expected_head or payload_target != expected_head:
        raise RuntimeError("cannot finalize wave: reviewed_target mismatch with gated head_ref")

    compiled_model = str(
        state.get("compiled_reviewer_model") or ctx.get("compiled_reviewer_model") or ctx.get("reviewer_model", "")
    ).strip()
    compiled_thinking = str(
        state.get("compiled_reviewer_thinking") or ctx.get("compiled_reviewer_thinking") or ctx.get("reviewer_thinking", "")
    ).strip()
    port_model = str(active_verdict.get("reviewer_model", "")).strip()
    port_thinking = str(active_verdict.get("reviewer_thinking", "")).strip()
    if not port_model or port_model.lower() != compiled_model.lower():
        raise RuntimeError("cannot finalize wave: verdict port reviewer_model mismatch")
    if not port_thinking or port_thinking.lower() != compiled_thinking.lower():
        raise RuntimeError("cannot finalize wave: verdict port reviewer_thinking mismatch")
    payload_model = str(review_payload.get("reviewer_model", "")).strip()
    payload_thinking = str(review_payload.get("reviewer_thinking", "")).strip()
    if not payload_model or payload_model.lower() != compiled_model.lower():
        raise RuntimeError("cannot finalize wave: reviewer_model mismatch")
    if not payload_thinking or payload_thinking.lower() != compiled_thinking.lower():
        raise RuntimeError("cannot finalize wave: reviewer_thinking mismatch")

    expected_reviewer_state = REVIEWER_ROLE_TO_STATE_ID.get(active_role, "independent-code-review")
    _verify_settled_child_identity(
        compiled_model,
        compiled_thinking,
        "verdict",
        active_verdict,
        expected_state_id=expected_reviewer_state,
        expected_inputs={
            "gate": {
                "gate_attempt_id": expected_gate_attempt_id,
                "checkpoint_digest": expected_checkpoint_digest,
            }
        },
        wave_id=expected_wave_id,
        state_file=state_file,
        artifact_dir=artifact_dir,
    )

    gates_verified = review_payload.get("gates_verified")
    if not isinstance(gates_verified, list) or not required_gates.issubset({str(g) for g in gates_verified}):
        raise RuntimeError("cannot finalize wave: gates_verified does not cover required gates")

    sanitized_findings = _sanitize_findings_for_pii(findings, artifact_dir=artifact_dir)
    now = _utc_now()
    structured_review = {
        "verdict": "APPROVED",
        "wave_id": expected_wave_id,
        "attempt_count": expected_attempt,
        "gate_attempt_id": expected_gate_attempt_id,
        "checkpoint_digest": expected_checkpoint_digest,
        "reviewer_model": payload_model,
        "reviewer_thinking": payload_thinking,
        "compiled_reviewer_model": compiled_model,
        "compiled_reviewer_thinking": compiled_thinking,
        "configured_reviewer_model": state.get("configured_reviewer_model") or compiled_model,
        "configured_reviewer_thinking": state.get("configured_reviewer_thinking") or compiled_thinking,
        "reviewed_target": payload_target,
        "gates_verified": list(gates_verified),
        "findings": sanitized_findings,
    }

    summary = {
        "status": "APPROVED",
        "wave_id": expected_wave_id,
        "attempt_count": expected_attempt,
        "gate_attempt_id": expected_gate_attempt_id,
        "checkpoint_digest": expected_checkpoint_digest,
        "head_ref": expected_head,
        "reviewed_target": payload_target,
        "selected_tier": ctx.get("selected_tier", ""),
        "executor_model": ctx.get("executor_model", ""),
        "reviewer_model": payload_model,
        "reviewer_thinking": payload_thinking,
        "compiled_reviewer_model": compiled_model,
        "compiled_reviewer_thinking": compiled_thinking,
        "rework_round": gate["rework_round"],
        "findings_file": str(findings_path),
        "gates_file": str(diag_path),
        "updated_at": now,
    }

    if plan_dir:
        expected_plan_gen = str(state.get("expected_plan_generation", "") or "").strip()
        expected_plan_scope = str(state.get("expected_plan_scope_hash", "") or "").strip()
        if not expected_plan_gen or not expected_plan_scope:
            raise RuntimeError(
                "cannot finalize wave: wave_state missing captured expected_plan_generation or expected_plan_scope_hash"
            )
        _update_plan_verification(
            plan_dir,
            expected_plan_gen,
            expected_plan_scope,
            "APPROVED",
            _build_sf_gates_schema(gate_diag, str(diag_path)),
            structured_review,
            summary,
            now,
        )

    return {"report": json.dumps(summary)}


def fail_wave(inputs):
    ctx = inputs.get("ctx") if isinstance(inputs.get("ctx"), dict) else {}
    gate = inputs.get("gate") if isinstance(inputs.get("gate"), dict) else {}
    verdict = (
        inputs.get("verdict")
        or inputs.get("sql_verdict")
        or inputs.get("strict_verdict")
        or inputs.get("ui_verdict")
    )
    verdict = verdict if isinstance(verdict, dict) else {}
    safe_status = str(gate.get("status", "")).strip()
    if safe_status not in ("passed", "failed", "exhausted", "needs_sql_review", "needs_strict_review", "needs_ui_review", "needs_review"):
        safe_status = "<unknown>"
    safe_decision = str(verdict.get("decision", "")).strip().lower()
    if safe_decision not in ("approve", "rework", "exhausted", "reject"):
        safe_decision = "<unknown>"
    summary = {
        "wave_id_present": bool(str(ctx.get("wave_id", "")).strip()),
        "gate_status": safe_status,
        "verdict_decision": safe_decision,
    }
    raise RuntimeError(f"bmad-gsd-wave failed: {json.dumps(summary)}")
