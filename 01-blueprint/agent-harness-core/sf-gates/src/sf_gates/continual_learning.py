from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import sqlite3
import subprocess
import tempfile
import threading
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from sf_gates.common import HOME_DIR, load_config, resolve_harness_home, run_cmd, sqlite_ro_uri
from sf_gates.harness_audit import (
    EPHEMERAL_SCAR_RE,
    FILE_LINE_SCAR_RE,
    MAX_TURN0_BYTES,
    NARROW_BUG_PHRASE_RE,
    SHA40_RE,
    _jaccard,
    _parse_skill_frontmatter,
    _retired_model_hits,
    _tokenize_words,
)
from sf_gates.pii_phi import run_pii_phi, scrub_text
from sf_gates.trajectories import classify_poteto_promotion

REVIEW_VERDICT_RE = re.compile(
    r"(?:\\?\"verdict\\?\"\s*:\s*\\?\"(APPROVED|REWORK_REQUIRED|REJECTED)\\?\"|\\?\"decision\\?\"\s*:\s*\\?\"(approve|approved|rework|rework_required|reject|exhausted)\\?\")",
    re.IGNORECASE,
)
R2_ESCALATION_RE = re.compile(r"(?:max_local_review_rounds|escalat(?:e|ed|ing)|REWORK_REQUIRED)", re.IGNORECASE)
CLAUDE_DIR_DEFAULT = HOME_DIR / ".claude"
CURSOR_DIR_DEFAULT = HOME_DIR / ".cursor"
COPILOT_DIR_DEFAULT = HOME_DIR / ".copilot"

BLOAT_INSTRUCTION_FILES = (
    "AGENTS.md",
    "CLAUDE.md",
    ".cursorrules",
    ".windsurfrules",
    ".clinerules",
    ".github/copilot-instructions.md",
)

HARNESS_SYNC_TARGETS = {
    "neutral": "AGENTS.md",
    "vscode": ".github/copilot-instructions.md",
    "copilot": "copilot-instructions.md",
    "cursor": ".cursor/rules/software-factory-learned.mdc",
    "claude": "CLAUDE.md",
    "agent-harness": "AGENTS.md",
}

IMPOSSIBILITY_HIERARCHY = (
    "1_architecture_codebase_shape",
    "2_types_or_restrictive_lint",
    "3_behavioral_test",
    "4_prose_judgment_last",
)

HUMAN_CORRECTION_RE = re.compile(
    r"\b(?:don't|dont|do not|stop|wrong|revert|instead of|why did you|incorrect|fix that|too many tokens|never do that|undo that)\b",
    re.IGNORECASE,
)

FAILURE_SIGNATURE_RE = re.compile(
    r"\b(?:SyntaxError|TypeError|ValueError|KeyError|AttributeError|ImportError|ModuleNotFoundError|AssertionError|ReferenceError|RangeError|SQL compilation error|ORA-\d{5}|OperationalError|IntegrityError|PermissionError|TimeoutError|FileNotFoundError)\b",
    re.IGNORECASE,
)

UNATTENDED_PERMISSION_RE = re.compile(
    r"(?:\bwithout asking\b|\bauto[-\s]?merge\b|--admin\b|\bbypass(?:ing)?\s+(?:review|gate|approval)\b|\bskip\s+confirmation\b)",
    re.IGNORECASE,
)

DEVIATION_CLASS_PATTERNS: tuple[tuple[str, re.Pattern[str], str], ...] = (
    (
        "comment_or_docstring_violation",
        re.compile(r"\b(?:comment|docstring|zero[-\s]?comments|commented[-\s]?out)\b", re.IGNORECASE),
        "2_types_or_restrictive_lint",
    ),
    (
        "suppression_or_gate_bypass",
        re.compile(r"\b(?:noqa|type:\s*ignore|eslint-disable|ts-ignore|bypass|suppress|skip\s+check)\b", re.IGNORECASE),
        "2_types_or_restrictive_lint",
    ),
    (
        "token_or_context_bloat",
        re.compile(r"\b(?:too many tokens|token\s+bloat|context\s+bloat|too\s+verbose|full\s+file\s+paste)\b", re.IGNORECASE),
        "1_architecture_codebase_shape",
    ),
    (
        "schema_or_type_mismatch",
        re.compile(r"\b(?:TypeError|AttributeError|KeyError|schema\s+mismatch|wrong\s+type|missing\s+column|SQL compilation error|null\s+column)\b", re.IGNORECASE),
        "2_types_or_restrictive_lint",
    ),
    (
        "boundary_or_scope_drift",
        re.compile(r"\b(?:out of scope|wrong file|touched\s+unrelated|revert|unauthorized\s+edit|scope\s+drift|single\s+writer)\b", re.IGNORECASE),
        "1_architecture_codebase_shape",
    ),
    (
        "missing_regression_test",
        re.compile(r"\b(?:AssertionError|flaky|regression|test\s+failed|didn't\s+run\s+tests|untested)\b", re.IGNORECASE),
        "3_behavioral_test",
    ),
    (
        "secret_or_pii_leak",
        re.compile(r"\b(?:secret|token\s+leak|pii|phi|hardcoded\s+path|credential)\b", re.IGNORECASE),
        "2_types_or_restrictive_lint",
    ),
    (
        "import_or_runtime_env_error",
        re.compile(r"\b(?:ImportError|ModuleNotFoundError|FileNotFoundError|SyntaxError|ReferenceError|RangeError|OperationalError|IntegrityError|PermissionError|TimeoutError)\b", re.IGNORECASE),
        "1_architecture_codebase_shape",
    ),
)


KNOWN_SF_GATES_SUBCOMMANDS = frozenset(
    {
        "resolve-reviewer",
        "resolve-model",
        "route-intake",
        "resolve-dod",
        "preflight",
        "zero-comments",
        "pii-phi",
        "static-suite",
        "sql-contract",
        "opal-contract",
        "wiki-lint",
        "gh-pr-audit",
        "harness-audit",
        "ontology-validate",
        "ontology-schema",
        "index-trajectories",
        "query-trajectories",
        "arch-boundaries",
        "doc-sprawl",
        "state-laws",
        "verify-diff",
        "memory-governor",
        "gauge-effort",
        "analyze-trajectories",
        "bootstrap-prune",
        "continual-learn",
        "rlm-exec",
        "dune-check",
        "ui-contract",
        "deviation-audit",
        "smell-ledger",
        "decision-triage",
        "worktree-audit",
        "needs-you",
        "graph-query",
    }
)

CHECK_EXECUTION_ERROR_RE = re.compile(
    r"(?:Traceback \(most recent call last\):|\bSyntaxError:|\bModuleNotFoundError:|\bImportError:|\bunrecognized arguments:|\bNo such file or directory\b|\bcommand not found\b|\bPermission denied\b)",
    re.IGNORECASE,
)

_FILE_LOCK_GUARD = threading.Lock()
_FILE_THREAD_LOCKS: dict[str, threading.Lock] = {}


def _get_thread_lock(lock_key: str) -> threading.Lock:
    with _FILE_LOCK_GUARD:
        lk = _FILE_THREAD_LOCKS.get(lock_key)
        if lk is None:
            lk = threading.Lock()
            _FILE_THREAD_LOCKS[lock_key] = lk
        return lk


@contextmanager
def _exclusive_file_lock(target_path: Path) -> Iterator[None]:
    lock_path = target_path.parent / f".{target_path.name}.lock"
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    t_lock = _get_thread_lock(str(lock_path.resolve()))
    with t_lock:
        with lock_path.open("a+b") as fh:
            if os.name == "nt":
                import msvcrt

                fh.seek(0)
                msvcrt.locking(fh.fileno(), msvcrt.LK_LOCK, 1)
                try:
                    yield
                finally:
                    fh.seek(0)
                    msvcrt.locking(fh.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                import fcntl

                fcntl.flock(fh.fileno(), fcntl.LOCK_EX)
                try:
                    yield
                finally:
                    fcntl.flock(fh.fileno(), fcntl.LOCK_UN)


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


def _atomic_write_json(path: Path, data: dict[str, Any], *, mode: int | None = None) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(dir=str(path.parent), prefix=f".{path.name}.", suffix=".tmp")
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(data, fh, indent=2, sort_keys=True)
            fh.write("\n")
        if mode is not None and os.name == "posix":
            os.chmod(tmp_path, mode)
        os.replace(tmp_path, path)
        if mode is not None and os.name == "posix":
            os.chmod(path, mode)
    except Exception:
        tmp_path.unlink(missing_ok=True)
        raise


def _ledger_path(harness_home: Path) -> Path:
    return harness_home / "harness" / "continual_memory.json"


def load_continual_ledger(harness_home: str | Path | None = None) -> dict[str, Any]:
    home = resolve_harness_home(harness_home)
    path = _ledger_path(home)
    if not path.is_file():
        return {
            "schema_version": 1,
            "updated_at": _utc_now(),
            "entries": [],
            "refinements": [],
            "enforced_rules": [],
        }
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
        if isinstance(raw, dict):
            raw.setdefault("schema_version", 1)
            raw.setdefault("entries", [])
            raw.setdefault("refinements", [])
            raw.setdefault("enforced_rules", [])
            return raw
    except Exception:
        pass
    return {
        "schema_version": 1,
        "updated_at": _utc_now(),
        "entries": [],
        "refinements": [],
        "enforced_rules": [],
    }


def _recent_files(directory: Path, pattern: str, limit: int = 80) -> list[Path]:
    if not directory.is_dir():
        return []
    items: list[tuple[float, Path]] = []
    for p in directory.glob(pattern):
        if p.is_file():
            try:
                items.append((p.stat().st_mtime, p))
            except OSError:
                continue
    items.sort(key=lambda pair: pair[0], reverse=True)
    return [pair[1] for pair in items[:limit]]


def _scan_multi_harness_trace_files(
    harness_home: Path,
    *,
    claude_dir: Path | None = None,
    cursor_dir: Path | None = None,
    copilot_dir: Path | None = None,
) -> dict[str, list[Path]]:
    c_dir = claude_dir or CLAUDE_DIR_DEFAULT
    cu_dir = cursor_dir or CURSOR_DIR_DEFAULT
    cp_dir = copilot_dir or COPILOT_DIR_DEFAULT

    found: dict[str, list[Path]] = {
        "agent-harness": [],
        "claude-code": [],
        "cursor": [],
        "copilot": [],
        "generic": [],
    }
    harness_sess = harness_home / "sessions"
    found["agent-harness"].extend(_recent_files(harness_sess, "*.jsonl", 120))
    if not found["agent-harness"] and harness_home.resolve() == (HOME_DIR / ".harness" / "agent").resolve():
        found["agent-harness"].extend(_recent_files(HOME_DIR / ".harness" / "agent" / "sessions", "*.jsonl", 120))
    harness_sa = harness_home / "session-artifacts"
    found["agent-harness"].extend(_recent_files(harness_sa, "*/inbox.jsonl", 80))
    found["agent-harness"].extend(_recent_files(harness_sa, "*/sub-*/*.jsonl", 80))
    found["agent-harness"].extend(_recent_files(harness_sa, "*/*/sub-*/*.jsonl", 80))

    found["claude-code"].extend(_recent_files(c_dir / "projects", "*/*.jsonl", 60))
    found["cursor"].extend(_recent_files(cu_dir / "projects", "*/*.jsonl", 50))
    found["cursor"].extend(_recent_files(cu_dir / "projects", "*/*.txt", 40))

    for cp_sub in (cp_dir / "logs", cp_dir / "session-state", cp_dir / "software-factory" / "state" / "runs"):
        found["copilot"].extend(_recent_files(cp_sub, "*.json", 50))
        found["copilot"].extend(_recent_files(cp_sub, "*/*.json", 50))
        found["copilot"].extend(_recent_files(cp_sub, "*.jsonl", 50))

    found["generic"].extend(_recent_files(harness_home / "telemetry" / "traces", "*.jsonl", 60))
    return found


def _analyze_review_and_skill_signals(
    trace_map: dict[str, list[Path]],
    known_skill_names: list[str],
) -> dict[str, Any]:
    skill_mentions: dict[str, int] = {name: 0 for name in known_skill_names}
    approved_count = 0
    rework_count = 0
    rejected_count = 0
    reviewer_models: dict[str, int] = {}
    traces_scanned = 0
    by_harness_counts: dict[str, int] = {}

    skill_patterns = {
        name: re.compile(rf"\b{re.escape(name)}\b|{re.escape(name.replace('-', '_'))}", re.IGNORECASE)
        for name in known_skill_names
    }

    for harness_name, paths in trace_map.items():
        by_harness_counts[harness_name] = len(paths)
        for path in paths:
            try:
                fsize = path.stat().st_size
                if fsize > 2 * 1024 * 1024:
                    with path.open("rb") as fh:
                        head_b = fh.read(512 * 1024)
                        fh.seek(max(0, fsize - 1536 * 1024))
                        tail_b = fh.read()
                    raw = (head_b + b"\n" + tail_b).decode("utf-8", errors="replace")
                else:
                    raw = path.read_text(encoding="utf-8", errors="replace")
            except OSError:
                continue
            traces_scanned += 1
            for s_name, pat in skill_patterns.items():
                if pat.search(raw):
                    skill_mentions[s_name] += 1
            for m in REVIEW_VERDICT_RE.finditer(raw):
                val = (m.group(1) or m.group(2) or "").lower()
                if val in ("approve", "approved"):
                    approved_count += 1
                elif val in ("rework", "rework_required"):
                    rework_count += 1
                elif val in ("reject", "rejected", "exhausted"):
                    rejected_count += 1
            for rm in re.finditer(r"\\?\"reviewer_model\\?\"\s*:\s*\\?\"([^\"\\]+)\\?\"", raw):
                sel = rm.group(1).strip()
                if sel:
                    reviewer_models[sel] = reviewer_models.get(sel, 0) + 1

    total_verdicts = approved_count + rework_count + rejected_count
    first_pass_rate = round(approved_count / total_verdicts, 3) if total_verdicts > 0 else None
    return {
        "traces_scanned": traces_scanned,
        "trace_files_by_harness": by_harness_counts,
        "review_verdicts": {
            "total": total_verdicts,
            "approved": approved_count,
            "rework_required": rework_count,
            "rejected_or_exhausted": rejected_count,
            "approval_share": first_pass_rate,
        },
        "reviewer_model_distribution": reviewer_models,
        "skill_usage_counts": skill_mentions,
    }


def run_analyze_trajectories(
    *,
    db_path: str | Path | None = None,
    harness_home: str | Path | None = None,
    claude_dir: str | Path | None = None,
    cursor_dir: str | Path | None = None,
    copilot_dir: str | Path | None = None,
) -> dict[str, Any]:
    home = resolve_harness_home(harness_home)
    target_db = Path(db_path).expanduser() if db_path else (home / "telemetry" / "trajectories.db")

    skill_names: list[str] = []
    for sroot in (home / "skills", HOME_DIR / ".local" / "share" / "agent-harness" / "skills"):
        if sroot.is_dir():
            for smd in sorted(sroot.glob("*/SKILL.md")):
                if smd.parent.name not in skill_names:
                    skill_names.append(smd.parent.name)

    trace_map = _scan_multi_harness_trace_files(
        home,
        claude_dir=Path(claude_dir).expanduser() if claude_dir else None,
        cursor_dir=Path(cursor_dir).expanduser() if cursor_dir else None,
        copilot_dir=Path(copilot_dir).expanduser() if copilot_dir else None,
    )
    signal_summary = _analyze_review_and_skill_signals(trace_map, skill_names)

    db_summary: dict[str, Any] = {
        "db_present": target_db.is_file(),
        "db_path": str(target_db),
        "session_count": 0,
        "subagent_spawn_edges": 0,
        "pr_convergence_events": 0,
        "token_efficiency": {},
        "poteto_promotions": [],
    }

    if target_db.is_file():
        conn = sqlite3.connect(sqlite_ro_uri(target_db), uri=True)
        conn.row_factory = sqlite3.Row
        try:
            db_summary["session_count"] = int(conn.execute("SELECT COUNT(*) FROM sessions").fetchone()[0])
            db_summary["subagent_spawn_edges"] = int(
                conn.execute("SELECT COUNT(*) FROM delegation_edges").fetchone()[0]
            )
            db_summary["pr_convergence_events"] = int(
                conn.execute("SELECT COUNT(*) FROM pr_convergence_events").fetchone()[0]
            )
            u_row = conn.execute(
                """
                SELECT COALESCE(SUM(input_tokens), 0) AS inp,
                       COALESCE(SUM(output_tokens), 0) AS outp,
                       COALESCE(SUM(cache_read_tokens), 0) AS cread,
                       COALESCE(SUM(total_tokens), 0) AS tot,
                       COALESCE(SUM(cost_usd), 0.0) AS cost
                FROM usage_rollups
                """
            ).fetchone()
            inp = int(u_row["inp"] or 0)
            cread = int(u_row["cread"] or 0)
            tot = int(u_row["tot"] or 0)
            denom = inp + cread
            db_summary["token_efficiency"] = {
                "total_tokens": tot,
                "cache_read_hit_ratio": round(cread / denom, 3) if denom > 0 else 0.0,
                "total_cost_usd": round(float(u_row["cost"] or 0.0), 4),
            }
            for f_row in conn.execute(
                """
                SELECT exception_class,
                       SUM(occurrences) AS occ,
                       COUNT(DISTINCT session_iri) AS sess_cnt,
                       MAX(signature) AS sig
                FROM failure_patterns
                GROUP BY exception_class
                ORDER BY occ DESC
                LIMIT 12
                """
            ).fetchall():
                promo = classify_poteto_promotion(
                    str(f_row["exception_class"] or ""),
                    sample_message=str(f_row["sig"] or ""),
                    occurrences=int(f_row["occ"] or 1),
                    distinct_sessions=int(f_row["sess_cnt"] or 1),
                )
                db_summary["poteto_promotions"].append(
                    {
                        "exception_class": f_row["exception_class"],
                        "occurrences": int(f_row["occ"] or 0),
                        "distinct_sessions": int(f_row["sess_cnt"] or 0),
                        **promo,
                    }
                )
        finally:
            conn.close()

    unused_skills = sorted(
        name for name, cnt in signal_summary["skill_usage_counts"].items() if cnt == 0
    )

    return {
        "ok": True,
        "harness_home": str(home),
        "database": db_summary,
        "review_and_trace_analysis": signal_summary,
        "unused_skill_candidates": unused_skills,
    }


def run_bootstrap_prune(
    *,
    harness_home: str | Path | None = None,
    repo_dir: str | Path | None = None,
    apply: bool = False,
    force: bool = False,
    stale_days: float = 30.0,
    config_path: str | Path | None = None,
) -> dict[str, Any]:
    home = resolve_harness_home(harness_home)
    marker_path = home / "telemetry" / "first_time_prune.json"
    if apply and marker_path.is_file() and not force:
        prev = json.loads(marker_path.read_text(encoding="utf-8"))
        return {
            "ok": True,
            "already_completed": True,
            "applied": False,
            "marker_file": str(marker_path),
            "previous_run": prev,
        }

    try:
        cfg = load_config(config_path)
    except Exception:
        cfg = {}

    trace_analysis = run_analyze_trajectories(harness_home=home)
    skill_usage = trace_analysis["review_and_trace_analysis"]["skill_usage_counts"]
    traces_scanned = int(trace_analysis["review_and_trace_analysis"]["traces_scanned"])

    now_ts = time.time()
    stale_cutoff_s = stale_days * 86400.0
    archive_stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    archive_dir = home / "backups" / f"first-time-prune-{archive_stamp}"

    protected_skills = {
        "agent-message",
        "agent-observe",
        "attach-image",
        "attach-video",
        "compact",
        "edit",
        "factory",
        "goal",
        "mcp",
        "refine",
        "rlm-heartbeat",
        "software-factory",
        "swarm",
        "company-agent-brain",
        "root-cause-investigation",
    }

    bloat_findings: list[dict[str, Any]] = []
    archived_items: list[dict[str, str]] = []

    user_skills_dir = home / "skills"
    if user_skills_dir.is_dir():
        for skill_md in sorted(user_skills_dir.glob("*/SKILL.md")):
            s_dir = skill_md.parent
            s_name = s_dir.name
            txt = skill_md.read_text(encoding="utf-8", errors="replace")
            _, _, disabled = _parse_skill_frontmatter(skill_md, txt)
            try:
                age_s = now_ts - skill_md.stat().st_mtime
            except OSError:
                age_s = 0.0
            used_cnt = int(skill_usage.get(s_name, 0))
            retired = _retired_model_hits(str(skill_md), txt, check_luna=True)
            reasons: list[str] = []
            if retired:
                reasons.append("references_retired_models")
            if s_name not in protected_skills and disabled:
                reasons.append("explicitly_disabled_frontmatter")
            if (
                s_name not in protected_skills
                and traces_scanned >= 15
                and used_cnt == 0
                and age_s >= stale_cutoff_s
            ):
                reasons.append(f"unused_across_{traces_scanned}_traces_and_older_than_{int(stale_days)}d")
            can_auto_archive_skill = bool(disabled or retired)
            if reasons:
                bloat_findings.append(
                    {
                        "kind": "skill",
                        "name": s_name,
                        "path": str(s_dir),
                        "bytes": len(txt.encode("utf-8")),
                        "reasons": reasons,
                    }
                )
                if apply and s_name not in protected_skills and can_auto_archive_skill:
                    dst = archive_dir / "skills" / s_name
                    dst.parent.mkdir(parents=True, exist_ok=True)
                    shutil.move(str(s_dir), str(dst))
                    archived_items.append({"kind": "skill", "source": str(s_dir), "archived_to": str(dst)})

    scan_roots: list[Path] = [home]
    if repo_dir is not None:
        scan_roots.append(Path(repo_dir).expanduser().resolve())

    for root in scan_roots:
        for rel_f in BLOAT_INSTRUCTION_FILES:
            inst_p = root / rel_f
            if not inst_p.is_file():
                continue
            raw_inst = inst_p.read_text(encoding="utf-8", errors="replace")
            size_b = len(raw_inst.encode("utf-8"))
            retired_inst = _retired_model_hits(str(inst_p), raw_inst, check_luna=True)
            lines = raw_inst.splitlines()
            seen_norm: set[str] = set()
            dup_lines = 0
            deduped_lines: list[str] = []
            for ln in lines:
                stripped = ln.strip()
                if len(stripped) >= 48 and stripped.startswith(("-", "*")):
                    norm = re.sub(r"\s+", " ", stripped.lower())
                    if norm in seen_norm:
                        dup_lines += 1
                        continue
                    seen_norm.add(norm)
                deduped_lines.append(ln)
            inst_reasons: list[str] = []
            if size_b > MAX_TURN0_BYTES:
                inst_reasons.append(f"exceeds_turn0_budget_{size_b}_gt_{MAX_TURN0_BYTES}")
            if retired_inst:
                inst_reasons.append(f"retired_model_selectors_{len(retired_inst)}")
            if dup_lines > 0:
                inst_reasons.append(f"duplicate_bullet_rules_{dup_lines}")
            if inst_reasons:
                bloat_findings.append(
                    {
                        "kind": "instruction_file",
                        "name": rel_f,
                        "path": str(inst_p),
                        "bytes": size_b,
                        "reasons": inst_reasons,
                    }
                )
                if apply and dup_lines > 0:
                    path_tag = hashlib.sha256(str(inst_p.resolve()).encode("utf-8")).hexdigest()[:8]
                    bak = archive_dir / "instructions" / f"{path_tag}-{inst_p.name}.bak"
                    bak.parent.mkdir(parents=True, exist_ok=True)
                    shutil.copy2(inst_p, bak)
                    inst_p.write_text("\n".join(deduped_lines) + "\n", encoding="utf-8")
                    archived_items.append(
                        {
                            "kind": "instruction_dedup",
                            "source": str(inst_p),
                            "archived_to": str(bak),
                        }
                    )

        for bak_file in sorted(root.glob("*.pre-sf-*.bak")) + sorted(root.glob("*.bak")):
            if bak_file.is_file():
                bloat_findings.append(
                    {
                        "kind": "stale_backup",
                        "name": bak_file.name,
                        "path": str(bak_file),
                        "bytes": bak_file.stat().st_size,
                        "reasons": ["legacy_backup_artifact"],
                    }
                )
                if apply:
                    b_tag = hashlib.sha256(str(bak_file.resolve()).encode("utf-8")).hexdigest()[:8]
                    dst_b = archive_dir / "legacy-backups" / f"{b_tag}-{bak_file.name}"
                    dst_b.parent.mkdir(parents=True, exist_ok=True)
                    shutil.move(str(bak_file), str(dst_b))
                    archived_items.append(
                        {"kind": "stale_backup", "source": str(bak_file), "archived_to": str(dst_b)}
                    )

    ledger = load_continual_ledger(home)
    entries = list(ledger.get("entries", []))
    kept_entries: list[dict[str, Any]] = []
    seen_tokens: list[set[str]] = []
    pruned_memories = 0
    for ent in entries:
        text = f"{ent.get('title', '')}\n{ent.get('content', '')}"
        toks = _tokenize_words(text)
        is_scar = bool(EPHEMERAL_SCAR_RE.search(text) or SHA40_RE.search(text))
        is_dup = any(_jaccard(toks, prev) >= 0.55 for prev in seen_tokens)
        if is_scar or is_dup:
            pruned_memories += 1
            bloat_findings.append(
                {
                    "kind": "continual_memory",
                    "name": str(ent.get("id", "unknown")),
                    "path": str(_ledger_path(home)),
                    "bytes": len(text.encode("utf-8")),
                    "reasons": ["ephemeral_scar" if is_scar else "duplicate_memory"],
                }
            )
            if not apply:
                kept_entries.append(ent)
        else:
            seen_tokens.append(toks)
            kept_entries.append(ent)

    if apply and pruned_memories > 0:
        ledger["entries"] = kept_entries
        ledger["updated_at"] = _utc_now()
        _atomic_write_json(_ledger_path(home), ledger)

    if apply:
        record = {
            "completed_at": _utc_now(),
            "harness_home": str(home),
            "findings_count": len(bloat_findings),
            "archived_count": len(archived_items),
            "pruned_memories": pruned_memories,
            "archive_dir": str(archive_dir) if archived_items else None,
        }
        _atomic_write_json(marker_path, record)

    return {
        "ok": True,
        "already_completed": False,
        "applied": apply,
        "harness_home": str(home),
        "traces_analyzed": traces_scanned,
        "bloat_finding_count": len(bloat_findings),
        "bloat_findings": bloat_findings[:40],
        "archived_items": archived_items,
        "pruned_memories": pruned_memories,
        "marker_file": str(marker_path) if apply else None,
    }


def _render_compact_digest(entries: list[dict[str, Any]], max_bytes: int = 2400) -> str:
    lines = [
        "<!-- SF_CONTINUAL_LEARNING_START -->",
        "## Continual Learning Digest (Pointer Index — Load Details On Demand via `sf-gates continual-learn search`)",
        "",
    ]
    used = sum(len(x.encode("utf-8")) + 1 for x in lines)
    for ent in entries:
        summary = str(ent.get("summary") or ent.get("content") or "").strip().replace("\n", " ")
        if len(summary) > 140:
            summary = summary[:137] + "..."
        bullet = f"- `[{ent.get('id')}]` (**{ent.get('title')}**, `{ent.get('tier_target', 'policy')}`, v{ent.get('version', 1)}): {summary}"
        b_len = len(bullet.encode("utf-8")) + 1
        if used + b_len > max_bytes - 48:
            break
        lines.append(bullet)
        used += b_len
    lines.append("<!-- SF_CONTINUAL_LEARNING_END -->")
    return "\n".join(lines)


def _upsert_digest_block(target_file: Path, digest_block: str, *, cursor_mdc: bool = False) -> None:
    target_file.parent.mkdir(parents=True, exist_ok=True)
    if not target_file.exists():
        header = (
            "---\ndescription: Software Factory Continual Learning Digest\nglobs: *\nalwaysApply: true\n---\n\n"
            if cursor_mdc
            else ""
        )
        target_file.write_text(header + digest_block + "\n", encoding="utf-8")
        return
    existing = target_file.read_text(encoding="utf-8")
    start_tag = "<!-- SF_CONTINUAL_LEARNING_START -->"
    end_tag = "<!-- SF_CONTINUAL_LEARNING_END -->"
    if start_tag in existing and end_tag in existing:
        s_idx = existing.index(start_tag)
        e_idx = existing.index(end_tag) + len(end_tag)
        updated = existing[:s_idx] + digest_block + existing[e_idx:]
    else:
        sep = "\n\n" if not existing.endswith("\n\n") else ""
        updated = existing + sep + digest_block + "\n"
    target_file.write_text(updated, encoding="utf-8")


def _smells_path(harness_home: Path) -> Path:
    return harness_home / "telemetry" / "smells.json"


def _deviation_buffer_path(harness_home: Path) -> Path:
    return harness_home / "telemetry" / "deviation-buffer.json"


def _normalize_slug(text: str, fallback: str = "unnamed") -> str:
    slug = re.sub(r"[^a-z0-9_]+", "_", text.strip().lower()).strip("_")[:64]
    return slug or fallback


def _normalize_workspace_key(workspace: str | Path) -> str:
    raw = str(workspace).strip()
    if not raw:
        return "default"
    clean, _ = scrub_text(raw)
    return clean


def _load_smells_store(harness_home: Path) -> dict[str, Any]:
    path = _smells_path(harness_home)
    if not path.is_file():
        return {"schema_version": 1, "updated_at": _utc_now(), "records": {}}
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
        if isinstance(raw, dict) and isinstance(raw.get("records"), dict):
            raw.setdefault("schema_version", 1)
            return raw
    except Exception:
        pass
    return {"schema_version": 1, "updated_at": _utc_now(), "records": {}}


def _smell_record_key(workspace_key: str, smell_slug: str) -> str:
    return f"{workspace_key}::{smell_slug}"


def prove_check_on_samples(
    *,
    bad_sample: str,
    good_sample: str | None = None,
    check_callable: Callable[[Path], Any] | None = None,
    check_cmd: list[str] | None = None,
    sample_suffix: str = ".py",
    timeout: int = 30,
) -> dict[str, Any]:
    if check_callable is None and not check_cmd:
        return {
            "ok": False,
            "proven": False,
            "reason": "missing_check",
            "error": "Either check_callable or check_cmd must be provided",
        }
    if not isinstance(bad_sample, str) or not bad_sample.strip():
        return {
            "ok": False,
            "proven": False,
            "reason": "missing_bad_sample",
            "error": "bad_sample must be a non-empty string",
        }
    if not isinstance(good_sample, str) or not good_sample.strip():
        return {
            "ok": False,
            "proven": False,
            "reason": "missing_good_sample",
            "error": "good_sample must be a non-empty string",
        }

    def _run_one(sample_text: str, stem: str) -> tuple[bool, bool, dict[str, Any]]:
        with tempfile.TemporaryDirectory(prefix="sf_mutation_proof_") as tmp_dir:
            sample_path = Path(tmp_dir) / f"{stem}{sample_suffix}"
            sample_path.write_text(sample_text, encoding="utf-8")
            if check_callable is not None:
                try:
                    res = check_callable(sample_path)
                except Exception as exc:
                    clean_exc, _ = scrub_text(f"{type(exc).__name__}: {exc}"[:600])
                    return False, True, {"ok": False, "execution_error": True, "error": clean_exc}
                if isinstance(res, dict):
                    if res.get("ok") is False:
                        return False, False, {"ok": False, "result": res}
                    passed = bool(res.get("ok"))
                    return passed, False, {"ok": passed, "result": res}
                if isinstance(res, bool):
                    return res, False, {"ok": res}
                if isinstance(res, int):
                    if res == 0:
                        return True, False, {"ok": True, "returncode": res}
                    if res == 1:
                        return False, False, {"ok": False, "returncode": res}
                    return False, True, {"ok": False, "returncode": res, "execution_error": True}
                passed = bool(res)
                return passed, False, {"ok": passed}
            assert check_cmd is not None
            argv = [
                str(sample_path) if arg == "{path}" else arg.replace("{path}", str(sample_path))
                for arg in check_cmd
            ]
            if not any("{path}" in arg for arg in check_cmd):
                argv.append(str(sample_path))
            try:
                rc, out, err = run_cmd(argv, cwd=tmp_dir, timeout=timeout)
            except (FileNotFoundError, OSError, subprocess.TimeoutExpired) as exc:
                clean_exc, _ = scrub_text(f"{type(exc).__name__}: {exc}"[:600])
                return False, True, {"ok": False, "execution_error": True, "error": clean_exc}
            clean_out, _ = scrub_text(out[:600])
            clean_err, _ = scrub_text(err[:600])
            combined_diag = f"{out}\n{err}"
            if rc == 0:
                return True, False, {"ok": True, "returncode": rc, "stdout": clean_out, "stderr": clean_err}
            if rc == 1 and not CHECK_EXECUTION_ERROR_RE.search(combined_diag):
                return False, False, {"ok": False, "returncode": rc, "stdout": clean_out, "stderr": clean_err}
            is_exec_err = (
                rc in (124, 126, 127)
                or rc < 0
                or rc >= 2
                or bool(CHECK_EXECUTION_ERROR_RE.search(combined_diag))
                or "timeout" in err.lower()
            )
            detail: dict[str, Any] = {
                "ok": False,
                "returncode": rc,
                "stdout": clean_out,
                "stderr": clean_err,
            }
            if is_exec_err:
                detail["execution_error"] = True
            return False, is_exec_err, detail

    bad_passed, bad_exec_err, bad_detail = _run_one(bad_sample, "bad_sample")
    good_passed, good_exec_err, good_detail = _run_one(good_sample, "good_sample")

    if bad_exec_err or good_exec_err:
        return {
            "ok": False,
            "proven": False,
            "reason": "check_execution_error",
            "bad_caught": False,
            "good_checked": True,
            "good_passed": False if good_exec_err else good_passed,
            "bad_detail": bad_detail,
            "good_detail": good_detail,
            "error": "Check command or callable errored during execution; cannot count crash as proof",
        }

    bad_failed_as_expected = not bad_passed
    good_passed_as_expected = good_passed
    proven = bool(bad_failed_as_expected and good_passed_as_expected)
    error_msg: str | None = None
    reason: str | None = None
    if not bad_failed_as_expected:
        error_msg = "Check failed to catch bad_sample (expected failure, got pass)"
        reason = "bad_sample_not_caught"
    elif not good_passed_as_expected:
        error_msg = "Check falsely rejected good_sample (expected pass, got failure)"
        reason = "good_sample_rejected"

    payload: dict[str, Any] = {
        "ok": proven,
        "proven": proven,
        "bad_caught": bad_failed_as_expected,
        "good_checked": True,
        "good_passed": good_passed_as_expected,
        "bad_detail": bad_detail,
        "good_detail": good_detail,
    }
    if reason:
        payload["reason"] = reason
    if error_msg:
        payload["error"] = error_msg
    return payload


def record_smell(
    workspace: str | Path,
    smell: str,
    evidence: str,
    *,
    source: str = "local",
    harness_home: str | Path | None = None,
) -> dict[str, Any]:
    home = resolve_harness_home(harness_home)
    smells_file = _smells_path(home)
    ws_key = _normalize_workspace_key(workspace)
    smell_slug = _normalize_slug(smell, fallback="smell")
    clean_evidence, _ = scrub_text(str(evidence or "").strip())
    clean_source, _ = scrub_text(str(source or "local").strip() or "local")

    with _exclusive_file_lock(smells_file):
        store = _load_smells_store(home)
        records: dict[str, dict[str, Any]] = store["records"]
        rec_key = _smell_record_key(ws_key, smell_slug)
        now = _utc_now()
        existing = records.get(rec_key)
        regressed = False

        if existing is None:
            rec: dict[str, Any] = {
                "ts": now,
                "source": clean_source,
                "workspace": ws_key,
                "smell": smell_slug,
                "n": 1,
                "action": "note",
                "evidence": [clean_evidence] if clean_evidence else [],
                "encoded_check": None,
                "proof_verified": False,
            }
        elif existing.get("action") == "encode":
            regressed = True
            prev_ev = list(existing.get("evidence") or [])
            if clean_evidence:
                prev_ev.append(clean_evidence)
            rec = {
                **existing,
                "ts": now,
                "source": clean_source,
                "workspace": ws_key,
                "smell": smell_slug,
                "n": 1,
                "action": "note",
                "evidence": prev_ev[-10:],
                "regressed_from_check": existing.get("encoded_check"),
                "encoded_check": None,
                "proof_verified": False,
            }
        else:
            prev_ev = list(existing.get("evidence") or [])
            if clean_evidence:
                prev_ev.append(clean_evidence)
            rec = {
                **existing,
                "ts": now,
                "source": clean_source,
                "workspace": ws_key,
                "smell": smell_slug,
                "n": int(existing.get("n", 0)) + 1,
                "action": "note",
                "evidence": prev_ev[-10:],
            }

        records[rec_key] = rec
        store["updated_at"] = now
        _atomic_write_json(smells_file, store, mode=0o600)

    status = "REPEAT_REQUIRES_ENCODING" if (rec["action"] == "note" and int(rec["n"]) >= 2) else "NOTED"
    return {
        "ok": True,
        "status": status,
        "regressed": regressed,
        "record": rec,
        "smells_file": str(smells_file),
    }


def list_open_repeats(
    *,
    workspace: str | Path | None = None,
    min_hits: int = 2,
    harness_home: str | Path | None = None,
) -> dict[str, Any]:
    home = resolve_harness_home(harness_home)
    store = _load_smells_store(home)
    ws_filter = _normalize_workspace_key(workspace) if workspace is not None else None
    repeats: list[dict[str, Any]] = []
    for rec in store["records"].values():
        if rec.get("action") != "note":
            continue
        if int(rec.get("n", 0)) < min_hits:
            continue
        if ws_filter is not None and rec.get("workspace") != ws_filter:
            continue
        repeats.append(rec)
    repeats.sort(key=lambda r: (-int(r.get("n", 0)), str(r.get("smell", ""))))
    return {
        "ok": True,
        "open_repeat_count": len(repeats),
        "open_repeats": repeats,
        "smells_file": str(_smells_path(home)),
    }


def encode_smell(
    workspace: str | Path,
    smell: str,
    *,
    encoded_check: str,
    bad_sample: str | None = None,
    good_sample: str | None = None,
    check_cmd: list[str] | None = None,
    check_callable: Callable[[Path], Any] | None = None,
    sample_suffix: str = ".py",
    allow_unproven: bool = False,
    harness_home: str | Path | None = None,
) -> dict[str, Any]:
    home = resolve_harness_home(harness_home)
    smells_file = _smells_path(home)
    clean_check, _ = scrub_text(str(encoded_check or "").strip())
    if not clean_check:
        return {
            "ok": False,
            "encoded": False,
            "error": "encoded_check is required to mark a smell as encoded",
        }

    ws_key = _normalize_workspace_key(workspace)
    smell_slug = _normalize_slug(smell, fallback="smell")
    rec_key = _smell_record_key(ws_key, smell_slug)

    proof: dict[str, Any] | None = None
    if not allow_unproven:
        proof = prove_check_on_samples(
            bad_sample=bad_sample or "",
            good_sample=good_sample,
            check_callable=check_callable,
            check_cmd=check_cmd,
            sample_suffix=sample_suffix,
        )
        if not proof.get("proven"):
            with _exclusive_file_lock(smells_file):
                existing = _load_smells_store(home)["records"].get(rec_key)
            return {
                "ok": False,
                "encoded": False,
                "error": proof.get("error") or "Mutation proof failed; refusing to mark smell as encoded",
                "mutation_proof": proof,
                "record": existing,
            }
    elif bad_sample is not None and good_sample is not None and (check_cmd is not None or check_callable is not None):
        proof = prove_check_on_samples(
            bad_sample=bad_sample,
            good_sample=good_sample,
            check_callable=check_callable,
            check_cmd=check_cmd,
            sample_suffix=sample_suffix,
        )
        if not proof.get("proven"):
            with _exclusive_file_lock(smells_file):
                existing = _load_smells_store(home)["records"].get(rec_key)
            return {
                "ok": False,
                "encoded": False,
                "error": proof.get("error") or "Mutation proof failed; refusing to mark smell as encoded",
                "mutation_proof": proof,
                "record": existing,
            }

    with _exclusive_file_lock(smells_file):
        store = _load_smells_store(home)
        existing = store["records"].get(rec_key)
        if existing is None:
            return {
                "ok": False,
                "encoded": False,
                "error": f"Smell record not found for ({ws_key}, {smell_slug})",
            }
        now = _utc_now()
        proven_flag = bool(proof and proof.get("proven"))
        updated = {
            **existing,
            "ts": now,
            "action": "encode",
            "encoded_check": clean_check,
            "mutation_proven": proven_flag,
            "proof_verified": proven_flag,
        }
        store["records"][rec_key] = updated
        store["updated_at"] = now
        _atomic_write_json(smells_file, store, mode=0o600)

    return {
        "ok": True,
        "encoded": True,
        "record": updated,
        "mutation_proof": proof,
        "smells_file": str(smells_file),
    }


def _extract_deviation_events_from_raw(raw: str, source_label: str) -> list[dict[str, Any]]:
    events: list[dict[str, Any]] = []
    for line in raw.splitlines():
        stripped = line.strip()
        if not stripped:
            continue
        role = ""
        text = ""
        verdict = ""
        if stripped.startswith("{") and stripped.endswith("}"):
            try:
                obj = json.loads(stripped)
            except Exception:
                obj = None
            if isinstance(obj, dict):
                inner_msg = obj.get("message") if isinstance(obj.get("message"), dict) else None
                role = str(
                    obj.get("role")
                    or (inner_msg.get("role") if inner_msg else "")
                    or obj.get("type")
                    or ""
                ).lower()
                verdict = str(obj.get("verdict") or obj.get("decision") or "").upper()
                raw_content = (
                    obj.get("content")
                    or (inner_msg.get("content") if inner_msg else None)
                    or obj.get("message")
                    or obj.get("text")
                    or obj.get("summary")
                    or ""
                )
                if isinstance(raw_content, list):
                    parts = [
                        str(item.get("text") or "")
                        for item in raw_content
                        if isinstance(item, dict) and item.get("text")
                    ]
                    text = " ".join(parts)
                elif isinstance(raw_content, dict):
                    text = json.dumps(raw_content, ensure_ascii=False)
                else:
                    text = str(raw_content)
                if not text:
                    text = stripped
        else:
            text = stripped

        clean_text, _ = scrub_text(text[:500])
        if not clean_text:
            continue

        if verdict in ("REWORK_REQUIRED", "REWORK", "REJECTED", "REJECT"):
            events.append({"kind": "review_rework", "text": clean_text, "source": source_label})
            continue
        if "REWORK_REQUIRED" in clean_text:
            events.append({"kind": "review_rework", "text": clean_text, "source": source_label})
            continue
        if role in ("user", "human", "") and HUMAN_CORRECTION_RE.search(clean_text):
            events.append({"kind": "human_correction", "text": clean_text, "source": source_label})
            continue
        if FAILURE_SIGNATURE_RE.search(clean_text):
            events.append({"kind": "failure_signature", "text": clean_text, "source": source_label})
    return events


def _classify_deviation_event(text: str) -> tuple[str, str]:
    for class_name, pattern, rung in DEVIATION_CLASS_PATTERNS:
        if pattern.search(text):
            return class_name, rung
    return "general_process_deviation", "4_prose_judgment_last"


def _two_question_prescriptions(mistake_class: str, rung: str) -> dict[str, str]:
    templates: dict[str, tuple[str, str]] = {
        "comment_or_docstring_violation": (
            "Add AST/tokenizer gate rule rejecting comments and docstrings in code files; error template: "
            "'Zero-comments violation in {file}:{line}: remove comment/docstring and run sf-gates zero-comments {file}.'",
            "Enforce pre-commit and verify-diff AST zero-comments hook as a required build step so commented code cannot be committed or merged.",
        ),
        "suppression_or_gate_bypass": (
            "Add regex/AST gate scanning diffs for noqa, type:ignore, eslint-disable, and ts-ignore; error template: "
            "'Lint suppression banned in {file}:{line}: fix the underlying invariant instead of suppressing the gate.'",
            "Remove bypass flags from wrapper scripts and enforce ticket-bound allowlists so no worker can disable lint or type checks.",
        ),
        "token_or_context_bloat": (
            "Add gate failing when turn-0 instruction files exceed byte budget or prompts inline full source files; error template: "
            "'Context budget exceeded ({bytes} > {limit}): pass file:line pointers and run sf-gates harness-audit.'",
            "Split static docs into on-demand skill references and replace full-file prompt dumps with typed file-slice pointer APIs.",
        ),
        "schema_or_type_mismatch": (
            "Add strict static type/schema check (mypy/pyright/pydantic validator) on boundary payloads; error template: "
            "'Schema mismatch in {module}.{symbol}: construct payload via validated dataclass/TypedDict {expected_type}.'",
            "Replace untyped dicts with frozen dataclasses/enums and a single validated parser constructor so invalid shapes cannot be constructed.",
        ),
        "boundary_or_scope_drift": (
            "Add ticket-bound file allowlist gate checking git diff paths against declared write scope; error template: "
            "'Out-of-scope edit to {file}: only files declared in allowed_paths may be modified; use {owner_module}.'",
            "Enforce single-writer module ownership and directory-level boundaries with disjoint worktrees per worker stream.",
        ),
        "missing_regression_test": (
            "Add verify-diff gate requiring a matching tests/test_*.py assertion for each modified source module; error template: "
            "'Missing regression test for {file}: add a failing-before-fix test in tests/test_{module}.py and run pytest.'",
            "Wire mandatory pytest + mutation-proof sample verification into the merge pipeline so untested changes cannot pass CI.",
        ),
        "secret_or_pii_leak": (
            "Add pre-write and pre-commit PII/PHI + secret scanner gate; error template: "
            "'Secret or PII pattern detected in {file}:{line}: load credentials via local secret reader and scrub output with sf_gates.pii_phi.scrub_text.'",
            "Centralize secret loading in one read-only credential helper and strip literal tokens/emails at serialization boundaries.",
        ),
        "import_or_runtime_env_error": (
            "Add environment/import smoke gate checking module imports through the project venv; error template: "
            "'Runtime import failure in {file}: invoke via project venv interpreter and verify exports in {module}.'",
            "Pin a single canonical entrypoint module and remove legacy/duplicate shims so callers can only import the valid interface.",
        ),
    }
    lint_rule, impossible_refactor = templates.get(
        mistake_class,
        (
            f"Add deterministic sf-gates check targeting '{mistake_class}'; error template: "
            f"'Blocked {mistake_class} in {{file}}:{{line}}: use the canonical safe helper instead.'",
            f"Refactor codebase shape around '{mistake_class}' into a single-writer typed module or convention-discovered folder so the wrong path cannot be written.",
        ),
    )
    return {
        "impossibility_rung": rung,
        "how_to_make_lint_rule": lint_rule,
        "how_to_make_codebase_impossible": impossible_refactor,
    }


def run_deviation_audit(
    *,
    events: list[dict[str, Any]] | None = None,
    harness_home: str | Path | None = None,
    claude_dir: str | Path | None = None,
    cursor_dir: str | Path | None = None,
    copilot_dir: str | Path | None = None,
    decision_cluster_fn: Callable[[list[dict[str, Any]]], dict[str, str]] | None = None,
    stage_buffer: bool = True,
) -> dict[str, Any]:
    home = resolve_harness_home(harness_home)
    collected: list[dict[str, Any]] = []
    traces_scanned = 0

    if events is None:
        trace_map = _scan_multi_harness_trace_files(
            home,
            claude_dir=Path(claude_dir).expanduser() if claude_dir else None,
            cursor_dir=Path(cursor_dir).expanduser() if cursor_dir else None,
            copilot_dir=Path(copilot_dir).expanduser() if copilot_dir else None,
        )
        for harness_name, paths in trace_map.items():
            for path in paths:
                try:
                    fsize = path.stat().st_size
                    if fsize > 1024 * 1024:
                        with path.open("rb") as fh:
                            fh.seek(max(0, fsize - 1024 * 1024))
                            raw = fh.read().decode("utf-8", errors="replace")
                    else:
                        raw = path.read_text(encoding="utf-8", errors="replace")
                except OSError:
                    continue
                traces_scanned += 1
                collected.extend(_extract_deviation_events_from_raw(raw, f"{harness_name}:{path.name}"))
    else:
        for idx, ev in enumerate(events):
            if not isinstance(ev, dict):
                continue
            raw_text = str(ev.get("text") or ev.get("content") or ev.get("message") or "").strip()
            clean_text, _ = scrub_text(raw_text[:500])
            if not clean_text:
                continue
            ev_kind = str(ev.get("kind") or "").strip().lower()
            role = str(ev.get("role") or "").strip().lower()
            verdict = str(ev.get("verdict") or "").strip().upper()
            if not ev_kind:
                if verdict in ("REWORK_REQUIRED", "REWORK", "REJECTED", "REJECT") or "REWORK_REQUIRED" in clean_text:
                    ev_kind = "review_rework"
                elif role in ("user", "human", "") and HUMAN_CORRECTION_RE.search(clean_text):
                    ev_kind = "human_correction"
                elif FAILURE_SIGNATURE_RE.search(clean_text):
                    ev_kind = "failure_signature"
                else:
                    continue
            collected.append(
                {
                    "id": str(ev.get("id") or f"ev_{idx}"),
                    "kind": ev_kind,
                    "text": clean_text,
                    "source": str(ev.get("source") or "inline"),
                }
            )

    max_model_calls = 10
    pre_classified: list[tuple[str, dict[str, Any], str, str]] = []
    grey_zone_events: list[dict[str, Any]] = []
    for idx, ev in enumerate(collected):
        ev_id = str(ev.get("id") or f"ev_{idx}")
        base_class, base_rung = _classify_deviation_event(ev["text"])
        pre_classified.append((ev_id, ev, base_class, base_rung))
        if base_class == "general_process_deviation" and len(grey_zone_events) < max_model_calls:
            sanitized_text, _ = scrub_text(str(ev["text"])[:300])
            grey_zone_events.append(
                {
                    "id": ev_id,
                    "kind": str(ev.get("kind") or "unknown")[:48],
                    "text": sanitized_text,
                    "source": str(ev.get("source") or "inline")[:80],
                }
            )

    refined_labels: dict[str, str] = {}
    if decision_cluster_fn is not None and grey_zone_events:
        try:
            res_map = decision_cluster_fn(grey_zone_events)
            if isinstance(res_map, dict):
                refined_labels = {
                    str(k): _normalize_slug(str(v), "general_process_deviation")
                    for k, v in res_map.items()
                    if str(v).strip()
                }
        except Exception:
            refined_labels = {}

    buckets: dict[str, dict[str, Any]] = {}
    for ev_id, ev, base_class, base_rung in pre_classified:
        if base_class == "general_process_deviation":
            mistake_class = refined_labels.get(ev_id) or refined_labels.get(ev["text"]) or base_class
        else:
            mistake_class = base_class
        rung = base_rung
        for known_cls, _, known_rung in DEVIATION_CLASS_PATTERNS:
            if mistake_class == known_cls:
                rung = known_rung
                break
        bucket = buckets.get(mistake_class)
        if bucket is None:
            presc = _two_question_prescriptions(mistake_class, rung)
            bucket = {
                "mistake_class": mistake_class,
                "count": 0,
                "kinds": {},
                "samples": [],
                **presc,
            }
            buckets[mistake_class] = bucket
        bucket["count"] += 1
        k_name = ev["kind"]
        bucket["kinds"][k_name] = int(bucket["kinds"].get(k_name, 0)) + 1
        if len(bucket["samples"]) < 5:
            bucket["samples"].append(ev["text"][:200])

    rung_rank = {name: i for i, name in enumerate(IMPOSSIBILITY_HIERARCHY)}
    clusters = sorted(
        buckets.values(),
        key=lambda c: (-int(c["count"]), rung_rank.get(str(c["impossibility_rung"]), 99), str(c["mistake_class"])),
    )
    recurring = [c for c in clusters if int(c["count"]) >= 2]

    buffer_path = _deviation_buffer_path(home)
    if stage_buffer and recurring:
        buf_payload = {
            "schema_version": 1,
            "updated_at": _utc_now(),
            "harness_home": str(home),
            "recurring_count": len(recurring),
            "clusters": recurring,
        }
        _atomic_write_json(buffer_path, buf_payload, mode=0o600)

    return {
        "ok": True,
        "harness_home": str(home),
        "traces_scanned": traces_scanned,
        "deviation_events_count": len(collected),
        "cluster_count": len(clusters),
        "recurring_count": len(recurring),
        "impossibility_hierarchy": list(IMPOSSIBILITY_HIERARCHY),
        "clusters": clusters,
        "recurring_clusters": recurring,
        "buffer_file": str(buffer_path) if (stage_buffer and recurring) else None,
    }


def _is_verified_enforcing_check(
    clean_check: str,
    harness_home: Path,
    *,
    rule_id: str,
    workspace: str | Path | None = None,
    bad_sample: str | None = None,
    good_sample: str | None = None,
    check_cmd: list[str] | None = None,
    check_callable: Callable[[Path], Any] | None = None,
    sample_suffix: str = ".py",
) -> tuple[bool, dict[str, Any] | None, str]:
    if bad_sample is not None or good_sample is not None or check_cmd is not None or check_callable is not None:
        proof = prove_check_on_samples(
            bad_sample=bad_sample or "",
            good_sample=good_sample,
            check_callable=check_callable,
            check_cmd=check_cmd,
            sample_suffix=sample_suffix,
        )
        if proof.get("proven"):
            return True, proof, "live_sample_proof"
        return False, proof, str(proof.get("reason") or "live_proof_failed")

    expected_ws = _normalize_workspace_key(workspace) if workspace is not None else "default"
    smells_store = _load_smells_store(harness_home)
    for rec in smells_store.get("records", {}).values():
        if (
            rec.get("action") == "encode"
            and rec.get("encoded_check") == clean_check
            and rec.get("smell") == rule_id
            and rec.get("workspace") == expected_ws
            and bool(rec.get("proof_verified"))
        ):
            return True, None, "verified_smell_ledger_check"
    return False, None, "unverified_enforcing_check"


def _strip_matching_rule_bullets(
    target_file: Path,
    match_ids: set[str],
    title_lower: str,
) -> int:
    if not target_file.is_file():
        return 0
    content = target_file.read_text(encoding="utf-8", errors="replace")
    start_tag = "<!-- SF_CONTINUAL_LEARNING_START -->"
    end_tag = "<!-- SF_CONTINUAL_LEARNING_END -->"
    if start_tag not in content or end_tag not in content:
        return 0
    s_idx = content.index(start_tag)
    e_idx = content.index(end_tag) + len(end_tag)
    if e_idx <= s_idx:
        return 0
    block_lines = content[s_idx:e_idx].splitlines()
    kept_block: list[str] = []
    removed = 0
    for ln in block_lines:
        stripped = ln.strip()
        if stripped.startswith(("-", "*")):
            low = stripped.lower()
            id_hit = any(f"`[{mid}]`" in stripped for mid in match_ids if mid)
            title_hit = bool(title_lower) and f"(**{title_lower}**" in low
            if id_hit or title_hit:
                removed += 1
                continue
        kept_block.append(ln)
    if removed > 0:
        updated = content[:s_idx] + "\n".join(kept_block) + content[e_idx:]
        target_file.write_text(updated, encoding="utf-8")
    return removed


def run_continual_learn(
    action: str,
    *,
    title: str = "",
    content: str = "",
    entry_id: str | None = None,
    query: str = "",
    occurrences: int = 2,
    distinct_sessions: int = 2,
    force_turn0: bool = False,
    harness_home: str | Path | None = None,
    workspace: str | Path | None = None,
    harnesses: list[str] | None = None,
    enforcing_check: str = "",
    apply_hygiene: bool = False,
    bad_sample: str | None = None,
    good_sample: str | None = None,
    check_cmd: list[str] | None = None,
    check_callable: Callable[[Path], Any] | None = None,
    sample_suffix: str = ".py",
) -> dict[str, Any]:
    home = resolve_harness_home(harness_home)
    ledger_file = _ledger_path(home)
    act = action.strip().lower()
    if act in {"delete", "record", "enforce-rule", "hygiene"}:
        with _exclusive_file_lock(ledger_file):
            return _run_continual_learn_locked(
                act,
                home=home,
                title=title,
                content=content,
                entry_id=entry_id,
                query=query,
                occurrences=occurrences,
                distinct_sessions=distinct_sessions,
                force_turn0=force_turn0,
                workspace=workspace,
                harnesses=harnesses,
                enforcing_check=enforcing_check,
                apply_hygiene=apply_hygiene,
                bad_sample=bad_sample,
                good_sample=good_sample,
                check_cmd=check_cmd,
                check_callable=check_callable,
                sample_suffix=sample_suffix,
            )
    return _run_continual_learn_locked(
        act,
        home=home,
        title=title,
        content=content,
        entry_id=entry_id,
        query=query,
        occurrences=occurrences,
        distinct_sessions=distinct_sessions,
        force_turn0=force_turn0,
        workspace=workspace,
        harnesses=harnesses,
        enforcing_check=enforcing_check,
        apply_hygiene=apply_hygiene,
        bad_sample=bad_sample,
        good_sample=good_sample,
        check_cmd=check_cmd,
        check_callable=check_callable,
        sample_suffix=sample_suffix,
    )


def _run_continual_learn_locked(
    act: str,
    *,
    home: Path,
    title: str = "",
    content: str = "",
    entry_id: str | None = None,
    query: str = "",
    occurrences: int = 2,
    distinct_sessions: int = 2,
    force_turn0: bool = False,
    workspace: str | Path | None = None,
    harnesses: list[str] | None = None,
    enforcing_check: str = "",
    apply_hygiene: bool = False,
    bad_sample: str | None = None,
    good_sample: str | None = None,
    check_cmd: list[str] | None = None,
    check_callable: Callable[[Path], Any] | None = None,
    sample_suffix: str = ".py",
) -> dict[str, Any]:
    ledger = load_continual_ledger(home)
    entries: list[dict[str, Any]] = list(ledger.get("entries", []))
    refinements: list[dict[str, Any]] = list(ledger.get("refinements", []))
    enforced_rules: list[dict[str, Any]] = list(ledger.get("enforced_rules", []))
    if act == "overview":
        turn0_entries = [e for e in entries if e.get("scope") == "turn0"]
        on_demand_entries = [e for e in entries if e.get("scope") != "turn0"]
        return {
            "ok": True,
            "harness_home": str(home),
            "ledger_file": str(_ledger_path(home)),
            "total_entries": len(entries),
            "turn0_entries": len(turn0_entries),
            "on_demand_entries": len(on_demand_entries),
            "refinement_count": len(refinements),
            "digest_preview": _render_compact_digest(turn0_entries),
        }

    if act == "search":
        q_toks = _tokenize_words(query)
        scored: list[tuple[float, dict[str, Any]]] = []
        for ent in entries:
            hay = f"{ent.get('id', '')} {ent.get('title', '')} {ent.get('content', '')}"
            if not query.strip():
                scored.append((1.0, ent))
                continue
            e_toks = _tokenize_words(hay)
            score = _jaccard(q_toks, e_toks)
            if query.lower() in hay.lower():
                score += 0.5
            if score > 0:
                scored.append((score, ent))
        scored.sort(key=lambda item: item[0], reverse=True)
        return {
            "ok": True,
            "query": query,
            "match_count": len(scored),
            "results": [item[1] for item in scored[:15]],
        }

    if act == "delete":
        if not entry_id:
            return {"ok": False, "error": "entry_id is required for delete"}
        before = len(entries)
        entries = [e for e in entries if e.get("id") != entry_id]
        if len(entries) == before:
            return {"ok": False, "error": f"Entry not found: {entry_id}"}
        ledger["entries"] = entries
        ledger["updated_at"] = _utc_now()
        _atomic_write_json(_ledger_path(home), ledger)
        return {"ok": True, "deleted_id": entry_id, "remaining_entries": len(entries)}

    if act == "record":
        clean_title, _ = scrub_text(title.strip())
        clean_content, _ = scrub_text(content.strip())
        if not clean_title or not clean_content:
            return {"ok": False, "error": "Both --title and --content are required to record a learning"}

        pii_check = run_pii_phi([], scrub=False, stdin_text=f"{clean_title}\n{clean_content}")
        if int(pii_check.get("finding_count", 0)) > 0:
            return {"ok": False, "error": "Rejected learning containing PII/PHI or secret material"}

        combined = f"{clean_title}\n{clean_content}"
        if (
            EPHEMERAL_SCAR_RE.search(combined)
            or FILE_LINE_SCAR_RE.search(combined)
            or NARROW_BUG_PHRASE_RE.search(combined)
            or SHA40_RE.search(combined)
        ):
            return {
                "ok": False,
                "rejected_overfitted": True,
                "error": "Rejected ephemeral/overfitted incident scar (commit SHA, temp path, or file:line); promote to code/test/gate instead",
            }

        promo = classify_poteto_promotion(
            clean_title,
            sample_message=clean_content,
            occurrences=occurrences,
            distinct_sessions=distinct_sessions,
        )
        scope = "turn0" if (force_turn0 or promo.get("eligible_for_turn0")) else "on_demand"

        slug_id = entry_id or re.sub(r"[^a-z0-9_]+", "_", clean_title.lower()).strip("_")[:48]
        if not slug_id:
            slug_id = "learn_" + hashlib.sha256(combined.encode("utf-8")).hexdigest()[:10]

        now = _utc_now()
        existing_idx = next((i for i, e in enumerate(entries) if e.get("id") == slug_id), None)
        if existing_idx is not None:
            prev = entries[existing_idx]
            record = {
                **prev,
                "title": clean_title,
                "content": clean_content,
                "summary": clean_content[:140],
                "scope": scope,
                "tier_target": promo["target"],
                "updated_at": now,
                "version": int(prev.get("version", 1)) + 1,
            }
            entries[existing_idx] = record
        else:
            record = {
                "id": slug_id,
                "title": clean_title,
                "content": clean_content,
                "summary": clean_content[:140],
                "scope": scope,
                "tier_target": promo["target"],
                "created_at": now,
                "updated_at": now,
                "version": 1,
            }
            entries.append(record)

        refinements.append(
            {
                "id": f"refine_{int(time.time() * 1000)}",
                "entry_id": slug_id,
                "scope": scope,
                "poteto_tier": promo["target"],
                "created_at": now,
            }
        )
        ledger["entries"] = entries
        ledger["refinements"] = refinements[-100:]
        ledger["updated_at"] = now
        _atomic_write_json(_ledger_path(home), ledger)

        if scope == "on_demand":
            ref_doc = home / "skills" / "software-factory" / "learned-tactics.md"
            ref_doc.parent.mkdir(parents=True, exist_ok=True)
            on_demand_lines = ["# On-Demand Learned Tactics & Domain Notes", ""]
            for ent in entries:
                if ent.get("scope") == "on_demand":
                    on_demand_lines.append(f"## [{ent['id']}] {ent['title']} (v{ent['version']})")
                    on_demand_lines.append(str(ent["content"]))
                    on_demand_lines.append("")
            ref_doc.write_text("\n".join(on_demand_lines), encoding="utf-8")

        return {
            "ok": True,
            "entry": record,
            "poteto_classification": promo,
            "ledger_file": str(_ledger_path(home)),
        }

    if act == "sync":
        turn0_entries = [e for e in entries if e.get("scope") == "turn0"]
        digest = _render_compact_digest(turn0_entries)
        selected = set(harnesses or ["neutral", "vscode", "copilot", "cursor", "claude"])
        synced_files: list[str] = []

        if "neutral" in selected:
            t_p = home / "AGENTS.md"
            if t_p.exists():
                _upsert_digest_block(t_p, digest)
                synced_files.append(str(t_p))

        ws_path = Path(workspace).expanduser().resolve() if workspace else None
        if ws_path is not None:
            ws_path.mkdir(parents=True, exist_ok=True)
            if "vscode" in selected or "copilot" in selected:
                p_vsc = ws_path / ".github" / "copilot-instructions.md"
                _upsert_digest_block(p_vsc, digest)
                synced_files.append(str(p_vsc))
            if "cursor" in selected:
                p_cur = ws_path / ".cursor" / "rules" / "software-factory-learned.mdc"
                _upsert_digest_block(p_cur, digest, cursor_mdc=True)
                synced_files.append(str(p_cur))
            if "claude" in selected:
                p_cl = ws_path / "CLAUDE.md"
                _upsert_digest_block(p_cl, digest)
                synced_files.append(str(p_cl))
            if "neutral" in selected:
                p_ag = ws_path / "AGENTS.md"
                _upsert_digest_block(p_ag, digest)
                synced_files.append(str(p_ag))

        return {
            "ok": True,
            "turn0_entries_synced": len(turn0_entries),
            "digest_bytes": len(digest.encode("utf-8")),
            "synced_files": synced_files,
        }

    if act == "enforce-rule":
        clean_check, _ = scrub_text(enforcing_check.strip())
        clean_title, _ = scrub_text(title.strip())
        if not clean_check:
            return {"ok": False, "error": "enforcing_check is required for enforce-rule"}
        if not entry_id and not clean_title:
            return {"ok": False, "error": "entry_id or title is required for enforce-rule"}

        matched_entries: list[dict[str, Any]] = []
        remaining_entries: list[dict[str, Any]] = []
        target_id = (entry_id or "").strip()
        target_title_norm = " ".join(clean_title.lower().split())

        for ent in entries:
            ent_id = str(ent.get("id") or "")
            ent_title_norm = " ".join(str(ent.get("title") or "").lower().split())
            if target_id:
                is_match = ent_id == target_id
            else:
                is_match = bool(target_title_norm) and ent_title_norm == target_title_norm
            if is_match:
                matched_entries.append(ent)
            else:
                remaining_entries.append(ent)

        if not matched_entries:
            return {
                "ok": False,
                "reason": "rule_entry_not_found",
                "error": "Cannot enforce-and-delete: no matching managed continual-learning entry found",
            }

        resolved_title = clean_title or str(matched_entries[0].get("title") or target_id)
        exact_ent_id = str(matched_entries[0].get("id") or target_id)
        rule_id = _normalize_slug(exact_ent_id or resolved_title, fallback="enforced_rule")

        verified, live_proof, verify_source = _is_verified_enforcing_check(
            clean_check,
            home,
            rule_id=rule_id,
            workspace=workspace,
            bad_sample=bad_sample,
            good_sample=good_sample,
            check_cmd=check_cmd,
            check_callable=check_callable,
            sample_suffix=sample_suffix,
        )
        if not verified:
            err_payload: dict[str, Any] = {
                "ok": False,
                "reason": verify_source,
                "error": (
                    f"enforcing_check '{clean_check}' lacks live sample proof or exact rule-bound "
                    f"verified smell record for rule '{rule_id}'"
                ),
            }
            if live_proof is not None:
                err_payload["mutation_proof"] = live_proof
            return err_payload
        now = _utc_now()
        rule_record = {
            "rule_id": rule_id,
            "title": resolved_title,
            "enforcing_check": clean_check,
            "verification_source": verify_source,
            "verified_at": now,
        }
        enforced_rules = [r for r in enforced_rules if r.get("rule_id") != rule_id]
        enforced_rules.append(rule_record)

        ledger["entries"] = remaining_entries
        ledger["enforced_rules"] = enforced_rules
        ledger["updated_at"] = now
        _atomic_write_json(_ledger_path(home), ledger)

        match_ids = {str(e.get("id") or "") for e in matched_entries if e.get("id")}
        if target_id:
            match_ids.add(target_id)

        bullets_removed = 0
        updated_files: list[str] = []
        candidate_files: list[Path] = [home / "AGENTS.md"]
        if workspace is not None:
            ws_p = Path(workspace).expanduser().resolve()
            candidate_files.append(ws_p / "AGENTS.md")
            candidate_files.append(ws_p / "CLAUDE.md")
            candidate_files.append(ws_p / ".github" / "copilot-instructions.md")

        turn0_remaining = [e for e in remaining_entries if e.get("scope") == "turn0"]
        digest = _render_compact_digest(turn0_remaining)
        for cf in candidate_files:
            if not cf.is_file():
                continue
            rem_n = _strip_matching_rule_bullets(cf, match_ids, resolved_title.lower())
            if "SF_CONTINUAL_LEARNING_START" in cf.read_text(encoding="utf-8", errors="replace"):
                _upsert_digest_block(cf, digest)
                updated_files.append(str(cf))
            elif rem_n > 0:
                updated_files.append(str(cf))
            bullets_removed += rem_n

        return {
            "ok": True,
            "enforced_rule": rule_record,
            "removed_prose_entries": [e.get("id") for e in matched_entries],
            "removed_prose_count": len(matched_entries),
            "bullets_removed": bullets_removed,
            "updated_files": updated_files,
            "enforced_rules_count": len(enforced_rules),
            "ledger_file": str(_ledger_path(home)),
        }

    if act == "hygiene":
        keep: list[dict[str, Any]] = []
        conflicting_or_stale: list[dict[str, Any]] = []
        unsure: list[dict[str, Any]] = []
        unattended_permission_flags: list[dict[str, Any]] = []

        enforced_titles = [str(r.get("title") or "").lower() for r in enforced_rules]
        enforced_toks = [_tokenize_words(str(r.get("title") or "")) for r in enforced_rules]

        entry_tokens: list[tuple[dict[str, Any], set[str]]] = [
            (ent, _tokenize_words(f"{ent.get('title', '')} {ent.get('content', '')}")) for ent in entries
        ]

        topic_groups: list[list[int]] = []
        assigned: set[int] = set()
        for i in range(len(entry_tokens)):
            if i in assigned:
                continue
            group = [i]
            assigned.add(i)
            for j in range(i + 1, len(entry_tokens)):
                if j in assigned:
                    continue
                if _jaccard(entry_tokens[i][1], entry_tokens[j][1]) >= 0.30:
                    group.append(j)
                    assigned.add(j)
            topic_groups.append(group)

        for group in topic_groups:
            group_items = [entry_tokens[idx] for idx in group]
            group_items.sort(
                key=lambda pair: (str(pair[0].get("updated_at") or ""), int(pair[0].get("version", 1))),
                reverse=True,
            )
            for pos, (ent, toks) in enumerate(group_items):
                combined = f"{ent.get('title', '')}\n{ent.get('content', '')}"
                if UNATTENDED_PERMISSION_RE.search(combined):
                    unattended_permission_flags.append(
                        {
                            "id": ent.get("id"),
                            "title": ent.get("title"),
                            "reason": "grants_unattended_or_admin_permission",
                        }
                    )

                is_scar = bool(EPHEMERAL_SCAR_RE.search(combined) or SHA40_RE.search(combined))
                already_enforced = any(
                    (et and et in str(ent.get("title") or "").lower()) or (len(etoks) >= 2 and _jaccard(toks, etoks) >= 0.45)
                    for et, etoks in zip(enforced_titles, enforced_toks)
                )
                if is_scar:
                    conflicting_or_stale.append(
                        {"id": ent.get("id"), "title": ent.get("title"), "reason": "ephemeral_scar"}
                    )
                elif already_enforced:
                    conflicting_or_stale.append(
                        {"id": ent.get("id"), "title": ent.get("title"), "reason": "superseded_by_enforced_rule"}
                    )
                elif pos > 0:
                    newest_id = group_items[0][0].get("id")
                    conflicting_or_stale.append(
                        {
                            "id": ent.get("id"),
                            "title": ent.get("title"),
                            "reason": f"overlaps_newer_topic_entry:{newest_id}",
                        }
                    )
                elif len(toks) < 4:
                    unsure.append({"id": ent.get("id"), "title": ent.get("title"), "reason": "sparse_content"})
                else:
                    keep.append({"id": ent.get("id"), "title": ent.get("title"), "scope": ent.get("scope")})

        removed_ids: list[str] = []
        if apply_hygiene and conflicting_or_stale:
            drop_ids = {str(item.get("id")) for item in conflicting_or_stale if item.get("id")}
            new_entries = [e for e in entries if str(e.get("id")) not in drop_ids]
            removed_ids = sorted(drop_ids)
            ledger["entries"] = new_entries
            ledger["updated_at"] = _utc_now()
            _atomic_write_json(_ledger_path(home), ledger)

        return {
            "ok": True,
            "applied": bool(apply_hygiene),
            "topic_group_count": len(topic_groups),
            "keep": keep,
            "conflicting_or_stale": conflicting_or_stale,
            "unsure": unsure,
            "unattended_permission_flags": unattended_permission_flags,
            "removed_ids": removed_ids,
            "ledger_file": str(_ledger_path(home)),
        }

    return {"ok": False, "error": f"Unknown continual-learn action: {action!r}"}
