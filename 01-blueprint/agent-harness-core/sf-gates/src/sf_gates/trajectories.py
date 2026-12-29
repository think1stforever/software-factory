from __future__ import annotations

import json
import os
import re
import sqlite3
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from sf_gates.common import HOME_DIR, resolve_harness_home, sqlite_ro_uri
from sf_gates.pii_phi import run_pii_phi, scrub_text

DEFAULT_TELEMETRY_DB = HOME_DIR / ".harness" / "agent" / "telemetry" / "trajectories.db"
DEFAULT_SF_HARNESS_HOME = HOME_DIR / ".harness" / "agent"
DEFAULT_ANTIGRAVITY_DB = HOME_DIR / ".gemini" / "antigravity" / "conversation_summaries.db"
DEFAULT_CORTEX_HOME = HOME_DIR / ".snowflake" / "cortex"
DEFAULT_COPILOT_SF_RUNS = HOME_DIR / ".copilot" / "software-factory" / "state" / "runs"

TRACEBACK_MARKER = "Traceback (most recent call last):"
EXC_CLASS_RE = re.compile(r"([A-Za-z_][A-Za-z0-9_.]*(?:Error|Exception|Warning|Exit|Interrupt|Failure|Timeout))\s*:(.*)")
ERROR_CODE_RE = re.compile(r"\b(?:HTTP\s*\d{3}|E[A-Z0-9_]{2,12}|SQLSTATE\s*[A-Z0-9]{5}|ERR_[A-Z0-9_]{2,20}|EXIT[_ ]?CODE[=:]\s*\d+)\b")
CORTEX_EXEC_RE = re.compile(r"cortex\s+exec\b")
PR_EVENT_RE = re.compile(r"(?:gh\s+pr\s+(?:create|merge|review|comment|view|checks)|gh-pr-audit|resolveReviewThread)", re.IGNORECASE)
PR_REPO_RE = re.compile(r"--repo\s+([A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+)")
PR_NUM_RE = re.compile(r"(?:--pr\s+|gh\s+pr\s+(?:merge|view|checks|review|comment)\s+)(\d+)")

EXTRA_SECRET_PATTERNS: list[tuple[re.Pattern[str], str]] = [
    (re.compile(r"\bsk-[A-Za-z0-9_\-]{20,}\b"), "[REDACTED_OPENAI_KEY]"),
    (re.compile(r"\b(?:sk_live|sk_test|pk_live|pk_test|xoxb|xoxp|xoxa)-[A-Za-z0-9_\-]{16,}\b"), "[REDACTED_API_KEY]"),
    (re.compile(r"(?i)(password|passwd|pwd|secret|api[_-]?key|access[_-]?token|refresh[_-]?token|token)\s*([=:])\s*['\"]?[^\s'\"&,;}{\])]{4,}['\"]?"), r"\1\2[REDACTED]"),
    (re.compile(r"(?i)(Authorization)\s*:\s*[^\r\n'\"]{6,}"), r"\1: [REDACTED]"),
    (re.compile(r"(?i)([a-z][a-z0-9+.-]*://[^\s:@/]+:)[^\s@/]+@"), r"\1[REDACTED]@"),
]

SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS sessions (
    session_iri TEXT PRIMARY KEY,
    harness TEXT NOT NULL,
    session_id TEXT NOT NULL,
    parent_session_id TEXT,
    title TEXT,
    cwd TEXT,
    model TEXT,
    status TEXT,
    depth INTEGER DEFAULT 0,
    started_at TEXT,
    updated_at TEXT,
    message_count INTEGER DEFAULT 0,
    tool_error_count INTEGER DEFAULT 0
);

CREATE TABLE IF NOT EXISTS delegation_edges (
    edge_iri TEXT PRIMARY KEY,
    edge_type TEXT NOT NULL,
    source_session_iri TEXT NOT NULL,
    target_session_iri TEXT NOT NULL,
    child_name TEXT,
    model TEXT,
    status TEXT,
    created_at TEXT
);

CREATE TABLE IF NOT EXISTS failure_patterns (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    pattern_iri TEXT NOT NULL,
    harness TEXT NOT NULL,
    session_iri TEXT NOT NULL,
    exception_class TEXT NOT NULL,
    signature TEXT NOT NULL,
    occurrences INTEGER NOT NULL DEFAULT 1,
    observed_at TEXT
);

CREATE TABLE IF NOT EXISTS pr_convergence_events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    event_iri TEXT NOT NULL,
    harness TEXT NOT NULL,
    session_iri TEXT NOT NULL,
    event_kind TEXT NOT NULL,
    repo TEXT,
    pr_number INTEGER,
    observed_at TEXT
);

CREATE TABLE IF NOT EXISTS usage_rollups (
    session_iri TEXT PRIMARY KEY,
    harness TEXT NOT NULL,
    session_id TEXT NOT NULL,
    input_tokens INTEGER NOT NULL DEFAULT 0,
    output_tokens INTEGER NOT NULL DEFAULT 0,
    cache_read_tokens INTEGER NOT NULL DEFAULT 0,
    cache_write_tokens INTEGER NOT NULL DEFAULT 0,
    total_tokens INTEGER NOT NULL DEFAULT 0,
    cost_usd REAL NOT NULL DEFAULT 0.0,
    events_count INTEGER NOT NULL DEFAULT 0
);

CREATE VIRTUAL TABLE IF NOT EXISTS trajectories_fts USING fts5(
    session_iri UNINDEXED,
    harness,
    title,
    cwd,
    model,
    failure_classes,
    pr_events
);
"""


POTETO_PROMOTION_HIERARCHY = [
    "api_or_type_refactor",
    "deterministic_sf_gate",
    "on_demand_skill_reference",
    "turn0_memory_last_resort",
]

_TIER1_EXCEPTIONS = frozenset(
    {
        "typeerror",
        "attributeerror",
        "keyerror",
        "valueerror",
        "validationerror",
    }
)
_TIER1_MSG_RE = re.compile(
    r"(?:unexpected keyword argument|missing \d+ required positional argument|"
    r"takes \d+ positional argument|signature mismatch|argument mismatch|schema validation)",
    re.IGNORECASE,
)
_TIER2_EXCEPTIONS = frozenset({"syntaxerror", "indentationerror", "taberror"})
_TIER2_MSG_RE = re.compile(
    r"(?:lint|comment|docstring|import|sql|opal|pull request|copilot|resolveReviewThread|"
    r"secret|pii|phi|boundary|zero-comments|static-suite)",
    re.IGNORECASE,
)
_TIER4_MSG_RE = re.compile(
    r"(?:policy|preference|behavioral|workflow rule|convention|cross-session|always use|never use)",
    re.IGNORECASE,
)


def classify_poteto_promotion(
    exception_class: str,
    sample_message: str = "",
    occurrences: int = 1,
    distinct_sessions: int = 1,
) -> dict[str, Any]:
    exc_norm = (exception_class or "").strip().lower()
    msg_norm = (sample_message or "").strip()

    if exc_norm in _TIER1_EXCEPTIONS or _TIER1_MSG_RE.search(msg_norm):
        return {
            "tier": 1,
            "target": "api_or_type_refactor",
            "turn0_token_cost": 0,
            "eligible_for_turn0": False,
            "recommendation": (
                f"Refactor footgun API or strengthen static types/schemas for {exception_class or 'type/signature error'}."
            ),
        }

    if exc_norm in _TIER2_EXCEPTIONS or _TIER2_MSG_RE.search(exc_norm) or _TIER2_MSG_RE.search(msg_norm):
        return {
            "tier": 2,
            "target": "deterministic_sf_gate",
            "turn0_token_cost": 0,
            "eligible_for_turn0": False,
            "recommendation": (
                f"Add or tighten a deterministic sf-gates check for {exception_class or 'static rule'}."
            ),
        }

    if distinct_sessions >= 2 and occurrences >= 2 and _TIER4_MSG_RE.search(f"{exception_class} {msg_norm}"):
        return {
            "tier": 4,
            "target": "turn0_memory_last_resort",
            "turn0_token_cost": 1,
            "eligible_for_turn0": True,
            "recommendation": (
                f"Cross-session policy preference observed across {distinct_sessions} sessions; eligible for lean Turn-0 memory."
            ),
        }

    if _TIER4_MSG_RE.search(f"{exception_class} {msg_norm}") and distinct_sessions < 2:
        return {
            "tier": 4,
            "target": "turn0_memory_last_resort",
            "turn0_token_cost": 0,
            "eligible_for_turn0": False,
            "recommendation": (
                "Single-session behavioral incident rejected for Turn-0 memory; keep in on-demand skill reference until repeated."
            ),
        }

    return {
        "tier": 3,
        "target": "on_demand_skill_reference",
        "turn0_token_cost": 0,
        "eligible_for_turn0": False,
        "recommendation": (
            f"Document CLI flag usage or domain playbook for {exception_class or 'workflow error'} in on-demand skill references/*.md."
        ),
    }


def _scrub_all(text: str) -> str:
    if not text:
        return ""
    cleaned, _ = scrub_text(text)
    for pattern, repl in EXTRA_SECRET_PATTERNS:
        cleaned = pattern.sub(repl, cleaned)
    cleaned, _ = scrub_text(cleaned)
    return cleaned


def _sanitize_short(text: Any, max_len: int = 160) -> str:
    if text is None:
        return ""
    cleaned = _scrub_all(str(text))
    collapsed = " ".join(cleaned.split())
    return collapsed[:max_len]


def _iri_slug(value: str) -> str:
    slug = re.sub(r"[^a-z0-9_.-]+", "-", _scrub_all(value).lower()).strip("-")
    return slug or "unknown"


def _session_iri(harness: str, session_id: str) -> str:
    return f"urn:sf:sf:session:{_iri_slug(harness)}:{_iri_slug(session_id)}"


def _ms_to_iso(val: Any) -> str | None:
    if val is None:
        return None
    if isinstance(val, str):
        return _sanitize_short(val, max_len=64)
    if isinstance(val, (int, float)) and not isinstance(val, bool) and val > 0:
        secs = val / 1000.0 if val > 1e11 else float(val)
        return datetime.fromtimestamp(secs, tz=timezone.utc).isoformat()
    return None


def _parse_iso_ts(ts: str | None) -> float | None:
    if not ts:
        return None
    try:
        cleaned = ts.replace("Z", "+00:00")
        return datetime.fromisoformat(cleaned).timestamp()
    except Exception:
        return None


def _extract_traceback_signature(text: str) -> tuple[str, str]:
    normalized = text.replace("\\n", "\n")
    idx = normalized.rfind(TRACEBACK_MARKER)
    tail = normalized[idx:] if idx != -1 else normalized
    lines = [ln.strip().strip('"').strip("'") for ln in tail.splitlines() if ln.strip()]
    for line in reversed(lines[-15:]):
        m = EXC_CLASS_RE.search(line)
        if m:
            exc_cls = re.sub(r"[^A-Za-z0-9_]", "", m.group(1).split(".")[-1]) or "PythonTraceback"
            code_match = ERROR_CODE_RE.search(m.group(2))
            if code_match:
                code_token = _sanitize_short(code_match.group(0), max_len=40)
                return exc_cls, f"{exc_cls}:{code_token}"
            return exc_cls, exc_cls
    return "PythonTraceback", "PythonTraceback"


def _extract_cortex_error_signature(logger_name: str, raw_msg: str) -> tuple[str, str]:
    cls = re.sub(r"[^A-Za-z0-9_.-]", "", _scrub_all(logger_name))[:64] or "CortexError"
    m_exc = EXC_CLASS_RE.search(raw_msg)
    if m_exc:
        exc_cls = re.sub(r"[^A-Za-z0-9_]", "", m_exc.group(1).split(".")[-1]) or cls
        code_m = ERROR_CODE_RE.search(m_exc.group(2))
        sig = f"{exc_cls}:{_sanitize_short(code_m.group(0), max_len=40)}" if code_m else exc_cls
        return exc_cls, sig
    code_m = ERROR_CODE_RE.search(raw_msg)
    if code_m:
        return cls, f"{cls}:{_sanitize_short(code_m.group(0), max_len=40)}"
    return cls, cls


def _create_private_temp_db(target_db: Path) -> tuple[Path, sqlite3.Connection]:
    target_db.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = target_db.parent / f"{target_db.name}.tmp.{os.getpid()}"
    if tmp_path.exists():
        tmp_path.unlink()
    fd = os.open(str(tmp_path), os.O_CREAT | os.O_RDWR | os.O_TRUNC, 0o600)
    os.close(fd)
    os.chmod(tmp_path, 0o600)
    conn = sqlite3.connect(str(tmp_path))
    conn.execute("PRAGMA journal_mode=DELETE")
    conn.execute("PRAGMA synchronous=NORMAL")
    conn.executescript(SCHEMA_SQL)
    return tmp_path, conn


def _verify_db_zero_pii(conn: sqlite3.Connection) -> int:
    tables_and_cols = [
        ("sessions", ("session_iri", "harness", "session_id", "parent_session_id", "title", "cwd", "model", "status", "started_at", "updated_at")),
        ("delegation_edges", ("edge_iri", "edge_type", "source_session_iri", "target_session_iri", "child_name", "model", "status", "created_at")),
        ("failure_patterns", ("pattern_iri", "harness", "session_iri", "exception_class", "signature", "observed_at")),
        ("pr_convergence_events", ("event_iri", "harness", "session_iri", "event_kind", "repo", "observed_at")),
        ("usage_rollups", ("session_iri", "harness", "session_id")),
        ("trajectories_fts", ("session_iri", "harness", "title", "cwd", "model", "failure_classes", "pr_events")),
    ]
    chunks: list[str] = []
    for table, cols in tables_and_cols:
        col_sql = ", ".join(cols)
        for row in conn.execute(f"SELECT {col_sql} FROM {table}"):
            for cell in row:
                if isinstance(cell, str) and cell:
                    chunks.append(cell)
    combined = "\n".join(chunks)
    if not combined:
        return 0
    res = run_pii_phi([], scrub=False, stdin_text=combined)
    extra_hits = 0
    for pattern, _ in EXTRA_SECRET_PATTERNS:
        for m in pattern.finditer(combined):
            if "[REDACTED" not in m.group(0):
                extra_hits += 1
    return int(res.get("finding_count", 0)) + extra_hits


def _index_harness_sessions(
    conn: sqlite3.Connection,
    harness_home: Path,
    cortex_exec_calls: list[dict[str, Any]],
) -> tuple[int, int, int, int, dict[str, list[str]]]:
    sessions_dir = harness_home / "sessions"
    sess_count = 0
    failure_count = 0
    pr_event_count = 0
    rejected_rows = 0
    pr_events_by_sess: dict[str, list[str]] = {}

    if not sessions_dir.exists():
        return sess_count, failure_count, pr_event_count, rejected_rows, pr_events_by_sess

    for sfile in sorted(sessions_dir.glob("*.jsonl")):
        session_id = _sanitize_short(sfile.stem, max_len=120)
        s_iri = _session_iri("harness", session_id)
        cwd = ""
        model = ""
        depth = 0
        started_at = ""
        updated_at = ""
        title = ""
        msg_count = 0
        err_count = 0
        local_failures: dict[tuple[str, str], tuple[int, str]] = {}
        local_pr_events: list[tuple[str, str | None, int | None, str]] = []

        try:
            with sfile.open("r", encoding="utf-8", errors="replace") as fh:
                for raw_line in fh:
                    if not raw_line.strip():
                        continue
                    try:
                        is_header = (
                            '"type":"session"' in raw_line
                            or '"type":"model_change"' in raw_line
                            or '"type": "session"' in raw_line
                            or '"type": "model_change"' in raw_line
                        )
                        has_tb = TRACEBACK_MARKER in raw_line
                        has_cortex = "cortex exec" in raw_line
                        has_pr = (
                            "gh pr " in raw_line
                            or "gh-pr-audit" in raw_line
                            or "resolveReviewThread" in raw_line
                        )
                        is_msg = '"type":"message"' in raw_line or '"type": "message"' in raw_line

                        if is_msg:
                            msg_count += 1

                        if not (is_header or has_tb or has_cortex or has_pr or (is_msg and not title)):
                            continue

                        obj = json.loads(raw_line)
                        if not isinstance(obj, dict):
                            rejected_rows += 1
                            continue

                        ts = _sanitize_short(obj.get("timestamp") or "", max_len=64)
                        if ts:
                            if not started_at:
                                started_at = ts
                            updated_at = ts

                        etype = obj.get("type")
                        if etype == "session":
                            session_id = _sanitize_short(obj.get("id") or session_id, max_len=120)
                            s_iri = _session_iri("harness", session_id)
                            cwd = _sanitize_short(obj.get("cwd") or cwd, max_len=160)
                            raw_depth = obj.get("rlmDepth")
                            depth = int(raw_depth) if isinstance(raw_depth, (int, float, str)) and not isinstance(raw_depth, bool) else depth
                            started_at = _sanitize_short(obj.get("timestamp") or started_at, max_len=64)
                            continue

                        if etype == "model_change":
                            prov = _sanitize_short(obj.get("provider") or "", max_len=64)
                            mid = _sanitize_short(obj.get("modelId") or "", max_len=96)
                            if mid:
                                model = f"{prov}/{mid}" if prov else mid
                            continue

                        if etype == "message":
                            msg_obj = obj.get("message")
                            if isinstance(msg_obj, dict):
                                role = msg_obj.get("role")
                                if role == "user" and not title:
                                    content = msg_obj.get("content")
                                    if isinstance(content, str):
                                        title = _sanitize_short(content, max_len=120)
                                    elif isinstance(content, list):
                                        for part in content:
                                            if isinstance(part, dict) and part.get("type") == "text":
                                                title = _sanitize_short(part.get("text") or "", max_len=120)
                                                break

                        if has_tb:
                            exc_cls, sig = _extract_traceback_signature(raw_line)
                            err_count += 1
                            prev_cnt, prev_ts = local_failures.get((exc_cls, sig), (0, ts))
                            local_failures[(exc_cls, sig)] = (prev_cnt + 1, ts or prev_ts)

                        if has_cortex and CORTEX_EXEC_RE.search(raw_line):
                            cortex_exec_calls.append(
                                {
                                    "source_session_iri": s_iri,
                                    "cwd": cwd,
                                    "timestamp": ts,
                                }
                            )

                        if has_pr:
                            m_ev = PR_EVENT_RE.search(raw_line)
                            if m_ev:
                                kind = _sanitize_short(" ".join(m_ev.group(0).lower().split()), max_len=64)
                                m_repo = PR_REPO_RE.search(raw_line)
                                m_num = PR_NUM_RE.search(raw_line)
                                repo_val = _sanitize_short(m_repo.group(1), max_len=120) if m_repo else None
                                num_val = int(m_num.group(1)) if m_num else None
                                local_pr_events.append((kind, repo_val, num_val, ts))
                    except Exception:
                        rejected_rows += 1
                        continue
        except Exception:
            rejected_rows += 1
            continue

        if not updated_at:
            updated_at = datetime.fromtimestamp(sfile.stat().st_mtime, tz=timezone.utc).isoformat()
        if not started_at:
            started_at = updated_at

        conn.execute(
            """
            INSERT OR REPLACE INTO sessions (
                session_iri, harness, session_id, parent_session_id, title, cwd, model,
                status, depth, started_at, updated_at, message_count, tool_error_count
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                s_iri,
                "harness",
                session_id,
                None,
                title or session_id,
                cwd,
                model,
                "recorded",
                depth,
                started_at,
                updated_at,
                msg_count,
                err_count,
            ),
        )
        sess_count += 1

        for (exc_cls, sig), (occ, obs_ts) in local_failures.items():
            p_iri = f"urn:sf:sf:failure_pattern:harness:{_iri_slug(exc_cls)}"
            conn.execute(
                """
                INSERT INTO failure_patterns (
                    pattern_iri, harness, session_iri, exception_class, signature, occurrences, observed_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (p_iri, "harness", s_iri, exc_cls, sig, occ, obs_ts),
            )
            failure_count += 1

        for idx, (kind, repo_val, num_val, obs_ts) in enumerate(local_pr_events[:50]):
            ev_iri = f"urn:sf:sf:pr_event:harness:{_iri_slug(session_id)}:{idx}"
            conn.execute(
                """
                INSERT INTO pr_convergence_events (
                    event_iri, harness, session_iri, event_kind, repo, pr_number, observed_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (ev_iri, "harness", s_iri, kind, repo_val, num_val, obs_ts),
            )
            pr_event_count += 1
            pr_events_by_sess.setdefault(s_iri, []).append(kind)

    return sess_count, failure_count, pr_event_count, rejected_rows, pr_events_by_sess


def _index_harness_subagents(conn: sqlite3.Connection, harness_home: Path) -> tuple[int, int, int]:
    artifacts_dir = harness_home / "session-artifacts"
    sub_sessions = 0
    edge_count = 0
    rejected_rows = 0
    if not artifacts_dir.exists():
        return sub_sessions, edge_count, rejected_rows

    for sub_json in sorted(artifacts_dir.glob("*/sub-*/rlm-subagent.json")):
        parent_id = _sanitize_short(sub_json.parent.parent.name, max_len=120)
        try:
            data = json.loads(sub_json.read_text(encoding="utf-8", errors="replace"))
            if not isinstance(data, dict):
                rejected_rows += 1
                continue
        except Exception:
            rejected_rows += 1
            continue
        child_id = _sanitize_short(data.get("childId") or sub_json.parent.name, max_len=120)
        child_name = _sanitize_short(data.get("sessionName") or child_id, max_len=120)
        status = _sanitize_short(data.get("status") or "unknown", max_len=64)
        created_at = _ms_to_iso(data.get("createdAt"))
        model_obj = data.get("model")
        if isinstance(model_obj, dict):
            prov = _sanitize_short(model_obj.get("provider") or "", max_len=64)
            mid = _sanitize_short(model_obj.get("modelId") or "", max_len=96)
            model_str = f"{prov}/{mid}" if prov and mid else mid
        else:
            model_str = _sanitize_short(model_obj or "", max_len=120)

        source_iri = _session_iri("harness", parent_id)
        target_iri = _session_iri("harness", f"{parent_id}-{child_id}")
        edge_iri = f"urn:sf:sf:delegation:rlm_spawn:{_iri_slug(parent_id)}:{_iri_slug(child_id)}"

        conn.execute(
            """
            INSERT OR IGNORE INTO sessions (
                session_iri, harness, session_id, parent_session_id, title, cwd, model,
                status, depth, started_at, updated_at, message_count, tool_error_count
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                target_iri,
                "harness",
                f"{parent_id}/{child_id}",
                parent_id,
                child_name,
                _sanitize_short(data.get("sessionDir") or "", max_len=160),
                model_str,
                status,
                1,
                created_at,
                created_at,
                0,
                0,
            ),
        )
        sub_sessions += 1

        conn.execute(
            """
            INSERT OR REPLACE INTO delegation_edges (
                edge_iri, edge_type, source_session_iri, target_session_iri,
                child_name, model, status, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                edge_iri,
                "rlm_spawn",
                source_iri,
                target_iri,
                child_name,
                model_str,
                status,
                created_at,
            ),
        )
        edge_count += 1

    return sub_sessions, edge_count, rejected_rows


def _index_harness_usage(conn: sqlite3.Connection, harness_home: Path) -> tuple[int, int]:
    usage_dir = harness_home / "usage-ledger"
    count = 0
    rejected_rows = 0
    if not usage_dir.exists():
        return count, rejected_rows

    for ufile in sorted(usage_dir.glob("*.jsonl")):
        session_id = _sanitize_short(ufile.stem, max_len=120)
        s_iri = _session_iri("harness", session_id)
        in_tok = 0
        out_tok = 0
        cache_r = 0
        cache_w = 0
        tot_tok = 0
        cost = 0.0
        events = 0
        try:
            with ufile.open("r", encoding="utf-8", errors="replace") as fh:
                for line in fh:
                    if not line.strip():
                        continue
                    try:
                        row = json.loads(line)
                        if not isinstance(row, dict):
                            rejected_rows += 1
                            continue
                        u = row.get("usage")
                        if not isinstance(u, dict):
                            continue
                        in_tok += int(u.get("input") or 0)
                        out_tok += int(u.get("output") or 0)
                        cache_r += int(u.get("cacheRead") or 0)
                        cache_w += int(u.get("cacheWrite") or 0)
                        tot_tok += int(u.get("totalTokens") or 0)
                        c_obj = u.get("cost")
                        if isinstance(c_obj, dict):
                            cost += float(c_obj.get("total") or 0.0)
                        elif isinstance(c_obj, (int, float)) and not isinstance(c_obj, bool):
                            cost += float(c_obj)
                        events += 1
                    except Exception:
                        rejected_rows += 1
                        continue
        except Exception:
            rejected_rows += 1
            continue
        if events == 0:
            continue
        conn.execute(
            """
            INSERT OR REPLACE INTO usage_rollups (
                session_iri, harness, session_id, input_tokens, output_tokens,
                cache_read_tokens, cache_write_tokens, total_tokens, cost_usd, events_count
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (s_iri, "harness", session_id, in_tok, out_tok, cache_r, cache_w, tot_tok, round(cost, 6), events),
        )
        count += 1
    return count, rejected_rows


def _index_antigravity(conn: sqlite3.Connection, antigravity_db: Path) -> tuple[int, int]:
    sess_count = 0
    edge_count = 0
    if not antigravity_db.is_file():
        return sess_count, edge_count

    src_conn: sqlite3.Connection | None = None
    try:
        src_conn = sqlite3.connect(sqlite_ro_uri(antigravity_db), uri=True)
        rows = src_conn.execute(
            """
            SELECT conversation_id, title, step_count, last_modified_time,
                   workspace_uris, status, agent_name, parent_conversation_id, nesting_depth
            FROM conversation_summaries
            """
        ).fetchall()
    except Exception:
        return sess_count, edge_count
    finally:
        if src_conn is not None:
            src_conn.close()

    for row in rows:
        cid, title, step_count, last_mod, ws, status, agent_name, parent_cid, depth = row
        clean_cid = _sanitize_short(cid, max_len=120)
        s_iri = _session_iri("antigravity", clean_cid)
        clean_parent = _sanitize_short(parent_cid, max_len=120) if parent_cid else None
        clean_agent = _sanitize_short(agent_name or "", max_len=96)
        clean_status = _sanitize_short(status or "", max_len=64)
        clean_mod = _sanitize_short(last_mod or "", max_len=64)
        conn.execute(
            """
            INSERT OR REPLACE INTO sessions (
                session_iri, harness, session_id, parent_session_id, title, cwd, model,
                status, depth, started_at, updated_at, message_count, tool_error_count
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                s_iri,
                "antigravity",
                clean_cid,
                clean_parent,
                _sanitize_short(title or clean_cid, max_len=120),
                _sanitize_short(ws or "", max_len=160),
                clean_agent,
                clean_status,
                int(depth or 0),
                clean_mod,
                clean_mod,
                int(step_count or 0),
                0,
            ),
        )
        sess_count += 1
        if clean_parent:
            p_iri = _session_iri("antigravity", clean_parent)
            e_iri = f"urn:sf:sf:delegation:antigravity_handoff:{_iri_slug(clean_parent)}:{_iri_slug(clean_cid)}"
            conn.execute(
                """
                INSERT OR REPLACE INTO delegation_edges (
                    edge_iri, edge_type, source_session_iri, target_session_iri,
                    child_name, model, status, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (e_iri, "antigravity_handoff", p_iri, s_iri, clean_agent, "", clean_status, clean_mod),
            )
            edge_count += 1

    return sess_count, edge_count


def _index_cortex(
    conn: sqlite3.Connection,
    cortex_home: Path,
    cortex_exec_calls: list[dict[str, Any]],
) -> tuple[int, int, int, int]:
    sess_count = 0
    edge_count = 0
    failure_count = 0
    rejected_rows = 0
    conv_dir = cortex_home / "conversations"
    if conv_dir.exists():
        for cfile in sorted(conv_dir.glob("*.json")):
            try:
                data = json.loads(cfile.read_text(encoding="utf-8", errors="replace"))
                if not isinstance(data, dict):
                    rejected_rows += 1
                    continue
            except Exception:
                rejected_rows += 1
                continue
            sid = _sanitize_short(data.get("session_id") or cfile.stem, max_len=120)
            s_iri = _session_iri("cortex", sid)
            cwd = _sanitize_short(data.get("working_directory") or "", max_len=160)
            created_at = _sanitize_short(data.get("created_at") or "", max_len=64)
            updated_at = _sanitize_short(data.get("last_updated") or created_at, max_len=64)
            title = _sanitize_short(data.get("title") or sid, max_len=120)
            hist_len = int(data.get("history_length") or 0)
            conn.execute(
                """
                INSERT OR REPLACE INTO sessions (
                    session_iri, harness, session_id, parent_session_id, title, cwd, model,
                    status, depth, started_at, updated_at, message_count, tool_error_count
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    s_iri,
                    "cortex",
                    sid,
                    None,
                    title,
                    cwd,
                    _sanitize_short(data.get("connection_name") or "cortex", max_len=64),
                    _sanitize_short(data.get("agent_mode") or "cli", max_len=64),
                    0,
                    created_at,
                    updated_at,
                    hist_len,
                    0,
                ),
            )
            sess_count += 1

            c_ts = _parse_iso_ts(created_at)
            for call in cortex_exec_calls:
                call_ts = _parse_iso_ts(call.get("timestamp"))
                same_cwd = bool(cwd and call.get("cwd") and (cwd.startswith(call["cwd"]) or call["cwd"].startswith(cwd)))
                close_time = c_ts is not None and call_ts is not None and abs(c_ts - call_ts) <= 300
                if same_cwd or close_time:
                    src_iri = str(call["source_session_iri"])
                    edge_iri = f"urn:sf:sf:delegation:cortex_exec:{_iri_slug(src_iri.split(':')[-1])}:{_iri_slug(sid)}"
                    conn.execute(
                        """
                        INSERT OR REPLACE INTO delegation_edges (
                            edge_iri, edge_type, source_session_iri, target_session_iri,
                            child_name, model, status, created_at
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                        """,
                        (edge_iri, "cortex_exec", src_iri, s_iri, "cortex-exec", "cortex", "stitched", created_at),
                    )
                    edge_count += 1
                    break

    err_log = cortex_home / "logs" / "coco_errors.log"
    if err_log.is_file():
        agg: dict[tuple[str, str, str], tuple[int, str]] = {}
        try:
            with err_log.open("r", encoding="utf-8", errors="replace") as fh:
                for line in fh:
                    if not line.strip():
                        continue
                    try:
                        row = json.loads(line)
                        if not isinstance(row, dict):
                            rejected_rows += 1
                            continue
                        raw_sid = row.get("session_id")
                        sid = _sanitize_short(raw_sid, max_len=120) if raw_sid else "coco_errors_log"
                        s_iri = (
                            "urn:sf:sf:session:cortex:coco_errors_log"
                            if sid == "coco_errors_log"
                            else _session_iri("cortex", sid)
                        )
                        raw_msg = str(row.get("msg") or "CortexError")
                        logger_name = str(row.get("logger") or "CortexError")
                        exc_cls, sig = _extract_cortex_error_signature(logger_name, raw_msg)
                        ts = _sanitize_short(row.get("ts") or "", max_len=64)
                        key = (s_iri, exc_cls, sig)
                        prev_cnt, prev_ts = agg.get(key, (0, ts))
                        agg[key] = (prev_cnt + 1, ts or prev_ts)
                    except Exception:
                        rejected_rows += 1
                        continue
        except Exception:
            rejected_rows += 1
        seen_coco_sessions: set[str] = set()
        for (s_iri, exc_cls, sig), (occ, ts) in agg.items():
            if s_iri not in seen_coco_sessions:
                seen_coco_sessions.add(s_iri)
                existing_sess = conn.execute(
                    "SELECT 1 FROM sessions WHERE session_iri = ? LIMIT 1",
                    (s_iri,),
                ).fetchone()
                if existing_sess is None:
                    syn_sid = "coco_errors_log" if s_iri.endswith(":coco_errors_log") else s_iri.rsplit(":", 1)[-1]
                    conn.execute(
                        """
                        INSERT OR IGNORE INTO sessions (
                            session_iri, harness, session_id, parent_session_id, title, cwd, model, status, started_at, updated_at
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                        """,
                        (s_iri, "cortex", syn_sid, None, "coco_errors.log", "", "cortex", "error_log", ts, ts),
                    )
                    sess_count += 1
            p_iri = f"urn:sf:sf:failure_pattern:cortex:{_iri_slug(exc_cls)}"
            conn.execute(
                """
                INSERT INTO failure_patterns (
                    pattern_iri, harness, session_iri, exception_class, signature, occurrences, observed_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (p_iri, "cortex", s_iri, exc_cls, sig, occ, ts),
            )
            failure_count += 1

    return sess_count, edge_count, failure_count, rejected_rows


def _index_copilot_sf(conn: sqlite3.Connection, runs_dir: Path) -> tuple[int, int, int]:
    sess_count = 0
    edge_count = 0
    rejected_rows = 0
    if not runs_dir.exists():
        return sess_count, edge_count, rejected_rows

    for run_dir in sorted(runs_dir.iterdir()):
        if not run_dir.is_dir():
            continue
        state_file = run_dir / "run-state.json"
        if not state_file.is_file():
            continue
        try:
            data = json.loads(state_file.read_text(encoding="utf-8", errors="replace"))
            if not isinstance(data, dict):
                rejected_rows += 1
                continue
        except Exception:
            rejected_rows += 1
            continue
        run_id = _sanitize_short(data.get("run_id") or run_dir.name, max_len=120)
        s_iri = _session_iri("copilot-sf", run_id)
        status = _sanitize_short(data.get("status") or "unknown", max_len=64)
        created_at = _sanitize_short(data.get("created_at") or "", max_len=64)
        updated_at = _sanitize_short(data.get("updated_at") or created_at, max_len=64)
        adapter = _sanitize_short(data.get("adapter") or "software-factory", max_len=64)
        phase = _sanitize_short(data.get("phase") or "", max_len=64)
        ev_dir = run_dir / "evidence"
        ev_count = len(list(ev_dir.glob("*.json"))) if ev_dir.exists() else 0

        conn.execute(
            """
            INSERT OR REPLACE INTO sessions (
                session_iri, harness, session_id, parent_session_id, title, cwd, model,
                status, depth, started_at, updated_at, message_count, tool_error_count
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                s_iri,
                "copilot-sf",
                run_id,
                None,
                _sanitize_short(f"{run_id} ({phase})" if phase else run_id, max_len=120),
                _sanitize_short(str(run_dir), max_len=160),
                adapter,
                status,
                0,
                created_at,
                updated_at,
                ev_count,
                0,
            ),
        )
        sess_count += 1

        handoffs = data.get("completed_handoffs")
        if isinstance(handoffs, list):
            for idx, h in enumerate(handoffs):
                raw_node = str(h) if not isinstance(h, dict) else str(h.get("node") or h.get("name") or f"node-{idx}")
                node_name = _sanitize_short(raw_node, max_len=96)
                target_iri = f"urn:sf:sf:factory_node:{_iri_slug(run_id)}:{_iri_slug(node_name)}"
                edge_iri = f"urn:sf:sf:delegation:factory_node:{_iri_slug(run_id)}:{idx}"
                conn.execute(
                    """
                    INSERT OR REPLACE INTO delegation_edges (
                        edge_iri, edge_type, source_session_iri, target_session_iri,
                        child_name, model, status, created_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (edge_iri, "factory_node", s_iri, target_iri, node_name, adapter, status, updated_at),
                )
                edge_count += 1

    return sess_count, edge_count, rejected_rows


def _populate_fts(
    conn: sqlite3.Connection,
    pr_events_by_sess: dict[str, list[str]],
) -> int:
    failures_by_sess: dict[str, list[str]] = {}
    for s_iri, exc_cls in conn.execute("SELECT session_iri, exception_class FROM failure_patterns"):
        if s_iri and exc_cls:
            failures_by_sess.setdefault(s_iri, []).append(exc_cls)

    rows = conn.execute(
        "SELECT session_iri, harness, title, cwd, model FROM sessions"
    ).fetchall()
    inserted = 0
    for s_iri, harness, title, cwd, model in rows:
        f_str = " ".join(sorted(set(failures_by_sess.get(s_iri, []))))
        p_str = " ".join(sorted(set(pr_events_by_sess.get(s_iri, []))))
        conn.execute(
            """
            INSERT INTO trajectories_fts (
                session_iri, harness, title, cwd, model, failure_classes, pr_events
            ) VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            (s_iri, harness or "", title or "", cwd or "", model or "", f_str, p_str),
        )
        inserted += 1
    return inserted


def run_index_trajectories(
    *,
    db_path: str | Path | None = None,
    harness_home: str | Path | None = None,
    antigravity_db: str | Path | None = None,
    cortex_home: str | Path | None = None,
    copilot_sf_runs: str | Path | None = None,
) -> dict[str, Any]:
    t0 = time.monotonic()
    p_home = resolve_harness_home(harness_home)
    target_db = Path(db_path).expanduser() if db_path else (p_home / "telemetry" / "trajectories.db")
    ag_db = Path(antigravity_db).expanduser() if antigravity_db else DEFAULT_ANTIGRAVITY_DB
    cx_home = Path(cortex_home).expanduser() if cortex_home else DEFAULT_CORTEX_HOME
    default_sf_home = Path(os.environ.get("SOFTWARE_FACTORY_HOME") or (HOME_DIR / ".copilot" / "software-factory")).expanduser()
    if not default_sf_home.is_dir() and (HOME_DIR / ".software-factory" / "runtime").is_dir():
        default_sf_home = HOME_DIR / ".software-factory" / "runtime"
    sf_runs = Path(copilot_sf_runs).expanduser() if copilot_sf_runs else (default_sf_home / "state" / "runs")

    tmp_path, conn = _create_private_temp_db(target_db)
    rejected_rows = 0
    try:
        cortex_exec_calls: list[dict[str, Any]] = []
        p_sess, p_fail, p_pr, p_rej, pr_map = _index_harness_sessions(conn, p_home, cortex_exec_calls)
        p_sub, p_edges, sub_rej = _index_harness_subagents(conn, p_home)
        p_usage, usage_rej = _index_harness_usage(conn, p_home)
        ag_sess, ag_edges = _index_antigravity(conn, ag_db)
        cx_sess, cx_edges, cx_fail, cx_rej = _index_cortex(conn, cx_home, cortex_exec_calls)
        sf_sess, sf_edges, sf_rej = _index_copilot_sf(conn, sf_runs)
        rejected_rows = p_rej + sub_rej + usage_rej + cx_rej + sf_rej
        fts_rows = _populate_fts(conn, pr_map)
        conn.commit()

        pii_findings = _verify_db_zero_pii(conn)
        if pii_findings > 0:
            raise ValueError(f"Trajectory DB failed zero-PII verification with {pii_findings} finding(s)")

        totals = {
            "sessions": conn.execute("SELECT COUNT(*) FROM sessions").fetchone()[0],
            "delegation_edges": conn.execute("SELECT COUNT(*) FROM delegation_edges").fetchone()[0],
            "failure_patterns": conn.execute("SELECT COUNT(*) FROM failure_patterns").fetchone()[0],
            "pr_convergence_events": conn.execute("SELECT COUNT(*) FROM pr_convergence_events").fetchone()[0],
            "usage_rollups": conn.execute("SELECT COUNT(*) FROM usage_rollups").fetchone()[0],
            "trajectories_fts": fts_rows,
        }
    except Exception:
        conn.close()
        if tmp_path.exists():
            tmp_path.unlink()
        raise
    else:
        conn.close()
        os.replace(tmp_path, target_db)
        os.chmod(target_db, 0o600)

    elapsed_ms = round((time.monotonic() - t0) * 1000.0, 1)
    return {
        "ok": True,
        "db_path": str(target_db),
        "elapsed_ms": elapsed_ms,
        "pii_findings": 0,
        "rejected_rows": rejected_rows,
        "counts": totals,
        "by_harness": {
            "harness_sessions": p_sess,
            "harness_subagents": p_sub,
            "harness_edges": p_edges,
            "harness_failures": p_fail,
            "harness_pr_events": p_pr,
            "harness_usage_rollups": p_usage,
            "antigravity_sessions": ag_sess,
            "antigravity_edges": ag_edges,
            "cortex_sessions": cx_sess,
            "cortex_edges": cx_edges,
            "cortex_failures": cx_fail,
            "copilot_sf_sessions": sf_sess,
            "copilot_sf_edges": sf_edges,
        },
    }


def run_query_trajectories(
    *,
    db_path: str | Path | None = None,
    query: str | None = None,
    harness: str | None = None,
    limit: int = 20,
) -> dict[str, Any]:
    target_db = Path(db_path).expanduser() if db_path else (resolve_harness_home() / "telemetry" / "trajectories.db")
    if not target_db.is_file():
        return {"ok": False, "error": f"Trajectories DB not found: {target_db}"}

    capped = max(1, min(limit, 100))
    conn = sqlite3.connect(sqlite_ro_uri(target_db), uri=True)
    conn.row_factory = sqlite3.Row
    try:
        if query:
            if harness:
                rows = conn.execute(
                    """
                    SELECT s.session_iri, s.harness, s.session_id, s.title, s.model,
                           s.status, s.updated_at, s.tool_error_count
                    FROM trajectories_fts f
                    JOIN sessions s ON s.session_iri = f.session_iri
                    WHERE trajectories_fts MATCH ? AND s.harness = ?
                    ORDER BY s.updated_at DESC
                    LIMIT ?
                    """,
                    (query, harness, capped),
                ).fetchall()
            else:
                rows = conn.execute(
                    """
                    SELECT s.session_iri, s.harness, s.session_id, s.title, s.model,
                           s.status, s.updated_at, s.tool_error_count
                    FROM trajectories_fts f
                    JOIN sessions s ON s.session_iri = f.session_iri
                    WHERE trajectories_fts MATCH ?
                    ORDER BY s.updated_at DESC
                    LIMIT ?
                    """,
                    (query, capped),
                ).fetchall()
        elif harness:
            rows = conn.execute(
                """
                SELECT session_iri, harness, session_id, title, model,
                       status, updated_at, tool_error_count
                FROM sessions
                WHERE harness = ?
                ORDER BY updated_at DESC
                LIMIT ?
                """,
                (harness, capped),
            ).fetchall()
        else:
            rows = conn.execute(
                """
                SELECT session_iri, harness, session_id, title, model,
                       status, updated_at, tool_error_count
                FROM sessions
                ORDER BY updated_at DESC
                LIMIT ?
                """,
                (capped,),
            ).fetchall()

        top_failures = []
        for r in conn.execute(
            """
            SELECT exception_class,
                   SUM(occurrences) AS total_occurrences,
                   COUNT(DISTINCT session_iri) AS distinct_sessions,
                   MAX(signature) AS sample_signature
            FROM failure_patterns
            GROUP BY exception_class
            ORDER BY total_occurrences DESC
            LIMIT 10
            """
        ).fetchall():
            row_dict = dict(r)
            sample_sig = str(row_dict.pop("sample_signature", "") or "")
            occ = int(row_dict.get("total_occurrences") or 0)
            dist = int(row_dict.get("distinct_sessions") or 0)
            row_dict["poteto_tier"] = classify_poteto_promotion(
                str(row_dict.get("exception_class") or ""),
                sample_message=sample_sig,
                occurrences=occ,
                distinct_sessions=dist,
            )
            top_failures.append(row_dict)
        results = [dict(r) for r in rows]
    finally:
        conn.close()

    promotion_recommendations = [
        {
            "exception_class": item["exception_class"],
            "total_occurrences": item["total_occurrences"],
            "distinct_sessions": item["distinct_sessions"],
            **item["poteto_tier"],
        }
        for item in top_failures
    ]

    return {
        "ok": True,
        "db_path": str(target_db),
        "match_count": len(results),
        "results": results,
        "top_failures": top_failures,
        "promotion_recommendations": promotion_recommendations,
        "promotion_hierarchy_order": list(POTETO_PROMOTION_HIERARCHY),
    }
