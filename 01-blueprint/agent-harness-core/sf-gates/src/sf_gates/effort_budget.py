from __future__ import annotations

import contextlib
import json
import os
import re
import threading
import time
from pathlib import Path
from typing import Any

from sf_gates.common import load_config, resolve_harness_home, resolve_tool_bin, run_cmd
from sf_gates.decision_model import detect_intent_ambiguity, run_decision_triage
from sf_gates.intake import (
    BMAD_ARCH_ACTION_RE,
    BMAD_ARCH_CUES,
    BMAD_EPIC_PATTERNS,
    COMPLEX_CODE_RE,
    CROSS_OR_MULTI_REPO_PATTERNS,
    DEEP_SCOUTING_RE,
    has_non_negated_mutation,
)

DEFAULT_EFFORT_BUDGET_CONFIG: dict[str, Any] = {
    "enabled": True,
    "t0_max_files": 1,
    "t0_max_loc": 40,
    "t0_max_workers": 0,
    "t0_max_reviewers": 0,
    "t0_max_total_spawns": 1,
    "t1_max_files": 3,
    "t1_max_loc": 150,
    "t1_max_workers": 1,
    "t1_max_reviewers": 1,
    "t1_max_total_spawns": 2,
    "t2_max_files": 10,
    "t2_max_loc": 1000,
    "t2_max_workers": 2,
    "t2_max_reviewers": 1,
    "t2_max_total_spawns": 4,
    "t3_default_workers": 8,
    "t3_max_reviewers": 1,
    "max_streams": 12,
    "forbid_per_sha_reviewer_spawns": True,
    "require_handle_reuse": True,
}

EXPLICIT_NO_FRAMEWORK_RE = re.compile(
    r"(?:"
    r"\bdo\s+not\s+do\s+software\s+factory\b"
    r"|\bdon['’]?t\s+do\s+software\s+factory\b"
    r"|\bwithout\s+software\s+factory\b"
    r"|\bno\s+framework\b"
    r"|\bframework\s+anything\b"
    r"|\banswer\s+the\s+question\b"
    r"|\bjust\s+answer\b"
    r"|\bdon['’]?t\s+send\s+a\s+whole\s+team\b"
    r"|\bdo\s+not\s+send\s+a\s+whole\s+team\b"
    r"|\bshouldn['’]?t\s+require\s+more\s+than\s+a\s+couple\s+sub[- ]?agents?\b"
    r"|\bdirect\s+read[- ]?only\b"
    r")",
    re.IGNORECASE,
)

EXPLICIT_SWARM_AUDIT_RE = re.compile(
    r"(?:"
    r"\bsend\s+out\s+agents?\b"
    r"|\bfan[- ]out\b"
    r"|\bparallel\s+wave\b"
    r"|\bparallel\s+workers?\b"
    r"|\bmulti[- ]agent\s+council\b"
    r"|\bspawn\s+sub[- ]?agents?\s+to\b"
    r"|\bacross\s+all\s+equations\b"
    r"|\bevery\s+equation\b"
    r")",
    re.IGNORECASE,
)

NEGATED_SWARM_OPT_OUT_RE = re.compile(
    r"(?:"
    r"\bdo\s+not\s+(?:fan[- ]out|spawn|use\s+swarm|use\s+sub[- ]?agents?|launch\s+swarm|run\s+a\s+swarm)\b"
    r"|\bdon['’]?t\s+(?:fan[- ]out|spawn|use\s+swarm|use\s+sub[- ]?agents?|launch\s+swarm|run\s+a\s+swarm)\b"
    r"|\bno\s+(?:fan[- ]out|sub[- ]?agents?|swarm|parallel\s+workers?|parallel\s+wave|multi[- ]agent)\b"
    r"|\bwithout\s+(?:fan[- ]out|sub[- ]?agents?|swarm|spawning|parallel\s+workers?)\b"
    r"|\bnever\s+(?:fan[- ]out|spawn|use\s+swarm)\b"
    r"|\bavoid\s+(?:fan[- ]out|swarm|sub[- ]?agents?|spawning)\b"
    r"|\bsingle[- ]agent\b"
    r"|\binline\s+only\b"
    r")",
    re.IGNORECASE,
)

EXPLICIT_NON_MUTATION_RE = re.compile(
    r"(?:"
    r"\bread[- ]?only\b"
    r"|\bdo\s+not\s+(?:change|edit|modify|write|touch|mutate|patch|update)\s+(?:anything|any\s+files?|code|files?|the\s+repo|prod(?:uction)?)\b"
    r"|\bdon['’]?t\s+(?:change|edit|modify|write|touch|mutate|patch|update)\s+(?:anything|any\s+files?|code|files?|the\s+repo|prod(?:uction)?)\b"
    r"|\bno\s+(?:edits?|changes?|modifications?|file\s+writes?|code\s+changes?)\b"
    r"|\bwithout\s+(?:changing|editing|modifying|touching|writing)\s+(?:anything|any\s+files?|code|files?)\b"
    r")",
    re.IGNORECASE,
)

EXPLICIT_NO_PR_RE = re.compile(
    r"(?:"
    r"\bno\s+pr\b"
    r"|\bdo\s+not\s+(?:open\s+(?:a\s+)?pr|create\s+(?:a\s+)?pr|make\s+(?:a\s+)?pr|open\s+pull\s+request)\b"
    r"|\bdon['’]?t\s+(?:open\s+(?:a\s+)?pr|create\s+(?:a\s+)?pr|make\s+(?:a\s+)?pr|open\s+pull\s+request)\b"
    r"|\bwithout\s+(?:opening\s+(?:a\s+)?pr|a\s+pr|pull\s+request)\b"
    r")",
    re.IGNORECASE,
)

_TIEBREAKER_ALLOWED_MODES: frozenset[str] = frozenset(
    {
        "answer_only",
        "hotfix_live_and_explain",
        "ship_pr_converge",
    }
)

_TIER_ORDER: dict[str, int] = {
    "T0_INLINE": 0,
    "T1_SURGICAL": 1,
    "T2_SCOPED": 2,
    "T3_WAVE_EPIC": 3,
}

_LEDGER_THREAD_LOCK = threading.Lock()

EXPLAIN_QUESTION_RE = re.compile(
    r"(?:"
    r"\bwhy\s+is\b"
    r"|\bwhy\s+does\b"
    r"|\bwhy\s+did\b"
    r"|\bwhat\s+happened\s+to\b"
    r"|\btakes?\s+so\s+long\b"
    r"|\bexplain\s+why\b"
    r")",
    re.IGNORECASE,
)

BUG_OR_FIX_RE = re.compile(
    r"\b(?:fix|bug|regression|hotfix|broken|crash|error|slow|latency|timeout|issue|patch)\b",
    re.IGNORECASE,
)

TRIVIAL_PROMPT_RE = re.compile(
    r"\b(?:one[- ]liner|typo|bump\s+version|pin\s+version|trivial\s+config|single\s+line)\b",
    re.IGNORECASE,
)

PER_SHA_REVIEWER_RE = re.compile(
    r"(?:premerge|review|verify|audit)[-_].*(?:[0-9a-f]{7,40}|r[3-9]|round[3-9])",
    re.IGNORECASE,
)

REVIEWER_ROLE_HINT_RE = re.compile(
    r"(?:review|verify|premerge|audit)",
    re.IGNORECASE,
)

SAFE_TASK_ID_RE = re.compile(r"^[a-zA-Z0-9._-]+$")


def _effort_cfg(config_path: str | Path | None = None) -> dict[str, Any]:
    merged = dict(DEFAULT_EFFORT_BUDGET_CONFIG)
    try:
        cfg = load_config(config_path)
    except FileNotFoundError:
        if config_path is not None:
            raise
        cfg = {}
    section = cfg.get("effort_budget")
    if isinstance(section, dict):
        merged.update(section)
    exec_section = cfg.get("execution")
    if isinstance(exec_section, dict) and "max_streams" not in (section or {}):
        gov_streams = cfg.get("resource_governor", {}).get("green_streams")
        if isinstance(gov_streams, int) and gov_streams > 0:
            merged["max_streams"] = gov_streams
    return merged


def _slug_from_inputs(task_id: str | None, prompt: str) -> str:
    raw = (task_id or "").strip()
    if not raw:
        words = re.findall(r"[a-zA-Z0-9]+", prompt.lower())
        raw = "-".join(words[:3]) if words else "task"
    cleaned = re.sub(r"[^a-zA-Z0-9._-]+", "-", raw).strip("-._").lower()
    return (cleaned or "task")[:36]


def _sanitize_task_id(task_id: str) -> str:
    raw = task_id.strip()
    if not raw or "/" in raw or "\\" in raw or ".." in raw:
        raise ValueError(f"Invalid task_id: {task_id!r}")
    if not SAFE_TASK_ID_RE.match(raw):
        raise ValueError(f"Invalid task_id characters: {task_id!r}")
    return raw


def _resolve_harness_home(harness_home: str | Path | None = None) -> Path:
    return resolve_harness_home(harness_home).resolve()


def _parse_spawn_spec(spec: str) -> tuple[str, str]:
    raw = spec.strip()
    if not raw:
        raise ValueError("Spawn spec cannot be empty")
    if ":" in raw:
        role_raw, name_raw = raw.split(":", 1)
        role = role_raw.strip().lower()
        name = name_raw.strip()
        if not name:
            raise ValueError(f"Spawn name missing in spec: {spec!r}")
        if role not in {"worker", "reviewer", "scout"}:
            role = "reviewer" if REVIEWER_ROLE_HINT_RE.search(role) else "worker"
        return role, name
    name = raw
    role = "reviewer" if REVIEWER_ROLE_HINT_RE.search(name) else "worker"
    return role, name


def _count_file_lines(path: Path) -> int:
    try:
        with path.open("rb") as handle:
            data = handle.read()
        if not data:
            return 0
        return data.count(b"\n") + (0 if data.endswith(b"\n") else 1)
    except OSError:
        return 0


def _parse_numstat_z(stdout: str) -> tuple[set[str], int]:
    files: set[str] = set()
    loc = 0
    tokens = stdout.split("\0")
    idx = 0
    n = len(tokens)
    while idx < n:
        token = tokens[idx]
        idx += 1
        if not token:
            continue
        parts = token.split("\t")
        if len(parts) < 3:
            continue
        added_str, deleted_str, path_part = parts[0], parts[1], parts[2]
        if added_str.isdigit():
            loc += int(added_str)
        if deleted_str.isdigit():
            loc += int(deleted_str)
        if path_part == "":
            if idx + 1 < n:
                new_path = tokens[idx + 1]
                idx += 2
                if new_path:
                    files.add(new_path)
        else:
            files.add(path_part)
    return files, loc


def _measure_repo_diff(
    repo_dir: str | Path | None,
    base_ref: str | None,
    changed_files: int | None,
    changed_loc: int | None,
) -> tuple[str, int, int]:
    if changed_files is not None or changed_loc is not None:
        files_val = 0 if changed_files is None else int(changed_files)
        loc_val = 0 if changed_loc is None else int(changed_loc)
        if files_val < 0 or loc_val < 0:
            raise ValueError("changed_files and changed_loc must be >= 0")
        return "explicit", files_val, loc_val

    if repo_dir is None:
        return "prompt_heuristic", 0, 0

    repo_path = Path(repo_dir).expanduser().resolve()
    if not repo_path.is_dir():
        return "prompt_heuristic", 0, 0

    git_bin = resolve_tool_bin("git")
    rc, _, _ = run_cmd([git_bin, "rev-parse", "--is-inside-work-tree"], cwd=repo_path, timeout=15)
    if rc != 0:
        return "prompt_heuristic", 0, 0

    resolved_base: str | None = None
    if base_ref:
        brc, bout, _ = run_cmd(
            [git_bin, "rev-parse", "--verify", f"{base_ref}^{{commit}}", "--"],
            cwd=repo_path,
            timeout=15,
        )
        if brc == 0 and bout.strip():
            resolved_base = bout.strip().splitlines()[0]

    tracked_files: set[str] = set()
    total_loc = 0

    if resolved_base:
        drc, dout, _ = run_cmd([git_bin, "diff", "--numstat", "-z", resolved_base], cwd=repo_path, timeout=30)
        if drc == 0 and dout:
            dfiles, dloc = _parse_numstat_z(dout)
            tracked_files.update(dfiles)
            total_loc += dloc
    else:
        hrc, _, _ = run_cmd([git_bin, "rev-parse", "--verify", "HEAD^{commit}"], cwd=repo_path, timeout=15)
        if hrc == 0:
            drc, dout, _ = run_cmd([git_bin, "diff", "--numstat", "-z", "HEAD"], cwd=repo_path, timeout=30)
            if drc == 0 and dout:
                dfiles, dloc = _parse_numstat_z(dout)
                tracked_files.update(dfiles)
                total_loc += dloc
        else:
            drc, dout, _ = run_cmd([git_bin, "diff", "--cached", "--numstat", "-z"], cwd=repo_path, timeout=30)
            if drc == 0 and dout:
                dfiles, dloc = _parse_numstat_z(dout)
                tracked_files.update(dfiles)
                total_loc += dloc

    src, sout, _ = run_cmd([git_bin, "status", "--porcelain=v1", "-z", "-uall"], cwd=repo_path, timeout=30)
    untracked_files: set[str] = set()
    if src == 0 and sout:
        entries = sout.split("\0")
        idx = 0
        while idx < len(entries):
            entry = entries[idx]
            idx += 1
            if len(entry) < 4:
                continue
            status_code = entry[:2]
            rel_path = entry[3:]
            if "R" in status_code or "C" in status_code:
                idx += 1
            if status_code == "??":
                if rel_path and rel_path not in tracked_files:
                    untracked_files.add(rel_path)
            elif rel_path:
                tracked_files.add(rel_path)

    for rel in untracked_files:
        total_loc += _count_file_lines(repo_path / rel)

    total_files = len(tracked_files | untracked_files)
    if total_files == 0 and not resolved_base:
        return "prompt_heuristic", 0, 0
    return "git_diff", total_files, total_loc


def _has_swarm_opt_out(prompt: str) -> bool:
    return bool(NEGATED_SWARM_OPT_OUT_RE.search(prompt))


def _classify_intent_mode(prompt: str) -> tuple[str, bool]:
    explicit_non_mutation = bool(EXPLICIT_NON_MUTATION_RE.search(prompt))
    has_mutation = False if explicit_non_mutation else has_non_negated_mutation(prompt)
    if EXPLICIT_NO_FRAMEWORK_RE.search(prompt):
        return "explicit_no_framework", has_mutation
    if explicit_non_mutation:
        return "answer_only", False
    if not _has_swarm_opt_out(prompt) and EXPLICIT_SWARM_AUDIT_RE.search(prompt):
        return "explicit_swarm_audit", has_mutation
    if not has_mutation:
        return "answer_only", False
    if EXPLAIN_QUESTION_RE.search(prompt) and (BUG_OR_FIX_RE.search(prompt) or has_mutation):
        return "hotfix_live_and_explain", True
    return "ship_pr_converge", True


def _has_epic_or_multi_repo_cues(prompt: str) -> bool:
    if any(p.search(prompt) for p in BMAD_EPIC_PATTERNS):
        return True
    if any(p.search(prompt) for p in CROSS_OR_MULTI_REPO_PATTERNS):
        return True
    if re.search(r"\b(?:bmad[\s_-]+epic|gsd[\s_-]+phase)\b", prompt, re.IGNORECASE):
        return True
    return False


def _has_scoped_cues(prompt: str) -> bool:
    if re.search(r"\b(?:bmad[\s_-]+fast|multi[- ]file|subsystem)\b", prompt, re.IGNORECASE):
        return True
    if BMAD_ARCH_ACTION_RE.search(prompt) or any(p.search(prompt) for p in BMAD_ARCH_CUES):
        return True
    if COMPLEX_CODE_RE.search(prompt):
        return True
    return False


def _select_effort_tier(
    *,
    prompt: str,
    intent_mode: str,
    has_mutation: bool,
    diff_source: str,
    changed_files: int,
    changed_loc: int,
    cfg: dict[str, Any],
) -> str:
    t0_max_files = int(cfg["t0_max_files"])
    t0_max_loc = int(cfg["t0_max_loc"])
    t1_max_files = int(cfg["t1_max_files"])
    t1_max_loc = int(cfg["t1_max_loc"])
    t2_max_files = int(cfg["t2_max_files"])
    t2_max_loc = int(cfg["t2_max_loc"])

    if intent_mode == "answer_only":
        return "T0_INLINE"
    if intent_mode == "explicit_no_framework" and not has_mutation:
        return "T0_INLINE"
    if intent_mode == "explicit_swarm_audit":
        return "T3_WAVE_EPIC"

    if diff_source != "prompt_heuristic":
        if changed_files > t2_max_files or changed_loc > t2_max_loc:
            tier = "T3_WAVE_EPIC"
        elif changed_files > t1_max_files or changed_loc >= t1_max_loc:
            tier = "T2_SCOPED"
        elif changed_files <= t0_max_files and changed_loc < t0_max_loc and not _has_epic_or_multi_repo_cues(prompt) and not COMPLEX_CODE_RE.search(prompt):
            tier = "T0_INLINE"
        else:
            tier = "T1_SURGICAL"
        if intent_mode == "hotfix_live_and_explain" and changed_loc <= t1_max_loc and tier in {"T2_SCOPED", "T3_WAVE_EPIC"}:
            return "T1_SURGICAL"
        return tier

    if intent_mode == "hotfix_live_and_explain":
        return "T1_SURGICAL"
    if _has_epic_or_multi_repo_cues(prompt):
        return "T3_WAVE_EPIC"
    if _has_scoped_cues(prompt):
        return "T2_SCOPED"
    if TRIVIAL_PROMPT_RE.search(prompt):
        return "T0_INLINE"
    return "T1_SURGICAL"


def _budget_for_tier(
    *,
    tier: str,
    intent_mode: str,
    has_mutation: bool,
    prompt: str,
    cfg: dict[str, Any],
) -> dict[str, Any]:
    if tier == "T0_INLINE":
        max_workers = int(cfg["t0_max_workers"])
        max_reviewers = int(cfg["t0_max_reviewers"])
        max_spawns = int(cfg["t0_max_total_spawns"])
        worktree_allowed = False
        prefer_inline = True
        background_swarm = False
        auto_open_pr = False
    elif tier == "T1_SURGICAL":
        max_workers = int(cfg["t1_max_workers"])
        max_reviewers = int(cfg["t1_max_reviewers"])
        max_spawns = int(cfg["t1_max_total_spawns"])
        worktree_allowed = False
        prefer_inline = True
        background_swarm = False
        auto_open_pr = True
    elif tier == "T2_SCOPED":
        max_workers = int(cfg["t2_max_workers"])
        max_reviewers = int(cfg["t2_max_reviewers"])
        max_spawns = int(cfg["t2_max_total_spawns"])
        worktree_allowed = True
        prefer_inline = False
        background_swarm = False
        auto_open_pr = True
    else:
        max_streams = max(1, int(cfg["max_streams"]))
        max_workers = min(int(cfg["t3_default_workers"]), max_streams)
        max_reviewers = int(cfg["t3_max_reviewers"])
        max_spawns = max_workers + 2
        worktree_allowed = True
        prefer_inline = False
        background_swarm = True
        auto_open_pr = True

    answer_before_bg = False

    if intent_mode == "explicit_no_framework":
        auto_open_pr = False
        background_swarm = False
        worktree_allowed = False
        prefer_inline = True
        max_workers = min(max_workers, 1) if has_mutation else 0
        max_reviewers = 0 if not has_mutation else min(max_reviewers, 1)
        max_spawns = min(max_spawns, 1) if has_mutation else 0
    elif intent_mode == "answer_only":
        auto_open_pr = False
        background_swarm = False
        worktree_allowed = False
        prefer_inline = True
        max_workers = 0
        max_reviewers = 0
        max_spawns = 1 if DEEP_SCOUTING_RE.search(prompt) else 0
    elif intent_mode == "hotfix_live_and_explain":
        answer_before_bg = True
        background_swarm = False
        worktree_allowed = False
    elif intent_mode == "explicit_swarm_audit":
        background_swarm = True

    if _has_swarm_opt_out(prompt):
        background_swarm = False
        max_workers = 0
        worktree_allowed = False
        prefer_inline = True

    return {
        "max_concurrent_workers": max_workers,
        "max_reviewers": max_reviewers,
        "max_total_spawns": max_spawns,
        "prefer_inline_execution": prefer_inline,
        "worktree_allowed": worktree_allowed,
        "auto_open_pr": auto_open_pr,
        "background_swarm_allowed": background_swarm,
        "answer_before_background_pr": answer_before_bg,
    }


def _ledger_path(harness_home: Path, safe_task_id: str) -> Path:
    return harness_home / "telemetry" / "spawn-ledger" / f"{safe_task_id}.json"


def _lock_file_exclusive(handle: Any) -> None:
    if os.name == "nt":
        import msvcrt

        handle.seek(0)
        msvcrt.locking(handle.fileno(), msvcrt.LK_LOCK, 1)
    else:
        import fcntl

        fcntl.flock(handle.fileno(), fcntl.LOCK_EX)


def _unlock_file(handle: Any) -> None:
    if os.name == "nt":
        import msvcrt

        handle.seek(0)
        msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
    else:
        import fcntl

        fcntl.flock(handle.fileno(), fcntl.LOCK_UN)


@contextlib.contextmanager
def _ledger_lock(ledger_file: Path | None):
    if ledger_file is None:
        with _LEDGER_THREAD_LOCK:
            yield
        return
    ledger_file.parent.mkdir(parents=True, exist_ok=True)
    lock_path = ledger_file.with_suffix(".lock")
    with _LEDGER_THREAD_LOCK:
        with lock_path.open("a+b") as lock_handle:
            if lock_handle.tell() == 0:
                lock_handle.write(b"0")
                lock_handle.flush()
            _lock_file_exclusive(lock_handle)
            try:
                yield
            finally:
                _unlock_file(lock_handle)


def _bindings_from_spawns(spawns: list[Any]) -> dict[str, str]:
    bindings: dict[str, str] = {}
    for item in spawns:
        if isinstance(item, dict):
            name = str(item.get("name", "")).strip()
            role = str(item.get("role", "")).strip()
            if name and role and name not in bindings:
                bindings[name] = role
    return bindings


def _sync_ledger_views(ledger: dict[str, Any]) -> dict[str, str]:
    raw_spawns = ledger.get("spawns")
    spawns = raw_spawns if isinstance(raw_spawns, list) else []
    normalized_spawns: list[dict[str, Any]] = []
    bindings: dict[str, str] = {}
    for item in spawns:
        if not isinstance(item, dict):
            continue
        name = str(item.get("name", "")).strip()
        role = str(item.get("role", "")).strip()
        if not name or not role:
            continue
        if name in bindings:
            continue
        bindings[name] = role
        normalized_spawns.append(
            {
                "role": role,
                "name": name,
                "ts": int(item.get("ts") or int(time.time())),
            }
        )
    workers = [n for n, r in bindings.items() if r == "worker"]
    reviewers = [n for n, r in bindings.items() if r == "reviewer"]
    ledger["spawns"] = normalized_spawns
    ledger["bindings"] = dict(bindings)
    ledger["workers"] = workers
    ledger["reviewers"] = reviewers
    ledger["reviewer_handle"] = reviewers[0] if reviewers else None
    return bindings


def _load_ledger(path: Path, safe_task_id: str) -> dict[str, Any]:
    if path.is_file():
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                spawns = data.get("spawns")
                if not isinstance(spawns, list):
                    spawns = []
                raw_bindings = data.get("bindings")
                if isinstance(raw_bindings, dict) and not spawns:
                    spawns = [
                        {"role": str(r).strip(), "name": str(n).strip(), "ts": 0}
                        for n, r in raw_bindings.items()
                        if str(n).strip() and str(r).strip()
                    ]
                ledger = {
                    "task_id": str(data.get("task_id", safe_task_id)),
                    "spawns": spawns,
                }
                _sync_ledger_views(ledger)
                return ledger
        except (OSError, json.JSONDecodeError):
            pass
    return {
        "task_id": safe_task_id,
        "spawns": [],
        "bindings": {},
        "workers": [],
        "reviewers": [],
        "reviewer_handle": None,
    }


def _write_ledger_atomic(path: Path, ledger: dict[str, Any]) -> None:
    _sync_ledger_views(ledger)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f"{path.name}.{os.getpid()}.{threading.get_ident()}.{time.time_ns()}.tmp")
    tmp.write_text(json.dumps(ledger, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    os.replace(tmp, path)


def _unique_spawn_names(ledger: dict[str, Any]) -> set[str]:
    return set(_sync_ledger_views(ledger).keys())


def _evaluate_spawn(
    *,
    spec: str,
    mode: str,
    ledger: dict[str, Any],
    max_total_spawns: int,
    max_concurrent_workers: int,
    max_reviewers: int,
    forbid_per_sha: bool,
    require_reuse: bool,
    escalate_override: bool,
) -> dict[str, Any]:
    role, name = _parse_spawn_spec(spec)
    bindings = _sync_ledger_views(ledger)
    bound_role = bindings.get(name)
    if bound_role is not None and bound_role != role:
        return {
            "mode": mode,
            "role": role,
            "name": name,
            "spawn_allowed": False,
            "reused": False,
            "violation": "handle_role_conflict",
            "reason": f"Handle {name!r} is already bound to role {bound_role!r} and cannot be reused as {role!r}.",
        }
    same_role_reused = bound_role == role
    recorded_workers = list(ledger["workers"])
    recorded_reviewers = list(ledger["reviewers"])
    existing_reviewer = ledger["reviewer_handle"]

    if forbid_per_sha and PER_SHA_REVIEWER_RE.search(name) and not escalate_override:
        return {
            "mode": mode,
            "role": role,
            "name": name,
            "spawn_allowed": False,
            "reused": False,
            "violation": "per_sha_or_duplicate_reviewer_forbidden",
            "reason": f"Per-SHA or high-round reviewer handle {name!r} is forbidden; reuse a single reviewer handle via agent_message.",
        }

    if role == "reviewer" and not escalate_override:
        if max_reviewers < 1:
            return {
                "mode": mode,
                "role": role,
                "name": name,
                "spawn_allowed": False,
                "reused": False,
                "violation": "reviewer_cap_exceeded",
                "reason": f"Reviewer cap is {max_reviewers}; cannot admit reviewer handle {name!r}.",
            }
        if require_reuse and existing_reviewer and existing_reviewer != name:
            return {
                "mode": mode,
                "role": role,
                "name": name,
                "spawn_allowed": False,
                "reused": False,
                "violation": "duplicate_reviewer_handle_use_agent_message_instead",
                "reason": f"Reviewer handle {existing_reviewer!r} already exists for this task; reuse it via agent_message instead of spawning {name!r}.",
            }
        if not same_role_reused and len(recorded_reviewers) >= max_reviewers:
            return {
                "mode": mode,
                "role": role,
                "name": name,
                "spawn_allowed": False,
                "reused": False,
                "violation": "reviewer_cap_exceeded",
                "reason": f"Reviewer cap exhausted ({len(recorded_reviewers)}/{max_reviewers}); reuse an existing reviewer handle.",
            }

    if not same_role_reused and len(bindings) >= max_total_spawns and not escalate_override:
        return {
            "mode": mode,
            "role": role,
            "name": name,
            "spawn_allowed": False,
            "reused": False,
            "violation": "spawn_budget_exhausted",
            "reason": f"Unique spawn budget exhausted ({len(bindings)}/{max_total_spawns}); pass escalate_override=True to override.",
        }

    if role == "worker" and not escalate_override:
        if max_concurrent_workers < 1:
            return {
                "mode": mode,
                "role": role,
                "name": name,
                "spawn_allowed": False,
                "reused": False,
                "violation": "worker_cap_exceeded",
                "reason": f"Worker cap is {max_concurrent_workers}; cannot admit worker handle {name!r}.",
            }
        if not same_role_reused and len(recorded_workers) >= max_concurrent_workers:
            return {
                "mode": mode,
                "role": role,
                "name": name,
                "spawn_allowed": False,
                "reused": False,
                "violation": "worker_cap_exceeded",
                "reason": f"Worker cap exhausted ({len(recorded_workers)}/{max_concurrent_workers}); reuse an existing worker handle or pass escalate_override=True.",
            }

    if mode == "record":
        if not same_role_reused:
            ledger.setdefault("spawns", []).append(
                {"role": role, "name": name, "ts": int(time.time())}
            )
            _sync_ledger_views(ledger)

    return {
        "mode": mode,
        "role": role,
        "name": name,
        "spawn_allowed": True,
        "reused": same_role_reused,
        "violation": None,
        "escalate_override": escalate_override,
    }


def _format_banner_tag(
    tier: str,
    intent_mode: str,
    max_spawns: int,
    max_workers: int,
    max_reviewers: int,
) -> str:
    return (
        f"[Effort: {tier} | Intent: {intent_mode} | "
        f"MaxSpawns: {max_spawns} (<={max_workers} worker, <={max_reviewers} reused reviewer)]"
    )


def _decision_tiebreaker_enabled(
    *,
    use_decision_tiebreaker: bool,
    decision_model_fn: Any,
    config_path: str | Path | None,
) -> bool:
    if use_decision_tiebreaker or decision_model_fn is not None:
        return True
    try:
        raw_cfg = load_config(config_path)
    except FileNotFoundError:
        return False
    dm_cfg = raw_cfg.get("decision_model")
    if not isinstance(dm_cfg, dict):
        return False
    if not bool(dm_cfg.get("escalate_on_ambiguous_intent", False)):
        return False
    from sf_gates.decision_model import _parse_local_command

    raw_cmd = os.environ.get("SF_DECISION_LOCAL_CMD") or dm_cfg.get("local_command")
    return bool(_parse_local_command(raw_cmd))


def run_gauge_effort(
    *,
    prompt: str = "",
    repo_dir: str | Path | None = None,
    base_ref: str | None = None,
    changed_files: int | None = None,
    changed_loc: int | None = None,
    task_id: str | None = None,
    record_spawn: str | None = None,
    check_spawn: str | None = None,
    escalate_override: bool = False,
    harness_home: str | Path | None = None,
    config_path: str | Path | None = None,
    use_decision_tiebreaker: bool = False,
    decision_model_fn: Any = None,
) -> dict[str, Any]:
    cfg = _effort_cfg(config_path)
    diff_source, files_count, loc_count = _measure_repo_diff(
        repo_dir, base_ref, changed_files, changed_loc
    )
    det_intent_mode, det_has_mutation = _classify_intent_mode(prompt)
    det_tier = _select_effort_tier(
        prompt=prompt,
        intent_mode=det_intent_mode,
        has_mutation=det_has_mutation,
        diff_source=diff_source,
        changed_files=files_count,
        changed_loc=loc_count,
        cfg=cfg,
    )
    det_budget = _budget_for_tier(
        tier=det_tier,
        intent_mode=det_intent_mode,
        has_mutation=det_has_mutation,
        prompt=prompt,
        cfg=cfg,
    )
    negated_fanout = _has_swarm_opt_out(prompt)
    explicit_non_mutation = bool(EXPLICIT_NON_MUTATION_RE.search(prompt))
    explicit_no_pr = bool(EXPLICIT_NO_PR_RE.search(prompt))
    hard_opt_out = (
        det_intent_mode == "explicit_no_framework"
        or explicit_non_mutation
        or negated_fanout
        or explicit_no_pr
    )
    intent_mode = det_intent_mode
    has_mutation = det_has_mutation
    tier = det_tier

    decision_escalation: dict[str, Any] | None = None
    tiebreaker_active = _decision_tiebreaker_enabled(
        use_decision_tiebreaker=use_decision_tiebreaker,
        decision_model_fn=decision_model_fn,
        config_path=config_path,
    )
    if tiebreaker_active:
        ambiguity = detect_intent_ambiguity(prompt)
        if det_intent_mode == "explicit_no_framework" or explicit_non_mutation:
            decision_escalation = {
                "invoked": False,
                "reason": "hard_user_policy_locked",
            }
        elif ambiguity["is_ambiguous"]:
            triage = run_decision_triage(
                "ambiguous_intent",
                {
                    "prompt": prompt,
                    "deterministic_intent_mode": det_intent_mode,
                    "deterministic_effort_tier": det_tier,
                    "diff_source": diff_source,
                    "changed_files": files_count,
                    "changed_loc": loc_count,
                },
                config_path=config_path,
                model_fn=decision_model_fn,
            )
            decision_obj = triage["decision"]
            if triage["meets_confidence_threshold"]:
                proposed_mode = str(decision_obj["intent_mode"])
                proposed_mutate = bool(decision_obj["should_mutate"])
                proposed_tier = str(decision_obj["effort_tier_hint"])
                if proposed_mode == "explicit_swarm_audit" and det_intent_mode != "explicit_swarm_audit":
                    proposed_mode = det_intent_mode
                elif proposed_mode not in _TIEBREAKER_ALLOWED_MODES and proposed_mode != det_intent_mode:
                    proposed_mode = det_intent_mode
                if hard_opt_out and not det_has_mutation:
                    proposed_mutate = False
                    if proposed_mode in {"hotfix_live_and_explain", "ship_pr_converge"}:
                        proposed_mode = "answer_only"
                intent_mode = proposed_mode
                has_mutation = proposed_mutate
                if diff_source == "prompt_heuristic" or intent_mode in {"answer_only", "explicit_no_framework"}:
                    if _TIER_ORDER.get(proposed_tier, 3) <= _TIER_ORDER.get(det_tier, 3):
                        tier = proposed_tier
                    else:
                        tier = det_tier
                else:
                    candidate_tier = _select_effort_tier(
                        prompt=prompt,
                        intent_mode=intent_mode,
                        has_mutation=has_mutation,
                        diff_source=diff_source,
                        changed_files=files_count,
                        changed_loc=loc_count,
                        cfg=cfg,
                    )
                    if _TIER_ORDER.get(candidate_tier, 3) <= _TIER_ORDER.get(det_tier, 3):
                        tier = candidate_tier
                    else:
                        tier = det_tier
            decision_escalation = {
                "invoked": True,
                "reason": ambiguity["reason"],
                "backend": triage["backend"],
                "model": triage["model"],
                "model_invoked": triage["model_invoked"],
                "tokens_used": triage["tokens_used"],
                "meets_confidence_threshold": triage["meets_confidence_threshold"],
                "decision": decision_obj,
            }
        else:
            decision_escalation = {
                "invoked": False,
                "reason": "deterministic_clear",
            }
    budget = _budget_for_tier(
        tier=tier,
        intent_mode=intent_mode,
        has_mutation=has_mutation,
        prompt=prompt,
        cfg=cfg,
    )
    if explicit_non_mutation or explicit_no_pr:
        budget["auto_open_pr"] = False
    if tiebreaker_active:
        if not det_budget["auto_open_pr"]:
            budget["auto_open_pr"] = False
        if not det_budget["worktree_allowed"]:
            budget["worktree_allowed"] = False
        if not det_budget["background_swarm_allowed"]:
            budget["background_swarm_allowed"] = False
        budget["max_concurrent_workers"] = min(
            budget["max_concurrent_workers"],
            det_budget["max_concurrent_workers"],
        )
        budget["max_reviewers"] = min(
            budget["max_reviewers"],
            det_budget["max_reviewers"],
        )
        budget["max_total_spawns"] = min(
            budget["max_total_spawns"],
            det_budget["max_total_spawns"],
        )

    forbid_per_sha = bool(cfg.get("forbid_per_sha_reviewer_spawns", True))
    require_reuse = bool(cfg.get("require_handle_reuse", True))
    slug = _slug_from_inputs(task_id, prompt)
    canonical_handles = {
        "worker": f"worker-{slug}",
        "reviewer": f"reviewer-{slug}",
    }

    ledger_file: Path | None = None
    safe_id: str | None = None
    if task_id is not None:
        safe_id = _sanitize_task_id(task_id)
        resolved_home = _resolve_harness_home(harness_home)
        ledger_file = _ledger_path(resolved_home, safe_id)

    spawn_check: dict[str, Any] | None = None
    ok = True
    with _ledger_lock(ledger_file):
        if ledger_file is not None and safe_id is not None:
            ledger = _load_ledger(ledger_file, safe_id)
        else:
            ledger = {
                "task_id": None,
                "spawns": [],
                "workers": [],
                "reviewers": [],
                "reviewer_handle": None,
            }

        if record_spawn is not None:
            spawn_check = _evaluate_spawn(
                spec=record_spawn,
                mode="record",
                ledger=ledger,
                max_total_spawns=budget["max_total_spawns"],
                max_concurrent_workers=budget["max_concurrent_workers"],
                max_reviewers=budget["max_reviewers"],
                forbid_per_sha=forbid_per_sha,
                require_reuse=require_reuse,
                escalate_override=escalate_override,
            )
            ok = bool(spawn_check["spawn_allowed"])
            if ok and ledger_file is not None:
                _write_ledger_atomic(ledger_file, ledger)
        elif check_spawn is not None:
            spawn_check = _evaluate_spawn(
                spec=check_spawn,
                mode="check",
                ledger=ledger,
                max_total_spawns=budget["max_total_spawns"],
                max_concurrent_workers=budget["max_concurrent_workers"],
                max_reviewers=budget["max_reviewers"],
                forbid_per_sha=forbid_per_sha,
                require_reuse=require_reuse,
                escalate_override=escalate_override,
            )
            ok = bool(spawn_check["spawn_allowed"])

    spawns_used = len(_unique_spawn_names(ledger))
    spawns_remaining = max(0, budget["max_total_spawns"] - spawns_used)
    banner_tag = _format_banner_tag(
        tier,
        intent_mode,
        budget["max_total_spawns"],
        budget["max_concurrent_workers"],
        budget["max_reviewers"],
    )

    result: dict[str, Any] = {
        "ok": ok,
        "effort_tier": tier,
        "intent_mode": intent_mode,
        "diff_source": diff_source,
        "changed_files": files_count,
        "changed_loc": loc_count,
        "max_concurrent_workers": budget["max_concurrent_workers"],
        "max_reviewers": budget["max_reviewers"],
        "max_total_spawns": budget["max_total_spawns"],
        "spawns_used": spawns_used,
        "spawns_remaining": spawns_remaining,
        "prefer_inline_execution": budget["prefer_inline_execution"],
        "worktree_allowed": budget["worktree_allowed"],
        "auto_open_pr": budget["auto_open_pr"],
        "background_swarm_allowed": budget["background_swarm_allowed"],
        "answer_before_background_pr": budget["answer_before_background_pr"],
        "require_handle_reuse": require_reuse,
        "forbid_per_sha_reviewer_spawns": forbid_per_sha,
        "canonical_handles": canonical_handles,
        "banner_tag": banner_tag,
    }
    if spawn_check is not None:
        result["spawn_check"] = spawn_check
    if decision_escalation is not None:
        result["decision_escalation"] = decision_escalation
    return result
