from __future__ import annotations

import json
import re
from datetime import date, datetime
from pathlib import Path
from typing import Any

IRI_RE = re.compile(r"^urn:sf:(infra|lineage|epistemic|sf):[a-z0-9_.-]+:[a-z0-9_./:-]+$")
REPO_SLUG_RE = re.compile(r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$")
PLACEHOLDER_RE = re.compile(
    r"^(?:REPLACE_WITH_[A-Z0-9_]+|TBD|TODO|UNKNOWN|N/A|NONE|PLACEHOLDER)$",
    re.IGNORECASE,
)

PREFIX_TO_MODULE = {
    "sf-infra": "infra",
    "sf-lineage": "lineage",
    "sf-epistemic": "epistemic",
    "sf": "sf",
}

DEPLOYMENT_ENVS = frozenset({"dev", "stage", "preprod", "prod"})
SNOWFLAKE_ENVS = frozenset({"dev", "preprod", "prod", "none"})
WAREHOUSE_ASSET_KINDS = frozenset({"TABLE", "VIEW", "DYNAMIC_TABLE", "TASK", "STREAM", "PROCEDURE"})
OBSERVABILITY_DATASET_KINDS = frozenset({"OpalPipeline", "ObserveDataset"})
EPISTEMIC_STATES = frozenset(
    {"observed_live", "observed_code", "intended", "planned", "historical", "deprecated", "unresolved"}
)
ORCHESTRATION_PATTERNS = frozenset(
    {
        "single_thread",
        "builder_verifier",
        "parallel_lanes",
        "best_of_n",
        "blind_council",
        "specialist_reviewers",
        "super_loop",
    }
)
DELEGATION_EDGE_TYPES = frozenset({"rlm_spawn", "factory_node", "cortex_exec", "antigravity_handoff"})
COPILOT_THREAD_DISPOSITIONS = frozenset({"fixed_in_commit", "rebutted_with_evidence", "open"})
PASSING_CI_STATES = frozenset({"SUCCESS", "NEUTRAL", "SKIPPED"})

ONTOLOGY_JSONLD_CONTEXT: dict[str, Any] = {
    "@vocab": "https://schema.org/",
    "id": "@id",
    "type": "@type",
    "schema": "https://schema.org/",
    "sf-infra": "urn:sf:infra:schema:",
    "sf-lineage": "urn:sf:lineage:schema:",
    "sf-epistemic": "urn:sf:epistemic:schema:",
    "sf": "urn:sf:sf:schema:",
    "Action": "schema:Action",
    "SoftwareSourceCode": "schema:SoftwareSourceCode",
    "Dataset": "schema:Dataset",
    "HowTo": "schema:HowTo",
    "DefinedTerm": "schema:DefinedTerm",
    "DefinedTermSet": "schema:DefinedTermSet",
    "Role": "schema:Role",
    "PropertyValue": "schema:PropertyValue",
}
ONTOLOGY_CONTEXT = ONTOLOGY_JSONLD_CONTEXT

KNOWN_SHAPES: dict[str, dict[str, Any]] = {
    "sf-infra:Service": {
        "module": "infra",
        "schema_org_type": "SoftwareSourceCode",
        "sh:closed": True,
        "required": ["id", "type", "name", "authoritative_record", "owner_sources"],
        "required_properties": ["name", "authoritative_record", "owner_sources"],
        "optional_properties": ["description", "environment", "repo", "tier", "tags"],
        "property_types": {
            "name": "str",
            "authoritative_record": "str",
            "owner_sources": "dict",
            "description": "str",
            "environment": "str",
            "repo": "str",
            "tier": "str",
            "tags": "list",
        },
        "enum_values": {"environment": sorted(DEPLOYMENT_ENVS)},
        "constraints": [
            "name, authoritative_record, and owner_sources.{technical,business,support} must be non-empty non-placeholders"
        ],
    },
    "sf-infra:InfrastructureNode": {
        "module": "infra",
        "schema_org_type": "PropertyValue",
        "sh:closed": True,
        "required": ["id", "type", "deployment_environment", "snowflake_environment"],
        "required_properties": ["deployment_environment", "snowflake_environment"],
        "optional_properties": ["name", "host", "region", "edges", "tags"],
        "property_types": {
            "deployment_environment": "str",
            "snowflake_environment": "str",
            "name": "str",
            "host": "str",
            "region": "str",
            "edges": "list",
            "tags": "list",
        },
        "enum_values": {
            "deployment_environment": sorted(DEPLOYMENT_ENVS),
            "snowflake_environment": sorted(SNOWFLAKE_ENVS),
        },
        "constraints": ["dev -> prod edge forbidden unless relation == 'promotes_to'"],
    },
    "sf-lineage:WarehouseAsset": {
        "module": "lineage",
        "schema_org_type": "Dataset",
        "sh:closed": True,
        "required": ["id", "type", "asset_kind", "grain", "environment"],
        "required_properties": ["asset_kind", "grain", "environment"],
        "optional_properties": ["database", "schema", "name", "upstream", "downstream"],
        "property_types": {
            "asset_kind": "str",
            "grain": "str",
            "environment": "str",
            "database": "str",
            "schema": "str",
            "name": "str",
            "upstream": "list",
            "downstream": "list",
        },
        "enum_values": {
            "asset_kind": sorted(WAREHOUSE_ASSET_KINDS),
            "environment": sorted(SNOWFLAKE_ENVS),
        },
        "constraints": ["grain must be non-empty string"],
    },
    "sf-lineage:ObservabilityDataset": {
        "module": "lineage",
        "schema_org_type": "Dataset",
        "sh:closed": True,
        "required": ["id", "type", "dataset_kind", "name"],
        "required_properties": ["dataset_kind", "name"],
        "optional_properties": ["workspace", "timezone", "upstream", "description"],
        "property_types": {
            "dataset_kind": "str",
            "name": "str",
            "workspace": "str",
            "timezone": "str",
            "upstream": "list",
            "description": "str",
        },
        "enum_values": {"dataset_kind": sorted(OBSERVABILITY_DATASET_KINDS)},
        "constraints": ["name must be non-empty string"],
    },
    "sf-lineage:SemanticMetric": {
        "module": "lineage",
        "schema_org_type": "DefinedTerm",
        "sh:closed": True,
        "required": ["id", "type", "term_code", "grain", "timestamp_anchor", "authoritative_mapping"],
        "required_properties": ["term_code", "grain", "timestamp_anchor", "authoritative_mapping"],
        "optional_properties": ["description", "unit", "owner"],
        "property_types": {
            "term_code": "str",
            "grain": "str",
            "timestamp_anchor": "str",
            "authoritative_mapping": "str",
            "description": "str",
            "unit": "str",
            "owner": "str",
        },
        "enum_values": {},
        "constraints": ["all required fields must be non-empty strings"],
    },
    "sf-epistemic:Claim": {
        "module": "epistemic",
        "schema_org_type": "PropertyValue",
        "sh:closed": True,
        "required": ["id", "type", "subject", "predicate", "object", "epistemic_state", "evidence_pointers"],
        "required_properties": ["subject", "predicate", "object", "epistemic_state", "evidence_pointers"],
        "optional_properties": ["verified_at", "verified_by_command", "confidence", "notes"],
        "property_types": {
            "subject": "str",
            "predicate": "str",
            "object": "str",
            "epistemic_state": "str",
            "evidence_pointers": "list",
            "verified_at": "iso_datetime",
            "verified_by_command": "str",
            "confidence": "float",
            "notes": "str",
        },
        "enum_values": {"epistemic_state": sorted(EPISTEMIC_STATES)},
        "constraints": ["observed_live requires valid ISO-8601 verified_at and non-empty verified_by_command"],
    },
    "sf-epistemic:ConflictRecord": {
        "module": "epistemic",
        "schema_org_type": "PropertyValue",
        "sh:closed": True,
        "required": ["id", "type", "conflicting_claims", "status"],
        "required_properties": ["conflicting_claims", "status"],
        "optional_properties": ["resolution", "resolved_at", "notes"],
        "property_types": {
            "conflicting_claims": "list",
            "status": "str",
            "resolution": "str",
            "resolved_at": "iso_datetime",
            "notes": "str",
        },
        "enum_values": {},
        "constraints": ["conflicting_claims must list at least 2 non-empty claim IRIs"],
    },
    "sf-epistemic:RunbookDocument": {
        "module": "epistemic",
        "schema_org_type": "HowTo",
        "sh:closed": True,
        "required": ["id", "type", "title", "last_reviewed_at", "last_executed_verified_at"],
        "required_properties": ["title", "last_reviewed_at", "last_executed_verified_at"],
        "optional_properties": ["path", "owner", "service_iri", "summary"],
        "property_types": {
            "title": "str",
            "last_reviewed_at": "iso_datetime",
            "last_executed_verified_at": "iso_datetime",
            "path": "str",
            "owner": "str",
            "service_iri": "str",
            "summary": "str",
        },
        "enum_values": {},
        "constraints": ["last_reviewed_at and last_executed_verified_at must be valid ISO-8601 dates or timestamps"],
    },
    "sf:TrajectorySession": {
        "module": "sf",
        "schema_org_type": "Action",
        "sh:closed": True,
        "required": ["id", "type", "harness", "session_id"],
        "required_properties": ["harness", "session_id"],
        "optional_properties": ["parent_session_id", "title", "cwd", "model", "status", "depth", "started_at", "updated_at"],
        "property_types": {
            "harness": "str",
            "session_id": "str",
            "parent_session_id": "str",
            "title": "str",
            "cwd": "str",
            "model": "str",
            "status": "str",
            "depth": "int",
            "started_at": "iso_datetime",
            "updated_at": "iso_datetime",
        },
        "enum_values": {},
        "constraints": ["harness and session_id must be non-empty strings"],
    },
    "sf:OrchestrationRun": {
        "module": "sf",
        "schema_org_type": "Action",
        "sh:closed": True,
        "required": ["id", "type", "pattern", "user_prompt_verbatim"],
        "required_properties": ["pattern", "user_prompt_verbatim"],
        "optional_properties": ["definition_of_done", "framework", "status", "started_at", "completed_at"],
        "property_types": {
            "pattern": "str",
            "user_prompt_verbatim": "str",
            "definition_of_done": "dict",
            "framework": "str",
            "status": "str",
            "started_at": "iso_datetime",
            "completed_at": "iso_datetime",
        },
        "enum_values": {"pattern": sorted(ORCHESTRATION_PATTERNS)},
        "constraints": ["user_prompt_verbatim must be non-empty string"],
    },
    "sf:DelegationEdge": {
        "module": "sf",
        "schema_org_type": "Action",
        "sh:closed": True,
        "required": ["id", "type", "edge_type", "source_session", "target_session"],
        "required_properties": ["edge_type", "source_session", "target_session"],
        "optional_properties": ["child_name", "model", "status", "created_at"],
        "property_types": {
            "edge_type": "str",
            "source_session": "str",
            "target_session": "str",
            "child_name": "str",
            "model": "str",
            "status": "str",
            "created_at": "iso_datetime",
        },
        "enum_values": {"edge_type": sorted(DELEGATION_EDGE_TYPES)},
        "constraints": ["source_session and target_session must be non-empty strings"],
    },
    "sf:ToolAction": {
        "module": "sf",
        "schema_org_type": "Action",
        "sh:closed": True,
        "required": ["id", "type", "tool_name", "status"],
        "required_properties": ["tool_name", "status"],
        "optional_properties": ["session_iri", "duration_ms", "exit_code", "observed_at"],
        "property_types": {
            "tool_name": "str",
            "status": "str",
            "session_iri": "str",
            "duration_ms": "float",
            "exit_code": "int",
            "observed_at": "iso_datetime",
        },
        "enum_values": {},
        "constraints": ["tool_name and status must be non-empty strings"],
    },
    "sf:GateVerdict": {
        "module": "sf",
        "schema_org_type": "PropertyValue",
        "sh:closed": True,
        "required": ["id", "type", "gate_name", "ok"],
        "required_properties": ["gate_name", "ok"],
        "optional_properties": ["errors", "warnings", "artifact_path", "observed_at"],
        "property_types": {
            "gate_name": "str",
            "ok": "bool",
            "errors": "list",
            "warnings": "list",
            "artifact_path": "str",
            "observed_at": "iso_datetime",
        },
        "enum_values": {},
        "constraints": ["ok must be boolean"],
    },
    "sf:FailurePattern": {
        "module": "sf",
        "schema_org_type": "DefinedTerm",
        "sh:closed": True,
        "required": ["id", "type", "exception_class", "signature"],
        "required_properties": ["exception_class", "signature"],
        "optional_properties": ["harness", "occurrences", "observed_at"],
        "property_types": {
            "exception_class": "str",
            "signature": "str",
            "harness": "str",
            "occurrences": "int",
            "observed_at": "iso_datetime",
        },
        "enum_values": {},
        "constraints": ["exception_class and signature must be non-empty strings"],
    },
    "sf:DistilledLesson": {
        "module": "sf",
        "schema_org_type": "DefinedTerm",
        "sh:closed": True,
        "required": ["id", "type", "title", "evidence_pointers"],
        "required_properties": ["title", "evidence_pointers"],
        "optional_properties": ["summary", "scope", "created_at"],
        "property_types": {
            "title": "str",
            "evidence_pointers": "list",
            "summary": "str",
            "scope": "str",
            "created_at": "iso_datetime",
        },
        "enum_values": {},
        "constraints": ["evidence_pointers must be non-empty list"],
    },
    "sf:CopilotPRConvergenceContract": {
        "module": "sf",
        "schema_org_type": "Action",
        "sh:closed": True,
        "required": [
            "id",
            "type",
            "repo",
            "pr_number",
            "head_oid",
            "copilot_reviewed_head",
            "unresolved_threads_count",
            "unaddressed_head_comments_count",
            "ci_state",
            "merge_eligible",
        ],
        "required_properties": [
            "repo",
            "pr_number",
            "head_oid",
            "copilot_reviewed_head",
            "unresolved_threads_count",
            "unaddressed_head_comments_count",
            "ci_state",
            "merge_eligible",
        ],
        "optional_properties": [
            "incomplete_pagination",
            "invalid_resolved_dispositions_count",
            "head_changes_requested_count",
        ],
        "property_types": {
            "repo": "str",
            "pr_number": "int",
            "head_oid": "str",
            "copilot_reviewed_head": "bool",
            "unresolved_threads_count": "int",
            "unaddressed_head_comments_count": "int",
            "ci_state": "str",
            "merge_eligible": "bool",
            "incomplete_pagination": "bool",
            "invalid_resolved_dispositions_count": "int",
            "head_changes_requested_count": "int",
        },
        "enum_values": {},
        "constraints": [
            "merge_eligible=True requires copilot_reviewed_head=True, unresolved_threads_count=0, "
            "unaddressed_head_comments_count=0, passing ci_state, incomplete_pagination=False, "
            "invalid_resolved_dispositions_count=0, and head_changes_requested_count=0"
        ],
    },
    "sf:CopilotReviewRound": {
        "module": "sf",
        "schema_org_type": "Action",
        "sh:closed": True,
        "required": ["id", "type", "repo", "pr_number", "head_oid", "round_index", "findings_count"],
        "required_properties": ["repo", "pr_number", "head_oid", "round_index", "findings_count"],
        "optional_properties": ["submitted_at", "state"],
        "property_types": {
            "repo": "str",
            "pr_number": "int",
            "head_oid": "str",
            "round_index": "int",
            "findings_count": "int",
            "submitted_at": "iso_datetime",
            "state": "str",
        },
        "enum_values": {},
        "constraints": ["pr_number >= 1, round_index >= 1, findings_count >= 0"],
    },
    "sf:CopilotReviewThread": {
        "module": "sf",
        "schema_org_type": "Action",
        "sh:closed": True,
        "required": ["id", "type", "thread_id", "path", "is_resolved", "disposition"],
        "required_properties": ["thread_id", "path", "is_resolved", "disposition"],
        "optional_properties": ["line", "fix_commit_oid", "evidence_reply"],
        "property_types": {
            "thread_id": "str",
            "path": "str",
            "is_resolved": "bool",
            "disposition": "str",
            "line": "int",
            "fix_commit_oid": "str",
            "evidence_reply": "str",
        },
        "enum_values": {"disposition": sorted(COPILOT_THREAD_DISPOSITIONS)},
        "constraints": [
            "is_resolved=True forbids disposition='open' and requires fix_commit_oid or evidence_reply"
        ],
    },
}

META_KEYS = frozenset({"@context", "@id", "id", "@type", "type"})


def _record_id(record: dict[str, Any]) -> str:
    raw = record.get("@id") if "@id" in record else record.get("id")
    return raw if isinstance(raw, str) else ""


def _record_type(record: dict[str, Any]) -> str:
    raw = record.get("@type") if "@type" in record else record.get("type")
    return raw if isinstance(raw, str) else ""


def _is_non_empty_str(val: Any) -> bool:
    return isinstance(val, str) and bool(val.strip())


def _is_strict_int(val: Any) -> bool:
    return isinstance(val, int) and not isinstance(val, bool)


def _is_strict_float(val: Any) -> bool:
    return isinstance(val, (int, float)) and not isinstance(val, bool)


def _is_valid_iso_datetime(val: Any) -> bool:
    if not isinstance(val, str) or not val.strip():
        return False
    s = val.strip()
    if re.fullmatch(r"\d{4}-\d{2}-\d{2}", s):
        try:
            date.fromisoformat(s)
            return True
        except ValueError:
            return False
    if "T" not in s and " " not in s:
        return False
    try:
        cleaned = s[:-1] + "+00:00" if s.endswith("Z") else s
        datetime.fromisoformat(cleaned)
        return True
    except ValueError:
        return False


def _is_placeholder(val: Any) -> bool:
    if not isinstance(val, str):
        return False
    stripped = val.strip()
    if not stripped:
        return True
    if stripped.upper().startswith("REPLACE_WITH_"):
        return True
    return PLACEHOLDER_RE.match(stripped) is not None


def _violation(iri: str, shape: str, field: str, rule: str, message: str) -> dict[str, str]:
    return {
        "iri": iri,
        "shape": shape,
        "field": field,
        "rule": rule,
        "message": message,
    }


def _check_closed_world_and_types(
    iri: str,
    shape: str,
    rec: dict[str, Any],
    violations: list[dict[str, str]],
) -> None:
    spec = KNOWN_SHAPES[shape]
    allowed = META_KEYS | set(spec["required_properties"]) | set(spec["optional_properties"])
    for key in sorted(rec.keys()):
        if key not in allowed:
            violations.append(
                _violation(
                    iri,
                    shape,
                    key,
                    "unexpected_property",
                    f"Property {key!r} is not declared on closed shape {shape}",
                )
            )

    prop_types = spec.get("property_types", {})
    for key, expected_type in prop_types.items():
        if key not in rec:
            continue
        val = rec.get(key)
        if expected_type == "str":
            if not isinstance(val, str):
                violations.append(_violation(iri, shape, key, "type_mismatch", f"{key} must be a string"))
        elif expected_type == "bool":
            if not isinstance(val, bool):
                violations.append(_violation(iri, shape, key, "type_mismatch", f"{key} must be a boolean"))
        elif expected_type == "int":
            if not _is_strict_int(val):
                violations.append(_violation(iri, shape, key, "type_mismatch", f"{key} must be an integer"))
        elif expected_type == "float":
            if not _is_strict_float(val):
                violations.append(_violation(iri, shape, key, "type_mismatch", f"{key} must be a number"))
        elif expected_type == "list":
            if not isinstance(val, list):
                violations.append(_violation(iri, shape, key, "type_mismatch", f"{key} must be a list"))
        elif expected_type == "dict":
            if not isinstance(val, dict):
                violations.append(_violation(iri, shape, key, "type_mismatch", f"{key} must be an object"))
        elif expected_type == "iso_datetime":
            if not _is_valid_iso_datetime(val):
                violations.append(
                    _violation(
                        iri,
                        shape,
                        key,
                        "iso_datetime",
                        f"{key} must be a valid ISO-8601 date or timestamp string",
                    )
                )


def _validate_service(iri: str, shape: str, rec: dict[str, Any], violations: list[dict[str, str]]) -> None:
    name = rec.get("name")
    if not _is_non_empty_str(name) or _is_placeholder(name):
        violations.append(
            _violation(iri, shape, "name", "required_non_placeholder", "name must be a concrete non-placeholder string")
        )
    auth = rec.get("authoritative_record")
    if not _is_non_empty_str(auth) or _is_placeholder(auth):
        violations.append(
            _violation(
                iri,
                shape,
                "authoritative_record",
                "required_non_placeholder",
                "authoritative_record must be a concrete non-placeholder reference",
            )
        )
    if "environment" in rec:
        env = rec.get("environment")
        if not isinstance(env, str) or env not in DEPLOYMENT_ENVS:
            violations.append(
                _violation(iri, shape, "environment", "enum", f"environment must be one of {sorted(DEPLOYMENT_ENVS)}")
            )
    owners = rec.get("owner_sources")
    if not isinstance(owners, dict):
        violations.append(
            _violation(
                iri,
                shape,
                "owner_sources",
                "required_mapping",
                "owner_sources must be a mapping with technical, business, and support keys",
            )
        )
        return
    for role_key in ("technical", "business", "support"):
        val = owners.get(role_key)
        if not _is_non_empty_str(val) or _is_placeholder(val):
            violations.append(
                _violation(
                    iri,
                    shape,
                    f"owner_sources.{role_key}",
                    "required_non_placeholder",
                    f"owner_sources.{role_key} must be concrete and not a placeholder",
                )
            )


def _validate_infra_node(iri: str, shape: str, rec: dict[str, Any], violations: list[dict[str, str]]) -> None:
    dep_env = rec.get("deployment_environment")
    if not isinstance(dep_env, str) or dep_env not in DEPLOYMENT_ENVS:
        violations.append(
            _violation(
                iri,
                shape,
                "deployment_environment",
                "enum",
                f"deployment_environment must be one of {sorted(DEPLOYMENT_ENVS)}",
            )
        )
    sf_env = rec.get("snowflake_environment")
    if not isinstance(sf_env, str) or sf_env not in SNOWFLAKE_ENVS:
        violations.append(
            _violation(
                iri,
                shape,
                "snowflake_environment",
                "enum",
                f"snowflake_environment must be one of {sorted(SNOWFLAKE_ENVS)}",
            )
        )
    edges = rec.get("edges")
    if isinstance(edges, list):
        for idx, edge in enumerate(edges):
            if not isinstance(edge, dict):
                violations.append(
                    _violation(iri, shape, f"edges[{idx}]", "type_mismatch", "edge entry must be an object")
                )
                continue
            target_env = edge.get("target_environment")
            relation = edge.get("relation")
            if dep_env == "dev" and target_env == "prod" and relation != "promotes_to":
                violations.append(
                    _violation(
                        iri,
                        shape,
                        f"edges[{idx}]",
                        "cross_env_isolation",
                        "dev -> prod edge is forbidden unless relation == 'promotes_to'",
                    )
                )


def _validate_warehouse_asset(iri: str, shape: str, rec: dict[str, Any], violations: list[dict[str, str]]) -> None:
    kind = rec.get("asset_kind")
    if not isinstance(kind, str) or kind not in WAREHOUSE_ASSET_KINDS:
        violations.append(
            _violation(iri, shape, "asset_kind", "enum", f"asset_kind must be one of {sorted(WAREHOUSE_ASSET_KINDS)}")
        )
    if not _is_non_empty_str(rec.get("grain")):
        violations.append(_violation(iri, shape, "grain", "required_non_empty", "grain must be a non-empty string"))
    env = rec.get("environment")
    if not isinstance(env, str) or env not in SNOWFLAKE_ENVS:
        violations.append(
            _violation(iri, shape, "environment", "enum", f"environment must be one of {sorted(SNOWFLAKE_ENVS)}")
        )


def _validate_observability_dataset(iri: str, shape: str, rec: dict[str, Any], violations: list[dict[str, str]]) -> None:
    kind = rec.get("dataset_kind")
    if not isinstance(kind, str) or kind not in OBSERVABILITY_DATASET_KINDS:
        violations.append(
            _violation(iri, shape, "dataset_kind", "enum", "dataset_kind must be 'OpalPipeline' or 'ObserveDataset'")
        )
    if not _is_non_empty_str(rec.get("name")):
        violations.append(_violation(iri, shape, "name", "required_non_empty", "name must be a non-empty string"))


def _validate_semantic_metric(iri: str, shape: str, rec: dict[str, Any], violations: list[dict[str, str]]) -> None:
    for field in ("term_code", "grain", "timestamp_anchor", "authoritative_mapping"):
        if not _is_non_empty_str(rec.get(field)):
            violations.append(_violation(iri, shape, field, "required_non_empty", f"{field} must be a non-empty string"))


def _validate_claim(iri: str, shape: str, rec: dict[str, Any], violations: list[dict[str, str]]) -> None:
    for field in ("subject", "predicate", "object"):
        if not _is_non_empty_str(rec.get(field)):
            violations.append(_violation(iri, shape, field, "required_non_empty", f"{field} must be a non-empty string"))
    state = rec.get("epistemic_state")
    if not isinstance(state, str) or state not in EPISTEMIC_STATES:
        violations.append(
            _violation(iri, shape, "epistemic_state", "enum", f"epistemic_state must be one of {sorted(EPISTEMIC_STATES)}")
        )
    pointers = rec.get("evidence_pointers")
    if not isinstance(pointers, list) or len(pointers) == 0 or not all(_is_non_empty_str(p) for p in pointers):
        violations.append(
            _violation(
                iri,
                shape,
                "evidence_pointers",
                "required_non_empty_list",
                "evidence_pointers must be a non-empty list of strings",
            )
        )
    if state == "observed_live":
        if "verified_at" not in rec:
            violations.append(
                _violation(
                    iri,
                    shape,
                    "verified_at",
                    "observed_live_requires_verification",
                    "observed_live claim requires ISO-8601 verified_at",
                )
            )
        if not _is_non_empty_str(rec.get("verified_by_command")):
            violations.append(
                _violation(
                    iri,
                    shape,
                    "verified_by_command",
                    "observed_live_requires_verification",
                    "observed_live claim requires verified_by_command",
                )
            )


def _validate_conflict_record(iri: str, shape: str, rec: dict[str, Any], violations: list[dict[str, str]]) -> None:
    claims = rec.get("conflicting_claims")
    if not isinstance(claims, list) or len(claims) < 2 or not all(_is_non_empty_str(c) for c in claims):
        violations.append(
            _violation(iri, shape, "conflicting_claims", "min_items", "conflicting_claims must list at least 2 claim IRIs")
        )
    if not _is_non_empty_str(rec.get("status")):
        violations.append(_violation(iri, shape, "status", "required_non_empty", "status must be a non-empty string"))


def _validate_runbook(iri: str, shape: str, rec: dict[str, Any], violations: list[dict[str, str]]) -> None:
    if not _is_non_empty_str(rec.get("title")):
        violations.append(_violation(iri, shape, "title", "required_non_empty", "title must be a non-empty string"))
    for field in ("last_reviewed_at", "last_executed_verified_at"):
        if field not in rec:
            violations.append(
                _violation(iri, shape, field, "iso_datetime", f"{field} must be a valid ISO-8601 date or timestamp")
            )


def _validate_orchestration_run(iri: str, shape: str, rec: dict[str, Any], violations: list[dict[str, str]]) -> None:
    pat = rec.get("pattern")
    if not isinstance(pat, str) or pat not in ORCHESTRATION_PATTERNS:
        violations.append(
            _violation(iri, shape, "pattern", "enum", f"pattern must be one of {sorted(ORCHESTRATION_PATTERNS)}")
        )
    if not _is_non_empty_str(rec.get("user_prompt_verbatim")):
        violations.append(
            _violation(iri, shape, "user_prompt_verbatim", "required_non_empty", "user_prompt_verbatim must be a non-empty string")
        )


def _validate_delegation_edge(iri: str, shape: str, rec: dict[str, Any], violations: list[dict[str, str]]) -> None:
    et = rec.get("edge_type")
    if not isinstance(et, str) or et not in DELEGATION_EDGE_TYPES:
        violations.append(
            _violation(iri, shape, "edge_type", "enum", f"edge_type must be one of {sorted(DELEGATION_EDGE_TYPES)}")
        )
    for field in ("source_session", "target_session"):
        if not _is_non_empty_str(rec.get(field)):
            violations.append(_violation(iri, shape, field, "required_non_empty", f"{field} must be a non-empty string"))


def _validate_copilot_contract(iri: str, shape: str, rec: dict[str, Any], violations: list[dict[str, str]]) -> None:
    repo = rec.get("repo")
    if not isinstance(repo, str) or not REPO_SLUG_RE.match(repo):
        violations.append(_violation(iri, shape, "repo", "repo_format", "repo must be 'owner/name'"))
    pr_num = rec.get("pr_number")
    if not _is_strict_int(pr_num) or pr_num < 1:
        violations.append(_violation(iri, shape, "pr_number", "positive_int", "pr_number must be an integer >= 1"))
    if not _is_non_empty_str(rec.get("head_oid")):
        violations.append(_violation(iri, shape, "head_oid", "required_non_empty", "head_oid must be a non-empty git SHA"))
    copilot_reviewed = rec.get("copilot_reviewed_head")
    if not isinstance(copilot_reviewed, bool):
        violations.append(_violation(iri, shape, "copilot_reviewed_head", "bool", "copilot_reviewed_head must be a boolean"))
    unresolved = rec.get("unresolved_threads_count")
    if not _is_strict_int(unresolved) or unresolved < 0:
        violations.append(
            _violation(iri, shape, "unresolved_threads_count", "non_negative_int", "unresolved_threads_count must be an int >= 0")
        )
    unaddressed = rec.get("unaddressed_head_comments_count")
    if not _is_strict_int(unaddressed) or unaddressed < 0:
        violations.append(
            _violation(
                iri,
                shape,
                "unaddressed_head_comments_count",
                "non_negative_int",
                "unaddressed_head_comments_count must be an int >= 0",
            )
        )
    ci_state = rec.get("ci_state")
    if not _is_non_empty_str(ci_state):
        violations.append(_violation(iri, shape, "ci_state", "required_non_empty", "ci_state must be a non-empty string"))
    incomplete_pagination = rec.get("incomplete_pagination", False)
    invalid_dispositions = rec.get("invalid_resolved_dispositions_count", 0)
    changes_requested = rec.get("head_changes_requested_count", 0)
    merge_eligible = rec.get("merge_eligible")
    if not isinstance(merge_eligible, bool):
        violations.append(_violation(iri, shape, "merge_eligible", "bool", "merge_eligible must be a boolean"))
    elif merge_eligible is True:
        if copilot_reviewed is not True:
            violations.append(
                _violation(
                    iri,
                    shape,
                    "merge_eligible",
                    "copilot_head_required",
                    "merge_eligible cannot be True when copilot_reviewed_head is not True",
                )
            )
        if _is_strict_int(unresolved) and unresolved > 0:
            violations.append(
                _violation(
                    iri,
                    shape,
                    "merge_eligible",
                    "zero_unresolved_threads_required",
                    "merge_eligible cannot be True when unresolved_threads_count > 0",
                )
            )
        if _is_strict_int(unaddressed) and unaddressed > 0:
            violations.append(
                _violation(
                    iri,
                    shape,
                    "merge_eligible",
                    "zero_unaddressed_head_comments_required",
                    "merge_eligible cannot be True when unaddressed_head_comments_count > 0",
                )
            )
        if not isinstance(ci_state, str) or ci_state not in PASSING_CI_STATES:
            violations.append(
                _violation(
                    iri,
                    shape,
                    "merge_eligible",
                    "passing_ci_required",
                    f"merge_eligible cannot be True when ci_state is {ci_state!r}",
                )
            )
        if incomplete_pagination is True:
            violations.append(
                _violation(
                    iri,
                    shape,
                    "merge_eligible",
                    "complete_pagination_required",
                    "merge_eligible cannot be True when incomplete_pagination is True",
                )
            )
        if _is_strict_int(invalid_dispositions) and invalid_dispositions > 0:
            violations.append(
                _violation(
                    iri,
                    shape,
                    "merge_eligible",
                    "valid_dispositions_required",
                    "merge_eligible cannot be True when invalid_resolved_dispositions_count > 0",
                )
            )
        if _is_strict_int(changes_requested) and changes_requested > 0:
            violations.append(
                _violation(
                    iri,
                    shape,
                    "merge_eligible",
                    "no_changes_requested_required",
                    "merge_eligible cannot be True when head_changes_requested_count > 0",
                )
            )


def _validate_copilot_review_round(iri: str, shape: str, rec: dict[str, Any], violations: list[dict[str, str]]) -> None:
    repo = rec.get("repo")
    if not isinstance(repo, str) or not REPO_SLUG_RE.match(repo):
        violations.append(_violation(iri, shape, "repo", "repo_format", "repo must be 'owner/name'"))
    pr_num = rec.get("pr_number")
    if not _is_strict_int(pr_num) or pr_num < 1:
        violations.append(_violation(iri, shape, "pr_number", "positive_int", "pr_number must be an integer >= 1"))
    if not _is_non_empty_str(rec.get("head_oid")):
        violations.append(_violation(iri, shape, "head_oid", "required_non_empty", "head_oid must be a non-empty git SHA"))
    round_idx = rec.get("round_index")
    if not _is_strict_int(round_idx) or round_idx < 1:
        violations.append(_violation(iri, shape, "round_index", "positive_int", "round_index must be an integer >= 1"))
    findings = rec.get("findings_count")
    if not _is_strict_int(findings) or findings < 0:
        violations.append(_violation(iri, shape, "findings_count", "non_negative_int", "findings_count must be an int >= 0"))


def _validate_copilot_review_thread(iri: str, shape: str, rec: dict[str, Any], violations: list[dict[str, str]]) -> None:
    if not _is_non_empty_str(rec.get("thread_id")):
        violations.append(_violation(iri, shape, "thread_id", "required_non_empty", "thread_id must be a non-empty string"))
    if not _is_non_empty_str(rec.get("path")):
        violations.append(_violation(iri, shape, "path", "required_non_empty", "path must be a non-empty string"))
    is_resolved = rec.get("is_resolved")
    if not isinstance(is_resolved, bool):
        violations.append(_violation(iri, shape, "is_resolved", "bool", "is_resolved must be a boolean"))
    disposition = rec.get("disposition")
    if not isinstance(disposition, str) or disposition not in COPILOT_THREAD_DISPOSITIONS:
        violations.append(
            _violation(
                iri,
                shape,
                "disposition",
                "enum",
                f"disposition must be one of {sorted(COPILOT_THREAD_DISPOSITIONS)}",
            )
        )
    if is_resolved is True:
        if disposition == "open":
            violations.append(
                _violation(
                    iri,
                    shape,
                    "disposition",
                    "resolved_requires_closed_disposition",
                    "is_resolved=True cannot have disposition='open'",
                )
            )
        elif disposition == "fixed_in_commit" and not _is_non_empty_str(rec.get("fix_commit_oid")):
            violations.append(
                _violation(
                    iri,
                    shape,
                    "fix_commit_oid",
                    "fixed_requires_commit_oid",
                    "is_resolved=True with disposition='fixed_in_commit' requires non-empty fix_commit_oid",
                )
            )
        elif disposition == "rebutted_with_evidence" and not _is_non_empty_str(rec.get("evidence_reply")):
            violations.append(
                _violation(
                    iri,
                    shape,
                    "evidence_reply",
                    "rebuttal_requires_evidence_reply",
                    "is_resolved=True with disposition='rebutted_with_evidence' requires non-empty evidence_reply",
                )
            )


def _validate_simple_required(iri: str, shape: str, rec: dict[str, Any], violations: list[dict[str, str]]) -> None:
    spec = KNOWN_SHAPES[shape]
    for field in spec["required_properties"]:
        val = rec.get(field)
        if field == "ok":
            if not isinstance(val, bool):
                violations.append(_violation(iri, shape, field, "bool", f"{field} must be a boolean"))
        elif field == "evidence_pointers":
            if not isinstance(val, list) or len(val) == 0 or not all(_is_non_empty_str(p) for p in val):
                violations.append(
                    _violation(iri, shape, field, "required_non_empty_list", f"{field} must be a non-empty list of strings")
                )
        elif not _is_non_empty_str(val):
            violations.append(_violation(iri, shape, field, "required_non_empty", f"{field} must be a non-empty string"))


SHAPE_VALIDATORS = {
    "sf-infra:Service": _validate_service,
    "sf-infra:InfrastructureNode": _validate_infra_node,
    "sf-lineage:WarehouseAsset": _validate_warehouse_asset,
    "sf-lineage:ObservabilityDataset": _validate_observability_dataset,
    "sf-lineage:SemanticMetric": _validate_semantic_metric,
    "sf-epistemic:Claim": _validate_claim,
    "sf-epistemic:ConflictRecord": _validate_conflict_record,
    "sf-epistemic:RunbookDocument": _validate_runbook,
    "sf:TrajectorySession": _validate_simple_required,
    "sf:OrchestrationRun": _validate_orchestration_run,
    "sf:DelegationEdge": _validate_delegation_edge,
    "sf:ToolAction": _validate_simple_required,
    "sf:GateVerdict": _validate_simple_required,
    "sf:FailurePattern": _validate_simple_required,
    "sf:DistilledLesson": _validate_simple_required,
    "sf:CopilotPRConvergenceContract": _validate_copilot_contract,
    "sf:CopilotReviewRound": _validate_copilot_review_round,
    "sf:CopilotReviewThread": _validate_copilot_review_thread,
}


def validate_ontology_record(record: dict[str, Any]) -> dict[str, Any]:
    violations: list[dict[str, str]] = []
    if not isinstance(record, dict):
        violations.append(_violation("", "", "@record", "type", "Record must be a JSON object"))
        return {"ok": False, "record_count": 1, "violation_count": len(violations), "violations": violations}

    iri = _record_id(record)
    shape = _record_type(record)

    iri_match = IRI_RE.match(iri)
    if not iri_match:
        violations.append(
            _violation(
                iri,
                shape,
                "id",
                "canonical_iri",
                "IRI must match ^urn:sf:(infra|lineage|epistemic|sf):[a-z0-9_.-]+:[a-z0-9_./:-]+$",
            )
        )

    prefix = shape.split(":", 1)[0] if ":" in shape else ""
    if prefix not in PREFIX_TO_MODULE or shape not in KNOWN_SHAPES:
        violations.append(
            _violation(iri, shape, "type", "closed_world_shape", f"Unknown ontology shape: {shape!r}")
        )
    else:
        expected_mod = PREFIX_TO_MODULE[prefix]
        if iri_match and iri_match.group(1) != expected_mod:
            violations.append(
                _violation(
                    iri,
                    shape,
                    "id",
                    "module_namespace_match",
                    f"Shape {shape} requires IRI module urn:sf:{expected_mod}:",
                )
            )
        _check_closed_world_and_types(iri, shape, record, violations)
        SHAPE_VALIDATORS[shape](iri, shape, record, violations)

    return {
        "ok": len(violations) == 0,
        "record_count": 1,
        "violation_count": len(violations),
        "violations": violations,
    }


def validate_ontology_bundle(records: list[dict[str, Any]]) -> dict[str, Any]:
    all_violations: list[dict[str, str]] = []
    seen_iris: set[str] = set()
    node_env_by_iri: dict[str, str] = {}

    for rec in records:
        if isinstance(rec, dict) and _record_type(rec) == "sf-infra:InfrastructureNode":
            rid = _record_id(rec)
            env = rec.get("deployment_environment")
            if rid and isinstance(env, str):
                node_env_by_iri[rid] = env

    for rec in records:
        res = validate_ontology_record(rec)
        all_violations.extend(res["violations"])
        if isinstance(rec, dict):
            rid = _record_id(rec)
            if rid:
                if rid in seen_iris:
                    all_violations.append(
                        _violation(rid, _record_type(rec), "id", "unique_iri", f"Duplicate IRI in bundle: {rid}")
                    )
                seen_iris.add(rid)
            if _record_type(rec) == "sf-infra:InfrastructureNode":
                src_env = rec.get("deployment_environment")
                edges = rec.get("edges")
                if src_env == "dev" and isinstance(edges, list):
                    for idx, edge in enumerate(edges):
                        if not isinstance(edge, dict):
                            continue
                        target_iri = edge.get("target")
                        if not isinstance(target_iri, str):
                            continue
                        relation = edge.get("relation")
                        if target_iri in node_env_by_iri and node_env_by_iri[target_iri] == "prod" and relation != "promotes_to":
                            all_violations.append(
                                _violation(
                                    rid,
                                    "sf-infra:InfrastructureNode",
                                    f"edges[{idx}]",
                                    "cross_env_isolation",
                                    f"dev node cannot link to prod node {target_iri} unless relation == 'promotes_to'",
                                )
                            )

    return {
        "ok": len(all_violations) == 0,
        "record_count": len(records),
        "violation_count": len(all_violations),
        "violations": all_violations,
    }


def build_copilot_convergence_contract(
    *,
    repo: str,
    pr_number: int,
    head_oid: str,
    copilot_reviewed_head: bool,
    unresolved_threads_count: int,
    unaddressed_head_comments_count: int,
    ci_state: str,
    incomplete_pagination: bool = False,
    invalid_resolved_dispositions_count: int = 0,
    head_changes_requested_count: int = 0,
) -> dict[str, Any]:
    repo_slug = re.sub(r"[^a-z0-9_.-]+", "-", repo.lower()).strip("-") or "unknown"
    head_short = re.sub(r"[^a-z0-9]+", "", head_oid.lower())[:12] or "unknown"
    merge_eligible = (
        copilot_reviewed_head is True
        and unresolved_threads_count == 0
        and unaddressed_head_comments_count == 0
        and ci_state in PASSING_CI_STATES
        and incomplete_pagination is False
        and invalid_resolved_dispositions_count == 0
        and head_changes_requested_count == 0
    )
    iri = f"urn:sf:sf:copilot_pr_contract:{repo_slug}:pr-{pr_number}:{head_short}"
    return {
        "@context": ONTOLOGY_JSONLD_CONTEXT,
        "@id": iri,
        "@type": "sf:CopilotPRConvergenceContract",
        "id": iri,
        "type": "sf:CopilotPRConvergenceContract",
        "repo": repo,
        "pr_number": pr_number,
        "head_oid": head_oid or "unknown",
        "copilot_reviewed_head": copilot_reviewed_head,
        "unresolved_threads_count": unresolved_threads_count,
        "unaddressed_head_comments_count": unaddressed_head_comments_count,
        "ci_state": ci_state,
        "incomplete_pagination": incomplete_pagination,
        "invalid_resolved_dispositions_count": invalid_resolved_dispositions_count,
        "head_changes_requested_count": head_changes_requested_count,
        "merge_eligible": merge_eligible,
    }


def run_ontology_validate(file_path: str | Path) -> dict[str, Any]:
    path = Path(file_path).expanduser().resolve()
    if not path.is_file():
        return {"ok": False, "error": f"Ontology file not found: {path}"}
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except Exception as exc:
        return {"ok": False, "error": f"Invalid JSON in {path}: {exc}"}

    if isinstance(raw, list):
        return validate_ontology_bundle(raw)
    if isinstance(raw, dict):
        if isinstance(raw.get("@graph"), list):
            return validate_ontology_bundle(raw["@graph"])
        if isinstance(raw.get("records"), list):
            return validate_ontology_bundle(raw["records"])
        return validate_ontology_record(raw)
    return {"ok": False, "error": "Ontology payload must be a JSON object or array"}


def run_ontology_schema() -> dict[str, Any]:
    shape_definitions = {
        name: {
            "sh:closed": True,
            "module": spec["module"],
            "schema_org_type": spec["schema_org_type"],
            "required_properties": list(spec["required_properties"]),
            "optional_properties": list(spec["optional_properties"]),
            "property_types": dict(spec["property_types"]),
            "enum_values": dict(spec["enum_values"]),
            "constraints": list(spec["constraints"]),
        }
        for name, spec in sorted(KNOWN_SHAPES.items())
    }
    return {
        "ok": True,
        "iri_pattern": IRI_RE.pattern,
        "context": ONTOLOGY_JSONLD_CONTEXT,
        "modules": ["sf-infra", "sf-lineage", "sf-epistemic", "sf"],
        "shape_count": len(KNOWN_SHAPES),
        "shapes": sorted(KNOWN_SHAPES.keys()),
        "shape_definitions": shape_definitions,
    }
