from __future__ import annotations

import json
import os
import posixpath
import re
import sqlite3
from collections import deque
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

DEFAULT_AGENT_GRAPHS_ENRICHED = Path.home() / ".software-factory/company/agent-graphs/artifacts/enriched/combined.json"
DEFAULT_AGENT_GRAPHS_BASE = Path.home() / ".software-factory/company/agent-graphs/artifacts/combined.json"
DEFAULT_CBM_CACHE_DIR = Path.home() / ".cache/codebase-memory-mcp-mac-v0.11.0"
DEFAULT_SNOWFLAKE_LINEAGE_DB = Path.home() / ".local/share/snowflake-lineage-mcp/lineage.db"
DEFAULT_REPOS_DIR = Path.home() / "codebase-memory-repos"
DEFAULT_AGENT_BRAIN_DB = Path.home() / ".software-factory/company/agent-brain/state/brain.db"
DEFAULT_AGENT_BRAIN_CONTEXT_DIR = Path.home() / ".software-factory/company/agent-brain/context/enterprise"
DEFAULT_SF_WIKI_INDEX = Path.home() / ".copilot/software-factory/state/memory/index/documents.json"
DEFAULT_SF_WIKI_ROOT = Path.home() / ".copilot/software-factory/wiki"


def _sqlite_ro_uri(path: str | Path) -> str:
    return f"{Path(path).expanduser().resolve().as_uri()}?mode=ro"

STOP_TOKENS = {
    "src", "app", "pkg", "lib", "bin", "cmd", "api", "service", "services", "module", "modules",
    "test", "tests", "spec", "main", "index", "init", "util", "utils", "common", "config",
    "yaml", "yml", "json", "tf", "py", "ts", "js", "go", "md", "txt", "sh", "sql",
    "org", "platform", "backend", "microservice", "resource", "data", "infra", "helm", "chart",
    "template", "templates", "workflow", "workflows", "skill", "skills", "agent", "agents",
    "prod", "dev", "stage", "staging", "nonprod", "default", "local", "repo", "repository",
}

SCAN_EXTENSIONS = {".tf", ".tfvars", ".yaml", ".yml", ".sql", ".json", ".toml", ".py", ".ts", ".js", ".go"}
SKIP_DIRS = {".git", ".venv", "venv", "node_modules", "__pycache__", "dist", "build", ".terraform", ".mypy_cache", ".pytest_cache"}
SNOWFLAKE_FQ_RE = re.compile(r"\b([A-Z][A-Z0-9_]{2,}\.[A-Z][A-Z0-9_]{1,}\.[A-Z][A-Z0-9_]{1,})\b")
OBSERVE_RE = re.compile(r"\b(telemetry\.example\.com|OBSERVE_[A-Z0-9_]+|dataset/[0-9]+)\b")
TERRAFORM_RES_RE = re.compile(r'resource\s+"([a-zA-Z0-9_]+)"\s+"([a-zA-Z0-9_-]+)"')
HELM_RELEASE_RE = re.compile(r"^(?:name|releaseName):\s*([a-zA-Z0-9_.-]+)", re.MULTILINE)
MD_LINK_RE = re.compile(r"\[([^\]]+)\]\(([^)]+)\)")
HEADING_RE = re.compile(r"^#\s+(.+)$", re.MULTILINE)
REPO_SLUG_RE = re.compile(r"\b([A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+)\b")

EPISTEMIC_KINDS = {"risk_record", "verification_blocker", "observability_contract"}
EXCLUDED_STATUSES = {"excluded", "archived", "quarantined"}
ENV_ALIASES = {
    "prod": "prod",
    "production": "prod",
    "prd": "prod",
    "preprod": "preprod",
    "pre-prod": "preprod",
    "pre_prod": "preprod",
    "stage": "stage",
    "staging": "stage",
    "stg": "stage",
    "dev": "dev",
    "development": "dev",
}


def _normalize_env_tokens(raw_value: Any) -> set[str]:
    if not raw_value:
        return set()
    cleaned = str(raw_value).strip().lower()
    if not cleaned:
        return set()
    if cleaned in ENV_ALIASES:
        return {ENV_ALIASES[cleaned]}
    tokens: set[str] = set()
    for part in re.split(r"[^a-z0-9_-]+", cleaned):
        if not part:
            continue
        if part in ENV_ALIASES:
            tokens.add(ENV_ALIASES[part])
            continue
        for sub in re.split(r"[-_]+", part):
            if sub in ENV_ALIASES:
                tokens.add(ENV_ALIASES[sub])
            elif sub:
                tokens.add(sub)
    return tokens


def _matches_environment(requested_env: str, *candidate_values: Any) -> bool:
    req_tokens = _normalize_env_tokens(requested_env)
    if not req_tokens:
        return True
    candidate_tokens: set[str] = set()
    for value in candidate_values:
        candidate_tokens.update(_normalize_env_tokens(value))
    return bool(req_tokens & candidate_tokens)


def _iso_mtime(path: Path) -> str | None:
    if not path.exists():
        return None
    return datetime.fromtimestamp(path.stat().st_mtime, tz=timezone.utc).isoformat()


def _tokenize(text: str) -> set[str]:
    raw = re.split(r"[^a-zA-Z0-9]+", text.lower())
    return {t for t in raw if len(t) >= 3 and t not in STOP_TOKENS}


def _slug(value: str) -> str:
    cleaned = re.sub(r"[^a-zA-Z0-9._:/-]+", "-", value.strip().lower()).strip("-")
    return cleaned or "unknown"


def _ontology_iri(source_graph: str, kind: str, identifier: str) -> str:
    slug_id = _slug(identifier)
    if source_graph == "agent_brain":
        domain = "epistemic" if kind in EPISTEMIC_KINDS else "infra"
        return f"urn:sf:{domain}:{_slug(kind)}:{slug_id}"
    if source_graph == "sf_wiki":
        return f"urn:sf:epistemic:wiki:{slug_id}"
    if source_graph == "snowflake_lineage":
        return f"urn:sf:data:snowflake:{slug_id}"
    if source_graph == "codebase_memory":
        return f"urn:sf:code:cbm:{slug_id}"
    return f"urn:sf:infra:{_slug(kind or 'entity')}:{slug_id}"


def _parse_frontmatter(text: str) -> tuple[dict[str, str], str]:
    if not text.startswith("---"):
        return {}, text
    parts = text.split("---", 2)
    if len(parts) < 3:
        return {}, text
    meta: dict[str, str] = {}
    for line in parts[1].splitlines():
        if ":" not in line:
            continue
        k, v = line.split(":", 1)
        k = k.strip()
        v = v.strip().strip('"').strip("'")
        if k:
            meta[k] = v
    return meta, parts[2]


def _repo_from_node_id(node_id: str, node: dict[str, Any]) -> str | None:
    parts = node_id.split(":")
    if len(parts) >= 2 and parts[0] in {
        "service", "api", "infra", "data", "module", "helm", "k8s", "agent",
        "skill", "prompt", "script", "workflow", "ci_job", "ci_step", "cbm",
    }:
        return parts[1]
    ev = node.get("evidence") or []
    if ev and isinstance(ev[0], dict):
        src = ev[0].get("source", "")
        if "/repos/" in src:
            tail = src.split("/repos/", 1)[1]
            return tail.split("/", 1)[0]
    return None


class UnifiedGraphIndex:
    def __init__(
        self,
        agent_graphs_enriched: Path = DEFAULT_AGENT_GRAPHS_ENRICHED,
        agent_graphs_base: Path = DEFAULT_AGENT_GRAPHS_BASE,
        cbm_cache_dir: Path = DEFAULT_CBM_CACHE_DIR,
        snowflake_db: Path = DEFAULT_SNOWFLAKE_LINEAGE_DB,
        repos_dir: Path = DEFAULT_REPOS_DIR,
        agent_brain_db: Path = DEFAULT_AGENT_BRAIN_DB,
        agent_brain_context_dir: Path = DEFAULT_AGENT_BRAIN_CONTEXT_DIR,
        sf_wiki_index: Path = DEFAULT_SF_WIKI_INDEX,
        sf_wiki_root: Path = DEFAULT_SF_WIKI_ROOT,
    ) -> None:
        self.agent_graphs_enriched = agent_graphs_enriched
        self.agent_graphs_base = agent_graphs_base
        self.cbm_cache_dir = cbm_cache_dir
        self.snowflake_db = snowflake_db
        self.repos_dir = repos_dir
        self.agent_brain_db = agent_brain_db
        self.agent_brain_context_dir = agent_brain_context_dir
        self.sf_wiki_index = sf_wiki_index
        self.sf_wiki_root = sf_wiki_root

        self._ag_path: Path | None = None
        self._ag_mtime: float | None = None
        self._ag_nodes: dict[str, dict[str, Any]] = {}
        self._ag_edges: list[dict[str, Any]] = []
        self._ag_adj_out: dict[str, list[dict[str, Any]]] = {}
        self._ag_adj_in: dict[str, list[dict[str, Any]]] = {}
        self._ag_repo_nodes: dict[str, list[str]] = {}

        self._cbm_projects: dict[str, dict[str, Any]] = {}
        self._cbm_loaded_mtime: float | None = None

        self._sf_mtime: float | None = None
        self._sf_nodes: dict[str, dict[str, Any]] = {}
        self._sf_edges: list[dict[str, Any]] = []
        self._sf_adj_out: dict[str, list[dict[str, Any]]] = {}
        self._sf_adj_in: dict[str, list[dict[str, Any]]] = {}
        self._sf_tables_found: list[str] = []

        self._ab_fingerprint: tuple[float | None, tuple[tuple[str, float], ...]] | None = None
        self._ab_nodes: dict[str, dict[str, Any]] = {}
        self._ab_edges: list[dict[str, Any]] = []
        self._ab_adj_out: dict[str, list[dict[str, Any]]] = {}
        self._ab_adj_in: dict[str, list[dict[str, Any]]] = {}
        self._ab_claims: dict[str, dict[str, Any]] = {}
        self._ab_conflicts: dict[str, dict[str, Any]] = {}
        self._ab_node_claims: dict[str, list[str]] = {}
        self._ab_node_conflicts: dict[str, list[str]] = {}
        self._ab_updated_at: str | None = None

        self._wiki_fingerprint: tuple[float | None, int, float | None, int] | None = None
        self._wiki_docs: dict[str, dict[str, Any]] = {}
        self._wiki_links: list[dict[str, Any]] = []
        self._wiki_adj_out: dict[str, list[dict[str, Any]]] = {}
        self._wiki_adj_in: dict[str, list[dict[str, Any]]] = {}
        self._wiki_repo_links: list[dict[str, Any]] = []
        self._wiki_repo_to_docs: dict[str, list[str]] = {}
        self._wiki_updated_at: str | None = None

        self._repo_refs_cache: dict[str, dict[str, Any]] = {}
        self._repo_list_loaded: bool = False

    def _active_ag_path(self) -> Path | None:
        if self.agent_graphs_enriched.exists():
            return self.agent_graphs_enriched
        if self.agent_graphs_base.exists():
            return self.agent_graphs_base
        return None

    def ensure_agent_graphs(self) -> None:
        path = self._active_ag_path()
        if path is None:
            self._ag_path = None
            self._ag_mtime = None
            self._ag_nodes = {}
            self._ag_edges = []
            self._ag_adj_out = {}
            self._ag_adj_in = {}
            self._ag_repo_nodes = {}
            return
        mtime = path.stat().st_mtime
        if self._ag_path == path and self._ag_mtime == mtime:
            return
        data = json.loads(path.read_text(encoding="utf-8"))
        nodes_map: dict[str, dict[str, Any]] = {}
        repo_nodes: dict[str, list[str]] = {}
        for n in data.get("nodes", []):
            nid = n.get("id")
            if not nid:
                continue
            nodes_map[nid] = n
            repo = _repo_from_node_id(nid, n)
            if repo:
                repo_nodes.setdefault(repo, []).append(nid)
        edges = data.get("edges", [])
        adj_out: dict[str, list[dict[str, Any]]] = {}
        adj_in: dict[str, list[dict[str, Any]]] = {}
        for e in edges:
            src = e.get("source")
            tgt = e.get("target")
            if src and tgt:
                adj_out.setdefault(src, []).append(e)
                adj_in.setdefault(tgt, []).append(e)
        self._ag_path = path
        self._ag_mtime = mtime
        self._ag_nodes = nodes_map
        self._ag_edges = edges
        self._ag_adj_out = adj_out
        self._ag_adj_in = adj_in
        self._ag_repo_nodes = repo_nodes

    def ensure_cbm_catalog(self) -> None:
        if not self.cbm_cache_dir.exists():
            self._cbm_projects = {}
            return
        dir_mtime = self.cbm_cache_dir.stat().st_mtime
        if self._cbm_loaded_mtime == dir_mtime and self._cbm_projects:
            return
        projects: dict[str, dict[str, Any]] = {}
        for db_path in sorted(self.cbm_cache_dir.glob("*.db")):
            if db_path.name == "_config.db":
                continue
            try:
                conn = sqlite3.connect(_sqlite_ro_uri(db_path), uri=True)
                row = conn.execute("SELECT name, indexed_at, root_path FROM projects LIMIT 1").fetchone()
                node_count = conn.execute("SELECT COUNT(*) FROM nodes").fetchone()[0]
                edge_count = conn.execute("SELECT COUNT(*) FROM edges").fetchone()[0]
                conn.close()
            except sqlite3.Error:
                continue
            if not row:
                continue
            proj_name, indexed_at, root_path = row
            repo_name = Path(root_path).name if root_path else db_path.stem
            projects[proj_name] = {
                "project": proj_name,
                "repo": repo_name,
                "root_path": root_path,
                "indexed_at": indexed_at,
                "db_path": str(db_path),
                "node_count": int(node_count),
                "edge_count": int(edge_count),
            }
        self._cbm_projects = projects
        self._cbm_loaded_mtime = dir_mtime

    def _query_cbm_symbols(self, query: str, limit: int = 20, repo_filter: str | None = None) -> list[dict[str, Any]]:
        self.ensure_cbm_catalog()
        q_lower = query.lower()
        like_pat = f"%{q_lower}%"
        results: list[dict[str, Any]] = []
        target_projects = list(self._cbm_projects.values())
        if repo_filter:
            rf = repo_filter.lower()
            target_projects = [
                p for p in target_projects
                if rf == p["repo"].lower() or rf in p["repo"].lower() or rf in p["project"].lower()
            ]
        else:
            prioritized = [p for p in target_projects if q_lower in p["repo"].lower()]
            others = [p for p in target_projects if q_lower not in p["repo"].lower()]
            target_projects = prioritized + others

        per_db_limit = max(3, min(limit, 10))
        for proj in target_projects:
            if len(results) >= limit:
                break
            try:
                conn = sqlite3.connect(_sqlite_ro_uri(proj["db_path"]), uri=True)
                rows = conn.execute(
                    """
                    SELECT label, name, qualified_name, file_path, start_line, end_line
                    FROM nodes
                    WHERE lower(name) LIKE ? OR lower(qualified_name) LIKE ? OR lower(file_path) LIKE ?
                    ORDER BY CASE WHEN lower(name) = ? THEN 0 WHEN lower(name) LIKE ? THEN 1 ELSE 2 END, length(name)
                    LIMIT ?
                    """,
                    (like_pat, like_pat, like_pat, q_lower, f"{q_lower}%", per_db_limit),
                ).fetchall()
                conn.close()
            except sqlite3.Error:
                continue
            for label, name, qname, fpath, sline, eline in rows:
                cid = f"cbm:{proj['repo']}:{qname}"
                results.append(
                    {
                        "canonical_id": cid,
                        "ontology_iri": _ontology_iri("codebase_memory", label, f"{proj['repo']}/{qname}"),
                        "epistemic_state": "observed",
                        "source_graph": "codebase_memory",
                        "type": label,
                        "name": name,
                        "qualified_name": qname,
                        "repo": proj["repo"],
                        "project": proj["project"],
                        "file_path": fpath,
                        "start_line": sline,
                        "end_line": eline,
                        "evidence": {
                            "kind": "direct",
                            "db_path": proj["db_path"],
                            "file_path": fpath,
                            "line": sline,
                        },
                    }
                )
                if len(results) >= limit:
                    break
        return results

    def ensure_snowflake_lineage(self) -> None:
        if not self.snowflake_db.exists():
            self._sf_mtime = None
            self._sf_nodes = {}
            self._sf_edges = []
            self._sf_adj_out = {}
            self._sf_adj_in = {}
            self._sf_tables_found = []
            return
        mtime = self.snowflake_db.stat().st_mtime
        if self._sf_mtime == mtime:
            return
        nodes: dict[str, dict[str, Any]] = {}
        edges: list[dict[str, Any]] = []
        adj_out: dict[str, list[dict[str, Any]]] = {}
        adj_in: dict[str, list[dict[str, Any]]] = {}
        tables_found: list[str] = []
        try:
            conn = sqlite3.connect(_sqlite_ro_uri(self.snowflake_db), uri=True)
            conn.row_factory = sqlite3.Row
            tables_found = [
                r[0]
                for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()
            ]
            node_table = next((t for t in ("objects", "nodes", "entities", "lineage_nodes") if t in tables_found), None)
            edge_table = next((t for t in ("edges", "lineage_edges", "dependencies", "lineage") if t in tables_found), None)
            if node_table:
                for row in conn.execute(f'SELECT * FROM "{node_table}"').fetchall():
                    d = dict(row)
                    fqn = (
                        d.get("fqn")
                        or d.get("full_name")
                        or d.get("object_name")
                        or d.get("id")
                        or d.get("name")
                    )
                    if not fqn:
                        parts = [d.get("database_name"), d.get("schema_name"), d.get("table_name") or d.get("name")]
                        fqn = ".".join([str(p) for p in parts if p])
                    if not fqn:
                        continue
                    key = str(fqn).upper()
                    nodes[key] = {
                        "id": f"snowflake:{key}",
                        "fqn": key,
                        "name": str(d.get("name") or key.split(".")[-1]),
                        "type": str(d.get("object_type") or d.get("type") or d.get("kind") or "snowflake_object"),
                        "properties": d,
                    }
            if edge_table:
                for row in conn.execute(f'SELECT * FROM "{edge_table}"').fetchall():
                    d = dict(row)
                    src = (
                        d.get("src_fqn")
                        or d.get("source_fqn")
                        or d.get("upstream_fqn")
                        or d.get("source")
                        or d.get("source_id")
                        or d.get("upstream")
                    )
                    tgt = (
                        d.get("dst_fqn")
                        or d.get("target_fqn")
                        or d.get("downstream_fqn")
                        or d.get("target")
                        or d.get("target_id")
                        or d.get("downstream")
                    )
                    if not src or not tgt:
                        continue
                    src_k = str(src).upper()
                    tgt_k = str(tgt).upper()
                    for k in (src_k, tgt_k):
                        if k not in nodes:
                            nodes[k] = {
                                "id": f"snowflake:{k}",
                                "fqn": k,
                                "name": k.split(".")[-1],
                                "type": "snowflake_object",
                                "properties": {},
                            }
                    edge = {
                        "source": f"snowflake:{src_k}",
                        "target": f"snowflake:{tgt_k}",
                        "source_fqn": src_k,
                        "target_fqn": tgt_k,
                        "type": str(d.get("edge_type") or d.get("relation") or d.get("type") or "flows_to"),
                        "properties": d,
                    }
                    edges.append(edge)
                    adj_out.setdefault(src_k, []).append(edge)
                    adj_in.setdefault(tgt_k, []).append(edge)
            conn.close()
        except sqlite3.Error:
            pass
        self._sf_mtime = mtime
        self._sf_nodes = nodes
        self._sf_edges = edges
        self._sf_adj_out = adj_out
        self._sf_adj_in = adj_in
        self._sf_tables_found = tables_found

    def ensure_agent_brain(self) -> None:
        db_mtime = self.agent_brain_db.stat().st_mtime if self.agent_brain_db.exists() else None
        json_files = sorted(self.agent_brain_context_dir.glob("*.json")) if self.agent_brain_context_dir.exists() else []
        json_sig = tuple((p.name, p.stat().st_mtime) for p in json_files)
        fingerprint = (db_mtime, json_sig)
        if self._ab_fingerprint == fingerprint:
            return

        payloads: list[tuple[str, dict[str, Any]]] = []
        seen_context_ids: set[str] = set()

        db_loaded = False
        if self.agent_brain_db.exists():
            try:
                conn = sqlite3.connect(_sqlite_ro_uri(self.agent_brain_db), uri=True)
                col_names = {row[1] for row in conn.execute("PRAGMA table_info(context_documents)").fetchall()}
                if "status" in col_names:
                    rows = conn.execute(
                        "SELECT context_id, payload_json, retrievable, status FROM context_documents"
                    ).fetchall()
                else:
                    rows = [
                        (cid, pj, ret, None)
                        for cid, pj, ret in conn.execute(
                            "SELECT context_id, payload_json, retrievable FROM context_documents"
                        ).fetchall()
                    ]
                conn.close()
                db_loaded = True
                for ctx_id, raw_json, retrievable, row_status in rows:
                    if retrievable == 0 or retrievable is False:
                        continue
                    if str(row_status or "").strip().lower() in EXCLUDED_STATUSES:
                        continue
                    try:
                        parsed = json.loads(raw_json)
                    except (TypeError, json.JSONDecodeError):
                        continue
                    if parsed.get("retrievable") is False or parsed.get("retrievable") == 0:
                        continue
                    if str(parsed.get("status") or "").strip().lower() in EXCLUDED_STATUSES:
                        continue
                    cid = str(ctx_id or parsed.get("context_id") or "")
                    if cid and cid not in seen_context_ids:
                        seen_context_ids.add(cid)
                        payloads.append((f"brain.db:{cid}", parsed))
            except sqlite3.Error:
                db_loaded = False

        if not db_loaded:
            for p in json_files:
                try:
                    parsed = json.loads(p.read_text(encoding="utf-8"))
                except (OSError, json.JSONDecodeError):
                    continue
                if parsed.get("retrievable") is False or parsed.get("retrievable") == 0:
                    continue
                if str(parsed.get("status") or "").strip().lower() in EXCLUDED_STATUSES:
                    continue
                cid = str(parsed.get("context_id") or p.stem)
                if cid in seen_context_ids:
                    continue
                seen_context_ids.add(cid)
                payloads.append((str(p), parsed))

        nodes: dict[str, dict[str, Any]] = {}
        edges: list[dict[str, Any]] = []
        adj_out: dict[str, list[dict[str, Any]]] = {}
        adj_in: dict[str, list[dict[str, Any]]] = {}
        claims: dict[str, dict[str, Any]] = {}
        conflicts: dict[str, dict[str, Any]] = {}
        node_claims: dict[str, list[str]] = {}
        node_conflicts: dict[str, list[str]] = {}

        for source_label, doc in payloads:
            context_id = str(doc.get("context_id") or "")
            doc_dep_env = doc.get("deployment_environment")
            doc_sf_env = doc.get("snowflake_environment")
            for raw_n in doc.get("nodes", []):
                nid = str(raw_n.get("node_id") or raw_n.get("id") or "").strip()
                if not nid:
                    continue
                kind = str(raw_n.get("kind") or "entity")
                cid = f"brain:{nid}"
                nodes[nid] = {
                    "canonical_id": cid,
                    "node_id": nid,
                    "ontology_iri": _ontology_iri("agent_brain", kind, nid),
                    "kind": kind,
                    "name": str(raw_n.get("name") or nid),
                    "identity": str(raw_n.get("identity") or ""),
                    "classification": raw_n.get("classification") or doc.get("classification"),
                    "deployment_environment": raw_n.get("deployment_environment") or doc_dep_env,
                    "snowflake_environment": raw_n.get("snowflake_environment") or doc_sf_env,
                    "raw_environment_label": raw_n.get("raw_environment_label"),
                    "properties": raw_n.get("properties") or {},
                    "source_refs": raw_n.get("source_refs") or [],
                    "context_id": context_id,
                    "source": source_label,
                    "epistemic_state": "observed",
                }

            for raw_e in doc.get("edges", []):
                src = str(raw_e.get("from_node") or raw_e.get("source") or "").strip()
                tgt = str(raw_e.get("to_node") or raw_e.get("target") or "").strip()
                if not src or not tgt:
                    continue
                edge = {
                    "edge_id": str(raw_e.get("edge_id") or f"{src}->{tgt}"),
                    "from_node": src,
                    "to_node": tgt,
                    "source": f"brain:{src}",
                    "target": f"brain:{tgt}",
                    "relation": str(raw_e.get("relation") or "related"),
                    "state": str(raw_e.get("state") or "observed"),
                    "confidence": str(raw_e.get("confidence") or "medium"),
                    "source_refs": raw_e.get("source_refs") or [],
                    "context_id": context_id,
                }
                edges.append(edge)
                adj_out.setdefault(src, []).append(edge)
                adj_in.setdefault(tgt, []).append(edge)

            for raw_c in doc.get("claims", []):
                claim_id = str(raw_c.get("claim_id") or "").strip()
                if not claim_id:
                    continue
                subj = str(raw_c.get("subject") or "").strip()
                claim = {
                    "claim_id": claim_id,
                    "ontology_iri": _ontology_iri("agent_brain", "claim", claim_id),
                    "subject": subj,
                    "predicate": str(raw_c.get("predicate") or ""),
                    "object": str(raw_c.get("object") or ""),
                    "state": str(raw_c.get("state") or "observed"),
                    "confidence": str(raw_c.get("confidence") or "medium"),
                    "source_refs": raw_c.get("source_refs") or [],
                    "conflict_set": raw_c.get("conflict_set") or [],
                    "context_id": context_id,
                    "deployment_environment": doc_dep_env,
                    "snowflake_environment": doc_sf_env,
                }
                claims[claim_id] = claim
                if subj:
                    node_claims.setdefault(subj, []).append(claim_id)

            for raw_cf in doc.get("conflicts", []):
                cf_id = str(raw_cf.get("conflict_id") or "").strip()
                if not cf_id:
                    continue
                claim_ids = [str(c) for c in (raw_cf.get("claim_ids") or [])]
                conflict = {
                    "conflict_id": cf_id,
                    "ontology_iri": _ontology_iri("agent_brain", "conflict", cf_id),
                    "title": str(raw_cf.get("title") or cf_id),
                    "claim_ids": claim_ids,
                    "status": str(raw_cf.get("status") or "unresolved"),
                    "severity": str(raw_cf.get("severity") or "medium"),
                    "notes": str(raw_cf.get("notes") or ""),
                    "source_refs": raw_cf.get("source_refs") or [],
                    "context_id": context_id,
                    "deployment_environment": doc_dep_env,
                    "snowflake_environment": doc_sf_env,
                }
                conflicts[cf_id] = conflict

        for cf_id, cf in conflicts.items():
            linked_subjects: set[str] = set()
            for cid in cf["claim_ids"]:
                cl = claims.get(cid)
                if cl and cl.get("subject"):
                    linked_subjects.add(cl["subject"])
            for subj in linked_subjects:
                node_conflicts.setdefault(subj, []).append(cf_id)

        for nid, node in nodes.items():
            states = {claims[cid]["state"] for cid in node_claims.get(nid, []) if cid in claims}
            for e in adj_out.get(nid, []) + adj_in.get(nid, []):
                states.add(e["state"])
            if node_conflicts.get(nid) or "unresolved" in states:
                node["epistemic_state"] = "unresolved"
            elif "observed" in states:
                node["epistemic_state"] = "observed"
            elif "intended" in states:
                node["epistemic_state"] = "intended"
            elif "planned" in states:
                node["epistemic_state"] = "planned"
            elif "historical" in states:
                node["epistemic_state"] = "historical"

        mtimes = [m for m in [db_mtime] + [m for _, m in json_sig] if m is not None]
        self._ab_updated_at = datetime.fromtimestamp(max(mtimes), tz=timezone.utc).isoformat() if mtimes else None
        self._ab_fingerprint = fingerprint
        self._ab_nodes = nodes
        self._ab_edges = edges
        self._ab_adj_out = adj_out
        self._ab_adj_in = adj_in
        self._ab_claims = claims
        self._ab_conflicts = conflicts
        self._ab_node_claims = node_claims
        self._ab_node_conflicts = node_conflicts

    def ensure_sf_wiki(self) -> None:
        idx_exists = self.sf_wiki_index.exists()
        idx_mtime = self.sf_wiki_index.stat().st_mtime if idx_exists else None

        indexed_meta: dict[str, dict[str, Any]] = {}
        if idx_exists:
            try:
                raw_idx = json.loads(self.sf_wiki_index.read_text(encoding="utf-8"))
                for doc in raw_idx.get("documents", []):
                    rel_path = str(doc.get("path") or "")
                    if rel_path.startswith("wiki/"):
                        rel_path = rel_path[len("wiki/"):]
                    if rel_path:
                        indexed_meta[rel_path] = doc
            except (OSError, json.JSONDecodeError):
                indexed_meta = {}

        if idx_exists:
            md_files = sorted(
                self.sf_wiki_root / rel_path
                for rel_path in indexed_meta
                if (self.sf_wiki_root / rel_path).is_file()
            )
        else:
            md_files = []

        max_md_mtime = max((p.stat().st_mtime for p in md_files), default=None)
        known_repo_count = len(self._ag_repo_nodes) + len(self._cbm_projects)
        fingerprint = (idx_mtime, len(md_files), max_md_mtime, known_repo_count)
        if self._wiki_fingerprint == fingerprint:
            return

        known_repos: dict[str, str] = {}
        for r in self._ag_repo_nodes:
            known_repos[r.lower()] = r
        for proj in self._cbm_projects.values():
            known_repos[proj["repo"].lower()] = proj["repo"]

        docs: dict[str, dict[str, Any]] = {}
        raw_links_by_doc: dict[str, list[tuple[str, str]]] = {}

        for wf in md_files:
            rel_posix = wf.relative_to(self.sf_wiki_root).as_posix()
            try:
                text = wf.read_text(encoding="utf-8", errors="ignore")
            except OSError:
                continue
            fm, body = _parse_frontmatter(text)
            status = fm.get("status", "active").lower()
            if status == "template" or wf.name.upper() == "TEMPLATE.MD":
                continue
            m_head = HEADING_RE.search(body)
            title = m_head.group(1).strip() if m_head else wf.stem
            excerpt = re.sub(r"\s+", " ", body.strip())[:320]
            idx_row = indexed_meta.get(rel_posix, {})
            cid = f"wiki:{rel_posix}"
            docs[rel_posix] = {
                "canonical_id": cid,
                "ontology_iri": _ontology_iri("sf_wiki", fm.get("type", "document"), rel_posix),
                "rel_path": rel_posix,
                "file_path": str(wf),
                "title": title,
                "doc_type": fm.get("type", "document"),
                "status": status,
                "updated": fm.get("updated") or _iso_mtime(wf),
                "source": fm.get("source") or idx_row.get("provenance_source"),
                "repository": fm.get("repository", ""),
                "cbm_target": fm.get("cbm_target", ""),
                "indexed_in_memory": rel_posix in indexed_meta,
                "excerpt": excerpt,
                "epistemic_state": "observed" if status == "active" else status,
                "body_lower": text.lower(),
            }
            raw_links_by_doc[rel_posix] = MD_LINK_RE.findall(body)

        wiki_links: list[dict[str, Any]] = []
        adj_out: dict[str, list[dict[str, Any]]] = {}
        adj_in: dict[str, list[dict[str, Any]]] = {}
        repo_links: list[dict[str, Any]] = []
        repo_to_docs: dict[str, list[str]] = {}
        seen_wiki_edges: set[tuple[str, str]] = set()
        seen_repo_edges: set[tuple[str, str]] = set()

        for rel_posix, doc in docs.items():
            parent_dir = posixpath.dirname(rel_posix)
            for label, target in raw_links_by_doc.get(rel_posix, []):
                clean_target = target.split("#", 1)[0].strip()
                if not clean_target.endswith(".md") or "://" in clean_target:
                    continue
                resolved = posixpath.normpath(posixpath.join(parent_dir, clean_target))
                if resolved not in docs or resolved == rel_posix:
                    continue
                ek = (rel_posix, resolved)
                if ek in seen_wiki_edges:
                    continue
                seen_wiki_edges.add(ek)
                edge = {
                    "source": doc["canonical_id"],
                    "target": docs[resolved]["canonical_id"],
                    "source_rel": rel_posix,
                    "target_rel": resolved,
                    "relation": "WIKI_LINKS_TO",
                    "label": label.strip(),
                }
                wiki_links.append(edge)
                adj_out.setdefault(rel_posix, []).append(edge)
                adj_in.setdefault(resolved, []).append(edge)

            matched_repos: set[str] = set()
            fm_repo = doc["repository"].strip()
            if fm_repo:
                short = fm_repo.split("/", 1)[-1]
                matched_repos.add(known_repos.get(short.lower(), short))
            cbm_target = doc["cbm_target"].strip()
            if cbm_target:
                for rk, rv in known_repos.items():
                    if cbm_target.lower() in rk:
                        matched_repos.add(rv)
            for slug_match in REPO_SLUG_RE.findall(doc["body_lower"].upper()):
                canon = known_repos.get(slug_match.lower())
                if canon:
                    matched_repos.add(canon)
            for rk, rv in known_repos.items():
                if len(rk) >= 6 and rk in doc["body_lower"]:
                    matched_repos.add(rv)

            for repo in sorted(matched_repos):
                rek = (rel_posix, repo)
                if rek in seen_repo_edges:
                    continue
                seen_repo_edges.add(rek)
                redge = {
                    "source": doc["canonical_id"],
                    "target": f"service:{repo}",
                    "source_rel": rel_posix,
                    "repo": repo,
                    "relation": "DESCRIBES_REPO",
                }
                repo_links.append(redge)
                repo_to_docs.setdefault(repo, []).append(rel_posix)

        for doc in docs.values():
            doc.pop("body_lower", None)

        mtimes = [m for m in (idx_mtime, max_md_mtime) if m is not None]
        self._wiki_updated_at = datetime.fromtimestamp(max(mtimes), tz=timezone.utc).isoformat() if mtimes else None
        self._wiki_fingerprint = fingerprint
        self._wiki_docs = docs
        self._wiki_links = wiki_links
        self._wiki_adj_out = adj_out
        self._wiki_adj_in = adj_in
        self._wiki_repo_links = repo_links
        self._wiki_repo_to_docs = repo_to_docs

    def scan_repo_metadata(self, repo_name: str) -> dict[str, Any]:
        if repo_name in self._repo_refs_cache:
            return self._repo_refs_cache[repo_name]
        repo_dir = self.repos_dir / repo_name
        if not repo_dir.is_dir():
            return {"exists": False}
        tf_resources: set[str] = set()
        helm_releases: set[str] = set()
        snowflake_refs: set[str] = set()
        observe_refs: set[str] = set()
        file_count = 0
        for root, dirs, files in os.walk(repo_dir):
            dirs[:] = [d for d in dirs if d not in SKIP_DIRS and not d.startswith(".")]
            for fname in files:
                fpath = Path(root) / fname
                if fpath.suffix.lower() not in SCAN_EXTENSIONS:
                    continue
                file_count += 1
                if file_count > 400:
                    break
                try:
                    if fpath.stat().st_size > 262144:
                        continue
                    text = fpath.read_text(encoding="utf-8", errors="ignore")
                except OSError:
                    continue
                if fpath.suffix.lower() == ".tf":
                    for rtype, rname in TERRAFORM_RES_RE.findall(text):
                        tf_resources.add(f"{rtype}.{rname}")
                if fpath.suffix.lower() in {".yaml", ".yml"} and ("Chart" in fname or "values" in fname or "helm" in str(fpath).lower()):
                    for rel in HELM_RELEASE_RE.findall(text):
                        helm_releases.add(rel)
                for sf in SNOWFLAKE_FQ_RE.findall(text):
                    if not sf.startswith(("HTTP.", "HTTPS.", "JSON.", "YAML.", "UTF.")):
                        snowflake_refs.add(sf)
                for obs in OBSERVE_RE.findall(text):
                    observe_refs.add(obs)
            if file_count > 400:
                break
        meta = {
            "exists": True,
            "path": str(repo_dir),
            "files_scanned": file_count,
            "terraform_resources": sorted(tf_resources)[:50],
            "helm_releases": sorted(helm_releases)[:30],
            "snowflake_references": sorted(snowflake_refs)[:50],
            "observe_references": sorted(observe_refs)[:30],
        }
        self._repo_refs_cache[repo_name] = meta
        return meta

    def status(self) -> dict[str, Any]:
        self.ensure_agent_graphs()
        self.ensure_cbm_catalog()
        self.ensure_snowflake_lineage()
        self.ensure_agent_brain()
        self.ensure_sf_wiki()
        cbm_total_nodes = sum(p["node_count"] for p in self._cbm_projects.values())
        cbm_total_edges = sum(p["edge_count"] for p in self._cbm_projects.values())
        cbm_latest = max((p["indexed_at"] for p in self._cbm_projects.values() if p.get("indexed_at")), default=None)
        indexed_repos = []
        if self.repos_dir.exists():
            indexed_repos = sorted([p.name for p in self.repos_dir.iterdir() if p.is_dir() and not p.name.startswith(".")])
        unresolved_conflicts = sum(1 for c in self._ab_conflicts.values() if c.get("status") == "unresolved")
        return {
            "agent_graphs": {
                "loaded": self._ag_path is not None,
                "path": str(self._ag_path) if self._ag_path else None,
                "variant": "enriched" if (self._ag_path and "enriched" in self._ag_path.parts) else "base",
                "nodes": len(self._ag_nodes),
                "edges": len(self._ag_edges),
                "repositories": len(self._ag_repo_nodes),
                "updated_at": _iso_mtime(self._ag_path) if self._ag_path else None,
            },
            "codebase_memory": {
                "loaded": bool(self._cbm_projects),
                "cache_dir": str(self.cbm_cache_dir),
                "projects": len(self._cbm_projects),
                "nodes": cbm_total_nodes,
                "edges": cbm_total_edges,
                "latest_indexed_at": cbm_latest,
            },
            "snowflake_lineage": {
                "loaded": self.snowflake_db.exists(),
                "db_path": str(self.snowflake_db),
                "tables": self._sf_tables_found,
                "nodes": len(self._sf_nodes),
                "edges": len(self._sf_edges),
                "updated_at": _iso_mtime(self.snowflake_db),
            },
            "agent_brain": {
                "loaded": bool(self._ab_nodes),
                "db_path": str(self.agent_brain_db),
                "context_dir": str(self.agent_brain_context_dir),
                "nodes": len(self._ab_nodes),
                "edges": len(self._ab_edges),
                "claims": len(self._ab_claims),
                "unresolved_conflicts": unresolved_conflicts,
                "updated_at": self._ab_updated_at,
            },
            "sf_wiki": {
                "loaded": bool(self._wiki_docs),
                "wiki_root": str(self.sf_wiki_root),
                "index_path": str(self.sf_wiki_index),
                "documents": len(self._wiki_docs),
                "wiki_links": len(self._wiki_links),
                "repo_links": len(self._wiki_repo_links),
                "updated_at": self._wiki_updated_at,
            },
            "local_repos": {
                "root": str(self.repos_dir),
                "count": len(indexed_repos),
            },
        }

    def resolve_entity(self, query: str, limit: int = 20) -> dict[str, Any]:
        self.ensure_agent_graphs()
        self.ensure_cbm_catalog()
        self.ensure_snowflake_lineage()
        self.ensure_agent_brain()
        self.ensure_sf_wiki()
        q = query.strip()
        if not q:
            return {"query": query, "total": 0, "matches": []}
        q_low = q.lower()
        q_tokens = _tokenize(q)
        limit = max(1, min(limit, 100))

        scored: list[tuple[int, dict[str, Any]]] = []

        for nid, node in self._ag_nodes.items():
            name = str(node.get("name", ""))
            ntype = str(node.get("type", ""))
            nid_low = nid.lower()
            name_low = name.lower()
            score = 0
            if name_low == q_low or nid_low == q_low:
                score = 100
            elif nid_low == f"service:{q_low}":
                score = 98
            elif name_low.startswith(q_low):
                score = 80
            elif q_low in name_low:
                score = 65
            elif q_low in nid_low:
                score = 55
            elif q_tokens and q_tokens.issubset(_tokenize(f"{nid} {name}")):
                score = 40
            if score > 0:
                if ntype == "repository":
                    score += 12
                repo = _repo_from_node_id(nid, node)
                cross_links = []
                if repo:
                    for proj in self._cbm_projects.values():
                        if proj["repo"].lower() == repo.lower():
                            cross_links.append(
                                {
                                    "target_graph": "codebase_memory",
                                    "target_id": f"cbm:{proj['repo']}",
                                    "relation": "indexed_in_cbm",
                                    "evidence_kind": "inferred_repo_name_match",
                                }
                            )
                    for wrel in self._wiki_repo_to_docs.get(repo, [])[:3]:
                        cross_links.append(
                            {
                                "target_graph": "sf_wiki",
                                "target_id": f"wiki:{wrel}",
                                "relation": "documented_in_wiki",
                                "evidence_kind": "wiki_repo_link",
                            }
                        )
                scored.append(
                    (
                        score,
                        {
                            "canonical_id": nid,
                            "ontology_iri": _ontology_iri("agent_graphs", ntype, nid),
                            "epistemic_state": "observed",
                            "source_graph": "agent_graphs",
                            "type": ntype,
                            "name": name,
                            "repo": repo,
                            "cross_links": cross_links,
                            "evidence": (node.get("evidence") or [])[:2],
                        },
                    )
                )

        for proj in self._cbm_projects.values():
            r_low = proj["repo"].lower()
            p_low = proj["project"].lower()
            score = 0
            if r_low == q_low:
                score = 96
            elif r_low.startswith(q_low):
                score = 78
            elif q_low in r_low or q_low in p_low:
                score = 60
            if score > 0:
                cross_links = []
                ag_repo_id = f"service:{proj['repo']}"
                if ag_repo_id in self._ag_nodes:
                    cross_links.append(
                        {
                            "target_graph": "agent_graphs",
                            "target_id": ag_repo_id,
                            "relation": "modeled_in_agent_graphs",
                            "evidence_kind": "inferred_repo_name_match",
                        }
                    )
                scored.append(
                    (
                        score,
                        {
                            "canonical_id": f"cbm:{proj['repo']}",
                            "ontology_iri": _ontology_iri("codebase_memory", "cbm_project", proj["repo"]),
                            "epistemic_state": "observed",
                            "source_graph": "codebase_memory",
                            "type": "cbm_project",
                            "name": proj["repo"],
                            "repo": proj["repo"],
                            "node_count": proj["node_count"],
                            "edge_count": proj["edge_count"],
                            "cross_links": cross_links,
                            "evidence": [{"kind": "direct", "db_path": proj["db_path"], "root_path": proj["root_path"]}],
                        },
                    )
                )

        for fqn, sf_node in self._sf_nodes.items():
            f_low = fqn.lower()
            n_low = sf_node["name"].lower()
            score = 0
            if f_low == q_low or n_low == q_low:
                score = 99
            elif q_low in n_low:
                score = 72
            elif q_low in f_low:
                score = 60
            if score > 0:
                scored.append(
                    (
                        score,
                        {
                            "canonical_id": sf_node["id"],
                            "ontology_iri": _ontology_iri("snowflake_lineage", sf_node["type"], fqn),
                            "epistemic_state": "observed",
                            "source_graph": "snowflake_lineage",
                            "type": sf_node["type"],
                            "name": sf_node["fqn"],
                            "repo": None,
                            "cross_links": [],
                            "evidence": [{"kind": "direct", "db_path": str(self.snowflake_db)}],
                        },
                    )
                )

        for nid, ab_node in self._ab_nodes.items():
            nid_low = nid.lower()
            name_low = ab_node["name"].lower()
            ident_low = ab_node["identity"].lower()
            score = 0
            if nid_low == q_low or name_low == q_low or ab_node["canonical_id"].lower() == q_low:
                score = 97
            elif name_low.startswith(q_low) or nid_low.startswith(q_low):
                score = 79
            elif q_low in name_low or q_low in nid_low or q_low in ident_low:
                score = 64
            elif q_tokens and q_tokens.issubset(_tokenize(f"{nid} {ab_node['name']} {ab_node['identity']} {ab_node['kind']}")):
                score = 46
            if score > 0:
                scored.append(
                    (
                        score,
                        {
                            "canonical_id": ab_node["canonical_id"],
                            "ontology_iri": ab_node["ontology_iri"],
                            "epistemic_state": ab_node["epistemic_state"],
                            "source_graph": "agent_brain",
                            "type": ab_node["kind"],
                            "name": ab_node["name"],
                            "repo": None,
                            "deployment_environment": ab_node["deployment_environment"],
                            "snowflake_environment": ab_node["snowflake_environment"],
                            "claim_count": len(self._ab_node_claims.get(nid, [])),
                            "conflict_count": len(self._ab_node_conflicts.get(nid, [])),
                            "cross_links": [],
                            "evidence": [{"kind": "direct", "source": ab_node["source"], "context_id": ab_node["context_id"]}],
                        },
                    )
                )

        for rel_posix, doc in self._wiki_docs.items():
            rel_low = rel_posix.lower()
            title_low = doc["title"].lower()
            excerpt_low = doc["excerpt"].lower()
            score = 0
            if rel_low == q_low or doc["canonical_id"].lower() == q_low or title_low == q_low:
                score = 95
            elif title_low.startswith(q_low) or rel_low.startswith(q_low):
                score = 76
            elif q_low in title_low or q_low in rel_low:
                score = 62
            elif q_low in excerpt_low:
                score = 48
            elif q_tokens and q_tokens.issubset(_tokenize(f"{rel_posix} {doc['title']} {doc['excerpt']}")):
                score = 42
            if score > 0:
                scored.append(
                    (
                        score,
                        {
                            "canonical_id": doc["canonical_id"],
                            "ontology_iri": doc["ontology_iri"],
                            "epistemic_state": doc["epistemic_state"],
                            "source_graph": "sf_wiki",
                            "type": "WikiDocument",
                            "name": doc["title"],
                            "rel_path": rel_posix,
                            "doc_type": doc["doc_type"],
                            "repo": doc["repository"] or None,
                            "cross_links": [
                                {
                                    "target_graph": "sf_wiki",
                                    "target_id": e["target"],
                                    "relation": e["relation"],
                                    "evidence_kind": "markdown_link",
                                }
                                for e in self._wiki_adj_out.get(rel_posix, [])[:5]
                            ],
                            "evidence": [{"kind": "direct", "file_path": doc["file_path"], "source": doc["source"]}],
                        },
                    )
                )

        cbm_symbol_budget = max(4, limit // 3)
        for sym in self._query_cbm_symbols(q, limit=cbm_symbol_budget):
            sym_score = 70 if sym["name"].lower() == q_low else 48
            scored.append((sym_score, sym))

        scored.sort(key=lambda item: (-item[0], item[1]["canonical_id"]))
        seen: set[str] = set()
        matches: list[dict[str, Any]] = []
        for _, item in scored:
            cid = item["canonical_id"]
            if cid in seen:
                continue
            seen.add(cid)
            matches.append(item)
            if len(matches) >= limit:
                break
        return {
            "query": query,
            "total": len(matches),
            "matches": matches,
        }

    def _match_agent_brain_nodes(self, query: str, environment: str = "", repos: set[str] | None = None) -> list[dict[str, Any]]:
        q_low = query.strip().lower()
        q_tokens = _tokenize(query)
        repo_tokens: set[str] = set()
        for r in repos or set():
            repo_tokens.update(_tokenize(r))
        matched: list[dict[str, Any]] = []
        for nid, node in self._ab_nodes.items():
            if environment.strip() and not _matches_environment(
                environment,
                node.get("deployment_environment"),
                node.get("snowflake_environment"),
            ):
                continue
            hay = f"{nid} {node['name']} {node['identity']} {node['kind']} {node['context_id']}".lower()
            hay_tokens = _tokenize(hay)
            is_match = False
            if q_low and q_low in hay:
                is_match = True
            elif q_tokens and len(q_tokens & hay_tokens) >= min(2, len(q_tokens)):
                is_match = True
            elif repo_tokens and len(repo_tokens & hay_tokens) >= min(2, len(repo_tokens)):
                is_match = True
            if is_match:
                matched.append(node)
        return matched

    def _match_conflicts(
        self,
        query: str,
        environment: str = "",
        brain_node_ids: set[str] | None = None,
    ) -> list[dict[str, Any]]:
        q_low = query.strip().lower()
        q_tokens = _tokenize(query)
        matched_ids: set[str] = set()
        for nid in brain_node_ids or set():
            matched_ids.update(self._ab_node_conflicts.get(nid, []))
        for cf_id, cf in self._ab_conflicts.items():
            hay = f"{cf_id} {cf['title']} {cf['notes']} {cf['context_id']}".lower()
            if q_low and q_low in hay:
                matched_ids.add(cf_id)
            elif q_tokens and len(q_tokens & _tokenize(hay)) >= min(2, len(q_tokens)):
                matched_ids.add(cf_id)
        out: list[dict[str, Any]] = []
        for cf_id in sorted(matched_ids):
            cf = self._ab_conflicts[cf_id]
            if environment.strip() and not _matches_environment(
                environment,
                cf.get("deployment_environment"),
                cf.get("snowflake_environment"),
            ):
                continue
            out.append(cf)
        return out

    def _match_wiki_pages(self, query: str, repos: set[str] | None = None) -> list[dict[str, Any]]:
        q_low = query.strip().lower()
        q_tokens = _tokenize(query)
        matched_rels: set[str] = set()
        for r in repos or set():
            matched_rels.update(self._wiki_repo_to_docs.get(r, []))
        for rel, doc in self._wiki_docs.items():
            hay = f"{rel} {doc['title']} {doc['excerpt']} {doc['repository']} {doc['cbm_target']}".lower()
            if q_low and q_low in hay:
                matched_rels.add(rel)
            elif q_tokens and len(q_tokens & _tokenize(hay)) >= min(2, len(q_tokens)):
                matched_rels.add(rel)
        return [
            {
                "canonical_id": self._wiki_docs[rel]["canonical_id"],
                "ontology_iri": self._wiki_docs[rel]["ontology_iri"],
                "rel_path": rel,
                "title": self._wiki_docs[rel]["title"],
                "doc_type": self._wiki_docs[rel]["doc_type"],
                "status": self._wiki_docs[rel]["status"],
                "repository": self._wiki_docs[rel]["repository"] or None,
                "outbound_links": len(self._wiki_adj_out.get(rel, [])),
                "inbound_links": len(self._wiki_adj_in.get(rel, [])),
            }
            for rel in sorted(matched_rels)
        ]

    def cross_links(self, repo_or_service: str) -> dict[str, Any]:
        self.ensure_agent_graphs()
        self.ensure_cbm_catalog()
        self.ensure_snowflake_lineage()
        self.ensure_agent_brain()
        self.ensure_sf_wiki()
        q = repo_or_service.strip()
        q_low = q.lower()
        q_tokens = _tokenize(q)

        matched_repos: set[str] = set()
        for repo in self._ag_repo_nodes:
            if q_low == repo.lower() or q_low in repo.lower():
                matched_repos.add(repo)
        for proj in self._cbm_projects.values():
            if q_low == proj["repo"].lower() or q_low in proj["repo"].lower():
                matched_repos.add(proj["repo"])

        ag_summary: dict[str, Any] = {
            "matched_repositories": sorted(matched_repos),
            "by_type": {},
            "sample_nodes": [],
        }
        ag_node_ids: set[str] = set()
        for r in matched_repos:
            ag_node_ids.update(self._ag_repo_nodes.get(r, []))
        for nid, node in self._ag_nodes.items():
            if q_low in nid.lower() or q_low in str(node.get("name", "")).lower():
                ag_node_ids.add(nid)
        for nid in sorted(ag_node_ids):
            node = self._ag_nodes[nid]
            ntype = str(node.get("type", "unknown"))
            ag_summary["by_type"][ntype] = ag_summary["by_type"].get(ntype, 0) + 1
            if len(ag_summary["sample_nodes"]) < 40:
                ag_summary["sample_nodes"].append(
                    {
                        "id": nid,
                        "ontology_iri": _ontology_iri("agent_graphs", ntype, nid),
                        "type": ntype,
                        "name": node.get("name"),
                        "evidence": (node.get("evidence") or [])[:1],
                    }
                )

        cbm_projects = [
            {
                "project": p["project"],
                "repo": p["repo"],
                "root_path": p["root_path"],
                "indexed_at": p["indexed_at"],
                "node_count": p["node_count"],
                "edge_count": p["edge_count"],
            }
            for p in self._cbm_projects.values()
            if p["repo"] in matched_repos or q_low in p["repo"].lower()
        ]
        cbm_symbols = self._query_cbm_symbols(q, limit=20, repo_filter=q if len(matched_repos) == 1 else None)

        sf_matches = []
        for fqn, sf_node in self._sf_nodes.items():
            if q_low in fqn.lower() or (q_tokens and q_tokens & _tokenize(fqn)):
                sf_matches.append(
                    {
                        "id": sf_node["id"],
                        "ontology_iri": _ontology_iri("snowflake_lineage", sf_node["type"], fqn),
                        "fqn": fqn,
                        "type": sf_node["type"],
                        "upstream_count": len(self._sf_adj_in.get(fqn, [])),
                        "downstream_count": len(self._sf_adj_out.get(fqn, [])),
                    }
                )

        local_metadata = {}
        for r in sorted(matched_repos)[:8]:
            meta = self.scan_repo_metadata(r)
            if meta.get("exists"):
                local_metadata[r] = meta

        ab_nodes = self._match_agent_brain_nodes(q, repos=matched_repos)
        ab_node_ids = {n["node_id"] for n in ab_nodes}
        epistemic_conflicts = self._match_conflicts(q, brain_node_ids=ab_node_ids)
        sf_wiki_pages = self._match_wiki_pages(q, repos=matched_repos)

        return {
            "query": repo_or_service,
            "agent_graphs": ag_summary,
            "codebase_memory": {
                "projects": cbm_projects,
                "sample_symbols": cbm_symbols,
            },
            "snowflake_lineage": {
                "loaded": self.snowflake_db.exists(),
                "matches": sf_matches[:30],
            },
            "local_repo_references": local_metadata,
            "agent_brain_nodes": [
                {
                    "canonical_id": n["canonical_id"],
                    "ontology_iri": n["ontology_iri"],
                    "node_id": n["node_id"],
                    "kind": n["kind"],
                    "name": n["name"],
                    "deployment_environment": n["deployment_environment"],
                    "snowflake_environment": n["snowflake_environment"],
                    "epistemic_state": n["epistemic_state"],
                }
                for n in ab_nodes[:30]
            ],
            "epistemic_conflicts": epistemic_conflicts[:30],
            "sf_wiki_pages": sf_wiki_pages[:30],
        }

    def epistemic_context(self, query: str, environment: str = "") -> dict[str, Any]:
        self.ensure_agent_graphs()
        self.ensure_cbm_catalog()
        self.ensure_snowflake_lineage()
        self.ensure_agent_brain()
        self.ensure_sf_wiki()
        q = query.strip()
        q_low = q.lower()
        q_tokens = _tokenize(q)

        matched_repos: set[str] = set()
        for repo in self._ag_repo_nodes:
            if q_low and (q_low == repo.lower() or q_low in repo.lower()):
                matched_repos.add(repo)
        for proj in self._cbm_projects.values():
            if q_low and (q_low == proj["repo"].lower() or q_low in proj["repo"].lower()):
                matched_repos.add(proj["repo"])

        ab_nodes = self._match_agent_brain_nodes(q, environment=environment, repos=matched_repos)
        ab_node_ids = {n["node_id"] for n in ab_nodes}

        claim_ids: set[str] = set()
        for nid in ab_node_ids:
            claim_ids.update(self._ab_node_claims.get(nid, []))
        for cid, cl in self._ab_claims.items():
            hay = f"{cid} {cl['subject']} {cl['predicate']} {cl['object']} {cl['context_id']}".lower()
            if q_low and q_low in hay:
                claim_ids.add(cid)
            elif q_tokens and len(q_tokens & _tokenize(hay)) >= min(2, len(q_tokens)):
                claim_ids.add(cid)

        claims_out: list[dict[str, Any]] = []
        for cid in sorted(claim_ids):
            cl = self._ab_claims[cid]
            if environment.strip() and not _matches_environment(
                environment,
                cl.get("deployment_environment"),
                cl.get("snowflake_environment"),
            ):
                continue
            claims_out.append(cl)

        conflicts_out = self._match_conflicts(q, environment=environment, brain_node_ids=ab_node_ids)
        wiki_pages = self._match_wiki_pages(q, repos=matched_repos)

        ontology_links: list[dict[str, Any]] = []
        for n in ab_nodes[:25]:
            ontology_links.append(
                {
                    "canonical_id": n["canonical_id"],
                    "ontology_iri": n["ontology_iri"],
                    "source_graph": "agent_brain",
                    "kind": n["kind"],
                    "name": n["name"],
                    "epistemic_state": n["epistemic_state"],
                }
            )
        for repo in sorted(matched_repos)[:15]:
            ontology_links.append(
                {
                    "canonical_id": f"service:{repo}",
                    "ontology_iri": _ontology_iri("agent_graphs", "repository", f"service:{repo}"),
                    "source_graph": "agent_graphs",
                    "kind": "repository",
                    "name": repo,
                    "epistemic_state": "observed",
                }
            )
        for wp in wiki_pages[:20]:
            ontology_links.append(
                {
                    "canonical_id": wp["canonical_id"],
                    "ontology_iri": wp["ontology_iri"],
                    "source_graph": "sf_wiki",
                    "kind": wp["doc_type"],
                    "name": wp["title"],
                    "epistemic_state": "observed" if wp["status"] == "active" else wp["status"],
                }
            )

        return {
            "query": query,
            "environment": environment,
            "summary": {
                "agent_brain_nodes": len(ab_nodes),
                "claims": len(claims_out),
                "unresolved_conflicts": sum(1 for c in conflicts_out if c.get("status") == "unresolved"),
                "wiki_pages": len(wiki_pages),
                "matched_repositories": sorted(matched_repos),
            },
            "claims": claims_out[:50],
            "conflicts": conflicts_out[:50],
            "wiki_pages": wiki_pages[:30],
            "ontology_links": ontology_links,
        }

    def blast_radius(self, entity: str, depth: int = 2, max_nodes: int = 80) -> dict[str, Any]:
        self.ensure_agent_graphs()
        self.ensure_cbm_catalog()
        self.ensure_snowflake_lineage()
        self.ensure_agent_brain()
        self.ensure_sf_wiki()
        depth = max(1, min(depth, 5))
        max_nodes = max(1, min(max_nodes, 250))

        q = entity.strip()
        q_low = q.lower()

        seed_ag_ids: list[str] = []
        seed_sf_fqns: list[str] = []
        seed_ab_ids: list[str] = []
        seed_wiki_rels: list[str] = []
        seed_repos: set[str] = set()

        if q in self._ag_nodes:
            seed_ag_ids.append(q)
        elif f"service:{q}" in self._ag_nodes:
            seed_ag_ids.append(f"service:{q}")
        else:
            for nid, node in self._ag_nodes.items():
                if nid.lower() == q_low or str(node.get("name", "")).lower() == q_low:
                    seed_ag_ids.append(nid)
            if not seed_ag_ids:
                for nid, node in self._ag_nodes.items():
                    if q_low in nid.lower() or q_low in str(node.get("name", "")).lower():
                        seed_ag_ids.append(nid)
                        if len(seed_ag_ids) >= 5:
                            break

        for nid in seed_ag_ids:
            repo = _repo_from_node_id(nid, self._ag_nodes[nid])
            if repo:
                seed_repos.add(repo)

        if q.upper() in self._sf_nodes:
            seed_sf_fqns.append(q.upper())
        elif q.lower().startswith("snowflake:") and q.split(":", 1)[1].upper() in self._sf_nodes:
            seed_sf_fqns.append(q.split(":", 1)[1].upper())
        else:
            for fqn in self._sf_nodes:
                if q_low in fqn.lower():
                    seed_sf_fqns.append(fqn)
                    if len(seed_sf_fqns) >= 5:
                        break

        for proj in self._cbm_projects.values():
            if proj["repo"].lower() == q_low:
                seed_repos.add(proj["repo"])

        if q in self._ab_nodes:
            seed_ab_ids.append(q)
        elif q_low.startswith("brain:") and q.split(":", 1)[1] in self._ab_nodes:
            seed_ab_ids.append(q.split(":", 1)[1])
        else:
            for ab_n in self._match_agent_brain_nodes(q, repos=seed_repos)[:5]:
                seed_ab_ids.append(ab_n["node_id"])

        if q in self._wiki_docs:
            seed_wiki_rels.append(q)
        elif q_low.startswith("wiki:") and q.split(":", 1)[1] in self._wiki_docs:
            seed_wiki_rels.append(q.split(":", 1)[1])
        else:
            for wp in self._match_wiki_pages(q, repos=seed_repos)[:5]:
                seed_wiki_rels.append(wp["rel_path"])

        nodes_out: dict[str, dict[str, Any]] = {}
        edges_out: list[dict[str, Any]] = []
        edge_keys: set[tuple[str, str, str, str]] = set()

        def add_node(cid: str, payload: dict[str, Any]) -> bool:
            if cid in nodes_out:
                return True
            if len(nodes_out) >= max_nodes:
                return False
            nodes_out[cid] = payload
            return True

        def add_edge(src: str, tgt: str, rel: str, kind: str, evidence: Any) -> None:
            ek = (src, tgt, rel, kind)
            if ek in edge_keys:
                return
            edge_keys.add(ek)
            edges_out.append(
                {
                    "source": src,
                    "target": tgt,
                    "relation": rel,
                    "link_kind": kind,
                    "evidence": evidence,
                }
            )

        ag_queue: deque[tuple[str, int]] = deque()
        visited_ag: set[str] = set()
        for sid in seed_ag_ids:
            node = self._ag_nodes[sid]
            ntype = str(node.get("type") or "entity")
            if add_node(
                sid,
                {
                    "canonical_id": sid,
                    "ontology_iri": _ontology_iri("agent_graphs", ntype, sid),
                    "epistemic_state": "observed",
                    "source_graph": "agent_graphs",
                    "type": ntype,
                    "name": node.get("name"),
                    "hop": 0,
                    "evidence": (node.get("evidence") or [])[:2],
                },
            ):
                visited_ag.add(sid)
                ag_queue.append((sid, 0))

        direct_budget = max(1, max_nodes - min(24, max_nodes // 3))
        while ag_queue and len(nodes_out) < direct_budget:
            cur_id, cur_d = ag_queue.popleft()
            if cur_d >= depth:
                continue
            neighbors = [(e, e["target"], "out") for e in self._ag_adj_out.get(cur_id, [])] + [
                (e, e["source"], "in") for e in self._ag_adj_in.get(cur_id, [])
            ]
            for e, nxt_id, _ in neighbors:
                if len(nodes_out) >= direct_budget:
                    break
                if nxt_id not in self._ag_nodes:
                    continue
                nxt_node = self._ag_nodes[nxt_id]
                nxt_type = str(nxt_node.get("type") or "entity")
                added = add_node(
                    nxt_id,
                    {
                        "canonical_id": nxt_id,
                        "ontology_iri": _ontology_iri("agent_graphs", nxt_type, nxt_id),
                        "epistemic_state": "observed",
                        "source_graph": "agent_graphs",
                        "type": nxt_type,
                        "name": nxt_node.get("name"),
                        "hop": cur_d + 1,
                        "evidence": (nxt_node.get("evidence") or [])[:1],
                    },
                )
                if added:
                    add_edge(
                        e["source"],
                        e["target"],
                        str(e.get("type", "related")),
                        "direct",
                        (e.get("evidence") or [])[:1],
                    )
                    if nxt_id not in visited_ag:
                        visited_ag.add(nxt_id)
                        ag_queue.append((nxt_id, cur_d + 1))

        sf_queue: deque[tuple[str, int]] = deque()
        visited_sf: set[str] = set()
        for fqn in seed_sf_fqns:
            sfn = self._sf_nodes[fqn]
            if add_node(
                sfn["id"],
                {
                    "canonical_id": sfn["id"],
                    "ontology_iri": _ontology_iri("snowflake_lineage", sfn["type"], fqn),
                    "epistemic_state": "observed",
                    "source_graph": "snowflake_lineage",
                    "type": sfn["type"],
                    "name": fqn,
                    "hop": 0,
                    "evidence": [{"kind": "direct", "db_path": str(self.snowflake_db)}],
                },
            ):
                visited_sf.add(fqn)
                sf_queue.append((fqn, 0))

        while sf_queue and len(nodes_out) < max_nodes:
            cur_fqn, cur_d = sf_queue.popleft()
            if cur_d >= depth:
                continue
            for e in self._sf_adj_out.get(cur_fqn, []) + self._sf_adj_in.get(cur_fqn, []):
                nxt_fqn = e["target_fqn"] if e["source_fqn"] == cur_fqn else e["source_fqn"]
                sfn = self._sf_nodes.get(nxt_fqn)
                if not sfn:
                    continue
                if add_node(
                    sfn["id"],
                    {
                        "canonical_id": sfn["id"],
                        "ontology_iri": _ontology_iri("snowflake_lineage", sfn["type"], nxt_fqn),
                        "epistemic_state": "observed",
                        "source_graph": "snowflake_lineage",
                        "type": sfn["type"],
                        "name": nxt_fqn,
                        "hop": cur_d + 1,
                        "evidence": [{"kind": "direct", "db_path": str(self.snowflake_db)}],
                    },
                ):
                    add_edge(
                        e["source"],
                        e["target"],
                        e["type"],
                        "direct",
                        [{"kind": "direct", "db_path": str(self.snowflake_db)}],
                    )
                    if nxt_fqn not in visited_sf:
                        visited_sf.add(nxt_fqn)
                        sf_queue.append((nxt_fqn, cur_d + 1))

        ab_queue: deque[tuple[str, int]] = deque()
        visited_ab: set[str] = set()
        for ab_id in seed_ab_ids:
            abn = self._ab_nodes[ab_id]
            if add_node(
                abn["canonical_id"],
                {
                    "canonical_id": abn["canonical_id"],
                    "ontology_iri": abn["ontology_iri"],
                    "epistemic_state": abn["epistemic_state"],
                    "source_graph": "agent_brain",
                    "type": abn["kind"],
                    "name": abn["name"],
                    "hop": 0,
                    "evidence": [{"kind": "direct", "source": abn["source"], "context_id": abn["context_id"]}],
                },
            ):
                visited_ab.add(ab_id)
                ab_queue.append((ab_id, 0))

        while ab_queue and len(nodes_out) < max_nodes:
            cur_ab, cur_d = ab_queue.popleft()
            if cur_d >= depth:
                continue
            for e in self._ab_adj_out.get(cur_ab, []) + self._ab_adj_in.get(cur_ab, []):
                nxt_ab = e["to_node"] if e["from_node"] == cur_ab else e["from_node"]
                abn = self._ab_nodes.get(nxt_ab)
                if not abn:
                    continue
                if add_node(
                    abn["canonical_id"],
                    {
                        "canonical_id": abn["canonical_id"],
                        "ontology_iri": abn["ontology_iri"],
                        "epistemic_state": abn["epistemic_state"],
                        "source_graph": "agent_brain",
                        "type": abn["kind"],
                        "name": abn["name"],
                        "hop": cur_d + 1,
                        "evidence": [{"kind": "direct", "source": abn["source"], "context_id": abn["context_id"]}],
                    },
                ):
                    add_edge(
                        e["source"],
                        e["target"],
                        e["relation"],
                        "direct",
                        [{"state": e["state"], "confidence": e["confidence"], "context_id": e["context_id"]}],
                    )
                    if nxt_ab not in visited_ab:
                        visited_ab.add(nxt_ab)
                        ab_queue.append((nxt_ab, cur_d + 1))

        wiki_queue: deque[tuple[str, int]] = deque()
        visited_wiki: set[str] = set()
        for wrel in seed_wiki_rels:
            doc = self._wiki_docs[wrel]
            if add_node(
                doc["canonical_id"],
                {
                    "canonical_id": doc["canonical_id"],
                    "ontology_iri": doc["ontology_iri"],
                    "epistemic_state": doc["epistemic_state"],
                    "source_graph": "sf_wiki",
                    "type": "WikiDocument",
                    "name": doc["title"],
                    "rel_path": wrel,
                    "hop": 0,
                    "evidence": [{"kind": "direct", "file_path": doc["file_path"]}],
                },
            ):
                visited_wiki.add(wrel)
                wiki_queue.append((wrel, 0))

        while wiki_queue and len(nodes_out) < max_nodes:
            cur_w, cur_d = wiki_queue.popleft()
            if cur_d >= depth:
                continue
            for e in self._wiki_adj_out.get(cur_w, []) + self._wiki_adj_in.get(cur_w, []):
                nxt_w = e["target_rel"] if e["source_rel"] == cur_w else e["source_rel"]
                doc = self._wiki_docs.get(nxt_w)
                if not doc:
                    continue
                if add_node(
                    doc["canonical_id"],
                    {
                        "canonical_id": doc["canonical_id"],
                        "ontology_iri": doc["ontology_iri"],
                        "epistemic_state": doc["epistemic_state"],
                        "source_graph": "sf_wiki",
                        "type": "WikiDocument",
                        "name": doc["title"],
                        "rel_path": nxt_w,
                        "hop": cur_d + 1,
                        "evidence": [{"kind": "direct", "file_path": doc["file_path"]}],
                    },
                ):
                    add_edge(
                        e["source"],
                        e["target"],
                        e["relation"],
                        "direct",
                        [{"label": e["label"]}],
                    )
                    if nxt_w not in visited_wiki:
                        visited_wiki.add(nxt_w)
                        wiki_queue.append((nxt_w, cur_d + 1))

        seed_tokens: set[str] = _tokenize(q)
        for nid in seed_ag_ids:
            seed_tokens.update(_tokenize(str(self._ag_nodes[nid].get("name", ""))))
        for repo in list(seed_repos):
            seed_tokens.update(_tokenize(repo))

        for repo in sorted(seed_repos):
            ag_repo_id = f"service:{repo}"
            for proj in self._cbm_projects.values():
                if proj["repo"].lower() == repo.lower():
                    cbm_id = f"cbm:{proj['repo']}"
                    if add_node(
                        cbm_id,
                        {
                            "canonical_id": cbm_id,
                            "ontology_iri": _ontology_iri("codebase_memory", "cbm_project", proj["repo"]),
                            "epistemic_state": "observed",
                            "source_graph": "codebase_memory",
                            "type": "cbm_project",
                            "name": proj["repo"],
                            "hop": 1,
                            "node_count": proj["node_count"],
                            "edge_count": proj["edge_count"],
                            "evidence": [{"kind": "inferred", "db_path": proj["db_path"], "reason": "exact_repo_name_bridge"}],
                        },
                    ):
                        if ag_repo_id in nodes_out:
                            add_edge(
                                ag_repo_id,
                                cbm_id,
                                "indexed_in_cbm",
                                "inferred_cross_graph",
                                [{"reason": "exact_repo_name_bridge", "repo": repo}],
                            )

            for wrel in self._wiki_repo_to_docs.get(repo, [])[:5]:
                doc = self._wiki_docs[wrel]
                if add_node(
                    doc["canonical_id"],
                    {
                        "canonical_id": doc["canonical_id"],
                        "ontology_iri": doc["ontology_iri"],
                        "epistemic_state": doc["epistemic_state"],
                        "source_graph": "sf_wiki",
                        "type": "WikiDocument",
                        "name": doc["title"],
                        "rel_path": wrel,
                        "hop": 1,
                        "evidence": [{"kind": "direct", "file_path": doc["file_path"]}],
                    },
                ):
                    if ag_repo_id in nodes_out:
                        add_edge(
                            doc["canonical_id"],
                            ag_repo_id,
                            "DESCRIBES_REPO",
                            "inferred_cross_graph",
                            [{"repo": repo}],
                        )

            meta = self.scan_repo_metadata(repo)
            if meta.get("exists"):
                for sf_ref in meta.get("snowflake_references", [])[:10]:
                    sf_key = sf_ref.upper()
                    sf_id = f"snowflake:{sf_key}"
                    in_sf_db = sf_key in self._sf_nodes
                    sftype = self._sf_nodes[sf_key]["type"] if in_sf_db else "snowflake_reference"
                    if add_node(
                        sf_id,
                        {
                            "canonical_id": sf_id,
                            "ontology_iri": _ontology_iri("snowflake_lineage", sftype, sf_key),
                            "epistemic_state": "observed",
                            "source_graph": "snowflake_lineage" if in_sf_db else "repo_reference",
                            "type": sftype,
                            "name": sf_key,
                            "hop": 1,
                            "evidence": [{"kind": "inferred", "repo": repo, "reason": "sql_or_config_fqn_reference"}],
                        },
                    ):
                        if ag_repo_id in nodes_out:
                            add_edge(
                                ag_repo_id,
                                sf_id,
                                "references_snowflake_object",
                                "inferred_cross_graph",
                                [{"reason": "sql_or_config_fqn_reference", "repo": repo}],
                            )

        if seed_tokens and len(nodes_out) < max_nodes:
            for other_repo in sorted(self._ag_repo_nodes):
                if other_repo in seed_repos:
                    continue
                overlap = seed_tokens & _tokenize(other_repo)
                if not overlap:
                    continue
                other_id = f"service:{other_repo}"
                if other_id not in self._ag_nodes:
                    continue
                if add_node(
                    other_id,
                    {
                        "canonical_id": other_id,
                        "ontology_iri": _ontology_iri("agent_graphs", "repository", other_id),
                        "epistemic_state": "observed",
                        "source_graph": "agent_graphs",
                        "type": "repository",
                        "name": other_repo,
                        "hop": 1,
                        "evidence": [{"kind": "inferred", "shared_tokens": sorted(overlap)}],
                    },
                ):
                    anchor = seed_ag_ids[0] if seed_ag_ids else f"service:{next(iter(seed_repos))}"
                    if anchor in nodes_out:
                        add_edge(
                            anchor,
                            other_id,
                            "shared_service_domain",
                            "inferred_cross_graph",
                            [{"reason": "shared_identifier_tokens", "tokens": sorted(overlap)}],
                        )

        touched_ab_ids = {
            cid.split(":", 1)[1]
            for cid in nodes_out
            if cid.startswith("brain:")
        }
        epistemic_conflicts = self._match_conflicts(q, brain_node_ids=touched_ab_ids)
        wiki_procedures = [
            wp
            for wp in self._match_wiki_pages(q, repos=seed_repos)
            if wp["rel_path"].startswith("Procedures/") or wp["doc_type"] in {"procedure", "sop", "decision"}
        ]
        for wrel in sorted(visited_wiki):
            doc = self._wiki_docs[wrel]
            if wrel.startswith("Procedures/") or doc["doc_type"] in {"procedure", "sop", "decision"}:
                if not any(wp["rel_path"] == wrel for wp in wiki_procedures):
                    wiki_procedures.append(
                        {
                            "canonical_id": doc["canonical_id"],
                            "ontology_iri": doc["ontology_iri"],
                            "rel_path": wrel,
                            "title": doc["title"],
                            "doc_type": doc["doc_type"],
                            "status": doc["status"],
                            "repository": doc["repository"] or None,
                            "outbound_links": len(self._wiki_adj_out.get(wrel, [])),
                            "inbound_links": len(self._wiki_adj_in.get(wrel, [])),
                        }
                    )

        direct_edge_count = sum(1 for e in edges_out if e["link_kind"] == "direct")
        inferred_edge_count = sum(1 for e in edges_out if e["link_kind"] != "direct")

        return {
            "entity": entity,
            "depth": depth,
            "max_nodes": max_nodes,
            "seeds": {
                "agent_graphs": seed_ag_ids,
                "snowflake_lineage": seed_sf_fqns,
                "agent_brain": seed_ab_ids,
                "sf_wiki": seed_wiki_rels,
                "repositories": sorted(seed_repos),
            },
            "summary": {
                "node_count": len(nodes_out),
                "edge_count": len(edges_out),
                "direct_edges": direct_edge_count,
                "inferred_cross_graph_edges": inferred_edge_count,
                "epistemic_conflict_count": len(epistemic_conflicts),
                "wiki_procedure_count": len(wiki_procedures),
                "truncated": len(nodes_out) >= max_nodes,
            },
            "nodes": list(nodes_out.values()),
            "edges": edges_out,
            "epistemic_conflicts": epistemic_conflicts[:30],
            "wiki_procedures": wiki_procedures[:20],
        }
