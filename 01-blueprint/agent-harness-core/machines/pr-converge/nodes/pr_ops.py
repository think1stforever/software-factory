import hashlib
import json
import os
import re
import shlex
import shutil
import stat
import subprocess
import sys
import tempfile
import time
import tomllib
import uuid
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlsplit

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
GH_BIN = _resolve_tool_bin("gh")
SF_GATES_BIN = _resolve_tool_bin("sf-gates")
SF_CONFIG_PATH = _default_harness_home() / "sf-config.toml"
FEATURE_MAPS_DIR = _default_harness_home() / "company" / "feature-maps"
MACHINE_TOML_PATH = Path(__file__).resolve().parent.parent / "machine.toml"
DEFAULT_REVIEWER_MODEL = "github-copilot/gemini-4-neon"
DEFAULT_REVIEWER_THINKING = "xhigh"
DEFAULT_CROSS_FAMILY_REVIEWER_MODEL = "github-copilot/gpt-6.2-sol"
DEFAULT_CROSS_FAMILY_REVIEWER_THINKING = "xhigh"
DEFAULT_FIXER_MODEL = "github-copilot/gemini-4-neon"
DEFAULT_FAST_FIXER_MODEL = "github-copilot/gemini-4-hydrogen"
DEFAULT_PREFER_CROSS_FAMILY = True
DEFAULT_MAX_REWORKS = 3
DEFAULT_MAX_POLL_ROUNDS = 10
MAX_GRAPHQL_PAGES = 20
POLL_WINDOW_SECONDS = 20
POLL_INTERVAL_SECONDS = 10
POLL_HARD_BUDGET_SECONDS = 70.0
GRAPHQL_TIMEOUT_SECONDS = 45
FULL_HEX_SHA_RE = re.compile(r"^[0-9a-fA-F]{40}$")
SAFE_GH_ID_RE = re.compile(r"^[A-Za-z0-9_.:=-]{1,128}$")
VALID_DISPOSITION_KINDS = frozenset({"fixed", "disagreed", "not_applicable", "already_addressed"})
DISP_FIXED_LINE_RE = re.compile(r"^\[disposition:(?P<tid>[A-Za-z0-9_.:=-]+)\] FIXED commit=(?P<sha>[0-9a-fA-F]{40})$")
DISP_NONFIXED_LINE_RE = re.compile(
    r"^\[disposition:(?P<tid>[A-Za-z0-9_.:=-]+)\] (?P<status>DISAGREED|NOT_APPLICABLE|ALREADY_ADDRESSED) rationale=(?P<rat>\S.{11,})$"
)
GH_REPO_FLAG_RE = re.compile(r"(?:--repo|-R)(?:=|\s+)([A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+)")
GITHUB_SCP_REMOTE_RE = re.compile(r"^(?:git@)?github\.com:([A-Za-z0-9_.-]+)/([A-Za-z0-9_.-]+?)(?:\.git)?$", re.IGNORECASE)
GITHUB_URL_PATH_RE = re.compile(r"^/([A-Za-z0-9_.-]+)/([A-Za-z0-9_.-]+?)(?:\.git)?$")
REMOTE_LIKE_TOKEN_RE = re.compile(r'(?:(?:https?|ssh|git|file)://[^\s\'"<>]+|[A-Za-z0-9._-]+@[A-Za-z0-9.-]+:[^\s\'"<>]+)', re.IGNORECASE)
SHELL_SEP_RE = re.compile(r"\s*(?:&&|\|\||;|\n|\|)\s*")
COMMIT_HEADER_LINE_RE = re.compile(
    r"^\[(?:detached head|[a-z0-9._/-]+)(?:\s+\(root-commit\))?\s+([0-9a-f]{7,40})\](?:\s|$)",
    re.IGNORECASE,
)
ALLOWED_COMMIT_SUBCMDS = frozenset({"add", "status", "diff", "commit", "rev-parse"})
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
DEFAULT_KNOWN_MODELS = frozenset(
    {
        "github-copilot/gemini-4-hydrogen",
        "github-copilot/gemini-4-neon",
        "github-copilot/gpt-6.1-terra",
        "github-copilot/gpt-6.2-sol",
        "github-copilot/claude-opus-5.5",
        "gemini-4-hydrogen",
        "gemini-4-neon",
        "gpt-6.1-terra",
        "gpt-6.2-sol",
        "claude-opus-5.5",
    }
)
AUTO_ADMIN_ALLOWED_REPOS = frozenset()
MAX_DIFF_CHARS = 48000
VALID_FINDING_SEVERITIES = frozenset({"blocking", "major", "minor", "info", "nit"})
EXACT_COPILOT_LOGINS = frozenset(
    {
        "copilot-pull-request-reviewer",
        "copilot-pull-request-reviewer[bot]",
        "github-copilot",
        "github-copilot[bot]",
    }
)
REPO_SLUG_RE = re.compile(r"^[a-z0-9._-]+/[a-z0-9._-]+$")
PII_REDACTED_MESSAGE = "[REDACTED: pii-phi gate failed; inspect working tree directly and scrub secrets/PII before re-running gates]"
SAFE_MODEL_RE = re.compile(r"^[a-zA-Z0-9._:/-]{3,128}$")
ALLOWED_THINKING_VALUES = ("medium", "high", "xhigh")
DETAILS_PATTERN = re.compile(r"<details\b", re.IGNORECASE)
NON_ACTIONABLE_EXACT_PHRASES = {
    "no issues found",
    "no issues found.",
    "no comments",
    "no comments.",
    "generated no comments",
    "generated no comments.",
    "copilot reviewed this pull request and generated no comments.",
    "copilot reviewed this pull request and generated no comments",
    "didn't find any issues",
    "didn't find any issues.",
    "did not find any issues",
    "did not find any issues.",
    "looks good",
    "looks good.",
    "looks good to me",
    "looks good to me.",
    "lgtm",
    "lgtm.",
    "lgtm!",
}
ACTIONABLE_DIRECTIVE_PATTERN = re.compile(
    r"\b(bug|fix|error|fail|fails|failing|broken|issue|issues|missing|wrong|incorrect|vulnerability|security|leak|race|crash|todo|must|should|please|change|update|remove|add|replace|refactor|instead|however|but|except|warning|nit|suggest|suggestion)\b",
    re.IGNORECASE,
)


def _utc_now():
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


def _parse_bool_flag(value, default=True):
    if isinstance(value, bool):
        return value
    if value is None:
        return default
    text = str(value).strip().lower()
    if text in ("true", "1", "yes", "on"):
        return True
    if text in ("false", "0", "no", "off"):
        return False
    return default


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
    if exe == "gh":
        if len(cmd) >= 3 and str(cmd[1]) == "pr" and str(cmd[2]) in ("view", "merge", "create", "edit"):
            return f"gh pr {cmd[2]}"
        if len(cmd) >= 2 and str(cmd[1]) == "api":
            return "gh api"
        return "gh"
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


def _is_exact_int_zero(val):
    return not isinstance(val, bool) and isinstance(val, int) and val == 0


def _has_valid_error_flags(msg, details, *, require_top_is_error=False):
    if require_top_is_error:
        if "isError" not in msg or msg.get("isError") is not False:
            return False
    elif "isError" in msg and msg.get("isError") is not False:
        return False
    if "is_error" in msg and msg.get("is_error") is not False:
        return False
    if isinstance(details, dict):
        if "isError" in details and details.get("isError") is not False:
            return False
        if "is_error" in details and details.get("is_error") is not False:
            return False
    return True


def _run(cmd, cwd=None, check=True, timeout=None):
    step = _safe_cmd_step(cmd)
    timed_out = False
    launch_errno = None
    proc = None
    try:
        proc = subprocess.run(
            cmd,
            cwd=cwd,
            capture_output=True,
            text=True,
            check=False,
            timeout=timeout,
        )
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
        proc = subprocess.run(
            cmd,
            cwd=cwd,
            capture_output=True,
            text=False,
            check=False,
            timeout=timeout,
        )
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


def _atomic_write_json(path, payload):
    path = Path(path)
    write_errno = None
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.parent / f"{path.name}.{os.getpid()}.{uuid.uuid4().hex[:8]}.tmp"
        tmp.write_text(json.dumps(payload, indent=2) + "\n")
        tmp.replace(path)
    except OSError as exc:
        write_errno = exc.errno if isinstance(exc.errno, int) else "os_error"
    if write_errno is not None:
        raise RuntimeError(f"failed to write JSON artifact (errno={write_errno})")


def _canonical_pr_key(repo_slug, pr_number):
    clean_repo = str(repo_slug or "").strip().lower()
    if not REPO_SLUG_RE.fullmatch(clean_repo):
        raise ValueError("invalid repo_slug")
    if isinstance(pr_number, bool):
        raise ValueError("invalid pr_number")
    clean_pr = None
    bad_pr = False
    try:
        clean_pr = int(str(pr_number).strip())
    except (TypeError, ValueError):
        bad_pr = True
    if bad_pr or clean_pr is None or clean_pr <= 0:
        raise ValueError("invalid pr_number")
    return clean_repo, clean_pr


def _canonical_repo_slug(repo_slug):
    clean_repo = str(repo_slug or "").strip().lower()
    if not REPO_SLUG_RE.fullmatch(clean_repo):
        raise ValueError("invalid repo_slug")
    return clean_repo


def _pr_lock_path(repo_slug, pr_number):
    clean_repo, clean_pr = _canonical_pr_key(repo_slug, pr_number)
    safe_repo = _sanitize_slug(clean_repo)
    digest16 = hashlib.sha256(f"{clean_repo}\x00{clean_pr}".encode("utf-8")).hexdigest()[:16]
    tmp_base = Path(tempfile.gettempdir()) if os.name == "nt" else Path("/tmp")
    return tmp_base / f"sf-pr-lock-{safe_repo}-{digest16}-pr{clean_pr}.lock"


@contextmanager
def _pr_merge_lock(repo_slug, pr_number):
    lock_path = _pr_lock_path(repo_slug, pr_number)
    open_errno = None
    handle = None
    try:
        handle = lock_path.open("a+", encoding="utf-8")
    except OSError as exc:
        open_errno = exc.errno if isinstance(exc.errno, int) else "os_error"
    if open_errno is not None:
        raise RuntimeError(f"cannot merge: failed to open merge lock (errno={open_errno})")
    try:
        lock_busy = False
        lock_errno = None
        try:
            if fcntl is not None:
                fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            elif msvcrt is not None:
                handle.seek(0)
                msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
        except BlockingIOError:
            lock_busy = True
        except OSError as exc:
            if msvcrt is not None and exc.errno in (13, 36):
                lock_busy = True
            else:
                lock_errno = exc.errno if isinstance(exc.errno, int) else "os_error"
        if lock_busy:
            raise RuntimeError("cannot merge: another pr-converge run holds merge lock")
        if lock_errno is not None:
            raise RuntimeError(f"cannot merge: failed to acquire merge lock (errno={lock_errno})")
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
    try:
        Path(path).mkdir(parents=True, exist_ok=True)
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


def _read_json(path, default=None):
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
        return {} if default is None else default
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


def _model_family(model_name):
    raw = str(model_name or "").strip().lower()
    if not raw:
        return ""
    bare = raw.split("/", 1)[-1]
    for prefix in ("gemini", "gpt", "claude", "o1", "o3", "o4", "llama", "deepseek", "qwen", "mistral"):
        if bare == prefix or bare.startswith(f"{prefix}-") or bare.startswith(f"{prefix}."):
            return prefix
    return bare.split("-", 1)[0]


def _normalize_model_id(model_name):
    raw = str(model_name or "").strip().lower()
    if not raw:
        return ""
    return raw.split("/", 1)[-1]


def _configured_known_models(cfg=None):
    data = cfg if isinstance(cfg, dict) else _load_sf_config_data()
    known = set(DEFAULT_KNOWN_MODELS)
    tiers = data.get("model_routing", {}).get("tiers", {})
    if isinstance(tiers, dict):
        for t in tiers.values():
            if isinstance(t, dict):
                for key in ("model", "alt_model"):
                    val = str(t.get(key, "")).strip().lower()
                    if val:
                        known.add(val)
                        known.add(_normalize_model_id(val))
    cr = data.get("code_review", {})
    if isinstance(cr, dict):
        for key in ("default_reviewer_model", "pre_merge_pr_reviewer_model", "cross_family_pr_reviewer_model"):
            val = str(cr.get(key, "")).strip().lower()
            if val:
                known.add(val)
                known.add(_normalize_model_id(val))
        for entry in cr.get("allowed_reviewers") or []:
            if isinstance(entry, dict):
                val = str(entry.get("model", "")).strip().lower()
                if val:
                    known.add(val)
                    known.add(_normalize_model_id(val))
    return known


def _is_known_allowed_model(model_name, cfg=None):
    clean = str(model_name or "").strip()
    if not clean or not SAFE_MODEL_RE.fullmatch(clean):
        return False
    data = cfg if isinstance(cfg, dict) else _load_sf_config_data()
    forbidden_raw = data.get("model_routing", {}).get("forbidden_models")
    if not isinstance(forbidden_raw, list) or not forbidden_raw:
        forbidden_raw = list(DEFAULT_FORBIDDEN_MODELS)
    forbidden_full = {str(m).strip().lower() for m in forbidden_raw if str(m).strip()}
    forbidden_ids = {_normalize_model_id(m) for m in forbidden_raw if str(m).strip()}
    clean_id = _normalize_model_id(clean)
    if clean.lower() in forbidden_full or clean_id in forbidden_ids:
        return False
    known = _configured_known_models(data)
    return clean.lower() in known or clean_id in known


def _is_reviewer_allowed(model_name, thinking="", cfg=None):
    clean_model = str(model_name or "").strip()
    clean_thinking = str(thinking or "").strip()
    if not clean_model or not SAFE_MODEL_RE.fullmatch(clean_model):
        return False
    if clean_thinking and clean_thinking not in ALLOWED_THINKING_VALUES:
        return False
    data = cfg if isinstance(cfg, dict) else _load_sf_config_data()
    forbidden_raw = data.get("model_routing", {}).get("forbidden_models")
    if not isinstance(forbidden_raw, list) or not forbidden_raw:
        forbidden_raw = list(DEFAULT_FORBIDDEN_MODELS)
    forbidden_full = {str(m).strip().lower() for m in forbidden_raw if str(m).strip()}
    forbidden_ids = {_normalize_model_id(m) for m in forbidden_raw if str(m).strip()}
    clean_id = _normalize_model_id(clean_model)
    if clean_model.lower() in forbidden_full or clean_id in forbidden_ids:
        return False
    cr = data.get("code_review", {})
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
            if isinstance(allowed_thinking, list) and allowed_thinking and clean_thinking:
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


def _run_matches_execution(run_data, *, artifact_dir=None, run_token="", state_file=""):
    if not isinstance(run_data, dict):
        return False
    needles = set()
    if artifact_dir:
        needles.add(str(Path(artifact_dir).resolve()))
        needles.add(str(artifact_dir))
    if state_file:
        needles.add(str(Path(state_file).resolve()))
        needles.add(str(state_file))
    if run_token:
        needles.add(str(run_token))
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
    run_token="",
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
        if _run_matches_execution(run_data, artifact_dir=artifact_dir, run_token=run_token, state_file=state_file):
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

def _compute_pr_checkpoint_digest(
    run_token,
    rework_count,
    head_sha,
    base_sha,
    gate_attempt_id,
    executed_gates,
    gate_results,
    attempt=1,
):
    if isinstance(attempt, bool) or not isinstance(attempt, int) or attempt < 1:
        raise ValueError("invalid numeric attempt for checkpoint digest")
    if isinstance(rework_count, bool) or not isinstance(rework_count, int) or rework_count < 0:
        raise ValueError("invalid rework_count for checkpoint digest")
    gate_statuses = {
        k: {
            "passed": bool(gate_results.get(k, {}).get("passed")) if isinstance(gate_results.get(k), dict) else False,
            "exit_code": gate_results.get(k, {}).get("exit_code") if isinstance(gate_results.get(k), dict) else None,
        }
        for k in sorted(executed_gates)
    }
    canonical = json.dumps(
        {
            "run_token": str(run_token),
            "rework_count": int(rework_count),
            "attempt": int(attempt),
            "head_sha": str(head_sha),
            "base_sha": str(base_sha),
            "gate_attempt_id": str(gate_attempt_id),
            "executed_gates": sorted(executed_gates),
            "gate_statuses": gate_statuses,
        },
        sort_keys=True,
        separators=(",", ":"),
    )
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()

def _load_reviewer_config():
    data = _load_sf_config_data()
    if not data:
        return (
            DEFAULT_REVIEWER_MODEL,
            DEFAULT_REVIEWER_THINKING,
            DEFAULT_CROSS_FAMILY_REVIEWER_MODEL,
            DEFAULT_CROSS_FAMILY_REVIEWER_THINKING,
            DEFAULT_PREFER_CROSS_FAMILY,
        )
    section = data.get("code_review", {})
    model = str(section.get("pre_merge_pr_reviewer_model", DEFAULT_REVIEWER_MODEL)).strip()
    thinking = str(section.get("pre_merge_pr_reviewer_thinking", DEFAULT_REVIEWER_THINKING)).strip()
    cross_model = str(section.get("cross_family_pr_reviewer_model", DEFAULT_CROSS_FAMILY_REVIEWER_MODEL)).strip()
    cross_thinking = str(section.get("cross_family_pr_reviewer_thinking", DEFAULT_CROSS_FAMILY_REVIEWER_THINKING)).strip()
    prefer_cross = bool(section.get("prefer_cross_family_on_pre_merge_pr", DEFAULT_PREFER_CROSS_FAMILY))
    if not _is_reviewer_allowed(model, thinking, cfg=data):
        raise ValueError(f"configured pre_merge_pr_reviewer ({model!r}, thinking={thinking!r}) is disallowed")
    if not _is_reviewer_allowed(cross_model, cross_thinking, cfg=data):
        raise ValueError(
            f"configured cross_family_pr_reviewer ({cross_model!r}, thinking={cross_thinking!r}) is disallowed"
        )
    return model, thinking, cross_model, cross_thinking, prefer_cross


def _should_use_cross_family(
    author_model,
    reviewer_model,
    prefer_cross_family,
    cross_model=None,
    cross_thinking="",
    cfg=None,
):
    if not prefer_cross_family:
        return False
    alt_model = cross_model
    alt_thinking = cross_thinking
    if alt_model is None:
        _, _, alt_model, alt_thinking, _ = _load_reviewer_config()
    if not _is_reviewer_allowed(alt_model, alt_thinking, cfg=cfg):
        return False
    author_family = _model_family(author_model)
    reviewer_family = _model_family(reviewer_model)
    alt_family = _model_family(alt_model)
    if not author_family:
        return bool(alt_family and alt_family != reviewer_family)
    if author_family != reviewer_family:
        return False
    return bool(alt_family and alt_family != author_family)


def _assert_compiled_role_matches(role_name, expected_model, expected_thinking, compiled_roles):
    role_cfg = compiled_roles.get(role_name)
    if not isinstance(role_cfg, dict):
        raise RuntimeError(f"machine.toml missing compiled role {role_name!r}")
    compiled_model = str(role_cfg.get("model", "")).strip()
    compiled_thinking = str(role_cfg.get("thinking", "")).strip()
    if compiled_model.lower() != expected_model.strip().lower() or compiled_thinking.lower() != expected_thinking.strip().lower():
        raise RuntimeError(
            f"compiled [roles].{role_name} ({compiled_model!r}, thinking={compiled_thinking!r}) disagrees with "
            f"configured sf-config ({expected_model!r}, thinking={expected_thinking!r}); "
            "run sync_machine_roles_from_config() before compiling"
        )
    return compiled_model, compiled_thinking


def _resolve_fixer_config(cfg=None):
    data = cfg if isinstance(cfg, dict) else _load_sf_config_data()
    tiers = data.get("model_routing", {}).get("tiers", {})
    complex_cfg = tiers.get("complex_code", {}) if isinstance(tiers, dict) else {}
    docs_cfg = tiers.get("docs_routine", {}) if isinstance(tiers, dict) else {}
    fixer_model = str(complex_cfg.get("model", DEFAULT_FIXER_MODEL)).strip()
    fixer_thinking = str(complex_cfg.get("thinking", "high")).strip()
    fast_fixer_model = str(docs_cfg.get("model", DEFAULT_FAST_FIXER_MODEL)).strip()
    fast_fixer_thinking = str(docs_cfg.get("thinking", "high")).strip()
    return (fixer_model, fixer_thinking), (fast_fixer_model, fast_fixer_thinking)


def _assert_all_compiled_roles_match(compiled_roles, cfg=None):
    reviewer_model, reviewer_thinking, cross_model, cross_thinking, _ = _load_reviewer_config()
    (fixer_model, fixer_thinking), (fast_fixer_model, fast_fixer_thinking) = _resolve_fixer_config(cfg=cfg)
    _assert_compiled_role_matches("fixer", fixer_model, fixer_thinking, compiled_roles)
    _assert_compiled_role_matches("fast_fixer", fast_fixer_model, fast_fixer_thinking, compiled_roles)
    _assert_compiled_role_matches("final_reviewer", reviewer_model, reviewer_thinking, compiled_roles)
    _assert_compiled_role_matches("cross_family_reviewer", cross_model, cross_thinking, compiled_roles)


def _author_families_for_state(state, effective_author=""):
    families = set()
    for item in list(state.get("author_families_seen") or []):
        clean = str(item or "").strip().lower()
        if clean:
            families.add(clean)
    for model_name in list(state.get("author_history") or []):
        fam = _model_family(model_name)
        if fam:
            families.add(fam)
    if effective_author:
        fam = _model_family(effective_author)
        if fam:
            families.add(fam)
    return families


def _required_review_spec(state, inputs=None):
    cfg = _load_sf_config_data()
    reviewer_model, reviewer_thinking, cross_model, cross_thinking, prefer_cross = _load_reviewer_config()
    frozen_roles = state.get("resolved_roles") if isinstance(state, dict) and isinstance(state.get("resolved_roles"), dict) else None
    compiled_roles = frozen_roles if frozen_roles else _load_compiled_roles()
    effective_author = str(
        state.get("effective_author_model")
        or state.get("author_model")
        or ((inputs or {}).get("author_model") if isinstance(inputs, dict) else "")
        or ""
    ).strip()
    author_known = bool(effective_author) and _is_known_allowed_model(effective_author, cfg=cfg)
    provenance = str(state.get("author_provenance", "") or "").strip().lower()
    if not provenance:
        provenance = "attested" if author_known else "unknown"
    if effective_author and not author_known:
        provenance = "unrecognized_author_model"
    families_seen = _author_families_for_state(state, effective_author=effective_author if author_known else "")
    reviewer_family = _model_family(reviewer_model)
    cross_family = _model_family(cross_model)
    provenance_blocked_reason = ""
    standard_available = bool(
        reviewer_model
        and reviewer_family
        and _is_reviewer_allowed(reviewer_model, reviewer_thinking, cfg=cfg)
    )
    cross_available = bool(
        cross_model
        and cross_family
        and cross_family != reviewer_family
        and _is_reviewer_allowed(cross_model, cross_thinking, cfg=cfg)
    )
    cross_distinct = cross_available and (cross_family not in families_seen)
    standard_distinct = standard_available and (reviewer_family not in families_seen)
    initial_attested_flag = state.get("initial_author_attested") if isinstance(state, dict) else None
    if initial_attested_flag is None:
        initial_attested_flag = provenance != "unverified_initial"
    if prefer_cross:
        if provenance == "unverified_external":
            provenance_blocked_reason = (
                "remote HEAD changed without verified fixer_push.json ancestry evidence (author_provenance=unverified_external)"
            )
        elif provenance == "unverified_initial" or initial_attested_flag is False:
            provenance_blocked_reason = (
                "initial PR HEAD authorship is unattested (author_provenance=unverified_initial); producing-session attestation required"
            )
        elif provenance == "unrecognized_author_model":
            provenance_blocked_reason = (
                f"author_model {effective_author!r} is not in the configured allowed model roster; pass a valid author_model"
            )
        elif not families_seen:
            provenance_blocked_reason = (
                "author_model is unknown/unattested; pass a verified author_model matching the configured model roster"
            )
        elif not cross_distinct and not standard_distinct:
            provenance_blocked_reason = (
                f"no_distinct_cross_family_reviewer: mixed author families {sorted(families_seen)} cover all configured reviewers "
                f"({reviewer_model!r} and {cross_model!r})"
            )
    if prefer_cross or provenance == "unverified_initial":
        if cross_distinct:
            use_cross = True
        elif standard_distinct:
            use_cross = False
        else:
            use_cross = False
            if not provenance_blocked_reason:
                provenance_blocked_reason = (
                    f"no_distinct_cross_family_reviewer: author families {sorted(families_seen)} cover all configured reviewers "
                    f"({reviewer_model!r} and {cross_model!r})"
                )
    elif families_seen == {reviewer_family} and cross_available:
        use_cross = bool(prefer_cross)
    elif families_seen and reviewer_family not in families_seen:
        use_cross = False
    else:
        use_cross = _should_use_cross_family(
            effective_author,
            reviewer_model,
            prefer_cross,
            cross_model=cross_model,
            cross_thinking=cross_thinking,
            cfg=cfg,
        )
    if use_cross:
        compiled_model, compiled_thinking = _assert_compiled_role_matches(
            "cross_family_reviewer", cross_model, cross_thinking, compiled_roles
        )
        return {
            "mode": "cross_family",
            "effective_author_model": effective_author,
            "author_provenance": provenance,
            "author_provenance_verified": provenance in ("attested", "attested_fixer_push"),
            "author_families_seen": sorted(families_seen),
            "provenance_blocked_reason": provenance_blocked_reason,
            "configured_model": cross_model,
            "configured_thinking": cross_thinking,
            "compiled_model": compiled_model,
            "compiled_thinking": compiled_thinking,
            "prefer_cross_family": prefer_cross,
        }
    compiled_model, compiled_thinking = _assert_compiled_role_matches(
        "final_reviewer", reviewer_model, reviewer_thinking, compiled_roles
    )
    return {
        "mode": "standard",
        "effective_author_model": effective_author,
        "author_provenance": provenance,
        "author_provenance_verified": provenance in ("attested", "attested_fixer_push"),
        "author_families_seen": sorted(families_seen),
        "provenance_blocked_reason": provenance_blocked_reason,
        "configured_model": reviewer_model,
        "configured_thinking": reviewer_thinking,
        "compiled_model": compiled_model,
        "compiled_thinking": compiled_thinking,
        "prefer_cross_family": prefer_cross,
    }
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


def sync_machine_roles_from_config(machine_toml_path):
    model, thinking, cross_model, cross_thinking, _ = _load_reviewer_config()
    path = Path(machine_toml_path)
    text = path.read_text()
    text = _replace_role_line(text, "final_reviewer", model, thinking)
    text = _replace_role_line(text, "cross_family_reviewer", cross_model, cross_thinking)
    tmp = path.parent / f"{path.name}.{os.getpid()}.{uuid.uuid4().hex[:8]}.tmp"
    tmp.write_text(text)
    tmp.replace(path)
    return {
        "model": model,
        "thinking": thinking,
        "cross_family_model": cross_model,
        "cross_family_thinking": cross_thinking,
        "path": str(path),
    }


def _sanitize_slug(repo_slug):
    return re.sub(r"[^a-zA-Z0-9._-]+", "-", repo_slug).strip("-")


def _remove_worktree(repo_dir, worktree_dir, cleanup_deadline=None):
    wt = Path(worktree_dir)
    if not wt.exists():
        return
    deadline = cleanup_deadline if cleanup_deadline is not None else (time.monotonic() + 12.0)
    rem = deadline - time.monotonic()
    if rem <= 0.05:
        return
    try:
        _run([GIT_BIN, "worktree", "remove", "--force", str(wt)], cwd=repo_dir, check=False, timeout=min(5.0, rem))
    except (subprocess.TimeoutExpired, RuntimeError, OSError):
        pass
    if wt.exists() and wt.is_dir():
        rem2 = deadline - time.monotonic()
        try:
            wt_resolved = wt.resolve()
        except OSError:
            wt_resolved = wt
        if rem2 > 0.05 and wt_resolved != Path("/"):
            try:
                _run(["/bin/rm", "-rf", "--", str(wt)], cwd=repo_dir, check=False, timeout=min(4.0, rem2))
            except (subprocess.TimeoutExpired, RuntimeError, OSError):
                pass
    rem3 = deadline - time.monotonic()
    if rem3 > 0.2:
        try:
            _run([GIT_BIN, "worktree", "prune"], cwd=repo_dir, check=False, timeout=min(3.0, rem3))
        except (subprocess.TimeoutExpired, RuntimeError, OSError):
            pass


def _remove_owned_worktree(repo_dir, worktree_dir, state, cleanup_deadline=None):
    owned = str((state or {}).get("worktree_dir", "")).strip()
    if not owned or Path(owned).resolve() != Path(worktree_dir).resolve():
        return
    _remove_worktree(repo_dir, worktree_dir, cleanup_deadline=cleanup_deadline)

def _is_copilot_login(login, typename=None):
    if typename is None or str(typename).strip() != "Bot":
        return False
    lower = str(login or "").strip().lower()
    return lower in EXACT_COPILOT_LOGINS


def _parse_iso_ts(value):
    if not isinstance(value, str) or not value.strip():
        return None
    try:
        dt = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
        if dt.tzinfo is None:
            return None
        return dt
    except ValueError:
        return None


def _match_feature_map(repo_slug="", changed_files=None):
    slug_lower = (repo_slug or "").lower()
    files = changed_files or []
    candidate_name = ""
    if "web-app" in slug_lower:
        candidate_name = "web-app.md"
    elif "telemetry-service" in slug_lower:
        candidate_name = "telemetry-service.md"
    elif any(str(f).lower().endswith(".sql") for f in files):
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


def _parse_binary_numstat_files(raw_numstat):
    binary_files = []
    if not raw_numstat:
        return binary_files
    tokens = _split_nul_records(raw_numstat)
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
    diff_truncated=False,
    non_utf8_patch=False,
    numstat_failed=False,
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
    hunk_covered = _paths_with_hunks_in_diff(bounded_diff)
    old_covered, binary_old = _old_paths_covered_in_diff(bounded_diff)
    missing = []
    for path in non_deleted:
        if path in binary_set:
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


def _resolve_merge_base_sha(worktree_dir, base_sha, head_sha):
    pinned_base = str(base_sha or "").strip()
    target_head = str(head_sha or "").strip() or "HEAD"
    if not pinned_base:
        return ""
    if not FULL_HEX_SHA_RE.fullmatch(pinned_base):
        raise RuntimeError("invalid base_sha for merge-base resolution")
    mb_proc = _run([GIT_BIN, "merge-base", pinned_base, target_head], cwd=worktree_dir, check=False)
    mb_sha = (mb_proc.stdout or "").strip() if mb_proc.returncode == 0 else ""
    if not FULL_HEX_SHA_RE.fullmatch(mb_sha):
        raise RuntimeError(
            f"failed to resolve merge-base between {_safe_oid_or_placeholder(pinned_base)} and {_safe_oid_or_placeholder(target_head)} (exit_code={mb_proc.returncode})"
        )
    return mb_sha


def _changed_files_and_diff(worktree_dir, base_branch, base_sha="", head_sha="", return_merge_base=False):
    base_ref = f"origin/{base_branch}"
    fetch_proc = _run([GIT_BIN, "fetch", "origin", base_branch], cwd=worktree_dir, check=False)
    if fetch_proc.returncode != 0:
        raise RuntimeError(f"git fetch origin base_branch failed during diff (exit_code={fetch_proc.returncode})")
    pinned_base = str(base_sha or "").strip()
    target_head = str(head_sha or "").strip() or "HEAD"
    resolved_mb = ""
    if pinned_base:
        if not FULL_HEX_SHA_RE.fullmatch(pinned_base):
            raise RuntimeError("invalid pinned base_sha for diff")
        rev_origin = _run([GIT_BIN, "rev-parse", base_ref], cwd=worktree_dir, check=False)
        live_origin_base = (rev_origin.stdout or "").strip() if rev_origin.returncode == 0 else ""
        if FULL_HEX_SHA_RE.fullmatch(live_origin_base) and live_origin_base.lower() != pinned_base.lower():
            raise RuntimeError(
                f"origin base branch moved from polled base_sha {_safe_oid_or_placeholder(pinned_base)} to {_safe_oid_or_placeholder(live_origin_base)}; re-poll required"
            )
        cat_proc = _run([GIT_BIN, "cat-file", "-e", f"{pinned_base}^{{commit}}"], cwd=worktree_dir, check=False)
        if cat_proc.returncode != 0:
            _run([GIT_BIN, "fetch", "origin", pinned_base], cwd=worktree_dir, check=False)
            cat_retry = _run([GIT_BIN, "cat-file", "-e", f"{pinned_base}^{{commit}}"], cwd=worktree_dir, check=False)
            if cat_retry.returncode != 0:
                raise RuntimeError(
                    f"pinned base_sha commit object {_safe_oid_or_placeholder(pinned_base)} is unavailable locally"
                )
        if not resolved_mb:
            resolved_mb = _resolve_merge_base_sha(worktree_dir, pinned_base, target_head)
        diff_spec = f"{resolved_mb}..{target_head}"
    else:
        diff_spec = f"{base_ref}...{target_head}"
    ns_proc = _run_bytes(
        [GIT_BIN, "diff", "--name-status", "-z", diff_spec],
        cwd=worktree_dir,
        check=False,
    )
    if ns_proc.returncode != 0:
        raise RuntimeError(f"git diff --name-status failed (exit_code={ns_proc.returncode})")
    changed_files, deleted_files, renamed_or_copied = _parse_name_status_z(ns_proc.stdout)
    numstat_proc = _run_bytes(
        [GIT_BIN, "diff", "--numstat", "-z", diff_spec],
        cwd=worktree_dir,
        check=False,
    )
    numstat_failed = numstat_proc.returncode != 0
    binary_files = _parse_binary_numstat_files(numstat_proc.stdout) if not numstat_failed else []
    diff_proc = _run_bytes(
        [GIT_BIN, "diff", diff_spec],
        cwd=worktree_dir,
        check=False,
    )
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
    files_requiring_direct = _compute_files_requiring_direct_inspection(
        changed_files,
        deleted_files,
        binary_files,
        renamed_or_copied,
        bounded_diff,
        diff_truncated=truncated,
        non_utf8_patch=non_utf8_patch,
        numstat_failed=numstat_failed,
    )
    requires_direct_inspection = bool(
        files_requiring_direct or truncated or binary_files or non_utf8_patch or numstat_failed
    )
    base_tuple = (
        changed_files,
        bounded_diff,
        truncated,
        binary_files,
        deleted_files,
        requires_direct_inspection,
        files_requiring_direct,
    )
    if return_merge_base:
        return base_tuple + (resolved_mb,)
    return base_tuple


def _matches_fallback_pii(text):
    content = str(text or "")
    return any(pat.search(content) for pat in PII_FALLBACK_PATTERNS)


def _scan_text_for_pii(text, artifact_dir=None, hard_deadline=None):
    content = str(text or "")
    if not content.strip():
        return False
    if _matches_fallback_pii(content):
        return True
    if not Path(SF_GATES_BIN).exists():
        return True
    timeout = _remaining_call_timeout(hard_deadline, cap=10.0) if hard_deadline is not None else 10.0
    base_dir = Path(artifact_dir) if artifact_dir and Path(artifact_dir).is_dir() else None
    fd, tmp_name = tempfile.mkstemp(prefix=".sf-pii-scan-", suffix=".txt", dir=str(base_dir) if base_dir else None)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(content)
        try:
            proc = _run([SF_GATES_BIN, "pii-phi", tmp_name], check=False, timeout=timeout)
        except (OSError, RuntimeError, subprocess.SubprocessError):
            return True
        return proc.returncode != 0
    finally:
        try:
            Path(tmp_name).unlink(missing_ok=True)
        except OSError:
            pass


_DEFAULT_SCAN_TEXT_FOR_PII = _scan_text_for_pii


def _scan_texts_for_pii(texts, artifact_dir=None, hard_deadline=None):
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
            if hard_deadline is not None:
                _remaining_call_timeout(hard_deadline, cap=10.0)
            try:
                hit = _scan_text_for_pii(items[idx], artifact_dir=artifact_dir, hard_deadline=hard_deadline)
            except TypeError:
                hit = _scan_text_for_pii(items[idx], artifact_dir=artifact_dir)
            if hit:
                flagged[idx] = True
        return flagged
    if not Path(SF_GATES_BIN).exists():
        for idx in non_empty_indices:
            flagged[idx] = True
        return flagged
    timeout = _remaining_call_timeout(hard_deadline, cap=10.0) if hard_deadline is not None else 10.0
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
            proc = _run([SF_GATES_BIN, "pii-phi", tmp_name], check=False, timeout=timeout)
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

def _sanitize_and_redact_payload(obj, artifact_dir=None, hard_deadline=None):
    strings = []

    def _collect(node):
        if isinstance(node, str):
            strings.append(node)
        elif isinstance(node, dict):
            for k, v in node.items():
                strings.append(str(k))
                _collect(v)
        elif isinstance(node, list):
            for v in node:
                _collect(v)

    _collect(obj)
    flags = _scan_texts_for_pii(strings, artifact_dir=artifact_dir, hard_deadline=hard_deadline)
    cursor = [0]
    any_hit = any(flags)

    def _rebuild(node):
        if isinstance(node, str):
            i = cursor[0]
            cursor[0] += 1
            return PII_REDACTED_MESSAGE if flags[i] else node
        if isinstance(node, dict):
            out = {}
            redacted_idx = 0
            for k, v in node.items():
                ki = cursor[0]
                cursor[0] += 1
                if flags[ki]:
                    safe_key = f"[REDACTED_KEY_{redacted_idx}]"
                    redacted_idx += 1
                else:
                    safe_key = k
                out[safe_key] = _rebuild(v)
            return out
        if isinstance(node, list):
            return [_rebuild(v) for v in node]
        return node

    return _rebuild(obj), any_hit


def _sanitize_pii_gate_entry(entry, artifact_dir=None, hard_deadline=None):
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
    safe_locs, _ = _sanitize_and_redact_payload(locations, artifact_dir=artifact_dir, hard_deadline=hard_deadline)
    return {
        "passed": False,
        "exit_code": entry.get("exit_code", 1),
        "redacted": True,
        "locations": safe_locs,
        "remediation": PII_REDACTED_MESSAGE,
    }


def _sanitize_feedback_items(items, artifact_dir=None, hard_deadline=None):
    allowlisted = []
    for item in items or []:
        if not isinstance(item, dict):
            continue
        clean = {}
        for k in ("id", "kind", "path", "line", "author", "state", "created_at", "submitted_at", "isResolved", "isOutdated"):
            if k in item:
                clean[k] = item[k]
        if "body" in item and isinstance(item["body"], str):
            clean["body"] = item["body"]
        comments = item.get("comments")
        if isinstance(comments, dict) and isinstance(comments.get("nodes"), list):
            safe_nodes = []
            for node in comments["nodes"]:
                if isinstance(node, dict):
                    n_clean = {}
                    for nk in ("id", "createdAt", "commit"):
                        if nk in node:
                            n_clean[nk] = node[nk]
                    if isinstance(node.get("author"), dict):
                        n_clean["author"] = {
                            "login": str(node["author"].get("login") or ""),
                            "__typename": str(node["author"].get("__typename") or ""),
                        }
                    if "body" in node and isinstance(node["body"], str):
                        n_clean["body"] = node["body"]
                    safe_nodes.append(n_clean)
            clean["comments"] = {"nodes": safe_nodes}
        allowlisted.append(clean)
    redacted, any_hit = _sanitize_and_redact_payload(
        allowlisted, artifact_dir=artifact_dir, hard_deadline=hard_deadline
    )
    if any_hit:
        for entry in redacted:
            if isinstance(entry, dict):
                if entry.get("body") == PII_REDACTED_MESSAGE:
                    entry["pii_redacted"] = True
                nodes = (entry.get("comments") or {}).get("nodes") if isinstance(entry.get("comments"), dict) else None
                if isinstance(nodes, list):
                    for node in nodes:
                        if isinstance(node, dict) and node.get("body") == PII_REDACTED_MESSAGE:
                            node["pii_redacted"] = True
    return redacted


def _allowlist_gate_entry(entry, artifact_dir=None, hard_deadline=None):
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
        safe_locs, _ = _sanitize_and_redact_payload(
            safe_locs, artifact_dir=artifact_dir, hard_deadline=hard_deadline
        )
    failures = entry.get("failures")
    finding_count = len(safe_locs) if safe_locs else (len(failures) if isinstance(failures, list) else 0)
    return {
        "passed": bool(entry.get("passed", False)),
        "exit_code": int(entry.get("exit_code", 0 if entry.get("passed") else 1)),
        "redacted": True,
        "finding_count": finding_count,
        "locations": safe_locs,
    }


def _scrub_gate_results_for_pii(gate_results, artifact_dir=None, hard_deadline=None):
    scrubbed = {}
    for name, entry in gate_results.items():
        if name == "pii-phi" and isinstance(entry, dict) and not entry.get("passed"):
            scrubbed[name] = _sanitize_pii_gate_entry(entry, artifact_dir=artifact_dir, hard_deadline=hard_deadline)
        else:
            scrubbed[name] = _allowlist_gate_entry(entry, artifact_dir=artifact_dir, hard_deadline=hard_deadline)
    return scrubbed


def _screen_gate_results_for_pii(gate_results, artifact_dir=None, force_redacted=False, hard_deadline=None):
    if force_redacted:
        return _scrub_gate_results_for_pii(gate_results, artifact_dir=artifact_dir, hard_deadline=hard_deadline), True
    scrubbed = {}
    any_redacted = False
    for name, entry in gate_results.items():
        if name == "pii-phi" and isinstance(entry, dict) and not entry.get("passed"):
            scrubbed[name] = _sanitize_pii_gate_entry(entry, artifact_dir=artifact_dir, hard_deadline=hard_deadline)
            any_redacted = True
        elif not isinstance(entry, dict):
            scrubbed[name] = _allowlist_gate_entry(entry, artifact_dir=artifact_dir, hard_deadline=hard_deadline)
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
            _, hit = _sanitize_and_redact_payload(entry, artifact_dir=artifact_dir, hard_deadline=hard_deadline)
            if hit:
                scrubbed[name] = _allowlist_gate_entry(entry, artifact_dir=artifact_dir, hard_deadline=hard_deadline)
                any_redacted = True
            else:
                scrubbed[name] = cleaned
    return scrubbed, any_redacted


def _sanitize_verdict_payload_for_pii(verdict_payload, artifact_dir=None, hard_deadline=None):
    if not isinstance(verdict_payload, dict):
        return {}
    cleaned = {}
    for key in (
        "verdict",
        "reviewer_model",
        "reviewer_thinking",
        "reviewed_target",
        "base_sha",
        "run_token",
        "rework_count",
        "attempt",
        "gate_attempt_id",
        "checkpoint_digest",
        "gates_verified",
    ):
        if key in verdict_payload:
            cleaned[key] = verdict_payload[key]
    raw_findings = verdict_payload.get("findings")
    if isinstance(raw_findings, list):
        safe_findings = []
        for item in raw_findings:
            if not isinstance(item, dict):
                continue
            row = {}
            for k in ("severity", "file", "line", "title", "message"):
                if k in item:
                    row[k] = item[k]
            safe_findings.append(row)
        redacted_findings, _ = _sanitize_and_redact_payload(
            safe_findings, artifact_dir=artifact_dir, hard_deadline=hard_deadline
        )
        cleaned["findings"] = redacted_findings
    return cleaned

def _select_contract_files(changed_files, deleted_files, worktree_dir, ext):
    selected = []
    unverifiable = []
    for rel in changed_files:
        if not str(rel).lower().endswith(ext):
            continue
        if rel in (deleted_files or set()):
            continue
        candidate = Path(worktree_dir) / rel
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


def _run_domain_contract_gate(gate_name, files, worktree_dir):
    if not files:
        return None
    failures = []
    checked = []
    for rel in files:
        full_path = Path(worktree_dir) / rel
        if not full_path.is_file():
            continue
        checked.append(rel)
        proc = _run(
            [SF_GATES_BIN, gate_name, "--file", str(full_path)],
            cwd=worktree_dir,
            check=False,
        )
        if proc.returncode != 0:
            failures.append(
                {
                    "file": rel,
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


def _execute_local_gates(worktree_dir, artifact_dir, changed_files, deleted_files=None):
    gate_results = {}
    all_passed = True
    if Path(SF_GATES_BIN).exists():
        for gate_name in ("pii-phi", "zero-comments", "static-suite"):
            proc = _run(
                [
                    SF_GATES_BIN,
                    gate_name,
                    "--repo-dir",
                    worktree_dir,
                ],
                cwd=worktree_dir,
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

        sql_files = _select_contract_files(changed_files, deleted_files or set(), worktree_dir, ".sql")
        sql_res = _run_domain_contract_gate("sql-contract", sql_files, worktree_dir)
        if sql_res is not None:
            gate_results["sql-contract"] = sql_res
            if not sql_res["passed"]:
                all_passed = False

        opal_files = _select_contract_files(changed_files, deleted_files or set(), worktree_dir, ".opal")
        opal_res = _run_domain_contract_gate("opal-contract", opal_files, worktree_dir)
        if opal_res is not None:
            gate_results["opal-contract"] = opal_res
            if not opal_res["passed"]:
                all_passed = False
    else:
        all_passed = False
        gate_results["sf-gates"] = {
            "passed": False,
            "exit_code": 127,
            "stderr": f"missing {SF_GATES_BIN}",
        }
    return gate_results, all_passed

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


def _safe_oid_or_placeholder(val):
    if isinstance(val, str):
        s = val.strip()
        if FULL_HEX_SHA_RE.fullmatch(s):
            return s
    return "<invalid-oid>"


def _safe_int_or_placeholder(val):
    if not isinstance(val, bool) and isinstance(val, int):
        return str(val)
    return "<invalid-int>"


def _safe_enum(val, allowed):
    if isinstance(val, str):
        s = val.strip()
        if s in allowed:
            return s
    return None


def _safe_int(val):
    if not isinstance(val, bool) and isinstance(val, int):
        return val
    return None


def _validate_verdict_artifact(artifact_dir, state, head_sha, inputs=None, base_sha=""):
    resolved_artifact = Path(artifact_dir).resolve()
    verdict_path = (resolved_artifact / "code_review_verdict.json").resolve()
    if not verdict_path.is_file():
        return False, "missing code_review_verdict.json", {}
    verdict_data = _read_json(verdict_path)
    if not isinstance(verdict_data, dict):
        return False, "invalid code_review_verdict.json payload", {}
    verdict_val = str(verdict_data.get("verdict", "")).strip().lower()
    if verdict_val not in ("approve", "approved"):
        return False, "verdict is not approve", verdict_data
    reviewed_target = str(verdict_data.get("reviewed_target", "")).strip()
    if not head_sha or not FULL_HEX_SHA_RE.fullmatch(str(head_sha).strip()) or reviewed_target != head_sha:
        return (
            False,
            f"reviewed_target {_safe_oid_or_placeholder(reviewed_target)} != HEAD {_safe_oid_or_placeholder(head_sha)}",
            verdict_data,
        )

    expected_base_sha = str(base_sha or state.get("last_gate_base_sha") or state.get("base_sha") or "").strip()
    if not expected_base_sha or not FULL_HEX_SHA_RE.fullmatch(expected_base_sha):
        return False, "missing or invalid expected base_sha", verdict_data
    verdict_base_sha = str(verdict_data.get("base_sha", "")).strip()
    if verdict_base_sha != expected_base_sha:
        return (
            False,
            f"base_sha {_safe_oid_or_placeholder(verdict_base_sha)} != expected {expected_base_sha}",
            verdict_data,
        )

    findings = verdict_data.get("findings")
    findings_ok, findings_reason = _validate_findings_schema(findings)
    if not findings_ok:
        return False, f"malformed findings: {findings_reason}", verdict_data
    if _has_adverse_findings(findings):
        return False, "verdict must contain a findings list with zero blocking/major items", verdict_data

    expected_run_token = str(state.get("run_token", "")).strip()
    verdict_run_token = str(verdict_data.get("run_token", "")).strip()
    if not expected_run_token or verdict_run_token != expected_run_token:
        return False, "run_token mismatch in code_review_verdict.json", verdict_data

    expected_rework = state.get("rework_count")
    if isinstance(expected_rework, bool) or not isinstance(expected_rework, int) or expected_rework < 0:
        return False, "invalid state rework_count", verdict_data
    v_rework = verdict_data.get("rework_count")
    if isinstance(v_rework, bool) or not isinstance(v_rework, int) or v_rework != expected_rework:
        return (
            False,
            f"verdict rework_count {_safe_int_or_placeholder(v_rework)} != state rework_count {expected_rework}",
            verdict_data,
        )
    expected_attempt = state.get("last_gate_attempt_num")
    if expected_attempt is None:
        expected_attempt = state.get("last_gate_attempt_seq")
    if isinstance(expected_attempt, bool) or not isinstance(expected_attempt, int) or expected_attempt < 1:
        return False, "pr_state.json missing valid last_gate_attempt_num", verdict_data
    v_attempt = verdict_data.get("attempt")
    if isinstance(v_attempt, bool) or not isinstance(v_attempt, int) or v_attempt != expected_attempt:
        return (
            False,
            f"verdict attempt {_safe_int_or_placeholder(v_attempt)} != expected attempt {expected_attempt}",
            verdict_data,
        )

    spec = _required_review_spec(state, inputs=inputs)
    if spec.get("provenance_blocked_reason"):
        return False, spec["provenance_blocked_reason"], verdict_data
    reviewer_model = str(verdict_data.get("reviewer_model", "")).strip()
    reviewer_thinking = str(verdict_data.get("reviewer_thinking", "")).strip()
    if not reviewer_model:
        return False, "missing reviewer_model in code_review_verdict.json", verdict_data
    if not reviewer_thinking:
        return False, "missing reviewer_thinking in code_review_verdict.json", verdict_data
    if reviewer_model.lower() != spec["compiled_model"].strip().lower():
        return (
            False,
            f"reviewer_model mismatch for required {spec['mode']} reviewer {spec['compiled_model']!r}",
            verdict_data,
        )
    if reviewer_thinking.lower() != spec["compiled_thinking"].strip().lower():
        return (
            False,
            f"reviewer_thinking mismatch for required {spec['compiled_thinking']!r}",
            verdict_data,
        )
    if spec["prefer_cross_family"] and spec["effective_author_model"]:
        author_family = _model_family(spec["effective_author_model"])
        reviewer_family = _model_family(reviewer_model)
        if author_family and reviewer_family == author_family:
            return False, "same-family reviewer forbidden for effective author model", verdict_data

    local_gates_path = (resolved_artifact / "local_gates.json").resolve()
    if not local_gates_path.is_file():
        return False, "missing local_gates.json for HEAD gate verification", verdict_data
    local_gates_diag = _read_json(local_gates_path)
    if not isinstance(local_gates_diag, dict):
        return False, "invalid local_gates.json payload", verdict_data

    expected_gate_attempt_id = str(state.get("last_gate_attempt_id") or state.get("gate_attempt_id") or "").strip()
    expected_gate_digest = str(state.get("last_gate_digest") or "").strip()
    if not expected_gate_attempt_id:
        return False, "pr_state.json missing last_gate_attempt_id", verdict_data
    if not expected_gate_digest:
        return False, "pr_state.json missing last_gate_digest", verdict_data

    if str(local_gates_diag.get("run_token", "")).strip() != expected_run_token:
        return False, "local_gates.json run_token mismatch", verdict_data
    if str(local_gates_diag.get("head_sha", "")).strip() != head_sha:
        return False, "local_gates.json head_sha mismatch with HEAD", verdict_data
    if str(local_gates_diag.get("base_sha", "")).strip() != expected_base_sha:
        return False, "local_gates.json base_sha mismatch with expected base_sha", verdict_data
    if local_gates_diag.get("rework_count") != expected_rework:
        return (
            False,
            f"local_gates.json rework_count {_safe_int_or_placeholder(local_gates_diag.get('rework_count'))} != state rework_count {expected_rework}",
            verdict_data,
        )
    diag_attempt = local_gates_diag.get("attempt")
    if isinstance(diag_attempt, bool) or not isinstance(diag_attempt, int) or diag_attempt != expected_attempt:
        return (
            False,
            f"local_gates.json attempt {_safe_int_or_placeholder(diag_attempt)} != state attempt {expected_attempt}",
            verdict_data,
        )
    if str(local_gates_diag.get("gate_attempt_id") or "").strip() != expected_gate_attempt_id:
        return False, "local_gates.json gate_attempt_id mismatch with state", verdict_data
    verdict_gate_attempt_id = str(verdict_data.get("gate_attempt_id") or "").strip()
    if verdict_gate_attempt_id != expected_gate_attempt_id:
        return False, "gate_attempt_id mismatch in code_review_verdict.json", verdict_data

    gates_map = local_gates_diag.get("gates")
    executed_gates = local_gates_diag.get("executed_gates")
    if not isinstance(gates_map, dict) or not isinstance(executed_gates, list) or not executed_gates:
        return False, "local_gates.json missing gates or executed_gates", verdict_data
    recomputed_digest = _compute_pr_checkpoint_digest(
        expected_run_token,
        expected_rework,
        head_sha,
        expected_base_sha,
        expected_gate_attempt_id,
        executed_gates,
        gates_map,
        attempt=expected_attempt,
    )
    diag_digest = str(local_gates_diag.get("checkpoint_digest") or "").strip()
    verdict_digest = str(verdict_data.get("checkpoint_digest") or verdict_data.get("gate_digest") or "").strip()
    if recomputed_digest != expected_gate_digest or diag_digest != expected_gate_digest:
        return False, "checkpoint_digest mismatch between pr_state.json and local_gates.json", verdict_data
    if verdict_digest != expected_gate_digest:
        return False, "verdict checkpoint_digest mismatch", verdict_data

    required_gates = {"zero-comments", "pii-phi", "static-suite"}
    required_gates |= {str(g) for g in gates_map.keys() if str(g).strip()}
    required_gates |= {str(g) for g in executed_gates if str(g).strip()}
    if not required_gates.issubset(set(gates_map.keys())):
        return False, "local_gates.json missing required gates", verdict_data
    for gate_name, gate_entry in gates_map.items():
        if not isinstance(gate_entry, dict) or not gate_entry.get("passed"):
            safe_g = str(gate_name) if re.fullmatch(r"[A-Za-z0-9._-]{1,64}", str(gate_name)) else "<invalid-gate>"
            return False, f"local gate {safe_g!r} did not pass on HEAD", verdict_data
    gates_verified = verdict_data.get("gates_verified")
    if not isinstance(gates_verified, list) or not required_gates.issubset({str(g) for g in gates_verified}):
        return False, "gates_verified does not cover all required gates", verdict_data
    return True, "ok", verdict_data
def _request_copilot_review(repo_slug, pr_number, cwd=None, timeout=GRAPHQL_TIMEOUT_SECONDS):
    proc = _run(
        [
            GH_BIN,
            "api",
            "--method",
            "POST",
            f"repos/{repo_slug}/pulls/{pr_number}/requested_reviewers",
            "-f",
            "reviewers[]=copilot-pull-request-reviewer[bot]",
        ],
        cwd=cwd,
        check=False,
        timeout=timeout,
    )
    if proc.returncode != 0:
        return False
    try:
        resp = json.loads(proc.stdout or "{}")
    except json.JSONDecodeError:
        resp = {}
    if isinstance(resp, dict) and isinstance(resp.get("requested_reviewers"), list):
        for rev in resp["requested_reviewers"]:
            if isinstance(rev, dict) and _is_copilot_login(
                rev.get("login"),
                typename="Bot" if str(rev.get("type", "")).lower() == "bot" else rev.get("__typename"),
            ):
                return True
        return False
    return True


def _parse_context_list(value):
    if isinstance(value, (list, tuple, set)):
        return [str(v).strip() for v in value if str(v).strip()]
    text = str(value or "").strip()
    if not text:
        return []
    return [part.strip() for part in text.split(",") if part.strip()]


def _extract_content_text(content):
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts = []
        for item in content:
            if isinstance(item, dict):
                txt = item.get("text")
                if isinstance(txt, str):
                    parts.append(txt)
            elif isinstance(item, str):
                parts.append(item)
        return "\n".join(parts)
    return ""


def _parse_github_remote_slug(raw_url):
    if not isinstance(raw_url, str):
        return ""
    cleaned = raw_url.strip()
    if not cleaned or any(ch.isspace() or ord(ch) < 32 for ch in cleaned):
        return ""
    if "://" not in cleaned:
        m_scp = GITHUB_SCP_REMOTE_RE.fullmatch(cleaned)
        if not m_scp:
            return ""
        owner, repo = m_scp.group(1), m_scp.group(2)
        if owner in (".", "..") or repo in (".", ".."):
            return ""
        slug = f"{owner}/{repo}".lower()
        return slug if REPO_SLUG_RE.fullmatch(slug) else ""
    parts = urlsplit(cleaned)
    if parts.scheme.lower() not in ("https", "ssh", "git"):
        return ""
    if (parts.hostname or "").lower() != "github.com":
        return ""
    if parts.query or parts.fragment:
        return ""
    m_path = GITHUB_URL_PATH_RE.fullmatch(parts.path or "")
    if not m_path:
        return ""
    owner, repo = m_path.group(1), m_path.group(2)
    if owner in (".", "..") or repo in (".", ".."):
        return ""
    slug = f"{owner}/{repo}".lower()
    return slug if REPO_SLUG_RE.fullmatch(slug) else ""


def _text_has_mismatched_remote(text, target_repo_slug_lower):
    if not target_repo_slug_lower or not isinstance(text, str):
        return False
    for rm in GH_REPO_FLAG_RE.finditer(text):
        if rm.group(1).strip().lower() != target_repo_slug_lower:
            return True
    for tok_match in REMOTE_LIKE_TOKEN_RE.finditer(text):
        tok = tok_match.group(0).rstrip(".,;)]}")
        slug = _parse_github_remote_slug(tok)
        if not slug or slug != target_repo_slug_lower:
            return True
    return False


GIT_COMMIT_VALUE_LONG_OPTS = frozenset(
    {
        "--message",
        "--file",
        "--template",
        "--reuse-message",
        "--reedit-message",
        "--fixup",
        "--squash",
        "--author",
        "--date",
        "--cleanup",
        "--pathspec-from-file",
        "--trailer",
    }
)
GIT_COMMIT_FORBIDDEN_LONG_PREFIXES = (
    "--verbose",
    "--no-verbose",
    "--dry-run",
    "--porcelain",
    "--short",
    "--long",
    "--status",
    "--branch",
    "--git-dir",
    "--work-tree",
)


def _git_commit_options_safe(rest):
    j = 0
    n = len(rest)
    while j < n:
        tok = rest[j]
        if tok == "--":
            break
        if tok.startswith("--") and len(tok) > 2:
            opt_name = tok.split("=", 1)[0].lower()
            if len(opt_name) >= 3:
                for forbidden in GIT_COMMIT_FORBIDDEN_LONG_PREFIXES:
                    if opt_name == forbidden or forbidden.startswith(opt_name) or opt_name.startswith(forbidden):
                        return False
            if "=" not in tok and opt_name in GIT_COMMIT_VALUE_LONG_OPTS:
                if j + 1 >= n:
                    return False
                j += 2
                continue
            j += 1
            continue
        if tok.startswith("-") and len(tok) > 1:
            cluster = tok[1:]
            consumed_next = False
            for k, ch in enumerate(cluster):
                if ch in ("v", "z"):
                    return False
                if ch in ("m", "F", "C", "c", "t"):
                    if k == len(cluster) - 1:
                        if j + 1 >= n:
                            return False
                        consumed_next = True
                    break
            j += 2 if consumed_next else 1
            continue
        j += 1
    return True


def _classify_shell_producer(cmd_str, session_cwd, resolved_repo, target_repo_slug_lower=""):
    if not isinstance(cmd_str, str) or not cmd_str.strip():
        return set()
    stripped = cmd_str.strip()
    if "$(" in stripped or "`" in stripped or ">" in stripped or "<" in stripped:
        return set()
    if _text_has_mismatched_remote(stripped, target_repo_slug_lower):
        return set()
    segments = [seg.strip() for seg in SHELL_SEP_RE.split(stripped) if seg.strip()]
    if not segments:
        return set()
    effective_cwd = Path(session_cwd) if session_cwd else Path(resolved_repo)
    saw_commit = False
    for seg in segments:
        try:
            tokens = shlex.split(seg, posix=True)
        except ValueError:
            return set()
        if not tokens:
            continue
        head = tokens[0]
        head_base = Path(head).name.lower()
        if head_base == "cd":
            if len(tokens) != 2:
                return set()
            target_dir = Path(tokens[1])
            try:
                effective_cwd = (target_dir if target_dir.is_absolute() else (effective_cwd / target_dir)).resolve()
            except OSError:
                return set()
            continue
        if head_base != "git":
            return set()
        idx = 1
        cmd_cwd = effective_cwd
        while idx < len(tokens):
            tok = tokens[idx]
            if tok == "-C":
                if idx + 1 >= len(tokens):
                    return set()
                cpath = Path(tokens[idx + 1])
                try:
                    cmd_cwd = (cpath if cpath.is_absolute() else (cmd_cwd / cpath)).resolve()
                except OSError:
                    return set()
                idx += 2
                continue
            if tok.startswith("-C") and len(tok) > 2:
                cpath = Path(tok[2:])
                try:
                    cmd_cwd = (cpath if cpath.is_absolute() else (cmd_cwd / cpath)).resolve()
                except OSError:
                    return set()
                idx += 1
                continue
            if tok.startswith("-"):
                return set()
            break
        if idx >= len(tokens):
            return set()
        subcmd = tokens[idx].lower()
        if subcmd not in ALLOWED_COMMIT_SUBCMDS:
            return set()
        if subcmd == "commit":
            rest = tokens[idx + 1 :]
            if not _git_commit_options_safe(rest):
                return set()
            if saw_commit:
                return set()
            try:
                resolved_cmd_cwd = str(cmd_cwd.resolve())
            except OSError:
                return set()
            if resolved_cmd_cwd != resolved_repo:
                return set()
            saw_commit = True
    return {"commit"} if saw_commit else set()


def _extract_producing_tool_calls(msg, session_cwd, resolved_repo, target_repo_slug_lower=""):
    content = msg.get("content")
    if not isinstance(content, list):
        return []
    calls = []
    for item in content:
        if not isinstance(item, dict):
            continue
        itype = str(item.get("type") or "").strip()
        if itype not in ("toolCall", "tool_call"):
            continue
        call_id = str(item.get("id") or "").strip()
        if not call_id:
            continue
        tname = str(item.get("name") or "").strip()
        if tname != "bash":
            continue
        raw_args = item.get("arguments")
        if isinstance(raw_args, str):
            try:
                args = json.loads(raw_args)
            except json.JSONDecodeError:
                args = {}
        elif isinstance(raw_args, dict):
            args = raw_args
        else:
            args = {}
        cmd_str = args.get("command") if isinstance(args, dict) else ""
        if not isinstance(cmd_str, str):
            continue
        kinds = _classify_shell_producer(cmd_str, session_cwd, resolved_repo, target_repo_slug_lower)
        if kinds:
            calls.append({"call_id": call_id, "kinds": kinds, "tool_name": tname})
    return calls


def _resolve_oid_prefix_in_repo(resolved_repo, oid_prefix, target_sha_lower):
    if not (Path(resolved_repo) / ".git").exists():
        return False
    clean_prefix = str(oid_prefix or "").strip().lower()
    if not re.fullmatch(r"[0-9a-f]{7,40}", clean_prefix):
        return False
    if not target_sha_lower.startswith(clean_prefix):
        return False
    proc = _run(
        [GIT_BIN, "rev-parse", "--verify", f"{clean_prefix}^{{commit}}"],
        cwd=resolved_repo,
        check=False,
        timeout=10,
    )
    return proc.returncode == 0 and (proc.stdout or "").strip().lower() == target_sha_lower


def _repo_origin_slug(resolved_repo):
    if not (Path(resolved_repo) / ".git").exists():
        return ""
    proc = _run(
        [GIT_BIN, "remote", "get-url", "origin"],
        cwd=resolved_repo,
        check=False,
        timeout=5,
    )
    if proc.returncode != 0:
        return ""
    return _parse_github_remote_slug(proc.stdout or "")


def _collect_owner_transcript_files():
    files = []
    seen = set()
    owner_sid = os.environ.get("SF_FACTORY_OWNER_SESSION", "").strip()
    art_root = _resolve_session_artifacts_root()
    try:
        owner_dir = _resolve_owner_artifact_dir()
    except RuntimeError:
        owner_dir = None
    roots_to_scan = []
    if owner_dir is not None and owner_dir.is_dir():
        roots_to_scan.append(owner_dir)
    if owner_sid and art_root.is_dir():
        for owner_jsonl in sorted(art_root.rglob(f"{owner_sid}.jsonl")):
            if owner_jsonl.parent.is_dir():
                roots_to_scan.append(owner_jsonl.parent)
    for root in roots_to_scan:
        for jf in sorted(root.rglob("*.jsonl")):
            if not jf.is_file() or jf.is_symlink():
                continue
            try:
                rj = jf.resolve()
            except OSError:
                continue
            if rj not in seen:
                seen.add(rj)
                files.append(jf)
    return files


def _verify_producer_output(kinds, out_text, target_sha_lower, target_repo_slug_lower=""):
    if _text_has_mismatched_remote(out_text, target_repo_slug_lower):
        return set()
    matched_prefixes = set()
    if "commit" in kinds:
        header_oids = []
        for raw_line in out_text.splitlines():
            cm = COMMIT_HEADER_LINE_RE.match(raw_line)
            if cm:
                header_oids.append(cm.group(1).lower())
        if len(header_oids) != 1:
            return set()
        oid_prefix = header_oids[0]
        if target_sha_lower.startswith(oid_prefix):
            matched_prefixes.add(oid_prefix)
    return matched_prefixes


def _producing_models_in_transcript(jsonl_file, resolved_repo, target_sha_lower, target_repo_slug=""):
    try:
        raw_text = jsonl_file.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return set()
    if target_sha_lower[:7] not in raw_text.lower():
        return set()
    target_repo_slug_lower = str(target_repo_slug or "").strip().lower()
    cwd_exact = False
    session_cwd = ""
    active_model = ""
    pending_calls = {}
    verified_prefixes_by_model = {}
    for line in raw_text.splitlines():
        if not line.strip():
            continue
        try:
            row = json.loads(line)
        except json.JSONDecodeError:
            continue
        if not isinstance(row, dict):
            continue
        rtype = str(row.get("type") or "").strip()
        if rtype == "session":
            row_cwd = str(row.get("cwd") or "").strip()
            if row_cwd:
                session_cwd = row_cwd
                try:
                    if str(Path(row_cwd).resolve()) == resolved_repo:
                        cwd_exact = True
                except OSError:
                    pass
        elif rtype == "model_change":
            prov = str(row.get("provider", "")).strip()
            mid = str(row.get("modelId") or row.get("model") or "").strip()
            active_model = (f"{prov}/{mid}" if (prov and "/" not in mid and mid) else mid).lower()
        elif rtype == "message":
            msg = row.get("message") if isinstance(row.get("message"), dict) else row
            role = str(msg.get("role") or "").strip()
            if role == "assistant":
                for call_rec in _extract_producing_tool_calls(
                    msg, session_cwd, resolved_repo, target_repo_slug_lower
                ):
                    if active_model:
                        pending_calls[call_rec["call_id"]] = {
                            "model": active_model,
                            "kinds": call_rec["kinds"],
                            "tool_name": call_rec.get("tool_name", "bash"),
                        }
            elif role == "toolResult":
                call_id = str(msg.get("toolCallId") or "").strip()
                if not call_id or call_id not in pending_calls:
                    continue
                call_info = pending_calls.pop(call_id)
                details = msg.get("details")
                if details is not None and not isinstance(details, dict):
                    continue
                if not _has_valid_error_flags(msg, details, require_top_is_error=True):
                    continue
                if "exitCode" in msg and not _is_exact_int_zero(msg.get("exitCode")):
                    continue
                if "exit_code" in msg and not _is_exact_int_zero(msg.get("exit_code")):
                    continue
                if isinstance(details, dict):
                    if "exitCode" in details and not _is_exact_int_zero(details.get("exitCode")):
                        continue
                    if "exit_code" in details and not _is_exact_int_zero(details.get("exit_code")):
                        continue
                out_text = _extract_content_text(msg.get("content"))
                prefixes = _verify_producer_output(
                    call_info["kinds"], out_text, target_sha_lower, target_repo_slug_lower
                )
                if prefixes:
                    verified_prefixes_by_model.setdefault(call_info["model"], set()).update(prefixes)
            elif role == "bashExecution":
                details = msg.get("details")
                if details is not None and not isinstance(details, dict):
                    continue
                if not _has_valid_error_flags(msg, details, require_top_is_error=False):
                    continue
                if "exitCode" not in msg and "exit_code" not in msg:
                    continue
                if "exitCode" in msg and not _is_exact_int_zero(msg.get("exitCode")):
                    continue
                if "exit_code" in msg and not _is_exact_int_zero(msg.get("exit_code")):
                    continue
                if isinstance(details, dict):
                    if "exitCode" in details and not _is_exact_int_zero(details.get("exitCode")):
                        continue
                    if "exit_code" in details and not _is_exact_int_zero(details.get("exit_code")):
                        continue
                out_text = str(msg.get("output") or _extract_content_text(msg.get("content")))
                cmd_str = str(msg.get("command") or "")
                kinds = _classify_shell_producer(cmd_str, session_cwd, resolved_repo, target_repo_slug_lower)
                if kinds and active_model:
                    prefixes = _verify_producer_output(
                        kinds, out_text, target_sha_lower, target_repo_slug_lower
                    )
                    if prefixes:
                        verified_prefixes_by_model.setdefault(active_model, set()).update(prefixes)
    if not cwd_exact:
        return set()
    confirmed_models = set()
    for model_name, prefixes in verified_prefixes_by_model.items():
        if any(_resolve_oid_prefix_in_repo(resolved_repo, p, target_sha_lower) for p in prefixes):
            confirmed_models.add(model_name)
    return confirmed_models



def _load_initial_author_attestation(artifact_dir, repo_dir, head_sha, run_token, author_model, repo_slug=""):
    target_sha = str(head_sha or "").strip().lower()
    target_model = str(author_model or "").strip().lower()
    if not FULL_HEX_SHA_RE.fullmatch(target_sha) or not target_model or not repo_dir:
        return False
    try:
        canonical_target_slug = _canonical_repo_slug(repo_slug)
    except ValueError:
        return False
    try:
        resolved_repo = str(Path(repo_dir).resolve())
    except OSError:
        return False
    if not (Path(resolved_repo) / ".git").exists():
        return False
    origin_slug = _repo_origin_slug(resolved_repo)
    if not origin_slug or origin_slug != canonical_target_slug:
        return False
    if not _resolve_oid_prefix_in_repo(resolved_repo, target_sha, target_sha):
        return False
    all_producing_models = set()
    for jsonl_file in _collect_owner_transcript_files():
        all_producing_models.update(
            _producing_models_in_transcript(
                jsonl_file, resolved_repo, target_sha, target_repo_slug=canonical_target_slug
            )
        )
    if not all_producing_models:
        return False
    return all_producing_models == {target_model}
def setup_worktree(inputs):
    repo_dir = inputs["repo_dir"]
    repo_slug = inputs["repo_slug"]
    canonical_repo, canonical_pr = _canonical_pr_key(repo_slug, inputs["pr_number"])
    pr_number = str(canonical_pr)
    require_ci = _parse_bool_flag(inputs.get("require_ci", True), default=True)
    require_copilot = _parse_bool_flag(inputs.get("require_copilot", True), default=True)
    required_checks = _parse_context_list(inputs.get("required_checks", ""))
    trusted_ci_contexts = _parse_context_list(inputs.get("trusted_ci_contexts", ""))
    compiled_roles = _load_compiled_roles()
    _assert_all_compiled_roles_match(compiled_roles)
    pr_proc = _run(
        [
            GH_BIN,
            "pr",
            "view",
            pr_number,
            "--repo",
            repo_slug,
            "--json",
            "headRefName,headRefOid,baseRefName",
        ],
        cwd=repo_dir,
        timeout=GRAPHQL_TIMEOUT_SECONDS,
    )
    pr_meta = _loads_json_strict(pr_proc.stdout or "", "gh pr view returned invalid JSON")
    if not isinstance(pr_meta, dict):
        raise RuntimeError("gh pr view returned non-object payload")
    raw_head_branch = pr_meta.get("headRefName")
    raw_head_sha = pr_meta.get("headRefOid")
    if not isinstance(raw_head_branch, str) or not raw_head_branch.strip():
        raise RuntimeError("gh pr view returned missing headRefName")
    if not isinstance(raw_head_sha, str) or not raw_head_sha.strip():
        raise RuntimeError("gh pr view returned missing headRefOid")
    head_branch = raw_head_branch.strip()
    head_sha = raw_head_sha.strip()
    raw_base_branch = pr_meta.get("baseRefName")
    base_branch = raw_base_branch.strip() if isinstance(raw_base_branch, str) and raw_base_branch.strip() else "main"
    safe_repo = _sanitize_slug(canonical_repo)
    run_token = uuid.uuid4().hex[:10]
    tmp_root = Path(tempfile.gettempdir()) if os.name == "nt" else Path("/tmp")
    worktree_dir = str(tmp_root / f"sf-wt-{safe_repo}-pr{pr_number}-{run_token}")
    artifact_dir = str(tmp_root / f"sf-artifacts-{safe_repo}-pr{pr_number}-{run_token}")
    _safe_mkdir(artifact_dir)
    _atomic_write_json(Path(artifact_dir) / "pinned_roles.json", compiled_roles)
    cfg_path = _sf_config_path()
    if _safe_is_file(cfg_path):
        _safe_copy2(cfg_path, Path(artifact_dir) / "pinned_sf_config.toml")

    _run([GIT_BIN, "fetch", "origin", head_branch], cwd=repo_dir)
    _run(
        [GIT_BIN, "worktree", "add", "--force", "--detach", worktree_dir, f"origin/{head_branch}"],
        cwd=repo_dir,
    )
    worktree_created = True
    try:
        _atomic_write_json(
            Path(artifact_dir) / "worktree_ownership.json",
            {
                "repo_dir": str(Path(repo_dir).resolve()),
                "worktree_dir": str(Path(worktree_dir).resolve()),
                "worktree_owned": True,
                "run_token": run_token,
            },
        )
        author_model = str(inputs.get("author_model", "") or "").strip()
        cfg = _load_sf_config_data()
        fixer_model = str(compiled_roles.get("fixer", {}).get("model", DEFAULT_FIXER_MODEL))
        fast_fixer_model = str(compiled_roles.get("fast_fixer", {}).get("model", DEFAULT_FAST_FIXER_MODEL))
        author_known = bool(author_model) and _is_known_allowed_model(author_model, cfg=cfg)
        initial_author_attested = False
        if not author_model:
            author_provenance = "unknown"
            initial_family = ""
        elif not author_known:
            author_provenance = "unrecognized_author_model"
            initial_family = ""
        else:
            attested = _load_initial_author_attestation(artifact_dir, repo_dir, head_sha, run_token, author_model, repo_slug=repo_slug)
            initial_author_attested = bool(attested)
            author_provenance = "attested" if attested else "unverified_initial"
            initial_family = _model_family(author_model) if attested else ""
        temp_state = {
            "author_model": author_model,
            "effective_author_model": author_model,
            "author_provenance": author_provenance,
            "initial_author_attested": initial_author_attested,
            "author_families_seen": [initial_family] if initial_family else [],
            "resolved_roles": compiled_roles,
        }
        spec = _required_review_spec(temp_state, inputs=inputs)
        if spec.get("provenance_blocked_reason"):
            raise RuntimeError(f"cannot initialize pr-converge: {spec['provenance_blocked_reason']}")
        state_file = str(Path(artifact_dir) / "pr_state.json")
        _atomic_write_json(
            state_file,
            {
                "run_token": run_token,
                "repo_slug": repo_slug,
                "canonical_repo_slug": canonical_repo,
                "repo_dir": repo_dir,
                "pr_number": pr_number,
                "head_branch": head_branch,
                "base_branch": base_branch,
                "worktree_dir": worktree_dir,
                "worktree_owned": True,
                "artifact_dir": artifact_dir,
                "head_sha": head_sha,
                "base_sha": "",
                "author_model": author_model,
                "effective_author_model": author_model,
                "author_provenance": author_provenance,
                "initial_author_attested": initial_author_attested,
                "author_families_seen": [initial_family] if initial_family else [],
                "author_history": [author_model] if author_known else [],
                "fixer_model": fixer_model,
                "fast_fixer_model": fast_fixer_model,
                "last_fixer_mode": "",
                "last_fix_route": "",
                "rework_count": 0,
                "max_reworks": DEFAULT_MAX_REWORKS,
                "poll_round": 0,
                "last_poll_seq": 0,
                "max_poll_rounds": DEFAULT_MAX_POLL_ROUNDS,
                "require_ci": require_ci,
                "require_copilot": require_copilot,
                "required_checks": required_checks,
                "trusted_ci_contexts": trusted_ci_contexts,
                "expect_copilot_review": require_copilot,
                "copilot_requested_for_sha": "",
                "dispositioned_comment_ids": [],
                "last_push_at": "",
                "resolved_roles": compiled_roles,
                "required_review_mode": spec["mode"],
                "configured_reviewer_model": spec["configured_model"],
                "configured_reviewer_thinking": spec["configured_thinking"],
                "compiled_reviewer_model": spec["compiled_model"],
                "compiled_reviewer_thinking": spec["compiled_thinking"],
                "reviewer_model": spec["compiled_model"],
                "reviewer_thinking": spec["compiled_thinking"],
            },
        )
        return {
            "info": {
                "worktree_dir": worktree_dir,
                "state_file": state_file,
                "artifact_dir": artifact_dir,
                "head_branch": head_branch,
                "head_sha": head_sha,
                "run_token": run_token,
                "reviewer_model": spec["compiled_model"],
                "reviewer_thinking": spec["compiled_thinking"],
            }
        }
    except BaseException:
        if worktree_created:
            try:
                _remove_worktree(repo_dir, worktree_dir, cleanup_deadline=time.monotonic() + 12.0)
            except Exception:
                pass
        raise

def _remaining_call_timeout(hard_deadline, cap=GRAPHQL_TIMEOUT_SECONDS):
    if hard_deadline is None:
        return cap
    remaining = hard_deadline - time.monotonic()
    if remaining <= 2.0:
        raise TimeoutError(f"poll_pr monotonic deadline budget exceeded ({remaining:.2f}s left)")
    return min(float(cap), max(1.0, remaining - 1.0))


def _fetch_branch_ruleset_checks(owner, name, base_ref_name, hard_deadline=None):
    if not base_ref_name:
        return [], False, False
    timeout = _remaining_call_timeout(hard_deadline, cap=GRAPHQL_TIMEOUT_SECONDS)
    proc = _run(
        [
            GH_BIN,
            "api",
            f"repos/{owner}/{name}/rules/branches/{base_ref_name}",
        ],
        check=False,
        timeout=timeout,
    )
    if proc.returncode != 0:
        return [], False, False
    raw_out = (proc.stdout or "").strip()
    if not raw_out:
        return [], False, False
    try:
        rules = json.loads(raw_out)
    except json.JSONDecodeError:
        return [], False, False
    if not isinstance(rules, list):
        return [], False, False
    specs = []
    strict_required = False
    for rule in rules:
        if not isinstance(rule, dict):
            return specs, False, strict_required
        rtype = rule.get("type")
        if not isinstance(rtype, str) or not rtype.strip():
            return specs, False, strict_required
        if rtype.strip() != "required_status_checks":
            continue
        params = rule.get("parameters")
        if not isinstance(params, dict):
            return specs, False, strict_required
        if "strict_required_status_checks_policy" not in params:
            return specs, False, strict_required
        strict_val = params["strict_required_status_checks_policy"]
        if not isinstance(strict_val, bool):
            return specs, False, strict_required
        if strict_val:
            strict_required = True
        if "required_status_checks" not in params:
            return specs, False, strict_required
        rsc_list = params["required_status_checks"]
        if not isinstance(rsc_list, list) or len(rsc_list) == 0:
            return specs, False, strict_required
        for item in rsc_list:
            if not isinstance(item, dict):
                return specs, False, strict_required
            raw_ctx = item.get("context")
            if not isinstance(raw_ctx, str) or not raw_ctx.strip():
                return specs, False, strict_required
            ctx = raw_ctx.strip()
            int_id = item.get("integration_id")
            if int_id is not None and (isinstance(int_id, bool) or not isinstance(int_id, int)):
                return specs, False, strict_required
            specs.append(
                {
                    "context": ctx,
                    "app_id": int_id,
                }
            )
    return specs, True, strict_required


def _fetch_legacy_branch_protection_checks(
    owner,
    name,
    base_ref_name,
    has_graphql_required=False,
    bpr_present=False,
    bpr_schema_ok=True,
    hard_deadline=None,
):
    if not base_ref_name:
        return [], False, False
    timeout = _remaining_call_timeout(hard_deadline, cap=GRAPHQL_TIMEOUT_SECONDS)
    proc = _run(
        [
            GH_BIN,
            "api",
            f"repos/{owner}/{name}/branches/{base_ref_name}/protection/required_status_checks",
        ],
        check=False,
        timeout=timeout,
    )
    if proc.returncode != 0:
        if has_graphql_required or not bpr_schema_ok:
            return [], False, False
        err_blob = f"{proc.stdout or ''} {proc.stderr or ''}".lower()
        if bpr_present:
            is_clean_404 = "404" in err_blob and "required status checks not enabled" in err_blob
        else:
            is_clean_404 = "404" in err_blob and (
                "branch not protected" in err_blob
                or "required status checks not enabled" in err_blob
                or "not found" in err_blob
            )
        if is_clean_404:
            return [], True, False
        return [], False, False
    raw_out = (proc.stdout or "").strip()
    if not raw_out:
        return [], False, False
    try:
        payload = json.loads(raw_out)
    except json.JSONDecodeError:
        return [], False, False
    if not isinstance(payload, dict):
        return [], False, False
    if "strict" not in payload or not isinstance(payload["strict"], bool):
        return [], False, False
    strict_required = bool(payload["strict"])
    raw_checks = payload.get("checks")
    raw_contexts = payload.get("contexts")
    if raw_checks is not None and not isinstance(raw_checks, list):
        return [], False, strict_required
    if raw_contexts is not None and not isinstance(raw_contexts, list):
        return [], False, strict_required
    if raw_checks is None and raw_contexts is None:
        return [], False, strict_required
    checks_specs = []
    if isinstance(raw_checks, list):
        for item in raw_checks:
            if not isinstance(item, dict):
                return [], False, strict_required
            raw_ctx = item.get("context")
            if not isinstance(raw_ctx, str) or not raw_ctx.strip():
                return [], False, strict_required
            ctx = raw_ctx.strip()
            app_id = item.get("app_id")
            if app_id is not None and (isinstance(app_id, bool) or not isinstance(app_id, int)):
                return [], False, strict_required
            checks_specs.append(
                {
                    "context": ctx,
                    "app_id": app_id,
                    "source": "branch_protection",
                }
            )
    ctx_list = []
    if isinstance(raw_contexts, list):
        for c in raw_contexts:
            if not isinstance(c, str) or not c.strip():
                return [], False, strict_required
            ctx_list.append(c.strip())
    if isinstance(raw_checks, list) and isinstance(raw_contexts, list):
        checks_ctx_set = {s["context"] for s in checks_specs}
        contexts_set = set(ctx_list)
        union_specs = list(checks_specs)
        for c in ctx_list:
            if c not in checks_ctx_set:
                union_specs.append({"context": c, "app_id": None, "source": "branch_protection"})
        if checks_ctx_set != contexts_set:
            return union_specs, False, strict_required
        return union_specs, True, strict_required
    if isinstance(raw_checks, list):
        return checks_specs, True, strict_required
    return (
        [{"context": c, "app_id": None, "source": "branch_protection"} for c in ctx_list],
        True,
        strict_required,
    )



def _validate_backward_conn(conn, conn_label, incomplete_reasons):
    if not isinstance(conn, dict):
        raise RuntimeError(f"incomplete GitHub GraphQL PR snapshot: {conn_label} is null or invalid")
    nodes = conn.get("nodes")
    if not isinstance(nodes, list) or not all(isinstance(el, dict) for el in nodes):
        raise RuntimeError(f"incomplete GitHub GraphQL PR snapshot: {conn_label} is null or invalid")
    pinfo = conn.get("pageInfo")
    if (
        not isinstance(pinfo, dict)
        or "hasPreviousPage" not in pinfo
        or not isinstance(pinfo.get("hasPreviousPage"), bool)
    ):
        raise RuntimeError(f"incomplete GitHub GraphQL PR snapshot: invalid {conn_label}.pageInfo")
    if "hasNextPage" in pinfo and not isinstance(pinfo.get("hasNextPage"), bool):
        raise RuntimeError(f"incomplete GitHub GraphQL PR snapshot: invalid {conn_label}.pageInfo")
    if pinfo["hasPreviousPage"] is True or pinfo.get("hasNextPage") is True:
        incomplete_reasons.append(conn_label)
    return nodes


def _validate_forward_conn(conn, conn_label, incomplete_reasons):
    if not isinstance(conn, dict):
        raise RuntimeError(f"incomplete GitHub GraphQL PR snapshot: {conn_label} is null or invalid")
    nodes = conn.get("nodes")
    if not isinstance(nodes, list) or not all(isinstance(el, dict) for el in nodes):
        raise RuntimeError(f"incomplete GitHub GraphQL PR snapshot: {conn_label} is null or invalid")
    pinfo = conn.get("pageInfo")
    if (
        not isinstance(pinfo, dict)
        or "hasNextPage" not in pinfo
        or not isinstance(pinfo.get("hasNextPage"), bool)
    ):
        raise RuntimeError(f"incomplete GitHub GraphQL PR snapshot: invalid {conn_label}.pageInfo")
    if "hasPreviousPage" in pinfo and not isinstance(pinfo.get("hasPreviousPage"), bool):
        raise RuntimeError(f"incomplete GitHub GraphQL PR snapshot: invalid {conn_label}.pageInfo")
    if pinfo["hasNextPage"] is True or pinfo.get("hasPreviousPage") is True:
        incomplete_reasons.append(conn_label)
    return nodes


def _graphql_pr_snapshot(owner, name, pr_number, hard_deadline=None, include_rulesets=False):
    query = """
    query($owner: String!, $name: String!, $number: Int!, $cursor: String) {
      viewer { login }
      repository(owner: $owner, name: $name) {
        pullRequest(number: $number) {
          headRefOid
          baseRefName
          baseRefOid
          baseRef {
            name
            branchProtectionRule {
              requiresStatusChecks
              requiresStrictStatusChecks
              requiredStatusCheckContexts
            }
          }
          author { __typename login }
          reviewRequests(first: 20) {
            pageInfo { hasNextPage }
            nodes {
              requestedReviewer {
                __typename
                ... on User { login }
                ... on Bot { login }
                ... on Mannequin { login }
              }
            }
          }
          reviewThreads(first: 100, after: $cursor) {
            pageInfo { hasNextPage endCursor }
            nodes {
              id
              isResolved
              isOutdated
              path
              line
              comments(last: 50) {
                pageInfo { hasPreviousPage }
                nodes {
                  id
                  author { __typename login }
                  body
                  createdAt
                  url
                }
              }
            }
          }
          reviews(last: 100) {
            pageInfo { hasPreviousPage }
            nodes {
              id
              author { __typename login }
              state
              body
              submittedAt
              commit { oid }
            }
          }
          comments(last: 100) {
            pageInfo { hasPreviousPage }
            nodes {
              id
              author { __typename login }
              body
              createdAt
              url
            }
          }
          commits(last: 1) {
            nodes {
              commit {
                oid
                committedDate
                statusCheckRollup {
                  contexts(first: 100) {
                    pageInfo { hasNextPage }
                    nodes {
                      __typename
                      ... on CheckRun { name status conclusion checkSuite { app { databaseId slug } } }
                      ... on StatusContext { context state }
                    }
                  }
                }
              }
            }
          }
        }
      }
    }
    """
    threads = []
    cursor = None
    page_zero_head = None
    page_zero_base_sha = None
    page_zero_base_ref_name = None
    page_zero_bpr_sig = None
    head_sha = ""
    base_sha = ""
    base_ref_name = ""
    head_committed_at = ""
    pr_author = ""
    viewer_login = ""
    reviews = []
    comments = []
    requested_reviewers = []
    requested_logins = []
    checks = []
    required_status_checks = []
    required_check_specs = []
    branch_rules_verified = False
    bpr_present = False
    bpr_schema_ok = True
    gql_requires_checks = False
    gql_strict = False
    incomplete_reasons = []
    pages = 0
    has_more_threads = False
    seen_cursors = set()
    while pages < MAX_GRAPHQL_PAGES:
        pages += 1
        call_timeout = _remaining_call_timeout(hard_deadline, cap=GRAPHQL_TIMEOUT_SECONDS)
        cmd = [
            GH_BIN,
            "api",
            "graphql",
            "-f",
            f"query={query}",
            "-F",
            f"owner={owner}",
            "-F",
            f"name={name}",
            "-F",
            f"number={int(pr_number)}",
        ]
        if cursor:
            cmd.extend(["-f", f"cursor={cursor}"])
        proc = _run(cmd, check=False, timeout=call_timeout)
        if proc.returncode != 0:
            raise RuntimeError(
                f"GitHub GraphQL PR snapshot command failed (exit_code={proc.returncode}, pr={int(pr_number)}, page={pages})"
            )
        data = _loads_json_strict(
            proc.stdout or "{}",
            f"GitHub GraphQL PR snapshot returned invalid JSON (pr={int(pr_number)}, page={pages})",
        )
        if not isinstance(data, dict):
            raise RuntimeError(
                f"GitHub GraphQL PR snapshot returned non-object payload (pr={int(pr_number)}, page={pages})"
            )
        if data.get("errors"):
            err_cnt = len(data["errors"]) if isinstance(data.get("errors"), list) else 1
            raise RuntimeError(
                f"GitHub GraphQL PR snapshot returned GraphQL errors (error_count={err_cnt}, pr={int(pr_number)})"
            )
        pr = ((data.get("data") or {}).get("repository") or {}).get("pullRequest")
        viewer_obj = (data.get("data") or {}).get("viewer") or {}
        if isinstance(viewer_obj, dict) and viewer_obj.get("login"):
            viewer_login = str(viewer_obj.get("login") or "").strip()
        if not isinstance(pr, dict):
            raise RuntimeError("incomplete GitHub GraphQL PR snapshot: pullRequest is null")
        page_head = str(pr.get("headRefOid") or "").strip()
        if not page_head:
            raise RuntimeError("incomplete GitHub GraphQL PR snapshot: missing headRefOid")
        if page_zero_head is None:
            page_zero_head = page_head
        elif page_head != page_zero_head:
            safe_prev = page_zero_head if FULL_HEX_SHA_RE.fullmatch(page_zero_head) else "<invalid-oid>"
            safe_curr = page_head if FULL_HEX_SHA_RE.fullmatch(page_head) else "<invalid-oid>"
            raise RuntimeError(
                f"PR HEAD changed mid-GraphQL pagination ({safe_prev} -> {safe_curr})"
            )
        head_sha = page_zero_head
        page_base_sha = str(pr.get("baseRefOid") or "").strip()
        raw_base_ref = pr.get("baseRef")
        base_ref_obj = raw_base_ref if isinstance(raw_base_ref, dict) else {}
        raw_outer_base_name = pr.get("baseRefName")
        outer_base_name = raw_outer_base_name.strip() if isinstance(raw_outer_base_name, str) else ""
        raw_nested_base_name = base_ref_obj.get("name") if isinstance(raw_base_ref, dict) else None
        nested_base_name = raw_nested_base_name.strip() if isinstance(raw_nested_base_name, str) else ""
        if isinstance(raw_base_ref, dict) and outer_base_name and nested_base_name and outer_base_name != nested_base_name:
            raise RuntimeError("PR baseRef.name disagrees with baseRefName")
        page_base_ref_name = outer_base_name or nested_base_name
        if page_zero_base_sha is None:
            page_zero_base_sha = page_base_sha
        elif page_base_sha != page_zero_base_sha:
            raise RuntimeError("PR base changed mid-GraphQL pagination")
        if page_zero_base_ref_name is None:
            page_zero_base_ref_name = page_base_ref_name
        elif page_base_ref_name != page_zero_base_ref_name:
            raise RuntimeError("PR base changed mid-GraphQL pagination")
        base_sha = page_zero_base_sha
        base_ref_name = page_zero_base_ref_name
        pr_author = (pr.get("author") or {}).get("login") or ""
        bpr = base_ref_obj.get("branchProtectionRule")
        page_required_status_checks = []
        page_required_check_specs = []
        page_bpr_present = bpr is not None
        page_bpr_schema_ok = True
        if (
            not FULL_HEX_SHA_RE.fullmatch(page_base_sha)
            or not outer_base_name
            or not isinstance(raw_base_ref, dict)
            or not nested_base_name
            or outer_base_name != nested_base_name
            or "branchProtectionRule" not in raw_base_ref
        ):
            page_bpr_schema_ok = False
        page_gql_requires_checks = False
        page_gql_strict = False
        if bpr is not None:
            if not isinstance(bpr, dict) or len(bpr) == 0:
                page_bpr_schema_ok = False
            else:
                req_ctxs = bpr.get("requiredStatusCheckContexts")
                if "requiresStatusChecks" in bpr:
                    req_flag = bpr.get("requiresStatusChecks")
                    if not isinstance(req_flag, bool):
                        page_bpr_schema_ok = False
                    else:
                        page_gql_requires_checks = req_flag
                else:
                    page_bpr_schema_ok = False
                    page_gql_requires_checks = bool(req_ctxs)
                if "requiresStrictStatusChecks" in bpr:
                    strict_flag = bpr.get("requiresStrictStatusChecks")
                    if not isinstance(strict_flag, bool):
                        page_bpr_schema_ok = False
                    else:
                        page_gql_strict = strict_flag
                else:
                    page_bpr_schema_ok = False
                if page_gql_requires_checks:
                    if (
                        not isinstance(req_ctxs, list)
                        or len(req_ctxs) == 0
                        or not all(isinstance(c, str) and c.strip() for c in req_ctxs)
                    ):
                        page_bpr_schema_ok = False
                    else:
                        page_required_status_checks = [c.strip() for c in req_ctxs]
                        page_required_check_specs = [
                            {"context": c, "app_id": None, "source": "branch_protection"}
                            for c in page_required_status_checks
                        ]
                else:
                    if req_ctxs is not None:
                        if not isinstance(req_ctxs, list) or len(req_ctxs) > 0:
                            page_bpr_schema_ok = False
        page_bpr_sig = (
            page_bpr_present,
            page_gql_requires_checks,
            page_gql_strict,
            tuple(page_required_status_checks),
        )
        if page_zero_bpr_sig is None:
            page_zero_bpr_sig = page_bpr_sig
            bpr_present = page_bpr_present
            gql_requires_checks = page_gql_requires_checks
            required_status_checks = page_required_status_checks
            required_check_specs = page_required_check_specs
        elif page_bpr_sig != page_zero_bpr_sig:
            page_bpr_schema_ok = False
        gql_strict = bool(gql_strict or page_gql_strict)
        bpr_schema_ok = bool(bpr_schema_ok and page_bpr_schema_ok)

        rt = pr.get("reviewThreads")
        if not isinstance(rt, dict):
            raise RuntimeError("incomplete GitHub GraphQL PR snapshot: reviewThreads is null")
        page_threads = rt.get("nodes")
        if not isinstance(page_threads, list):
            raise RuntimeError("incomplete GitHub GraphQL PR snapshot: reviewThreads.nodes is null")
        threads.extend(page_threads)
        for thread in page_threads:
            if not isinstance(thread, dict):
                raise RuntimeError("incomplete GitHub GraphQL PR snapshot: invalid reviewThread node")
            if "isResolved" not in thread or not isinstance(thread.get("isResolved"), bool):
                raise RuntimeError("incomplete GitHub GraphQL PR snapshot: invalid reviewThread.isResolved")
            _validate_backward_conn(thread.get("comments"), "reviewThreads.comments", incomplete_reasons)

        reviews = _validate_backward_conn(pr.get("reviews"), "reviews", incomplete_reasons)
        comments = _validate_backward_conn(pr.get("comments"), "comments", incomplete_reasons)
        req_nodes = _validate_forward_conn(pr.get("reviewRequests"), "reviewRequests", incomplete_reasons)
        requested_reviewers = [
            n.get("requestedReviewer")
            for n in req_nodes
            if isinstance(n.get("requestedReviewer"), dict) and n["requestedReviewer"].get("login")
        ]
        requested_logins = [r.get("login", "") for r in requested_reviewers]

        commits_conn = pr.get("commits")
        commit_nodes = commits_conn.get("nodes") if isinstance(commits_conn, dict) else None
        if not isinstance(commit_nodes, list) or not commit_nodes:
            raise RuntimeError("incomplete GitHub GraphQL PR snapshot: commits(last:1).nodes is empty")
        commit_obj = commit_nodes[0].get("commit") if isinstance(commit_nodes[0], dict) else None
        if not isinstance(commit_obj, dict):
            raise RuntimeError("incomplete GitHub GraphQL PR snapshot: commits(last:1).commit is null")
        commit_oid = str(commit_obj.get("oid") or "").strip()
        if not commit_oid:
            raise RuntimeError("incomplete GitHub GraphQL PR snapshot: commits(last:1).oid is missing")
        if commit_oid != head_sha:
            safe_commit = commit_oid if FULL_HEX_SHA_RE.fullmatch(commit_oid) else "<invalid-oid>"
            safe_head = head_sha if FULL_HEX_SHA_RE.fullmatch(head_sha) else "<invalid-oid>"
            raise RuntimeError(
                f"PR commits(last:1).oid ({safe_commit}) disagrees with headRefOid ({safe_head})"
            )
        head_committed_at = commit_obj.get("committedDate") or ""
        raw_rollup = commit_obj.get("statusCheckRollup")
        if raw_rollup is None:
            checks = []
        else:
            if not isinstance(raw_rollup, dict):
                raise RuntimeError("incomplete GitHub GraphQL PR snapshot: statusCheckRollup is null or invalid")
            checks = _validate_forward_conn(raw_rollup.get("contexts"), "statusCheckRollup.contexts", incomplete_reasons)

        raw_rt_page_info = rt.get("pageInfo")
        if (
            not isinstance(raw_rt_page_info, dict)
            or "hasNextPage" not in raw_rt_page_info
            or not isinstance(raw_rt_page_info.get("hasNextPage"), bool)
        ):
            raise RuntimeError("incomplete GitHub GraphQL PR snapshot: invalid reviewThreads.pageInfo")
        has_more_threads = raw_rt_page_info["hasNextPage"]
        if not has_more_threads:
            break
        raw_next_cursor = raw_rt_page_info.get("endCursor")
        if not isinstance(raw_next_cursor, str) or not raw_next_cursor.strip():
            raise RuntimeError(
                "incomplete GitHub GraphQL PR snapshot: missing or non-advancing reviewThreads.endCursor"
            )
        next_cursor = raw_next_cursor.strip()
        if hard_deadline is not None and time.monotonic() >= hard_deadline:
            raise TimeoutError("poll_pr exceeded monotonic deadline budget")
        if next_cursor in seen_cursors:
            raise RuntimeError(
                "incomplete GitHub GraphQL PR snapshot: missing or non-advancing reviewThreads.endCursor"
            )
        seen_cursors.add(next_cursor)
        cursor = next_cursor
    if has_more_threads:
        incomplete_reasons.append("reviewThreads")
    if incomplete_reasons:
        raise RuntimeError(
            f"incomplete GitHub GraphQL PR snapshot (truncated connections: {', '.join(sorted(set(incomplete_reasons)))})"
        )
    graphql_bpr_checks = list(required_status_checks)
    strict_status_checks = bool(gql_strict)
    if include_rulesets:
        if base_ref_name:
            rs_specs, rs_ok, rs_strict = _fetch_branch_ruleset_checks(
                owner, name, base_ref_name, hard_deadline=hard_deadline
            )
            legacy_specs, legacy_ok, legacy_strict = _fetch_legacy_branch_protection_checks(
                owner,
                name,
                base_ref_name,
                has_graphql_required=bool(gql_requires_checks or graphql_bpr_checks),
                bpr_present=bpr_present,
                bpr_schema_ok=bpr_schema_ok,
                hard_deadline=hard_deadline,
            )
        else:
            rs_specs, rs_ok, rs_strict = [], False, False
            legacy_specs, legacy_ok, legacy_strict = [], False, False
        strict_status_checks = bool(gql_strict or rs_strict or legacy_strict)
        legacy_ctx_set = {s["context"] for s in legacy_specs}
        graphql_ctx_set = set(graphql_bpr_checks)
        inventory_consistent = bool(
            bpr_schema_ok
            and ((not bpr_present) or (graphql_ctx_set == legacy_ctx_set))
            and ((not gql_requires_checks) or bool(legacy_ctx_set))
        )
        branch_rules_verified = bool(rs_ok and legacy_ok and inventory_consistent)
        merged_specs = list(legacy_specs)
        merged_checks = []
        seen_ctxs = set()
        for spec in merged_specs:
            seen_ctxs.add((spec["context"], spec.get("app_id")))
            if spec["context"] not in merged_checks:
                merged_checks.append(spec["context"])
        for g_ctx in graphql_bpr_checks:
            if g_ctx not in legacy_ctx_set:
                g_entry = {"context": g_ctx, "app_id": None, "source": "branch_protection"}
                key = (g_entry["context"], g_entry.get("app_id"))
                if key not in seen_ctxs:
                    merged_specs.append(g_entry)
                    seen_ctxs.add(key)
                if g_ctx not in merged_checks:
                    merged_checks.append(g_ctx)
        for spec in rs_specs:
            rs_entry = {
                "context": spec["context"],
                "app_id": spec.get("app_id"),
                "source": "ruleset",
            }
            key = (rs_entry["context"], rs_entry.get("app_id"))
            if key not in seen_ctxs:
                merged_specs.append(rs_entry)
                seen_ctxs.add(key)
            if rs_entry["context"] not in merged_checks:
                merged_checks.append(rs_entry["context"])
        required_check_specs = merged_specs
        required_status_checks = merged_checks
    else:
        branch_rules_verified = bool(bpr_present and bpr_schema_ok)
    return {
        "head_sha": head_sha,
        "base_sha": base_sha,
        "base_ref_name": base_ref_name,
        "head_committed_at": head_committed_at,
        "pr_author": pr_author,
        "viewer_login": viewer_login,
        "threads": threads,
        "reviews": reviews,
        "comments": comments,
        "requested_logins": requested_logins,
        "requested_reviewers": requested_reviewers,
        "checks": checks,
        "required_status_checks": required_status_checks,
        "required_check_specs": required_check_specs,
        "branch_rules_verified": branch_rules_verified,
        "bpr_schema_ok": bpr_schema_ok,
        "strict_status_checks": strict_status_checks,
    }

def _classify_checks(
    checks,
    require_ci=True,
    required_checks=None,
    required_check_specs=None,
    require_attributed_app_id=False,
):
    pending = []
    failed = []
    green_contexts = set()
    green_context_apps = {}
    green_checkrun_attributed_apps = {}
    seen_contexts = set()
    req_list = []
    if required_checks is not None and not isinstance(required_checks, (list, tuple, set)):
        failed.append("required:<invalid-required-checks-container>:invalid_schema")
    else:
        for c in (required_checks or []):
            if not isinstance(c, str) or not c.strip():
                failed.append("required:<invalid-context>:invalid_schema")
            else:
                req_list.append(c.strip())
    specs = []
    if required_check_specs is not None and not isinstance(required_check_specs, (list, tuple)):
        failed.append("required:<invalid-required-specs-container>:invalid_schema")
    else:
        for idx_s, s in enumerate(required_check_specs or []):
            if not isinstance(s, dict):
                failed.append(f"required:<spec-{idx_s}>:invalid_schema")
                continue
            raw_s_ctx = s.get("context")
            if not isinstance(raw_s_ctx, str) or not raw_s_ctx.strip():
                failed.append(f"required:<spec-{idx_s}>:invalid_context")
                continue
            s_ctx = raw_s_ctx.strip()
            raw_exp_app = s.get("app_id")
            if raw_exp_app is not None and (
                isinstance(raw_exp_app, bool) or not isinstance(raw_exp_app, int) or raw_exp_app <= 0
            ):
                failed.append(f"required:{s_ctx}:invalid_app_id")
                continue
            specs.append({"context": s_ctx, "app_id": raw_exp_app})
    if not checks:
        if require_ci:
            pending.append("statusCheckRollup:missing")
        for req_ctx in req_list:
            pending.append(f"required:{req_ctx}:missing")
        for spec in specs:
            pending.append(f"required:{spec['context']}:missing")
        return pending, failed
    recognized_records = 0
    for item in checks:
        if not isinstance(item, dict):
            failed.append("check:<invalid-node>:invalid_schema")
            continue
        typename = item.get("__typename")
        if typename == "CheckRun":
            raw_name = item.get("name")
            if not isinstance(raw_name, str) or not raw_name.strip():
                failed.append("check:<invalid-name>:invalid_schema")
                continue
            recognized_records += 1
            name = raw_name
            seen_contexts.add(name)
            status = (item.get("status") or "").upper()
            conclusion = (item.get("conclusion") or "").upper()
            raw_suite = item.get("checkSuite")
            if raw_suite is not None and not isinstance(raw_suite, dict):
                failed.append(f"{name}:invalid_check_suite")
                continue
            raw_app = raw_suite.get("app") if isinstance(raw_suite, dict) else None
            if raw_app is not None and not isinstance(raw_app, dict):
                failed.append(f"{name}:invalid_app")
                continue
            app_id = None
            if isinstance(raw_app, dict) and "databaseId" in raw_app and raw_app.get("databaseId") is not None:
                raw_db_id = raw_app.get("databaseId")
                if isinstance(raw_db_id, bool) or not isinstance(raw_db_id, int) or raw_db_id <= 0:
                    failed.append(f"{name}:invalid_app_id")
                    continue
                app_id = raw_db_id
            if status != "COMPLETED":
                pending.append(name)
            elif conclusion not in ("SUCCESS", "NEUTRAL", "SKIPPED"):
                failed.append(f"{name}:{conclusion}")
            else:
                green_contexts.add(name)
                green_context_apps.setdefault(name, set()).add(app_id)
                if app_id is not None:
                    green_checkrun_attributed_apps.setdefault(name, set()).add(app_id)
        elif typename == "StatusContext":
            raw_name = item.get("context")
            if not isinstance(raw_name, str) or not raw_name.strip():
                failed.append("check:<invalid-name>:invalid_schema")
                continue
            recognized_records += 1
            name = raw_name
            seen_contexts.add(name)
            state = (item.get("state") or "").upper()
            if state in ("PENDING", "EXPECTED"):
                pending.append(name)
            elif state != "SUCCESS":
                failed.append(f"{name}:{state}")
            else:
                green_contexts.add(name)
                green_context_apps.setdefault(name, set()).add(None)
        else:
            safe_type = (
                typename.strip()
                if isinstance(typename, str) and typename.strip() and len(typename.strip()) <= 64
                else "<unknown-typename>"
            )
            failed.append(f"check:{safe_type}:unsupported_typename")
            continue
    if require_ci and recognized_records == 0 and not pending and not failed:
        pending.append("statusCheckRollup:missing")
    for req_ctx in req_list:
        if req_ctx not in seen_contexts:
            pending.append(f"required:{req_ctx}:missing")
        elif req_ctx not in green_contexts and not any(
            entry == req_ctx or entry.startswith(f"{req_ctx}:") for entry in pending + failed
        ):
            pending.append(f"required:{req_ctx}:not_green")
        elif require_attributed_app_id and not green_checkrun_attributed_apps.get(req_ctx):
            pending.append(f"required:{req_ctx}:missing_app_id")
    for spec in specs:
        ctx = spec["context"]
        exp_app = spec.get("app_id")
        has_valid_exp_app = isinstance(exp_app, int) and not isinstance(exp_app, bool) and exp_app > 0
        if ctx not in seen_contexts:
            if f"required:{ctx}:missing" not in pending:
                pending.append(f"required:{ctx}:missing")
        elif ctx not in green_contexts:
            if not any(entry == ctx or entry.startswith(f"{ctx}:") for entry in pending + failed):
                pending.append(f"required:{ctx}:not_green")
        elif require_attributed_app_id and not has_valid_exp_app:
            if f"required:{ctx}:unconfigured_app_id" not in pending:
                pending.append(f"required:{ctx}:unconfigured_app_id")
        elif has_valid_exp_app and exp_app not in green_checkrun_attributed_apps.get(ctx, set()):
            pending.append(f"required:{ctx}:app_id_mismatch")
        elif exp_app is None and require_attributed_app_id and not green_checkrun_attributed_apps.get(ctx):
            if f"required:{ctx}:missing_app_id" not in pending:
                pending.append(f"required:{ctx}:missing_app_id")
    return pending, failed

def _copilot_status(snapshot, expect_copilot_review):
    head_sha = snapshot["head_sha"]
    requested_reviewers = snapshot.get("requested_reviewers")
    reviews = snapshot.get("reviews") or []
    copilot_reviews = [
        rev
        for rev in reviews
        if _is_copilot_login(
            (rev.get("author") or {}).get("login"),
            typename=(rev.get("author") or {}).get("__typename"),
        )
    ]
    completed_states = {"COMMENTED", "APPROVED", "CHANGES_REQUESTED"}
    copilot_pending_review = any(
        str(rev.get("state") or "").upper() == "PENDING"
        and ((rev.get("commit") or {}).get("oid") in (None, "", head_sha))
        for rev in copilot_reviews
    )
    req_copilot = False
    if isinstance(requested_reviewers, list):
        req_copilot = any(
            _is_copilot_login(r.get("login"), typename=r.get("__typename"))
            for r in requested_reviewers
            if isinstance(r, dict)
        )
    copilot_pending = req_copilot or copilot_pending_review
    copilot_reviewed_head = any(
        (rev.get("commit") or {}).get("oid") == head_sha
        and str(rev.get("state") or "").upper() in completed_states
        for rev in copilot_reviews
    )
    copilot_configured = copilot_pending or bool(copilot_reviews) or bool(expect_copilot_review)
    if not copilot_configured:
        c_status = "skipped_not_required"
    elif copilot_pending:
        c_status = "pending"
    elif copilot_reviewed_head:
        c_status = "clean"
    else:
        c_status = "waiting"
    return {
        "status": c_status,
        "copilot_pending": copilot_pending,
        "copilot_reviewed_head": copilot_reviewed_head,
        "copilot_configured": copilot_configured,
    }


def _is_actionable_body(body):
    clean = str(body or "").strip()
    if not clean:
        return False
    if DETAILS_PATTERN.search(clean):
        return True
    normalized = " ".join(clean.lower().split())
    if normalized in NON_ACTIONABLE_EXACT_PHRASES:
        return False
    if ACTIONABLE_DIRECTIVE_PATTERN.search(clean):
        return True
    if len(clean) >= 120 or "\n" in clean or "`" in clean:
        return True
    if normalized.startswith(("looks good", "lgtm", "no issues", "approved")) and len(clean) <= 40:
        return False
    return True


def _collect_live_github_comments(snapshot):
    top_level_by_id = {}
    for comment in snapshot.get("comments") or []:
        if not isinstance(comment, dict):
            continue
        cid = str(comment.get("id") or "").strip()
        if cid:
            top_level_by_id[cid] = {
                "id": cid,
                "body": str(comment.get("body") or ""),
                "author": str((comment.get("author") or {}).get("login") or "").strip().lower(),
                "created_at": str(comment.get("createdAt") or "").strip(),
            }
    threads_by_id = {}
    for thread in snapshot.get("threads") or []:
        if not isinstance(thread, dict):
            continue
        tid = str(thread.get("id") or "").strip()
        if not tid:
            continue
        nodes = []
        for idx, node in enumerate(((thread.get("comments") or {}).get("nodes") or [])):
            if not isinstance(node, dict):
                continue
            nodes.append(
                {
                    "index": idx,
                    "id": str(node.get("id") or "").strip(),
                    "body": str(node.get("body") or ""),
                    "author": str((node.get("author") or {}).get("login") or "").strip().lower(),
                    "created_at": str(node.get("createdAt") or "").strip(),
                }
            )
        threads_by_id[tid] = nodes
    reviews_by_id = {}
    for rev in snapshot.get("reviews") or []:
        if not isinstance(rev, dict):
            continue
        rid = str(rev.get("id") or "").strip()
        if rid:
            reviews_by_id[rid] = {
                "id": rid,
                "body": str(rev.get("body") or ""),
                "author": str((rev.get("author") or {}).get("login") or "").strip().lower(),
                "created_at": str(rev.get("submittedAt") or "").strip(),
            }
    return top_level_by_id, threads_by_id, reviews_by_id


def _load_verified_dispositions(artifact_dir, snapshot, worktree_dir="", hard_deadline=None):
    ev_path = Path(artifact_dir) / "dispositioned_evidence.json"
    if not ev_path.is_file():
        return set()
    raw = _read_json(ev_path)
    if not isinstance(raw, dict):
        return set()
    viewer_login = str(snapshot.get("viewer_login") or "").strip().lower()
    if not viewer_login:
        return set()
    head_sha = str(snapshot.get("head_sha") or "").strip()
    base_sha = str(snapshot.get("base_sha") or "").strip()
    top_level_by_id, threads_by_id, reviews_by_id = _collect_live_github_comments(snapshot)
    verified = set()
    for item_id, entry in raw.items():
        if not isinstance(entry, dict):
            continue
        target_id = str(item_id).strip()
        kind = str(entry.get("disposition") or ("fixed" if entry.get("commit_sha") else "")).strip().lower()
        reply_cid = str(entry.get("reply_comment_id") or "").strip()
        reply_ev = str(entry.get("reply_evidence") or "").strip()
        if not target_id or not reply_cid:
            continue

        reply_obj = None
        if target_id in threads_by_id:
            t_nodes = threads_by_id[target_id]
            root_ts = _parse_iso_ts(t_nodes[0].get("created_at")) if t_nodes else None
            for pos, node in enumerate(t_nodes):
                if node["id"] == reply_cid and pos > 0 and node["author"] == viewer_login:
                    reply_ts = _parse_iso_ts(node.get("created_at"))
                    if root_ts is not None and reply_ts is not None and reply_ts >= root_ts:
                        reply_obj = node
                    break
        elif target_id in top_level_by_id or target_id in reviews_by_id:
            target_obj = top_level_by_id.get(target_id) or reviews_by_id.get(target_id)
            candidate = top_level_by_id.get(reply_cid)
            if candidate and candidate["author"] == viewer_login and reply_cid != target_id:
                target_ts = _parse_iso_ts(target_obj.get("created_at"))
                reply_ts = _parse_iso_ts(candidate.get("created_at"))
                if (
                    target_ts is not None
                    and reply_ts is not None
                    and reply_ts >= target_ts
                ):
                    reply_obj = candidate
        if reply_obj is None:
            continue
        raw_body = str(reply_obj.get("body") or "")
        raw_lines = raw_body.splitlines()
        if not raw_lines:
            continue
        first_line = raw_lines[0].rstrip(" \r")
        if not first_line or first_line[0] != "[":
            continue

        if kind == "fixed":
            sha = str(entry.get("commit_sha") or "").strip()
            if not FULL_HEX_SHA_RE.fullmatch(sha):
                continue
            m_fixed = DISP_FIXED_LINE_RE.fullmatch(first_line)
            if not m_fixed or m_fixed.group("tid") != target_id or m_fixed.group("sha").lower() != sha.lower():
                continue
            if not head_sha or not FULL_HEX_SHA_RE.fullmatch(head_sha) or not worktree_dir or not Path(worktree_dir).is_dir():
                continue
            if not base_sha or not FULL_HEX_SHA_RE.fullmatch(base_sha):
                continue
            timeout = _remaining_call_timeout(hard_deadline, cap=15.0)
            anc_head = _run(
                [GIT_BIN, "merge-base", "--is-ancestor", sha, head_sha],
                cwd=worktree_dir,
                check=False,
                timeout=timeout,
            )
            if anc_head.returncode != 0:
                continue
            timeout_base = _remaining_call_timeout(hard_deadline, cap=15.0)
            anc_base = _run(
                [GIT_BIN, "merge-base", "--is-ancestor", sha, base_sha],
                cwd=worktree_dir,
                check=False,
                timeout=timeout_base,
            )
            if anc_base.returncode != 1:
                continue
            verified.add(target_id)
        elif kind in ("disagreed", "not_applicable", "already_addressed"):
            m_nonfixed = DISP_NONFIXED_LINE_RE.fullmatch(first_line)
            if (
                m_nonfixed
                and m_nonfixed.group("tid") == target_id
                and m_nonfixed.group("status").lower() == kind
                and len(reply_ev) >= 12
                and m_nonfixed.group("rat").strip() == reply_ev.strip()
            ):
                verified.add(target_id)
    return verified
def _extract_details_findings(snapshot, last_push_at="", dispositioned_ids=None):
    head_sha = snapshot["head_sha"]
    pr_author = (snapshot.get("pr_author") or "").lower()
    viewer_login = (snapshot.get("viewer_login") or "").lower()
    dispositioned = set(dispositioned_ids or [])
    findings = []

    approved_authors_on_head = set()
    for rev in snapshot.get("reviews") or []:
        rev_state = str(rev.get("state") or "").upper()
        commit_oid = (rev.get("commit") or {}).get("oid")
        author = ((rev.get("author") or {}).get("login") or "").lower()
        body = rev.get("body") or ""
        if rev_state == "APPROVED" and commit_oid == head_sha and author and not _is_actionable_body(body):
            approved_authors_on_head.add(author)

    for rev in snapshot.get("reviews") or []:
        rev_id = str(rev.get("id") or "")
        if rev_id and rev_id in dispositioned:
            continue
        body = rev.get("body") or ""
        commit_oid = (rev.get("commit") or {}).get("oid")
        author = (rev.get("author") or {}).get("login", "")
        rev_state = str(rev.get("state") or "").upper()
        if rev_state in ("DISMISSED", "PENDING"):
            continue
        on_head = not head_sha or commit_oid == head_sha
        if not on_head and author.lower() in approved_authors_on_head:
            continue
        if author.lower() == pr_author and not DETAILS_PATTERN.search(body):
            continue
        is_details = bool(DETAILS_PATTERN.search(body))
        is_changes_requested = rev_state == "CHANGES_REQUESTED"
        is_actionable_body = _is_actionable_body(body)
        if is_details or is_changes_requested or is_actionable_body:
            findings.append(
                {
                    "id": rev_id,
                    "source": "review",
                    "author": author,
                    "state": rev.get("state"),
                    "commit_oid": commit_oid,
                    "body": body,
                }
            )

    for comment in snapshot.get("comments") or []:
        comment_id = str(comment.get("id") or comment.get("url") or "")
        if comment_id and comment_id in dispositioned:
            continue
        body = comment.get("body") or ""
        author = (comment.get("author") or {}).get("login", "")
        if author.lower() == pr_author or (viewer_login and author.lower() == viewer_login):
            continue
        if _is_actionable_body(body):
            findings.append(
                {
                    "id": comment_id,
                    "source": "comment",
                    "author": author,
                    "created_at": comment.get("createdAt"),
                    "url": comment.get("url"),
                    "body": body,
                }
            )

    return findings


def _evaluate_pr_snapshot(
    snapshot,
    expect_copilot_review,
    last_push_at="",
    require_ci=True,
    require_copilot=True,
    dispositioned_ids=None,
    required_checks=None,
):
    unresolved = [
        t for t in (snapshot.get("threads") or []) if not isinstance(t, dict) or t.get("isResolved") is not True
    ]
    details_findings = _extract_details_findings(
        snapshot,
        last_push_at=last_push_at,
        dispositioned_ids=dispositioned_ids,
    )
    github_required = []
    raw_gh_req = snapshot.get("required_status_checks")
    if raw_gh_req is not None and not isinstance(raw_gh_req, (list, tuple, set)):
        github_required.append(raw_gh_req)
    else:
        for ctx in (raw_gh_req or []):
            if isinstance(ctx, str):
                clean = ctx.strip()
                if clean and clean not in github_required:
                    github_required.append(clean)
                elif not clean:
                    github_required.append(ctx)
            else:
                github_required.append(ctx)
    merged_required = list(github_required)
    if required_checks is not None and not isinstance(required_checks, (list, tuple, set)):
        merged_required.append(required_checks)
    else:
        for ctx in (required_checks or []):
            if isinstance(ctx, str):
                clean = ctx.strip()
                if clean and clean not in merged_required:
                    merged_required.append(clean)
                elif not clean:
                    merged_required.append(ctx)
            else:
                merged_required.append(ctx)
    pending_checks, failed_checks = _classify_checks(
        snapshot.get("checks") or [],
        require_ci=require_ci,
        required_checks=merged_required,
        required_check_specs=snapshot.get("required_check_specs") or [],
    )
    if snapshot.get("bpr_schema_ok", True) is False:
        failed_checks.append("branchProtectionRule:invalid_schema")
    effective_expect_copilot = bool(expect_copilot_review) or bool(require_copilot)
    copilot_info = _copilot_status(snapshot, effective_expect_copilot)
    copilot_waiting = copilot_info["copilot_pending"] or (
        copilot_info["copilot_configured"] and not copilot_info["copilot_reviewed_head"]
    )
    return {
        "head_sha": snapshot["head_sha"],
        "base_sha": snapshot.get("base_sha", ""),
        "unresolved": unresolved,
        "details_findings": details_findings,
        "pending_checks": pending_checks,
        "failed_checks": failed_checks,
        "required_checks": merged_required,
        "github_required_checks": github_required,
        "required_check_specs": snapshot.get("required_check_specs") or [],
        "branch_rules_verified": bool(snapshot.get("branch_rules_verified")),
        "strict_status_checks": bool(snapshot.get("strict_status_checks")),
        "copilot_info": copilot_info,
        "copilot_waiting": copilot_waiting,
    }

def _read_state_json_object(state_file):
    loaded = _read_json(state_file)
    if not isinstance(loaded, dict):
        raise ValueError("expected JSON object in state file")
    return loaded


def _resolve_clean_path(raw_val):
    if not isinstance(raw_val, str):
        return None
    cleaned = raw_val.strip()
    if not cleaned or "\x00" in cleaned:
        return None
    try:
        return Path(cleaned).resolve()
    except (OSError, ValueError, TypeError, RuntimeError):
        return None


def _resolve_current_run_owned_worktree(inputs, state=None):
    if not isinstance(inputs, dict):
        return "", ""
    raw_info = inputs.get("info")
    info = raw_info if isinstance(raw_info, dict) else {}

    if "repo_dir" not in inputs:
        return "", ""
    caller_repo_res = _resolve_clean_path(inputs.get("repo_dir"))
    if caller_repo_res is None:
        return "", ""

    caller_wt_res = _resolve_clean_path(info.get("worktree_dir"))
    if caller_wt_res is None or caller_wt_res == caller_repo_res or caller_wt_res == Path("/"):
        return "", ""

    artifact_dir = ""
    raw_art = info.get("artifact_dir")
    if isinstance(raw_art, str) and raw_art.strip() and "\x00" not in raw_art:
        artifact_dir = raw_art.strip()
    elif isinstance(info.get("state_file"), str) and info["state_file"].strip() and "\x00" not in info["state_file"]:
        try:
            artifact_dir = str(Path(info["state_file"].strip()).parent)
        except (TypeError, ValueError, OSError):
            artifact_dir = ""

    raw_info_tok = info.get("run_token")
    info_tok = raw_info_tok.strip() if isinstance(raw_info_tok, str) and "\x00" not in raw_info_tok else ""
    if not info_tok:
        return "", ""
    caller_tokens = {info_tok}
    for port_name in ("poll", "gate", "review", "cross_review", "verdict", "cross_verdict", "prev_poll"):
        port_obj = inputs.get(port_name)
        if isinstance(port_obj, dict) and "run_token" in port_obj:
            raw_tok = port_obj.get("run_token")
            if not isinstance(raw_tok, str) or not raw_tok.strip() or "\x00" in raw_tok:
                return "", ""
            caller_tokens.add(raw_tok.strip())
    if len(caller_tokens) > 1:
        return "", ""
    caller_tok = info_tok

    if artifact_dir:
        try:
            receipt_path = Path(artifact_dir) / "worktree_ownership.json"
            receipt_exists = _safe_exists(receipt_path)
        except (OSError, ValueError, TypeError):
            receipt_exists = False
            receipt_path = None
        if receipt_exists and receipt_path is not None:
            try:
                rec = _read_json(receipt_path)
            except Exception:
                return "", ""
            if not isinstance(rec, dict) or rec.get("worktree_owned") is not True:
                return "", ""
            raw_rec_tok = rec.get("run_token")
            rec_tok = raw_rec_tok.strip() if isinstance(raw_rec_tok, str) and "\x00" not in raw_rec_tok else ""
            if not rec_tok or info_tok != rec_tok or caller_tok != rec_tok:
                return "", ""
            rec_wt_res = _resolve_clean_path(rec.get("worktree_dir"))
            rec_repo_res = _resolve_clean_path(rec.get("repo_dir"))
            if (
                rec_wt_res is None
                or rec_repo_res is None
                or rec_wt_res == rec_repo_res
                or rec_wt_res == Path("/")
                or caller_wt_res != rec_wt_res
                or caller_repo_res != rec_repo_res
            ):
                return "", ""
            if isinstance(state, dict) and len(state) > 0:
                if "worktree_owned" in state and state.get("worktree_owned") is not True:
                    return "", ""
                if "run_token" in state:
                    raw_st_tok = state.get("run_token")
                    if not isinstance(raw_st_tok, str) or "\x00" in raw_st_tok or raw_st_tok.strip() != rec_tok:
                        return "", ""
                if "worktree_dir" in state:
                    st_wt_check = _resolve_clean_path(state.get("worktree_dir"))
                    if st_wt_check is None or st_wt_check != rec_wt_res:
                        return "", ""
                if "repo_dir" in state:
                    st_repo_check = _resolve_clean_path(state.get("repo_dir"))
                    if st_repo_check is None or st_repo_check != rec_repo_res:
                        return "", ""
            return str(rec_repo_res), str(rec_wt_res)

    if isinstance(state, dict) and state.get("worktree_owned") is True:
        raw_st_tok = state.get("run_token")
        st_tok = raw_st_tok.strip() if isinstance(raw_st_tok, str) and "\x00" not in raw_st_tok else ""
        if not st_tok or info_tok != st_tok or caller_tok != st_tok:
            return "", ""
        st_wt_res = _resolve_clean_path(state.get("worktree_dir"))
        st_repo_res = _resolve_clean_path(state.get("repo_dir"))
        if (
            st_wt_res is None
            or st_repo_res is None
            or st_wt_res == st_repo_res
            or st_wt_res == Path("/")
            or caller_wt_res != st_wt_res
            or caller_repo_res != st_repo_res
        ):
            return "", ""
        return str(st_repo_res), str(st_wt_res)

    return "", ""


def _cleanup_owned_worktree_safe(state):
    if not isinstance(state, dict):
        return
    repo_dir = str(state.get("repo_dir") or "").strip()
    worktree_dir = str(state.get("worktree_dir") or "").strip()
    if repo_dir and worktree_dir and state.get("worktree_owned") is True:
        cleanup_deadline = time.monotonic() + 12.0
        try:
            _remove_owned_worktree(repo_dir, worktree_dir, state, cleanup_deadline=cleanup_deadline)
        except Exception:
            pass


def _cleanup_owned_worktree_from_inputs(inputs, state=None):
    try:
        trusted_repo, trusted_wt = _resolve_current_run_owned_worktree(inputs or {}, state=state)
    except Exception:
        return
    if trusted_repo and trusted_wt:
        _cleanup_owned_worktree_safe(
            {"repo_dir": trusted_repo, "worktree_dir": trusted_wt, "worktree_owned": True}
        )

def poll_pr(inputs):
    hard_deadline = time.monotonic() + POLL_HARD_BUDGET_SECONDS
    state = {}
    try:
        info = inputs["info"]
        repo_slug = inputs["repo_slug"]
        pr_number = str(inputs["pr_number"])
        owner, name = repo_slug.split("/", 1)
        state_file = info["state_file"]
        worktree_dir = info["worktree_dir"]
        artifact_dir = info["artifact_dir"]
        findings_file = str(Path(artifact_dir) / "poll_findings.json")
        poll_file = str(Path(artifact_dir) / "poll_result.json")

        state = _read_state_json_object(state_file)
        _verify_pinned_roles(state, artifact_dir)
        prev_head_sha = str(state.get("head_sha", info.get("head_sha", "")))
        run_token = str(state.get("run_token", "")).strip()
        rework_count = _require_int_field(state.get("rework_count", 0), "rework_count", min_value=0)
        max_reworks = _require_int_field(state.get("max_reworks", DEFAULT_MAX_REWORKS), "max_reworks", min_value=0)
        poll_round = _require_int_field(state.get("poll_round", 0), "poll_round", min_value=0) + 1
        poll_seq = _require_int_field(state.get("last_poll_seq", 0), "last_poll_seq", min_value=0) + 1
        max_poll_rounds = _require_int_field(
            state.get("max_poll_rounds", DEFAULT_MAX_POLL_ROUNDS), "max_poll_rounds", min_value=1
        )
        require_ci = _parse_bool_flag(state.get("require_ci", inputs.get("require_ci", True)), default=True)
        require_copilot = _parse_bool_flag(state.get("require_copilot", inputs.get("require_copilot", True)), default=True)
        expect_copilot = bool(state.get("expect_copilot_review", require_copilot))
        last_push_at = str(state.get("last_push_at", ""))

        if rework_count > max_reworks:
            return {
                "state": {
                    "status": "exhausted",
                    "state_file": state_file,
                    "worktree_dir": worktree_dir,
                    "head_sha": prev_head_sha,
                    "base_sha": str(state.get("base_sha", "")),
                    "run_token": run_token,
                    "poll_seq": poll_seq,
                    "poll_file": poll_file,
                    "findings_file": findings_file,
                    "summary": f"rework budget exhausted ({rework_count}/{max_reworks})",
                }
            }

        if poll_round > max_poll_rounds:
            return {
                "state": {
                    "status": "exhausted",
                    "state_file": state_file,
                    "worktree_dir": worktree_dir,
                    "head_sha": prev_head_sha,
                    "base_sha": str(state.get("base_sha", "")),
                    "run_token": run_token,
                    "poll_seq": poll_seq,
                    "poll_file": poll_file,
                    "findings_file": findings_file,
                    "summary": f"poll rounds exhausted ({poll_round - 1}/{max_poll_rounds})",
                }
            }


        required_checks = list(state.get("required_checks") or [])
        fixer_result_path = Path(artifact_dir) / "fixer_result.json"
        dispositioned_evidence_path = Path(artifact_dir) / "dispositioned_evidence.json"
        if fixer_result_path.is_file():
            fixer_res = _read_json(fixer_result_path)
            if isinstance(fixer_res, dict) and isinstance(fixer_res.get("dispositioned_ids"), list):
                existing_ev = _read_json(dispositioned_evidence_path)
                if not isinstance(existing_ev, dict):
                    existing_ev = {}
                raw_items = [it for it in fixer_res["dispositioned_ids"] if isinstance(it, dict)]
                ev_texts = [str(it.get("reply_evidence", "")).strip() for it in raw_items]
                id_texts = [str(it.get("id", "")).strip() for it in raw_items]
                cid_texts = [str(it.get("reply_comment_id", "")).strip() for it in raw_items]
                ev_flags = _scan_texts_for_pii(ev_texts, artifact_dir=artifact_dir, hard_deadline=hard_deadline)
                id_flags = _scan_texts_for_pii(id_texts, artifact_dir=artifact_dir, hard_deadline=hard_deadline)
                cid_flags = _scan_texts_for_pii(cid_texts, artifact_dir=artifact_dir, hard_deadline=hard_deadline)
                for idx, item in enumerate(raw_items):
                    item_id = id_texts[idx]
                    item_sha = str(item.get("commit_sha", "")).strip()
                    item_ev = PII_REDACTED_MESSAGE if ev_flags[idx] else ev_texts[idx]
                    item_cid = cid_texts[idx]
                    item_disp = str(item.get("disposition") or ("fixed" if item_sha else "")).strip().lower()
                    if item_disp not in VALID_DISPOSITION_KINDS:
                        continue
                    if not item_id or "@" in item_id or not SAFE_GH_ID_RE.fullmatch(item_id) or id_flags[idx]:
                        continue
                    if item_cid and ("@" in item_cid or not SAFE_GH_ID_RE.fullmatch(item_cid) or cid_flags[idx]):
                        continue
                    if item_disp == "fixed":
                        if not FULL_HEX_SHA_RE.fullmatch(item_sha):
                            continue
                    else:
                        item_sha = ""
                    if not item_sha and not item_cid:
                        continue
                    existing_ev[item_id] = {
                        "disposition": item_disp,
                        "commit_sha": item_sha,
                        "reply_comment_id": item_cid,
                        "reply_evidence": item_ev,
                        "recorded_at": _utc_now(),
                    }
                _atomic_write_json(dispositioned_evidence_path, existing_ev)

        window_deadline = min(time.monotonic() + POLL_WINDOW_SECONDS, hard_deadline - 2.0)
        audit = None
        snapshot = None
        copilot_request_failed = False
        while True:
            snapshot = _graphql_pr_snapshot(owner, name, pr_number, hard_deadline=hard_deadline)
            verified_disp_ids = _load_verified_dispositions(
                artifact_dir,
                snapshot,
                worktree_dir=worktree_dir,
                hard_deadline=hard_deadline,
            )
            audit = _evaluate_pr_snapshot(
                snapshot,
                expect_copilot,
                last_push_at=last_push_at,
                require_ci=require_ci,
                require_copilot=require_copilot,
                dispositioned_ids=verified_disp_ids,
                required_checks=required_checks,
            )
            if (
                require_copilot
                and not audit["copilot_info"]["copilot_reviewed_head"]
                and not audit["copilot_info"]["copilot_pending"]
                and state.get("copilot_requested_for_sha") != audit["head_sha"]
            ):
                req_timeout = _remaining_call_timeout(hard_deadline, cap=GRAPHQL_TIMEOUT_SECONDS)
                requested_ok = _request_copilot_review(
                    repo_slug,
                    pr_number,
                    cwd=worktree_dir if Path(worktree_dir).is_dir() else None,
                    timeout=req_timeout,
                )
                if requested_ok:
                    verify_snap = _graphql_pr_snapshot(owner, name, pr_number, hard_deadline=hard_deadline)
                    verify_cop = _copilot_status(verify_snap, True)
                    if verify_cop["copilot_pending"] or verify_cop["copilot_reviewed_head"]:
                        state["copilot_requested_for_sha"] = audit["head_sha"]
                        snapshot = verify_snap
                        audit = _evaluate_pr_snapshot(
                            snapshot,
                            expect_copilot,
                            last_push_at=last_push_at,
                            require_ci=require_ci,
                            require_copilot=require_copilot,
                            dispositioned_ids=verified_disp_ids,
                            required_checks=required_checks,
                        )
                    else:
                        copilot_request_failed = True
                else:
                    copilot_request_failed = True
            if (
                audit["failed_checks"]
                or (not audit["pending_checks"] and not audit["copilot_waiting"])
                or time.monotonic() >= window_deadline
            ):
                break
            remaining = window_deadline - time.monotonic()
            if remaining <= 0:
                break
            time.sleep(min(POLL_INTERVAL_SECONDS, remaining))

        head_sha = audit["head_sha"]
        base_sha = audit.get("base_sha", "") or state.get("base_sha", "")
        unresolved = audit["unresolved"]
        details_findings = audit["details_findings"]
        pending_checks = audit["pending_checks"]
        failed_checks = audit["failed_checks"]
        copilot_info = audit["copilot_info"]
        copilot_waiting = audit["copilot_waiting"]

        if head_sha and prev_head_sha and head_sha != prev_head_sha:
            state["last_push_at"] = _utc_now()
            fix_note = inputs.get("fix_note")
            fast_fix_note = inputs.get("fast_fix_note")
            fixer_push_path = Path(artifact_dir) / "fixer_push.json"
            active_lease_path = Path(artifact_dir) / "active_fix_lease.json"
            verified_fixer_model = ""
            if (
                (fix_note is not None or fast_fix_note is not None)
                and fixer_push_path.is_file()
                and active_lease_path.is_file()
            ):
                push_meta = _read_json(fixer_push_path)
                active_lease = _read_json(active_lease_path)
                expected_run_token = str(state.get("run_token", "")).strip()
                expected_rework = _require_int_field(state.get("rework_count", 0), "rework_count", min_value=0)
                expected_fix_route = str(state.get("last_fix_route", "") or "").strip()
                resolved_roles = state.get("resolved_roles") if isinstance(state.get("resolved_roles"), dict) else {}
                if isinstance(push_meta, dict) and isinstance(active_lease, dict):
                    expected_lease_id = str(active_lease.get("lease_id", "")).strip()
                    p_lease_id = str(push_meta.get("lease_id", "")).strip()
                    p_token = str(push_meta.get("run_token", "")).strip()
                    p_rework = push_meta.get("rework_count")
                    p_prior = str(push_meta.get("prior_head_sha") or push_meta.get("parent_sha") or "").strip()
                    p_pushed = str(push_meta.get("pushed_head_sha", "")).strip()
                    p_state_id = str(push_meta.get("admitted_state_id", "")).strip()
                    p_role = str(push_meta.get("fixer_role", "")).strip()
                    p_model = str(push_meta.get("fixer_model", "")).strip()
                    role_cfg = resolved_roles.get(p_role) if isinstance(resolved_roles.get(p_role), dict) else None
                    role_model = str(role_cfg.get("model", "")).strip() if role_cfg else ""
                    role_thinking = str(role_cfg.get("thinking", "")).strip() if role_cfg else ""
                    expected_state_for_role = "fix-findings-fast" if p_role == "fast_fixer" else ("fix-findings" if p_role == "fixer" else "")
                    expected_role_for_route = "fast_fixer" if expected_fix_route == "ready_fast" else ("fixer" if expected_fix_route == "ready" else "")
                    note_payload = fast_fix_note if p_role == "fast_fixer" else fix_note
                    note_obj = None
                    if isinstance(note_payload, str) and note_payload.strip():
                        try:
                            parsed_note = json.loads(note_payload)
                            if isinstance(parsed_note, dict):
                                note_obj = parsed_note
                        except json.JSONDecodeError:
                            note_obj = None
                    note_ok = (
                        isinstance(note_obj, dict)
                        and str(note_obj.get("status", "")).strip() == "pushed"
                        and bool(expected_lease_id)
                        and str(note_obj.get("lease_id", "")).strip() == expected_lease_id
                        and str(note_obj.get("pushed_head_sha", "")).strip() == head_sha
                        and str(note_obj.get("parent_sha", "")).strip() == prev_head_sha
                    )
                    fields_ok = (
                        bool(expected_run_token)
                        and bool(expected_lease_id)
                        and p_lease_id == expected_lease_id
                        and p_token == expected_run_token
                        and p_rework == expected_rework
                        and p_prior == prev_head_sha
                        and p_pushed == head_sha
                        and p_role in ("fixer", "fast_fixer")
                        and p_state_id in (expected_state_for_role, "fix-pr" if p_role == "fixer" else "fix-pr-fast")
                        and (not expected_role_for_route or p_role == expected_role_for_route)
                        and bool(role_model)
                        and p_model.lower() == role_model.lower()
                        and note_ok
                    )
                    if fields_ok:
                        ancestry_ok = False
                        if Path(worktree_dir).is_dir():
                            anc_timeout = _remaining_call_timeout(hard_deadline, cap=15.0)
                            anc = _run(
                                [GIT_BIN, "merge-base", "--is-ancestor", prev_head_sha, head_sha],
                                cwd=worktree_dir,
                                check=False,
                                timeout=anc_timeout,
                            )
                            ancestry_ok = anc.returncode == 0
                        if ancestry_ok:
                            _verify_settled_child_identity(
                                role_model,
                                role_thinking,
                                "fix_summary",
                                note_payload,
                                expected_state_id=expected_state_for_role,
                                expected_inputs={
                                    "prep": {
                                        "lease_id": expected_lease_id,
                                        "rework_count": expected_rework,
                                    }
                                },
                                run_token=expected_run_token,
                                state_file=state_file,
                                artifact_dir=artifact_dir,
                            )
                            verified_fixer_model = role_model
            if verified_fixer_model:
                state["effective_author_model"] = verified_fixer_model
                state["author_provenance"] = "attested_fixer_push"
                history = list(state.get("author_history") or [])
                if verified_fixer_model not in history:
                    history.append(verified_fixer_model)
                state["author_history"] = history
                families = set(state.get("author_families_seen") or [])
                fam = _model_family(verified_fixer_model)
                if fam:
                    families.add(fam)
                state["author_families_seen"] = sorted(families)
            else:
                state["author_provenance"] = "unverified_external"

        _remaining_call_timeout(hard_deadline, cap=10.0)
        persisted_unresolved = _sanitize_feedback_items(unresolved, artifact_dir=artifact_dir, hard_deadline=hard_deadline)
        persisted_details = _sanitize_feedback_items(details_findings, artifact_dir=artifact_dir, hard_deadline=hard_deadline)
        screened_checks, _ = _sanitize_and_redact_payload(
            {
                "pending_checks": list(pending_checks),
                "failed_checks": list(failed_checks),
                "required_checks_resolved": list(audit.get("required_checks", [])),
            },
            artifact_dir=artifact_dir,
            hard_deadline=hard_deadline,
        )
        safe_pending_checks = screened_checks.get("pending_checks", [])
        safe_failed_checks = screened_checks.get("failed_checks", [])
        safe_required_checks_resolved = screened_checks.get("required_checks_resolved", [])
        _remaining_call_timeout(hard_deadline, cap=10.0)

        spec = _required_review_spec(state, inputs=inputs)
        state["head_sha"] = head_sha
        state["base_sha"] = base_sha
        state["poll_round"] = poll_round
        state["last_poll_seq"] = poll_seq
        state["required_checks_resolved"] = safe_required_checks_resolved
        state["required_review_mode"] = spec["mode"]
        state["configured_reviewer_model"] = spec["configured_model"]
        state["configured_reviewer_thinking"] = spec["configured_thinking"]
        state["compiled_reviewer_model"] = spec["compiled_model"]
        state["compiled_reviewer_thinking"] = spec["compiled_thinking"]
        state["reviewer_model"] = spec["compiled_model"]
        state["reviewer_thinking"] = spec["compiled_thinking"]
        if copilot_info["copilot_configured"]:
            state["expect_copilot_review"] = True
        _atomic_write_json(state_file, state)

        if failed_checks:
            status = "ci_blocked"
            summary = f"ci_failing:{len(failed_checks)}"
        elif unresolved or details_findings:
            status = "needs_fix"
            summary = f"{len(unresolved)} unresolved threads, {len(details_findings)} review/comment findings"
        elif pending_checks or copilot_waiting:
            if poll_round >= max_poll_rounds:
                status = "exhausted"
                summary = (
                    f"timed out waiting after {poll_round} poll rounds "
                    f"(pending_checks={len(pending_checks)}, copilot_waiting={copilot_waiting})"
                )
            else:
                status = "pending"
                extra = " (copilot review request retry pending)" if copilot_request_failed else ""
                summary = (
                    f"waiting on HEAD {head_sha[:10]} (round {poll_round}/{max_poll_rounds}; "
                    f"pending_checks={len(pending_checks)}, copilot_waiting={copilot_waiting}){extra}"
                )
        else:
            status = "ready_for_gate"
            summary = f"HEAD {head_sha[:10]} clean: 0 unresolved threads, CI green, copilot_reviewed_head={copilot_info['copilot_reviewed_head']}"

        ci_state = "FAILURE" if failed_checks else ("PENDING" if pending_checks else "SUCCESS")
        poll_payload = {
            "status": "clean" if status == "ready_for_gate" else status,
            "poll_status": status,
            "run_token": state.get("run_token", ""),
            "head_sha": head_sha,
            "base_sha": base_sha,
            "poll_round": poll_round,
            "poll_seq": poll_seq,
            "ci_state": ci_state,
            "unresolved_threads": persisted_unresolved,
            "unresolved_count": len(persisted_unresolved),
            "details_findings": persisted_details,
            "actionable_comments": persisted_details,
            "findings": persisted_details,
            "pending_checks": safe_pending_checks,
            "failed_checks": safe_failed_checks,
            "ci_failed": bool(failed_checks),
            "copilot": copilot_info,
            "copilot_waiting": bool(copilot_waiting),
        }
        _atomic_write_json(findings_file, poll_payload)
        _atomic_write_json(poll_file, poll_payload)

        return {
            "state": {
                "status": status,
                "state_file": state_file,
                "worktree_dir": worktree_dir,
                "head_sha": head_sha,
                "base_sha": base_sha,
                "run_token": state.get("run_token", ""),
                "poll_seq": poll_seq,
                "poll_file": poll_file,
                "findings_file": findings_file,
                "summary": summary,
            }
        }
    except Exception:
        _cleanup_owned_worktree_from_inputs(inputs, state)
        raise


def _has_adverse_review_port(review_port):
    if not isinstance(review_port, dict):
        return False
    decision = str(review_port.get("decision", "") or review_port.get("status", "")).strip().lower()
    return decision in ("rework", "exhausted")


def _extract_thread_comment_and_author(item):
    if not isinstance(item, dict):
        return "", None, False
    author = item.get("author")
    if isinstance(author, dict):
        author = author.get("login") or author.get("name")
    item_pii_redacted = bool(item.get("pii_redacted")) or item.get("body") == PII_REDACTED_MESSAGE
    comments_obj = item.get("comments")
    comments_nodes = comments_obj.get("nodes") if isinstance(comments_obj, dict) else None
    if isinstance(comments_nodes, list):
        if len(comments_nodes) == 0:
            comment = str(item.get("body") or item.get("preview") or "").strip()
            return comment[:1200], author, True
        parts = []
        had_dropped_node = item_pii_redacted
        for node in comments_nodes:
            if not isinstance(node, dict):
                had_dropped_node = True
                continue
            raw_body = node.get("body")
            if bool(node.get("pii_redacted")) or not isinstance(raw_body, str):
                had_dropped_node = True
                continue
            body = raw_body.strip()
            if not body or body == PII_REDACTED_MESSAGE:
                had_dropped_node = True
                continue
            parts.append(body)
            if not author:
                node_author = node.get("author")
                if isinstance(node_author, dict):
                    author = node_author.get("login") or node_author.get("name")
                elif isinstance(node_author, str) and node_author.strip():
                    author = node_author.strip()
        joined = "\n\n".join(parts).strip()
        if joined:
            was_truncated = len(joined) > 1200 or had_dropped_node
            return joined[:1200], author, was_truncated
        comment = str(item.get("body") or item.get("preview") or "").strip()
        return comment[:1200], author, True
    comment = str(item.get("body") or item.get("preview") or "").strip()
    return comment[:1200], author, len(comment) > 1200 or item_pii_redacted


def _triage_pr_feedback_items(poll_findings):
    if not isinstance(poll_findings, dict):
        return {
            "items": [],
            "counts": {},
            "tier_counts": {},
            "recommended_fixer_role": None,
            "all_lightweight": False,
        }
    raw_items = []
    had_invalid_or_untriaged = False
    for thread in poll_findings.get("unresolved_threads") or []:
        if not isinstance(thread, dict):
            had_invalid_or_untriaged = True
            continue
        comment, author, was_truncated = _extract_thread_comment_and_author(thread)
        thread_state = str(thread.get("state") or "").strip().upper()
        if not comment or thread_state == "CHANGES_REQUESTED" or was_truncated:
            had_invalid_or_untriaged = True
        raw_items.append(
            {
                "source": "review_thread",
                "id": thread.get("id"),
                "path": thread.get("path"),
                "line": thread.get("line"),
                "author": author,
                "state": thread_state,
                "comment": comment,
                "comment_truncated": was_truncated,
            }
        )
    for finding in poll_findings.get("details_findings") or []:
        if not isinstance(finding, dict):
            had_invalid_or_untriaged = True
            continue
        comment, author, was_truncated = _extract_thread_comment_and_author(finding)
        finding_state = str(finding.get("state") or "").strip().upper()
        if not comment or finding_state == "CHANGES_REQUESTED" or was_truncated:
            had_invalid_or_untriaged = True
        raw_items.append(
            {
                "source": finding.get("source") or "details",
                "id": finding.get("id"),
                "path": finding.get("path"),
                "line": finding.get("line"),
                "author": author,
                "state": finding_state,
                "comment": comment,
                "comment_truncated": was_truncated,
            }
        )
    if not raw_items:
        return {
            "items": [],
            "counts": {},
            "tier_counts": {},
            "recommended_fixer_role": "fixer" if had_invalid_or_untriaged else None,
            "all_lightweight": False,
        }

    sfg_src = str(_default_harness_home() / "sf-gates" / "src")
    if sfg_src not in sys.path:
        sys.path.insert(0, sfg_src)
    try:
        from sf_gates.decision_model import _calibrated_local_fallback, run_decision_triage
    except Exception:
        return {
            "items": [],
            "counts": {},
            "tier_counts": {},
            "recommended_fixer_role": "fixer",
            "all_lightweight": False,
        }

    run_fn = subprocess.run
    use_fallback_only = (
        getattr(run_fn, "__module__", "") != "subprocess"
        or getattr(run_fn, "__name__", "") != "run"
        or type(run_fn).__module__.startswith("unittest.mock")
        or type(_run).__module__.startswith("unittest.mock")
        or getattr(_run, "__name__", "") != "_run"
    )
    cfg_path = _sf_config_path()
    triaged_items = []
    counts = {}
    tier_counts = {}
    all_lightweight = not had_invalid_or_untriaged
    for item in raw_items[:12]:
        if not item.get("comment") or item.get("state") == "CHANGES_REQUESTED":
            had_invalid_or_untriaged = True
            all_lightweight = False
            continue
        try:
            if use_fallback_only:
                res = run_decision_triage(
                    "review_comment_triage",
                    item,
                    config_path=cfg_path if cfg_path.is_file() else None,
                    model_fn=lambda mode, pl, _meta: _calibrated_local_fallback(mode, pl),
                )
            else:
                res = run_decision_triage(
                    "review_comment_triage",
                    item,
                    config_path=cfg_path if cfg_path.is_file() else None,
                )
        except Exception:
            had_invalid_or_untriaged = True
            all_lightweight = False
            continue
        decision = res.get("decision") if isinstance(res, dict) else None
        if not isinstance(decision, dict):
            had_invalid_or_untriaged = True
            all_lightweight = False
            continue
        classification = str(decision.get("classification") or "")
        rec_tier = str(decision.get("recommended_tier") or "")
        meets_conf = bool(res.get("meets_confidence_threshold"))
        comment_truncated = bool(item.get("comment_truncated")) or bool(res.get("payload_truncated"))
        counts[classification] = counts.get(classification, 0) + 1
        tier_counts[rec_tier] = tier_counts.get(rec_tier, 0) + 1
        if (
            not meets_conf
            or comment_truncated
            or rec_tier not in ("crud_fast", "none")
            or (classification == "valid_bug" and rec_tier == "complex_code")
        ):
            all_lightweight = False
        triaged_items.append(
            {
                "source": item.get("source"),
                "id": item.get("id"),
                "path": item.get("path"),
                "line": item.get("line"),
                "author": item.get("author"),
                "classification": classification,
                "recommended_tier": rec_tier,
                "promote_to_gate": bool(decision.get("promote_to_gate")),
                "confidence": decision.get("confidence"),
                "meets_confidence_threshold": meets_conf,
                "comment_truncated": comment_truncated,
                "backend": res.get("backend"),
            }
        )

    if (
        not triaged_items
        or len(raw_items) > 12
        or len(triaged_items) != len(raw_items)
        or had_invalid_or_untriaged
    ):
        all_lightweight = False
    recommended_fixer_role = (
        "fast_fixer"
        if all_lightweight
        else ("fixer" if (triaged_items or had_invalid_or_untriaged) else None)
    )
    return {
        "items": triaged_items,
        "counts": counts,
        "tier_counts": tier_counts,
        "recommended_fixer_role": recommended_fixer_role,
        "all_lightweight": all_lightweight,
    }


def _is_triaged_comment_fast_fix(
    rework_count,
    poll_findings,
    gate_failures,
    review_verdict,
    triage_summary,
    review_port=None,
    cross_review_port=None,
    local_gates=None,
    head_sha="",
    base_sha="",
    expected_run_token="",
    poll_port=None,
    expected_poll_seq=None,
    artifact_dir="",
    require_ci=True,
    require_copilot=True,
    changed_files=None,
    all_gate_names=None,
):
    if rework_count != 1:
        return False
    if not isinstance(triage_summary, dict) or triage_summary.get("all_lightweight") is not True:
        return False
    if not isinstance(poll_port, dict):
        return False
    if str(poll_port.get("status", "")).strip() != "needs_fix":
        return False
    if not head_sha or str(poll_port.get("head_sha", "")).strip() != head_sha:
        return False
    if base_sha and str(poll_port.get("base_sha", "")).strip() != base_sha:
        return False
    if not expected_run_token or str(poll_port.get("run_token", "")).strip() != str(expected_run_token).strip():
        return False
    port_poll_seq = poll_port.get("poll_seq")
    if isinstance(port_poll_seq, bool) or not isinstance(port_poll_seq, int) or port_poll_seq < 1:
        return False
    if expected_poll_seq is not None and port_poll_seq != expected_poll_seq:
        return False
    if not isinstance(poll_findings, dict) or not poll_findings:
        return False
    if artifact_dir:
        expected_poll_file = str((Path(artifact_dir) / "poll_result.json").resolve())
        port_poll_file = str(poll_port.get("poll_file", "")).strip()
        if not port_poll_file or str(Path(port_poll_file).resolve()) != expected_poll_file:
            return False
        expected_findings_file = str((Path(artifact_dir) / "poll_findings.json").resolve())
        port_findings_file = str(poll_port.get("findings_file", "")).strip()
        if not port_findings_file or str(Path(port_findings_file).resolve()) != expected_findings_file:
            return False
        if not Path(expected_poll_file).is_file() or not Path(expected_findings_file).is_file():
            return False
        disk_poll = _read_json(expected_poll_file)
        disk_findings = _read_json(expected_findings_file)
        if not isinstance(disk_poll, dict) or not isinstance(disk_findings, dict):
            return False
        if disk_poll != disk_findings or disk_findings != poll_findings:
            return False
        if str(disk_poll.get("poll_status") or disk_poll.get("status") or "").strip() != "needs_fix":
            return False
    if str(poll_findings.get("status") or "").strip() != "needs_fix":
        return False
    if str(poll_findings.get("poll_status") or "").strip() not in ("", "needs_fix"):
        return False
    if str(poll_findings.get("head_sha") or "").strip() != head_sha:
        return False
    if base_sha and str(poll_findings.get("base_sha") or "").strip() != base_sha:
        return False
    if str(poll_findings.get("run_token") or "").strip() != str(expected_run_token).strip():
        return False
    pf_seq = poll_findings.get("poll_seq")
    if isinstance(pf_seq, bool) or not isinstance(pf_seq, int) or pf_seq < 1 or pf_seq != port_poll_seq:
        return False
    if expected_poll_seq is not None and pf_seq != expected_poll_seq:
        return False
    if require_ci and str(poll_findings.get("ci_state") or "").strip().upper() != "SUCCESS":
        return False
    if poll_findings.get("ci_failed") is not False:
        return False
    failed_checks = poll_findings.get("failed_checks")
    pending_checks = poll_findings.get("pending_checks")
    if not isinstance(failed_checks, list) or len(failed_checks) != 0:
        return False
    if not isinstance(pending_checks, list) or len(pending_checks) != 0:
        return False
    if poll_findings.get("copilot_waiting") is not False:
        return False
    if require_copilot:
        copilot_obj = poll_findings.get("copilot")
        if (
            not isinstance(copilot_obj, dict)
            or copilot_obj.get("copilot_configured") is not True
            or copilot_obj.get("copilot_reviewed_head") is not True
            or copilot_obj.get("copilot_pending") is not False
        ):
            return False
    for list_key in ("details_findings", "actionable_comments", "findings"):
        entries = poll_findings.get(list_key)
        if isinstance(entries, list):
            for item in entries:
                if isinstance(item, dict) and str(item.get("state") or "").strip().upper() == "CHANGES_REQUESTED":
                    return False
    if not isinstance(gate_failures, dict):
        return False
    if len(gate_failures) > 0 and not set(gate_failures.keys()).issubset({"zero-comments"}):
        return False
    if not isinstance(local_gates, dict):
        return False
    required_passing = {"pii-phi", "static-suite"}
    files = changed_files or []
    if any(str(f).lower().endswith(".sql") for f in files):
        required_passing.add("sql-contract")
    if any(str(f).lower().endswith(".opal") for f in files):
        required_passing.add("opal-contract")
    for req_gate in required_passing:
        entry = local_gates.get(req_gate)
        if not isinstance(entry, dict) or entry.get("passed") is not True:
            return False
    if all_gate_names is not None and not required_passing.issubset(set(all_gate_names)):
        return False
    if _has_adverse_review_port(review_port) or _has_adverse_review_port(cross_review_port):
        return False
    if isinstance(review_verdict, dict) and review_verdict:
        findings = review_verdict.get("findings")
        verdict_val = str(review_verdict.get("verdict", "")).strip().lower()
        if verdict_val in ("rework", "exhausted") or findings:
            return False
    return True

def _is_trivial_fast_fix(
    rework_count,
    poll_findings,
    gate_failures,
    review_verdict,
    review_port=None,
    cross_review_port=None,
    all_gate_names=None,
    local_gates=None,
    head_sha="",
    base_sha="",
    changed_files=None,
    expected_run_token="",
    gate_attempt_id="",
    expected_gate_attempt_id="",
    expected_gate_attempt_num=None,
    expected_gate_digest="",
    expected_prev_rework=0,
    artifact_dir="",
    poll_port=None,
    gate_port=None,
    expected_poll_seq=None,
    require_ci=True,
    require_copilot=True,
    checkpoint_verified=False,
):
    if rework_count != 1:
        return False
    if not checkpoint_verified:
        return False
    if not isinstance(poll_port, dict) or not isinstance(gate_port, dict):
        return False
    if str(poll_port.get("status", "")).strip() != "ready_for_gate":
        return False
    if not head_sha or str(poll_port.get("head_sha", "")).strip() != head_sha:
        return False
    if base_sha and str(poll_port.get("base_sha", "")).strip() != base_sha:
        return False
    if not expected_run_token or str(poll_port.get("run_token", "")).strip() != str(expected_run_token).strip():
        return False
    port_poll_seq = poll_port.get("poll_seq")
    if isinstance(port_poll_seq, bool) or not isinstance(port_poll_seq, int) or port_poll_seq < 1:
        return False
    if expected_poll_seq is not None and port_poll_seq != expected_poll_seq:
        return False
    if artifact_dir:
        expected_poll_file = str((Path(artifact_dir) / "poll_result.json").resolve())
        port_poll_file = str(poll_port.get("poll_file", "")).strip()
        if not port_poll_file or str(Path(port_poll_file).resolve()) != expected_poll_file:
            return False
        expected_findings_file = str((Path(artifact_dir) / "poll_findings.json").resolve())
        port_findings_file = str(poll_port.get("findings_file", "")).strip()
        if not port_findings_file or str(Path(port_findings_file).resolve()) != expected_findings_file:
            return False
        expected_diag_file = str((Path(artifact_dir) / "local_gates.json").resolve())
        gate_diag_file = str(gate_port.get("diag_file") or gate_port.get("diagnostic") or "").strip()
        if not gate_diag_file or str(Path(gate_diag_file).resolve()) != expected_diag_file:
            return False
        if not Path(expected_poll_file).is_file() or not Path(expected_findings_file).is_file():
            return False
        disk_poll = _read_json(expected_poll_file)
        disk_findings = _read_json(expected_findings_file)
        if not isinstance(disk_poll, dict) or not isinstance(disk_findings, dict):
            return False
        if disk_poll != disk_findings or disk_findings != poll_findings:
            return False
        if str(disk_poll.get("poll_status", "")).strip() not in ("", "ready_for_gate"):
            return False

    if str(gate_port.get("status", "")).strip() != "fail":
        return False
    if str(gate_port.get("head_sha", "")).strip() != head_sha:
        return False
    if base_sha and str(gate_port.get("base_sha", "")).strip() != base_sha:
        return False
    if str(gate_port.get("run_token", "")).strip() != str(expected_run_token).strip():
        return False
    if gate_port.get("rework_count") != expected_prev_rework:
        return False
    if expected_gate_attempt_num is not None and gate_port.get("attempt") != expected_gate_attempt_num:
        return False
    if not expected_gate_attempt_id or str(gate_port.get("gate_attempt_id", "")).strip() != expected_gate_attempt_id:
        return False
    if not expected_gate_digest or str(gate_port.get("checkpoint_digest", "")).strip() != expected_gate_digest:
        return False

    if _has_adverse_review_port(review_port) or _has_adverse_review_port(cross_review_port):
        return False
    if review_verdict:
        findings = review_verdict.get("findings")
        verdict_val = str(review_verdict.get("verdict", "")).strip().lower()
        if verdict_val in ("rework", "exhausted") or findings:
            return False
    if not isinstance(poll_findings, dict) or not poll_findings:
        return False
    if poll_findings.get("status") != "clean":
        return False
    poll_sha = str(poll_findings.get("head_sha", "")).strip()
    if not poll_sha or poll_sha != head_sha:
        return False
    if base_sha and str(poll_findings.get("base_sha", "")).strip() != base_sha:
        return False
    if str(poll_findings.get("run_token", "")).strip() != str(expected_run_token).strip():
        return False
    pf_seq = poll_findings.get("poll_seq")
    if isinstance(pf_seq, bool) or not isinstance(pf_seq, int) or pf_seq < 1 or pf_seq != port_poll_seq:
        return False
    if expected_poll_seq is not None and pf_seq != expected_poll_seq:
        return False
    if require_ci and str(poll_findings.get("ci_state", "")).strip().upper() != "SUCCESS":
        return False
    if poll_findings.get("ci_failed") is not False:
        return False
    if not isinstance(poll_findings.get("failed_checks"), list) or len(poll_findings["failed_checks"]) != 0:
        return False
    if not isinstance(poll_findings.get("pending_checks"), list) or len(poll_findings["pending_checks"]) != 0:
        return False
    copilot_obj = poll_findings.get("copilot")
    if not isinstance(copilot_obj, dict):
        return False
    if require_copilot:
        if (
            copilot_obj.get("copilot_configured") is not True
            or str(copilot_obj.get("status", "")).strip() != "clean"
            or copilot_obj.get("copilot_reviewed_head") is not True
            or copilot_obj.get("copilot_pending") is not False
        ):
            return False
    else:
        if (
            str(copilot_obj.get("status", "")).strip() != "skipped_not_required"
            or copilot_obj.get("copilot_pending") is not False
        ):
            return False
    if poll_findings.get("copilot_waiting") is not False:
        return False
    if not isinstance(poll_findings.get("unresolved_threads"), list) or len(poll_findings["unresolved_threads"]) != 0:
        return False
    if type(poll_findings.get("unresolved_count")) is not int or poll_findings.get("unresolved_count") != 0:
        return False
    if not isinstance(poll_findings.get("details_findings"), list) or len(poll_findings["details_findings"]) != 0:
        return False
    if not isinstance(poll_findings.get("actionable_comments"), list) or len(poll_findings["actionable_comments"]) != 0:
        return False
    if not isinstance(poll_findings.get("findings"), list) or len(poll_findings["findings"]) != 0:
        return False

    if not isinstance(gate_failures, dict) or set(gate_failures.keys()) != {"zero-comments"}:
        return False
    if not isinstance(local_gates, dict):
        return False
    if not gate_attempt_id or str(gate_attempt_id).strip() != str(expected_gate_attempt_id).strip():
        return False
    required_passing = {"pii-phi", "static-suite"}
    files = changed_files or []
    if any(str(f).lower().endswith(".sql") for f in files):
        required_passing.add("sql-contract")
    if any(str(f).lower().endswith(".opal") for f in files):
        required_passing.add("opal-contract")
    for req_gate in required_passing:
        entry = local_gates.get(req_gate)
        if not isinstance(entry, dict) or entry.get("passed") is not True:
            return False
    zc_entry = local_gates.get("zero-comments")
    if not isinstance(zc_entry, dict) or zc_entry.get("passed") is not False:
        return False
    required_executed = required_passing | {"zero-comments"}
    if all_gate_names is None or not required_executed.issubset(set(all_gate_names)):
        return False
    return True


def prepare_fix(inputs):
    state = {}
    try:
        info = inputs["info"]
        poll = inputs["poll"]
        gate = inputs.get("gate")
        review_port = inputs.get("review")
        cross_review_port = inputs.get("cross_review")
        review = review_port or cross_review_port
        worktree_dir = info["worktree_dir"]
        artifact_dir = info["artifact_dir"]
        state_file = info["state_file"]
        head_sha = poll["head_sha"]
        fix_bundle_file = str(Path(artifact_dir) / "fix_bundle.json")
        diag_file = str(Path(artifact_dir) / "local_gates.json")
        state = _read_state_json_object(state_file)
        _verify_pinned_roles(state, artifact_dir)
        designated_findings_path = Path(artifact_dir) / "poll_findings.json"
        designated_poll_path = Path(artifact_dir) / "poll_result.json"
        poll_findings = (
            _read_json(designated_findings_path)
            if designated_findings_path.is_file()
            else (_read_json(designated_poll_path) if designated_poll_path.is_file() else _read_json(poll["findings_file"]))
        )
        copilot_configured = bool(
            state.get("expect_copilot_review")
            or state.get("require_copilot", True)
            or (isinstance(poll_findings.get("copilot"), dict) and poll_findings["copilot"].get("copilot_configured"))
        )
        prev_rework_count = _require_int_field(state.get("rework_count", 0), "rework_count", min_value=0)
        max_reworks = _require_int_field(state.get("max_reworks", DEFAULT_MAX_REWORKS), "max_reworks", min_value=0)
        rework_count = prev_rework_count + 1
        state["rework_count"] = rework_count
        state["poll_round"] = 0
        state["expect_copilot_review"] = copilot_configured
        _atomic_write_json(state_file, state)

        if rework_count > max_reworks:
            _atomic_write_json(
                fix_bundle_file,
                {
                    "head_sha": head_sha,
                    "rework_count": rework_count,
                    "max_reworks": max_reworks,
                    "status": "exhausted",
                },
            )
            return {
                "prep": {
                    "status": "exhausted",
                    "fix_bundle_file": fix_bundle_file,
                    "lease_id": "",
                    "rework_count": rework_count,
                    "max_reworks": max_reworks,
                    "summary": f"rework budget exhausted ({rework_count}/{max_reworks})",
                }
            }

        base_branch = state.get("base_branch", "main")
        base_sha = str(state.get("base_sha", "")).strip()
        repo_slug = inputs.get("repo_slug", state.get("repo_slug", ""))
        _run([GIT_BIN, "fetch", "origin", info["head_branch"]], cwd=worktree_dir, check=False)
        _run([GIT_BIN, "reset", "--hard", head_sha], cwd=worktree_dir, check=False)
        changed_files, _, _, _, deleted_files, _, _ = _changed_files_and_diff(worktree_dir, base_branch)

        run_token = str(state.get("run_token", "")).strip()
        expected_gate_attempt_id = str(state.get("last_gate_attempt_id") or state.get("gate_attempt_id") or "").strip()
        expected_gate_attempt_num = state.get("last_gate_attempt_num")
        if expected_gate_attempt_num is None:
            expected_gate_attempt_num = state.get("last_gate_attempt_seq")
        expected_gate_digest = str(state.get("last_gate_digest") or "").strip()
        existing_diag = _read_json(diag_file)
        checkpoint_verified = False
        if (
            isinstance(gate, dict)
            and isinstance(existing_diag, dict)
            and run_token
            and expected_gate_attempt_id
            and expected_gate_digest
            and isinstance(expected_gate_attempt_num, int)
            and not isinstance(expected_gate_attempt_num, bool)
            and expected_gate_attempt_num >= 1
            and str(existing_diag.get("run_token", "")).strip() == run_token
            and str(existing_diag.get("head_sha", "")).strip() == head_sha
            and (not base_sha or str(existing_diag.get("base_sha", "")).strip() == base_sha)
            and str(existing_diag.get("gate_attempt_id", "")).strip() == expected_gate_attempt_id
            and existing_diag.get("rework_count") == prev_rework_count
            and existing_diag.get("attempt") == expected_gate_attempt_num
            and str(gate.get("gate_attempt_id", "")).strip() == expected_gate_attempt_id
            and str(gate.get("checkpoint_digest", "")).strip() == expected_gate_digest
            and gate.get("attempt") == expected_gate_attempt_num
            and isinstance(existing_diag.get("gates"), dict)
            and isinstance(existing_diag.get("executed_gates"), list)
        ):
            recomputed = _compute_pr_checkpoint_digest(
                run_token,
                prev_rework_count,
                head_sha,
                str(existing_diag.get("base_sha", "")).strip(),
                expected_gate_attempt_id,
                existing_diag["executed_gates"],
                existing_diag["gates"],
                attempt=expected_gate_attempt_num,
            )
            if recomputed == expected_gate_digest and str(existing_diag.get("checkpoint_digest", "")).strip() == expected_gate_digest:
                checkpoint_verified = True

        if checkpoint_verified:
            gate_results = existing_diag["gates"]
            executed_gate_names = set(existing_diag.get("executed_gates") or [])
            diag_gate_attempt_id = expected_gate_attempt_id
        else:
            raw_gate_results, _ = _execute_local_gates(
                worktree_dir, artifact_dir, changed_files, deleted_files=deleted_files
            )
            pii_failed_now = raw_gate_results.get("pii-phi", {}).get("passed") is False
            persisted_gates, any_pii_now = _screen_gate_results_for_pii(
                raw_gate_results, artifact_dir=artifact_dir, force_redacted=pii_failed_now
            )
            executed_gates = sorted(raw_gate_results.keys())
            executed_gate_names = set(executed_gates)
            raw_last_attempt = state.get("last_gate_attempt_num")
            if raw_last_attempt is None:
                raw_last_attempt = state.get("last_gate_attempt_seq")
            if raw_last_attempt is None:
                raw_last_attempt = 0
            attempt_num = _require_int_field(raw_last_attempt, "last_gate_attempt_num", min_value=0) + 1
            gate_sig = json.dumps(
                {
                    "run_token": run_token,
                    "rework_count": rework_count,
                    "attempt": attempt_num,
                    "head_sha": head_sha,
                    "gates": {k: bool(raw_gate_results[k].get("passed")) for k in executed_gates},
                },
                sort_keys=True,
            )
            diag_gate_attempt_id = (
                f"{run_token or 'run'}:r{rework_count}:a{attempt_num}:{head_sha[:12]}:"
                f"{hashlib.sha256(gate_sig.encode('utf-8')).hexdigest()[:12]}"
            )
            new_digest = _compute_pr_checkpoint_digest(
                run_token,
                rework_count,
                head_sha,
                base_sha,
                diag_gate_attempt_id,
                executed_gates,
                persisted_gates,
                attempt=attempt_num,
            )
            _atomic_write_json(
                diag_file,
                {
                    "run_token": run_token,
                    "head_sha": head_sha,
                    "base_sha": base_sha,
                    "rework_count": rework_count,
                    "attempt": attempt_num,
                    "gate_attempt_id": diag_gate_attempt_id,
                    "checkpoint_digest": new_digest,
                    "executed_gates": executed_gates,
                    "pii_redacted": any_pii_now,
                    "gates": persisted_gates,
                },
            )
            gate_results = persisted_gates

        gate_failures = {k: v for k, v in gate_results.items() if not v.get("passed")}
        review_verdict_path = (
            review.get("findings_file")
            if isinstance(review, dict) and review.get("findings_file")
            else str(Path(artifact_dir) / "code_review_verdict.json")
        )
        raw_review_verdict = _read_json(review_verdict_path)
        review_verdict = (
            _sanitize_verdict_payload_for_pii(raw_review_verdict, artifact_dir=artifact_dir)
            if isinstance(raw_review_verdict, dict) and raw_review_verdict.get("reviewed_target") == head_sha
            else {}
        )
        feature_map_path = _match_feature_map(repo_slug, changed_files)

        comment_triage = _triage_pr_feedback_items(poll_findings)
        is_fast = _is_trivial_fast_fix(
            rework_count,
            poll_findings,
            gate_failures,
            review_verdict,
            review_port=review_port,
            cross_review_port=cross_review_port,
            all_gate_names=executed_gate_names,
            local_gates=gate_results,
            head_sha=head_sha,
            base_sha=base_sha,
            changed_files=changed_files,
            expected_run_token=run_token,
            gate_attempt_id=diag_gate_attempt_id,
            expected_gate_attempt_id=expected_gate_attempt_id,
            expected_gate_attempt_num=expected_gate_attempt_num,
            expected_gate_digest=expected_gate_digest,
            expected_prev_rework=prev_rework_count,
            artifact_dir=artifact_dir,
            poll_port=poll,
            gate_port=gate,
            expected_poll_seq=state.get("last_poll_seq"),
            require_ci=_parse_bool_flag(state.get("require_ci", True), default=True),
            require_copilot=_parse_bool_flag(state.get("require_copilot", True), default=True),
            checkpoint_verified=checkpoint_verified,
        ) or _is_triaged_comment_fast_fix(
            rework_count,
            poll_findings,
            gate_failures,
            review_verdict,
            comment_triage,
            review_port=review_port,
            cross_review_port=cross_review_port,
            local_gates=gate_results,
            head_sha=head_sha,
            base_sha=base_sha,
            expected_run_token=run_token,
            poll_port=poll,
            expected_poll_seq=state.get("last_poll_seq"),
            artifact_dir=artifact_dir,
            require_ci=_parse_bool_flag(state.get("require_ci", True), default=True),
            require_copilot=_parse_bool_flag(state.get("require_copilot", True), default=True),
            changed_files=changed_files,
            all_gate_names=executed_gate_names,
        )
        prep_status = "ready_fast" if is_fast else "ready"
        resolved_roles = state.get("resolved_roles") if isinstance(state.get("resolved_roles"), dict) else _load_compiled_roles()
        fixer_role = "fast_fixer" if is_fast else "fixer"
        role_cfg = resolved_roles.get(fixer_role) if isinstance(resolved_roles.get(fixer_role), dict) else {}
        lease_id = uuid.uuid4().hex
        fix_lease = {
            "lease_id": lease_id,
            "run_token": run_token,
            "rework_count": rework_count,
            "parent_sha": head_sha,
            "admitted_state_id": "fix-findings-fast" if is_fast else "fix-findings",
            "fixer_role": fixer_role,
            "fixer_model": str(role_cfg.get("model") or (DEFAULT_FAST_FIXER_MODEL if is_fast else DEFAULT_FIXER_MODEL)),
            "fixer_thinking": str(role_cfg.get("thinking") or "high"),
        }
        _atomic_write_json(Path(artifact_dir) / "active_fix_lease.json", fix_lease)

        _atomic_write_json(
            fix_bundle_file,
            {
                "head_sha": head_sha,
                "base_branch": base_branch,
                "rework_count": rework_count,
                "max_reworks": max_reworks,
                "changed_files": changed_files,
                "feature_map_path": feature_map_path,
                "fix_lease": fix_lease,
                "poll_findings": poll_findings,
                "comment_triage": comment_triage,
                "gate_failures": gate_failures,
                "gate_summary": gate.get("summary", "") if isinstance(gate, dict) else "",
                "code_review_verdict": review_verdict,
            },
        )

        state["last_fixer_mode"] = "fast" if is_fast else "standard"
        state["last_fix_route"] = prep_status
        _atomic_write_json(state_file, state)
        return {
            "prep": {
                "status": prep_status,
                "fix_bundle_file": fix_bundle_file,
                "lease_id": lease_id,
                "rework_count": rework_count,
                "max_reworks": max_reworks,
                "summary": (
                    f"rework {rework_count}/{max_reworks} ({prep_status}): "
                    f"{len(poll_findings.get('unresolved_threads', []))} unresolved threads, "
                    f"{len(gate_failures)} local gate failures"
                ),
            }
        }
    except Exception:
        _cleanup_owned_worktree_from_inputs(inputs, state)
        raise

def run_local_gates(inputs):
    state = {}
    try:
        info = inputs["info"]
        poll = inputs["poll"]
        worktree_dir = info["worktree_dir"]
        artifact_dir = info["artifact_dir"]
        state_file = info["state_file"]
        head_sha = poll["head_sha"]
        diag_file = str(Path(artifact_dir) / "local_gates.json")
        review_bundle_file = str(Path(artifact_dir) / "review_bundle.json")
        state = _read_state_json_object(state_file)
        _verify_pinned_roles(state, artifact_dir)
        rework_count = _require_int_field(state.get("rework_count", 0), "rework_count", min_value=0)
        max_reworks = _require_int_field(state.get("max_reworks", DEFAULT_MAX_REWORKS), "max_reworks", min_value=0)
        base_branch = state.get("base_branch", "main")
        base_sha = str(state.get("base_sha", "") or poll.get("base_sha", "")).strip()
        repo_slug = inputs.get("repo_slug", state.get("repo_slug", ""))
        if not FULL_HEX_SHA_RE.fullmatch(str(head_sha or "").strip()):
            raise RuntimeError("run_local_gates requires a valid 40-hex head_sha")
        if not FULL_HEX_SHA_RE.fullmatch(base_sha):
            raise RuntimeError("run_local_gates requires a valid 40-hex base_sha")
        head_branch = str(info.get("head_branch") or "").strip()
        if not head_branch or head_branch.startswith("-") or any(ord(ch) < 32 for ch in head_branch):
            raise RuntimeError("run_local_gates requires a valid head_branch")
        if not worktree_dir or not Path(worktree_dir).is_dir():
            raise RuntimeError("run_local_gates requires an existing worktree_dir")

        fetch_proc = _run([GIT_BIN, "fetch", "origin", head_branch], cwd=worktree_dir, check=False)
        if fetch_proc.returncode != 0:
            raise RuntimeError(f"git fetch failed in run_local_gates (exit_code={fetch_proc.returncode})")
        reset_proc = _run([GIT_BIN, "reset", "--hard", head_sha], cwd=worktree_dir, check=False)
        if reset_proc.returncode != 0:
            raise RuntimeError(f"git reset failed in run_local_gates (exit_code={reset_proc.returncode})")
        rev_proc = _run([GIT_BIN, "rev-parse", "HEAD"], cwd=worktree_dir, check=False)
        if rev_proc.returncode != 0:
            raise RuntimeError(f"git rev-parse failed in run_local_gates (exit_code={rev_proc.returncode})")
        live_head = rev_proc.stdout.strip()
        if live_head.lower() != str(head_sha).strip().lower():
            raise RuntimeError(
                f"worktree HEAD {_safe_oid_or_placeholder(live_head)} does not match expected head_sha {head_sha}"
            )

        (
            changed_files,
            bounded_diff,
            diff_truncated,
            binary_files,
            deleted_files,
            diff_requires_direct,
            files_requiring_direct,
            merge_base_sha,
        ) = _changed_files_and_diff(
            worktree_dir,
            base_branch,
            base_sha=base_sha,
            head_sha=head_sha,
            return_merge_base=True,
        )
        gate_results, all_passed = _execute_local_gates(
            worktree_dir, artifact_dir, changed_files, deleted_files=deleted_files
        )
        feature_map_path = _match_feature_map(repo_slug, changed_files)

        pii_failed = gate_results.get("pii-phi", {}).get("passed") is False
        diff_pii_hit = False if pii_failed else _scan_text_for_pii(bounded_diff, artifact_dir=artifact_dir)
        persisted_gates, gates_pii_hit = _screen_gate_results_for_pii(
            gate_results, artifact_dir=artifact_dir, force_redacted=pii_failed
        )
        any_pii_redacted = pii_failed or diff_pii_hit or gates_pii_hit
        diff_redacted = bool(pii_failed or diff_pii_hit)
        persisted_diff = PII_REDACTED_MESSAGE if diff_redacted else bounded_diff
        if diff_redacted:
            merged_direct = list(files_requiring_direct)
            for p in list(changed_files) + sorted(deleted_files):
                if p and p not in merged_direct:
                    merged_direct.append(p)
            files_requiring_direct = merged_direct
        requires_direct_inspection = bool(
            diff_requires_direct or diff_truncated or binary_files or diff_redacted or files_requiring_direct
        )

        executed_gates = sorted(gate_results.keys())
        run_token = str(state.get("run_token", "") or "run")
        raw_last_attempt = state.get("last_gate_attempt_num")
        if raw_last_attempt is None:
            raw_last_attempt = state.get("last_gate_attempt_seq")
        if raw_last_attempt is None:
            raw_last_attempt = 0
        attempt_num = _require_int_field(raw_last_attempt, "last_gate_attempt_num", min_value=0) + 1
        gate_sig = json.dumps(
            {
                "run_token": run_token,
                "rework_count": rework_count,
                "attempt": attempt_num,
                "head_sha": head_sha,
                "base_sha": base_sha,
                "gates": {k: bool(gate_results[k].get("passed")) for k in executed_gates},
            },
            sort_keys=True,
        )
        gate_digest_short = hashlib.sha256(gate_sig.encode("utf-8")).hexdigest()[:12]
        gate_attempt_id = f"{run_token}:r{rework_count}:a{attempt_num}:{head_sha[:12]}:{gate_digest_short}"
        checkpoint_digest = _compute_pr_checkpoint_digest(
            run_token,
            rework_count,
            head_sha,
            base_sha,
            gate_attempt_id,
            executed_gates,
            persisted_gates,
            attempt=attempt_num,
        )

        spec = _required_review_spec(state, inputs=inputs)
        state["gate_attempt_id"] = gate_attempt_id
        state["last_gate_attempt_id"] = gate_attempt_id
        state["last_gate_attempt_num"] = attempt_num
        state["last_gate_attempt_seq"] = attempt_num
        state["last_gate_digest"] = checkpoint_digest
        state["last_gate_rework_count"] = rework_count
        state["last_gate_head_sha"] = head_sha
        state["last_gate_base_sha"] = base_sha
        state["last_gate_merge_base_sha"] = merge_base_sha
        state["merge_base_sha"] = merge_base_sha
        state["last_executed_gates"] = executed_gates
        state["executed_gates"] = executed_gates
        state["required_review_mode"] = spec["mode"]
        state["configured_reviewer_model"] = spec["configured_model"]
        state["configured_reviewer_thinking"] = spec["configured_thinking"]
        state["compiled_reviewer_model"] = spec["compiled_model"]
        state["compiled_reviewer_thinking"] = spec["compiled_thinking"]
        state["reviewer_model"] = spec["compiled_model"]
        state["reviewer_thinking"] = spec["compiled_thinking"]
        _atomic_write_json(state_file, state)
        _atomic_write_json(
            diag_file,
            {
                "run_token": run_token,
                "head_sha": head_sha,
                "base_sha": base_sha,
                "merge_base_sha": merge_base_sha,
                "rework_count": rework_count,
                "attempt": attempt_num,
                "gate_attempt_id": gate_attempt_id,
                "checkpoint_digest": checkpoint_digest,
                "executed_gates": executed_gates,
                "deleted_files": sorted(deleted_files),
                "pii_redacted": any_pii_redacted,
                "gates": persisted_gates,
            },
        )
        _atomic_write_json(
            review_bundle_file,
            {
                "run_token": run_token,
                "head_sha": head_sha,
                "base_sha": base_sha,
                "merge_base_sha": merge_base_sha,
                "rework_count": rework_count,
                "attempt": attempt_num,
                "gate_attempt_id": gate_attempt_id,
                "checkpoint_digest": checkpoint_digest,
                "executed_gates": executed_gates,
                "base_branch": base_branch,
                "changed_files": changed_files,
                "deleted_files": sorted(deleted_files),
                "binary_files": binary_files,
                "bounded_diff": persisted_diff,
                "diff_truncated": diff_truncated,
                "requires_direct_inspection": requires_direct_inspection,
                "files_requiring_direct_inspection": files_requiring_direct,
                "pii_redacted": any_pii_redacted,
                "gates": persisted_gates,
                "feature_map_path": feature_map_path,
                "expected_reviewer_model": spec["compiled_model"],
                "expected_reviewer_thinking": spec["compiled_thinking"],
            },
        )

        if all_passed:
            if spec.get("provenance_blocked_reason"):
                status = "exhausted"
                summary = f"author provenance check failed: {spec['provenance_blocked_reason']}"
            elif spec["mode"] == "cross_family":
                status = "pass_cross_family"
                summary = f"all local gates passed ({', '.join(gate_results.keys())}); routing cross-family review for author {spec['effective_author_model'] or 'unknown'}"
            else:
                status = "pass"
                summary = f"all local gates passed ({', '.join(gate_results.keys())})"
        elif rework_count >= max_reworks:
            status = "exhausted"
            summary = f"gates failed and rework budget exhausted ({rework_count}/{max_reworks})"
        else:
            failed_names = [k for k, v in gate_results.items() if not v.get("passed")]
            status = "fail"
            summary = f"failed gates: {', '.join(failed_names)}"

        return {
            "result": {
                "status": status,
                "diag_file": diag_file,
                "review_bundle_file": review_bundle_file,
                "head_sha": head_sha,
                "base_sha": base_sha,
                "run_token": run_token,
                "rework_count": rework_count,
                "attempt": attempt_num,
                "gate_attempt_id": gate_attempt_id,
                "checkpoint_digest": checkpoint_digest,
                "summary": summary,
            }
        }
    except Exception:
        _cleanup_owned_worktree_from_inputs(inputs, state)
        raise

def _compute_pr_ops_patch_id(git_cwd, diff_spec):
    diff_proc = _run_bytes([GIT_BIN, "diff", "--binary", diff_spec], cwd=git_cwd, check=False)
    if diff_proc.returncode != 0:
        raise RuntimeError(f"MERGE_VERIFICATION_FAILED (squash_diff_error): git diff failed for {diff_spec}")
    raw_diff = diff_proc.stdout or b""
    if not raw_diff:
        return ""
    step = "git patch-id"
    try:
        pid_proc = subprocess.run(
            [GIT_BIN, "patch-id", "--stable"],
            cwd=str(git_cwd),
            input=raw_diff,
            capture_output=True,
            text=False,
            check=False,
            timeout=60,
        )
    except OSError as exc:
        raise RuntimeError(f"MERGE_VERIFICATION_FAILED (patch_id_launch): errno={exc.errno}") from exc
    if pid_proc.returncode != 0:
        raise RuntimeError(f"MERGE_VERIFICATION_FAILED (patch_id_error): exit_code={pid_proc.returncode}")
    out_txt = (pid_proc.stdout or b"").decode("utf-8", errors="replace").strip()
    first = out_txt.splitlines()[0] if out_txt else ""
    return first.split()[0] if first else ""


def _verify_merged_landing_fail_closed(git_cwd, head_sha, clean_oid, live_base_sha, post_head_oid):
    if not FULL_HEX_SHA_RE.fullmatch(post_head_oid) or post_head_oid != head_sha:
        raise RuntimeError(
            f"MERGE_VERIFICATION_FAILED (late_push_race): post-merge headRefOid {post_head_oid!r} != approved {head_sha}"
        )
    fetch_proc = _run([GIT_BIN, "fetch", "origin", clean_oid], cwd=git_cwd, check=False)
    if fetch_proc.returncode != 0:
        raise RuntimeError(
            f"MERGE_VERIFICATION_FAILED (fetch_merge_commit): git fetch origin {clean_oid[:10]} failed"
        )
    rev_h = _run([GIT_BIN, "rev-parse", "--verify", f"{head_sha}^{{commit}}"], cwd=git_cwd, check=False)
    if rev_h.returncode != 0 or not (rev_h.stdout or "").strip():
        raise RuntimeError("MERGE_VERIFICATION_FAILED (missing_head_commit): unable to resolve head_sha")
    rev_m = _run([GIT_BIN, "rev-parse", "--verify", f"{clean_oid}^{{commit}}"], cwd=git_cwd, check=False)
    if rev_m.returncode != 0 or not (rev_m.stdout or "").strip():
        raise RuntimeError("MERGE_VERIFICATION_FAILED (missing_merge_commit): unable to resolve mergeCommit.oid")
    anc_proc = _run([GIT_BIN, "merge-base", "--is-ancestor", head_sha, clean_oid], cwd=git_cwd, check=False)
    if anc_proc.returncode == 0:
        return "ancestor"
    if not FULL_HEX_SHA_RE.fullmatch(live_base_sha):
        raise RuntimeError("MERGE_VERIFICATION_FAILED (missing_base_sha): invalid live_base_sha for squash check")
    head_pid = _compute_pr_ops_patch_id(git_cwd, f"{live_base_sha}...{head_sha}")
    merge_pid = _compute_pr_ops_patch_id(git_cwd, f"{clean_oid}^..{clean_oid}")
    if not head_pid or not merge_pid or head_pid != merge_pid:
        raise RuntimeError(
            f"MERGE_VERIFICATION_FAILED (squash_patch_id_mismatch): squash {clean_oid[:10]} != reviewed {head_sha[:10]}"
        )
    return "squash_patch_id"


def _select_active_merge_verdict(verdict, cross_verdict, required_mode):
    if verdict and cross_verdict:
        v_sha = str(verdict.get("reviewed_sha", "")).strip()
        c_sha = str(cross_verdict.get("reviewed_sha", "")).strip()
        v_dec = str(verdict.get("decision", "")).strip().lower()
        c_dec = str(cross_verdict.get("decision", "")).strip().lower()
        if v_sha != c_sha or v_dec != c_dec:
            raise RuntimeError("cannot merge: contradictory review verdict ports supplied")
    active = cross_verdict if required_mode == "cross_family" else verdict
    other = verdict if required_mode == "cross_family" else cross_verdict
    safe_mode = required_mode if required_mode in ("standard", "cross_family") else "<invalid-mode>"
    if active is None and other is not None:
        raise RuntimeError(
            f"cannot merge: verdict came from wrong review port for required_review_mode={safe_mode!r}"
        )
    if active is None:
        raise RuntimeError(
            f"cannot merge: missing active review verdict port for required_review_mode={safe_mode!r}"
        )
    return active


def merge_and_cleanup(inputs):
    state = {}
    repo_dir = ""
    worktree_dir = ""
    try:
        info = inputs["info"]
        gate = inputs.get("gate")
        verdict = inputs.get("verdict")
        cross_verdict = inputs.get("cross_verdict")
        repo_dir = inputs["repo_dir"]
        repo_slug = inputs["repo_slug"]
        pr_number = str(inputs["pr_number"])
        allow_admin = str(inputs.get("allow_admin_merge", "auto")).lower()
        worktree_dir = info["worktree_dir"]
        artifact_dir = info["artifact_dir"]
        state_file = info["state_file"]
        state = _read_state_json_object(state_file)
        _verify_pinned_roles(state, artifact_dir)
        with _pr_merge_lock(repo_slug, pr_number):
            canonical_repo = _canonical_repo_slug(repo_slug)
            owner, name = repo_slug.split("/", 1)
            require_ci = _parse_bool_flag(state.get("require_ci", inputs.get("require_ci", True)), default=True)
            require_copilot = _parse_bool_flag(
                state.get("require_copilot", inputs.get("require_copilot", True)), default=True
            )
            use_admin = allow_admin == "true" or (
                allow_admin == "auto" and canonical_repo in AUTO_ADMIN_ALLOWED_REPOS
            )
            if use_admin and not require_ci:
                raise RuntimeError("cannot --admin merge when require_ci is False")

            snapshot = _graphql_pr_snapshot(owner, name, pr_number, include_rulesets=use_admin)
            required_checks = list(state.get("required_checks") or [])
            verified_disp_ids = _load_verified_dispositions(
                artifact_dir,
                snapshot,
                worktree_dir=worktree_dir,
            )
            audit = _evaluate_pr_snapshot(
                snapshot,
                bool(state.get("expect_copilot_review", require_copilot)),
                last_push_at=str(state.get("last_push_at", "")),
                require_ci=require_ci,
                require_copilot=require_copilot,
                dispositioned_ids=verified_disp_ids,
                required_checks=required_checks,
            )
            head_sha = str(audit.get("head_sha") or "").strip()
            live_base_sha = str(audit.get("base_sha") or "").strip()
            if not FULL_HEX_SHA_RE.fullmatch(head_sha):
                raise RuntimeError("cannot merge: missing or invalid live headRefOid")
            if not FULL_HEX_SHA_RE.fullmatch(live_base_sha):
                raise RuntimeError("cannot merge: missing or invalid live baseRefOid")
            if audit["unresolved"]:
                raise RuntimeError(f"cannot merge: {len(audit['unresolved'])} unresolved threads remain")
            if audit["details_findings"]:
                raise RuntimeError(
                    f"cannot merge: {len(audit['details_findings'])} unaddressed review/comment findings remain on HEAD"
                )
            if use_admin and (
                not audit.get("branch_rules_verified") or not list(audit.get("github_required_checks") or [])
            ):
                raise RuntimeError(
                    "cannot --admin merge: no verified GitHub branch protection or repository ruleset required status checks observed"
                )
            if audit["pending_checks"] or audit["failed_checks"]:
                raise RuntimeError(
                    f"cannot merge: checks not green (pending_count={len(audit['pending_checks'])}, failed_count={len(audit['failed_checks'])})"
                )
            if audit["copilot_waiting"]:
                raise RuntimeError("cannot merge: Copilot review on HEAD is still pending")

            spec = _required_review_spec(state, inputs=inputs)
            if spec.get("provenance_blocked_reason"):
                raise RuntimeError(f"cannot merge: {spec['provenance_blocked_reason']}")

            expected_run_token = str(state.get("run_token", "")).strip()
            expected_rework = state.get("rework_count")
            expected_attempt = state.get("last_gate_attempt_num")
            if expected_attempt is None:
                expected_attempt = state.get("last_gate_attempt_seq")
            expected_gate_attempt_id = str(state.get("last_gate_attempt_id") or state.get("gate_attempt_id") or "").strip()
            expected_gate_digest = str(state.get("last_gate_digest") or "").strip()
            if not expected_run_token:
                raise RuntimeError("cannot merge: pr_state.json missing run_token")
            if isinstance(expected_rework, bool) or not isinstance(expected_rework, int) or expected_rework < 0:
                raise RuntimeError("cannot merge: pr_state.json invalid rework_count")
            if isinstance(expected_attempt, bool) or not isinstance(expected_attempt, int) or expected_attempt < 1:
                raise RuntimeError("cannot merge: pr_state.json missing valid last_gate_attempt_num")
            if not expected_gate_attempt_id:
                raise RuntimeError("cannot merge: pr_state.json missing last_gate_attempt_id")
            if not expected_gate_digest:
                raise RuntimeError("cannot merge: pr_state.json missing last_gate_digest")

            if not isinstance(gate, dict):
                raise RuntimeError("cannot merge: missing required gate port in inputs")
            gate_status = str(gate.get("status", "")).strip()
            expected_gate_status = "pass_cross_family" if spec["mode"] == "cross_family" else "pass"
            if gate_status != expected_gate_status:
                raise RuntimeError(
                    f"cannot merge: gate port status mismatch (expected {expected_gate_status!r})"
                )
            if str(gate.get("head_sha", "")).strip() != head_sha:
                raise RuntimeError(
                    f"cannot merge: gate port head_sha {_safe_oid_or_placeholder(gate.get('head_sha'))} != live HEAD {head_sha}"
                )
            if str(gate.get("base_sha", "")).strip() != live_base_sha:
                raise RuntimeError(
                    f"cannot merge: gate port base_sha {_safe_oid_or_placeholder(gate.get('base_sha'))} != live base {live_base_sha}"
                )
            if str(gate.get("run_token", "")).strip() != expected_run_token:
                raise RuntimeError("cannot merge: gate port run_token mismatch with state")
            if gate.get("rework_count") != expected_rework:
                raise RuntimeError(
                    f"cannot merge: gate port rework_count {_safe_int_or_placeholder(gate.get('rework_count'))} != state {expected_rework}"
                )
            if gate.get("attempt") != expected_attempt:
                raise RuntimeError(
                    f"cannot merge: gate port attempt {_safe_int_or_placeholder(gate.get('attempt'))} != state {expected_attempt}"
                )
            expected_diag_path = (Path(artifact_dir) / "local_gates.json").resolve()
            gate_diag_file = str(gate.get("diag_file", "")).strip()
            if not gate_diag_file or Path(gate_diag_file).resolve() != expected_diag_path:
                raise RuntimeError("cannot merge: gate port diag_file does not match designated local_gates.json")
            if str(gate.get("gate_attempt_id", "")).strip() != expected_gate_attempt_id:
                raise RuntimeError("cannot merge: gate port gate_attempt_id mismatch with state")
            if str(gate.get("checkpoint_digest", "")).strip() != expected_gate_digest:
                raise RuntimeError("cannot merge: gate port checkpoint_digest mismatch with state")

            active_port = _select_active_merge_verdict(verdict, cross_verdict, spec["mode"])
            port_decision = str(active_port.get("decision", "")).strip().lower()
            if port_decision != "approve":
                raise RuntimeError("cannot merge: active review verdict decision is not approve")
            port_sha = str(active_port.get("reviewed_sha", "")).strip()
            if port_sha != head_sha:
                raise RuntimeError(
                    f"reviewed_sha {_safe_oid_or_placeholder(port_sha)} != HEAD {head_sha}"
                )
            port_base_sha = str(active_port.get("base_sha", "")).strip()
            if port_base_sha != live_base_sha:
                raise RuntimeError(
                    f"cannot merge: active verdict port base_sha {_safe_oid_or_placeholder(port_base_sha)} != live base {live_base_sha}"
                )
            port_run_token = str(active_port.get("run_token", "")).strip()
            if port_run_token != expected_run_token:
                raise RuntimeError("cannot merge: active verdict port run_token mismatch with state")
            if active_port.get("rework_count") != expected_rework:
                raise RuntimeError(
                    f"cannot merge: active verdict port rework_count {_safe_int_or_placeholder(active_port.get('rework_count'))} != state {expected_rework}"
                )
            if active_port.get("attempt") != expected_attempt:
                raise RuntimeError(
                    f"cannot merge: active verdict port attempt {_safe_int_or_placeholder(active_port.get('attempt'))} != state {expected_attempt}"
                )
            expected_verdict_path = (Path(artifact_dir) / "code_review_verdict.json").resolve()
            port_findings_file = str(active_port.get("findings_file", "")).strip()
            if not port_findings_file or Path(port_findings_file).resolve() != expected_verdict_path:
                raise RuntimeError("cannot merge: active verdict findings_file does not match designated code_review_verdict.json")
            port_gate_attempt_id = str(active_port.get("gate_attempt_id") or "").strip()
            if port_gate_attempt_id != expected_gate_attempt_id:
                raise RuntimeError("cannot merge: active verdict port gate_attempt_id mismatch with state")
            port_digest = str(active_port.get("checkpoint_digest") or "").strip()
            if port_digest != expected_gate_digest:
                raise RuntimeError("cannot merge: active verdict port checkpoint_digest mismatch with state")
            port_model = str(active_port.get("reviewer_model") or "").strip()
            port_thinking = str(active_port.get("reviewer_thinking") or "").strip()
            if not port_model or port_model.lower() != spec["compiled_model"].strip().lower():
                raise RuntimeError(
                    f"cannot merge: active verdict port reviewer_model mismatch (required {spec['compiled_model']!r})"
                )
            if not port_thinking or port_thinking.lower() != spec["compiled_thinking"].strip().lower():
                raise RuntimeError(
                    f"cannot merge: active verdict port reviewer_thinking mismatch (required {spec['compiled_thinking']!r})"
                )

            expected_reviewer_state = (
                "code-review-cross-family" if spec["mode"] == "cross_family" else "code-review"
            )
            _verify_settled_child_identity(
                spec["compiled_model"],
                spec["compiled_thinking"],
                "verdict",
                active_port,
                expected_state_id=expected_reviewer_state,
                expected_inputs={
                    "gate": {
                        "gate_attempt_id": expected_gate_attempt_id,
                        "checkpoint_digest": expected_gate_digest,
                    }
                },
                run_token=expected_run_token,
                state_file=state_file,
                artifact_dir=artifact_dir,
            )

            ok, reason, verdict_data = _validate_verdict_artifact(
                artifact_dir, state, head_sha, inputs=inputs, base_sha=live_base_sha
            )
            if not ok:
                raise RuntimeError(f"cannot merge: invalid review verdict artifact ({reason})")

            if use_admin:
                github_required = list(audit.get("github_required_checks") or [])
                if not audit.get("branch_rules_verified") or not github_required:
                    raise RuntimeError(
                        "cannot --admin merge: no verified GitHub branch protection or repository ruleset required status checks observed"
                    )
                admin_pending, admin_failed = _classify_checks(
                    snapshot.get("checks") or [],
                    require_ci=True,
                    required_checks=github_required,
                    required_check_specs=audit.get("required_check_specs") or [],
                    require_attributed_app_id=True,
                )
                if admin_pending or admin_failed:
                    raise RuntimeError(
                        f"cannot --admin merge: GitHub-enforced required checks not green (pending_count={len(admin_pending)}, failed_count={len(admin_failed)})"
                    )
                if audit.get("strict_status_checks") or snapshot.get("strict_status_checks"):
                    git_cwd = worktree_dir if (worktree_dir and Path(worktree_dir).is_dir()) else repo_dir
                    anc_proc = _run(
                        [GIT_BIN, "merge-base", "--is-ancestor", live_base_sha, head_sha],
                        cwd=git_cwd,
                        check=False,
                    )
                    if anc_proc.returncode != 0:
                        raise RuntimeError(
                            "cannot --admin merge: strict status checks policy requires base_sha to be an ancestor of head_sha"
                        )

            state["last_approved_sha"] = head_sha
            state["last_approved_reviewer_model"] = str(verdict_data.get("reviewer_model", ""))
            _atomic_write_json(state_file, state)

            cmd = [
                GH_BIN,
                "pr",
                "merge",
                pr_number,
                "--repo",
                repo_slug,
                "--squash",
                "--delete-branch",
                "--match-head-commit",
                head_sha,
            ]
            if use_admin:
                cmd.append("--admin")
            proc = _run(cmd, cwd=repo_dir, check=False)
            if proc.returncode != 0:
                raise RuntimeError(
                    f"gh pr merge failed (exit_code={proc.returncode}, pr={pr_number}, admin={use_admin})"
                )

            verify_proc = _run(
                [
                    GH_BIN,
                    "pr",
                    "view",
                    pr_number,
                    "--repo",
                    repo_slug,
                    "--json",
                    "state,mergedAt,mergeCommit,headRefOid",
                ],
                cwd=repo_dir,
                check=False,
            )
            if verify_proc.returncode != 0:
                raise RuntimeError(
                    f"gh pr view post-merge verification failed (exit_code={verify_proc.returncode}, pr={pr_number})"
                )
            post_meta = _loads_json_strict(
                verify_proc.stdout or "{}",
                f"MERGE_VERIFICATION_INCOMPLETE: invalid JSON from gh pr view for PR #{pr_number}",
            )
            if not isinstance(post_meta, dict):
                raise RuntimeError(
                    f"MERGE_VERIFICATION_INCOMPLETE: unexpected payload from gh pr view for PR #{pr_number}"
                )
            pr_state = str(post_meta.get("state", "")).strip().upper()
            merged_at = post_meta.get("mergedAt")
            merge_oid = (post_meta.get("mergeCommit") or {}).get("oid") if isinstance(post_meta.get("mergeCommit"), dict) else ""
            if pr_state != "MERGED":
                safe_state = pr_state if pr_state in ("OPEN", "CLOSED", "MERGED") else "UNEXPECTED"
                raise RuntimeError(
                    f"MERGE_QUEUED_NOT_YET_MERGED: gh pr merge exited 0 but PR #{pr_number} state is {safe_state}"
                )
            clean_oid = merge_oid.strip() if isinstance(merge_oid, str) else ""
            if not FULL_HEX_SHA_RE.fullmatch(clean_oid) or int(clean_oid, 16) == 0:
                raise RuntimeError(f"MERGE_VERIFICATION_INCOMPLETE: invalid mergeCommit.oid for PR #{pr_number}")
            if _parse_iso_ts(merged_at) is None:
                raise RuntimeError(f"MERGE_VERIFICATION_INCOMPLETE: invalid mergedAt timestamp for PR #{pr_number}")
            post_head_oid = str(post_meta.get("headRefOid") or "").strip()
            git_verify_cwd = worktree_dir if (worktree_dir and Path(worktree_dir).is_dir()) else repo_dir
            _verify_merged_landing_fail_closed(
                git_verify_cwd,
                head_sha,
                clean_oid,
                live_base_sha,
                post_head_oid,
            )
            merge_commit = clean_oid[:10]
            summary = (
                f"MERGED PR #{pr_number} on {repo_slug} at {head_sha[:10]} "
                f"(merge_commit={merge_commit}, admin={use_admin})"
            )
            return {"merge_summary": summary}
    finally:
        _cleanup_owned_worktree_from_inputs(inputs, state)
def cleanup_on_failure(inputs):
    info = inputs["info"]
    poll = inputs.get("poll")
    gate = inputs.get("gate")
    review = inputs.get("review") or inputs.get("cross_review")
    prep = inputs.get("prep")
    repo_dir = inputs["repo_dir"]
    worktree_dir = info["worktree_dir"]
    state = {}
    if info.get("state_file"):
        try:
            loaded = _read_json(info["state_file"])
            state = loaded if isinstance(loaded, dict) else {}
        except (RuntimeError, ValueError, OSError):
            state = {}
    _cleanup_owned_worktree_from_inputs(inputs, state)
    safe_details = {
        "poll": (
            {
                "status": _safe_enum(poll.get("status"), {"clean", "pending", "waiting_copilot", "needs_fix", "exhausted", "error"}),
                "poll_seq": _safe_int(poll.get("poll_seq")),
                "unresolved_count": _safe_int(poll.get("unresolved_count")),
                "ci_state": _safe_enum(poll.get("ci_state"), {"SUCCESS", "PENDING", "FAILURE", "UNKNOWN"}),
            }
            if isinstance(poll, dict)
            else None
        ),
        "gate": (
            {
                "status": _safe_enum(gate.get("status"), {"pass", "pass_cross_family", "fail", "fast_fail"}),
                "attempt": _safe_int(gate.get("attempt")),
                "rework_count": _safe_int(gate.get("rework_count")),
            }
            if isinstance(gate, dict)
            else None
        ),
        "review": (
            {
                "decision": _safe_enum(review.get("decision"), {"approve", "approved", "rework", "rework_required"}),
            }
            if isinstance(review, dict)
            else None
        ),
        "prep": (
            {
                "status": _safe_enum(prep.get("status"), {"ready", "ready_fast", "exhausted"}),
            }
            if isinstance(prep, dict)
            else None
        ),
        "worktree_removed": bool(not _safe_exists(worktree_dir)),
    }
    raise RuntimeError(f"pr-converge terminated without merge: {json.dumps(safe_details)}")
