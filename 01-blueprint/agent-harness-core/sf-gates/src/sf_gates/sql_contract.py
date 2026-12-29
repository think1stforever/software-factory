from __future__ import annotations

import json
import math
import re
from pathlib import Path
from typing import Any

BANNED_AUTH_RE = re.compile(r"\b(externalbrowser|oauth_authorization_code)\b", re.IGNORECASE)
ACCOUNTADMIN_RE = re.compile(r"\bACCOUNTADMIN\b", re.IGNORECASE)
CREATE_TABLE_RE = re.compile(
    r"\bCREATE\s+(?:OR\s+REPLACE\s+)?(?:(?P<kind>TEMPORARY|TEMP|TRANSIENT)\s+)?TABLE\s+(?:IF\s+NOT\s+EXISTS\s+)?(?P<name>[A-Za-z0-9_.\"']+)",
    re.IGNORECASE,
)
DROP_TABLE_RE = re.compile(
    r"\bDROP\s+TABLE\s+(?:IF\s+EXISTS\s+)?(?P<name>[A-Za-z0-9_.\"']+)",
    re.IGNORECASE,
)
CLONE_RE = re.compile(r"\bCLONE\b", re.IGNORECASE)
CROSS_JOIN_RE = re.compile(r"\bCROSS\s+JOIN\b", re.IGNORECASE)
SQL_RESERVED_JOIN_KEYWORDS = (
    r"ON|USING|INNER|LEFT|RIGHT|FULL|CROSS|JOIN|WHERE|GROUP|ORDER|QUALIFY|LIMIT|HAVING|UNION|EXCEPT|INTERSECT|WINDOW|SET|INTO|VALUES"
)
JOIN_CLAUSE_RE = re.compile(
    rf"\b(?:(?:LEFT|RIGHT|FULL|INNER)\s+(?:OUTER\s+)?)?JOIN\s+[A-Za-z0-9_.\"']+(?:\s+(?:AS\s+[A-Za-z0-9_\"']+|(?!(?:{SQL_RESERVED_JOIN_KEYWORDS})\b)[A-Za-z0-9_\"']+))?",
    re.IGNORECASE,
)
JOIN_CONDITION_RE = re.compile(r"^\s*(?:ON|USING)\b", re.IGNORECASE)
COMMA_FROM_JOIN_RE = re.compile(
    rf"\bFROM\s+[A-Za-z0-9_.\"']+(?:\s+(?:AS\s+[A-Za-z0-9_\"']+|(?!(?:{SQL_RESERVED_JOIN_KEYWORDS})\b)[A-Za-z0-9_\"']+))?\s*,\s*[A-Za-z0-9_.\"']+",
    re.IGNORECASE,
)
GRAIN_KEY_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_.\"']*$")


def _parse_nonneg_finite_number(
    value: Any,
    field_name: str,
    *,
    strictly_positive: bool = False,
) -> tuple[float | None, str | None]:
    if value is None or isinstance(value, bool):
        return None, f"Invalid numeric metric/threshold {field_name}: got {value!r}"
    if isinstance(value, (int, float)):
        try:
            num = float(value)
        except (ValueError, TypeError, OverflowError):
            return None, f"Out-of-range numeric metric/threshold {field_name}: got {value!r}"
    elif isinstance(value, str):
        stripped = value.strip()
        if not stripped:
            return None, f"Invalid numeric metric/threshold {field_name}: got {value!r}"
        try:
            num = float(stripped)
        except (ValueError, TypeError, OverflowError):
            return None, f"Invalid numeric metric/threshold {field_name}: got {value!r}"
    else:
        return None, f"Invalid numeric metric/threshold {field_name}: got {value!r}"
    if not math.isfinite(num):
        return None, f"Non-finite numeric metric/threshold {field_name}: got {value!r}"
    if strictly_positive and num <= 0:
        return None, f"Threshold {field_name} must be > 0: got {value!r}"
    if not strictly_positive and num < 0:
        return None, f"Negative numeric metric/threshold {field_name}: got {value!r}"
    return num, None


def _parse_nonneg_int(
    value: Any,
    field_name: str,
) -> tuple[int | None, str | None]:
    if value is None or isinstance(value, bool):
        return None, f"Invalid integer count {field_name}: got {value!r}"
    if isinstance(value, int):
        try:
            as_float = float(value)
        except (ValueError, TypeError, OverflowError):
            return None, f"Out-of-range integer count {field_name}: got {value!r}"
        if not math.isfinite(as_float):
            return None, f"Out-of-range integer count {field_name}: got {value!r}"
        if value < 0:
            return None, f"Negative integer count {field_name}: got {value!r}"
        return value, None
    if isinstance(value, float):
        if not math.isfinite(value):
            return None, f"Non-finite integer count {field_name}: got {value!r}"
        if value < 0:
            return None, f"Negative integer count {field_name}: got {value!r}"
        if not value.is_integer():
            return None, f"Fractional integer count {field_name}: got {value!r}"
        try:
            return int(value), None
        except (ValueError, TypeError, OverflowError):
            return None, f"Out-of-range integer count {field_name}: got {value!r}"
    return None, f"Invalid integer count {field_name}: got {value!r}"


def _parse_finite_non_negative(
    value: Any,
    field_name: str,
    *,
    strictly_positive: bool = False,
) -> tuple[float | None, str | None]:
    return _parse_nonneg_finite_number(
        value,
        field_name,
        strictly_positive=strictly_positive,
    )


def _table_basename(raw_name: str) -> str:
    cleaned = raw_name.strip().strip('"').strip("'")
    if "." in cleaned:
        cleaned = cleaned.split(".")[-1].strip('"').strip("'")
    return cleaned.upper()


def _normalize_grain_keys(raw_keys: list[str] | None) -> list[str]:
    if not raw_keys:
        return []
    cleaned: list[str] = []
    for item in raw_keys:
        key = str(item).strip()
        if key and GRAIN_KEY_RE.fullmatch(key):
            cleaned.append(key)
    return cleaned


def _build_grain_law_sql(grain_keys: list[str], target_expr: str) -> str:
    if len(grain_keys) == 1:
        distinct_expr = grain_keys[0]
    else:
        distinct_expr = f"HASH({', '.join(grain_keys)})"
    cleaned_target = target_expr.strip().rstrip(";") or "TARGET_QUERY"
    return (
        f"SELECT COUNT(*) AS row_count, "
        f"COUNT(DISTINCT {distinct_expr}) AS distinct_grain_count, "
        f"COUNT(*) - COUNT(DISTINCT {distinct_expr}) AS duplicate_grain_rows "
        f"FROM ({cleaned_target}) AS _grain_check"
    )


def _parse_int_alias_group(
    source: dict[str, Any],
    keys: tuple[str, ...],
    *,
    label: str,
    group_name: str,
) -> tuple[bool, int | None, list[str]]:
    present = [k for k in keys if k in source]
    if not present:
        return False, None, []
    errs: list[str] = []
    parsed: list[tuple[str, int]] = []
    for k in present:
        val, err = _parse_nonneg_int(source[k], k)
        if err:
            errs.append(f"{label}: {err}")
        elif val is not None:
            parsed.append((k, val))
    if not parsed:
        return True, None, errs
    unique_vals = {v for _, v in parsed}
    if len(unique_vals) > 1:
        detail = ", ".join(f"{k}={v}" for k, v in parsed)
        errs.append(
            f"{label} contradictory_row_count_aliases ({group_name}): {detail}"
        )
        return True, None, errs
    return True, parsed[0][1], errs


def _parse_ratio_alias_group(
    source: dict[str, Any],
    keys: tuple[str, ...],
    *,
    label: str,
) -> tuple[bool, float | None, str | None, list[str]]:
    present = [k for k in keys if k in source]
    if not present:
        return False, None, None, []
    errs: list[str] = []
    parsed: list[tuple[str, float]] = []
    for k in present:
        val, err = _parse_nonneg_finite_number(source[k], k)
        if err:
            errs.append(f"{label}: {err}")
        elif val is not None:
            parsed.append((k, val))
    if not parsed:
        return True, None, present[0], errs
    first_key, first_val = parsed[0]
    for k, val in parsed[1:]:
        if abs(val - first_val) > 1e-9:
            detail = ", ".join(f"{pk}={pv}" for pk, pv in parsed)
            errs.append(f"{label} contradictory_fanout_ratio_aliases: {detail}")
            return True, None, first_key, errs
    return True, first_val, first_key, errs


def _check_grain_and_fanout_metrics(
    metrics_source: dict[str, Any],
    *,
    max_join_fanout_ratio: float | None,
    label: str,
    require_grain_metrics: bool = False,
    require_fanout_metrics: bool = False,
) -> tuple[list[str], dict[str, Any]]:
    violations: list[str] = []
    extra_deltas: dict[str, Any] = {}

    if not isinstance(metrics_source, dict):
        return [f"{label} metrics payload must be a JSON object"], extra_deltas

    has_row, row_count, row_errs = _parse_int_alias_group(
        metrics_source,
        ("row_count", "total_rows"),
        label=label,
        group_name="grain_row_count",
    )
    has_distinct, distinct_grain_count, dist_errs = _parse_int_alias_group(
        metrics_source,
        ("distinct_grain_count", "distinct_grain_rows"),
        label=label,
        group_name="distinct_grain_count",
    )

    if has_row or has_distinct or require_grain_metrics:
        violations.extend(row_errs)
        violations.extend(dist_errs)
        if not has_row or not has_distinct:
            if (
                require_grain_metrics
                or (has_row and not has_distinct and "distinct_grain_count" in metrics_source)
                or (has_distinct and not has_row)
            ):
                violations.append(
                    f"{label} missing required grain metrics (row_count/total_rows and distinct_grain_count/distinct_grain_rows)"
                )
        elif row_count is not None and distinct_grain_count is not None:
            extra_deltas["duplicate_grain_rows"] = row_count - distinct_grain_count
            if distinct_grain_count > row_count:
                violations.append(
                    f"{label} invalid grain metrics: distinct_grain_count ({distinct_grain_count}) > row_count ({row_count})"
                )
            elif row_count > distinct_grain_count:
                violations.append(
                    f"{label} failed grain uniqueness law: row_count ({row_count}) > distinct_grain_count ({distinct_grain_count})"
                )

    has_direct_ratio, direct_ratio, ratio_key, ratio_errs = _parse_ratio_alias_group(
        metrics_source,
        ("join_fanout_ratio", "fanout_ratio"),
        label=label,
    )
    violations.extend(ratio_errs)

    has_pre, pre_rows, pre_errs = _parse_int_alias_group(
        metrics_source,
        ("pre_join_row_count", "input_rows", "source_row_count"),
        label=label,
        group_name="pre_join_row_count",
    )
    has_post, post_rows, post_errs = _parse_int_alias_group(
        metrics_source,
        ("post_join_row_count", "output_rows"),
        label=label,
        group_name="post_join_row_count",
    )
    violations.extend(pre_errs)
    violations.extend(post_errs)

    derived_ratio: float | None = None
    if has_pre or has_post:
        if not (has_pre and has_post):
            violations.append(
                f"{label} incomplete_fanout_row_counts: both pre_join_row_count and post_join_row_count are required"
            )
        elif pre_rows is not None and post_rows is not None:
            if row_count is not None and row_count != post_rows:
                violations.append(
                    f"{label} contradictory_row_count_aliases (post_join_row_count): row_count={row_count}, post_join_row_count={post_rows}"
                )
            if pre_rows > 0:
                try:
                    derived_ratio = post_rows / pre_rows
                except OverflowError:
                    violations.append(f"{label}: fan-out ratio overflow from counts")
                    derived_ratio = None
            elif post_rows > 0:
                derived_ratio = float("inf")
            else:
                derived_ratio = 0.0

    if not has_direct_ratio and not (has_pre or has_post) and require_fanout_metrics:
        violations.append(
            f"{label} missing required fan-out metrics (join_fanout_ratio or pre_join_row_count + post_join_row_count)"
        )

    if direct_ratio is not None and derived_ratio is not None:
        if not math.isfinite(derived_ratio) or abs(direct_ratio - derived_ratio) > 1e-6:
            violations.append(
                f"{label} inconsistent_fanout_metrics: explicit {ratio_key} ({direct_ratio}) != derived ratio ({derived_ratio})"
            )

    authoritative_ratio = derived_ratio if (has_pre or has_post) else direct_ratio

    if authoritative_ratio is not None and max_join_fanout_ratio is not None:
        extra_deltas["join_fanout_ratio"] = (
            round(authoritative_ratio, 6) if math.isfinite(authoritative_ratio) else "inf"
        )
        if authoritative_ratio > max_join_fanout_ratio:
            violations.append(
                f"Join fan-out ratio {authoritative_ratio:.4f} exceeds max_join_fanout_ratio {max_join_fanout_ratio:.4f}"
            )

    return violations, extra_deltas


def _detect_static_fanout_hazards(sql_text: str, *, allow_cross_join: bool) -> list[str]:
    if allow_cross_join:
        return []
    warnings: list[str] = []
    if CROSS_JOIN_RE.search(sql_text):
        warnings.append("Static SQL fan-out hazard: CROSS JOIN detected without allow_cross_join=true")
    if COMMA_FROM_JOIN_RE.search(sql_text):
        warnings.append("Static SQL fan-out hazard: comma join in FROM clause without explicit ON/USING")
    unqualified_joins = 0
    for match in JOIN_CLAUSE_RE.finditer(sql_text):
        prefix = sql_text[max(0, match.start() - 12) : match.start()].upper()
        if prefix.rstrip().endswith("CROSS") or prefix.rstrip().endswith("NATURAL"):
            continue
        trailing = sql_text[match.end() :]
        if not JOIN_CONDITION_RE.match(trailing):
            unqualified_joins += 1
    if unqualified_joins > 0:
        warnings.append(
            f"Static SQL fan-out hazard: {unqualified_joins} JOIN clause(s) missing ON/USING predicate"
        )
    return warnings


def _compare_outcome_manifests(
    baseline: dict[str, Any],
    candidate: dict[str, Any],
    max_null_rate_delta: float,
    max_row_pct_delta: float,
) -> tuple[list[str], dict[str, Any]]:
    violations: list[str] = []
    deltas: dict[str, Any] = {}

    if not isinstance(baseline, dict) or not isinstance(candidate, dict):
        return ["Baseline and candidate manifests must be JSON objects"], deltas

    if "row_count" in baseline and "row_count" in candidate:
        b_rows, b_err = _parse_nonneg_int(baseline["row_count"], "baseline.row_count")
        c_rows, c_err = _parse_nonneg_int(candidate["row_count"], "candidate.row_count")
        if b_err:
            violations.append(b_err)
        if c_err:
            violations.append(c_err)
        if b_rows is not None and c_rows is not None:
            pct_delta = abs(c_rows - b_rows) / b_rows if b_rows > 0 else (0.0 if c_rows == 0 else 1.0)
            deltas["row_count_pct_delta"] = round(pct_delta, 6)
            if pct_delta > max_row_pct_delta:
                violations.append(
                    f"Row count delta {pct_delta:.4f} exceeds max {max_row_pct_delta:.4f}"
                )

    if "null_rate" in baseline and "null_rate" in candidate:
        b_nr, b_err = _parse_finite_non_negative(baseline["null_rate"], "baseline.null_rate")
        c_nr, c_err = _parse_finite_non_negative(candidate["null_rate"], "candidate.null_rate")
        if b_err:
            violations.append(b_err)
        if c_err:
            violations.append(c_err)
        if b_nr is not None and c_nr is not None:
            nr_delta = abs(c_nr - b_nr)
            deltas["null_rate_delta"] = round(nr_delta, 6)
            if nr_delta > max_null_rate_delta:
                violations.append(
                    f"Null rate delta {nr_delta:.4f} exceeds max {max_null_rate_delta:.4f}"
                )

    if "pk_unique" in candidate and not bool(candidate["pk_unique"]):
        violations.append("Candidate failed PK grain uniqueness check (pk_unique=false)")

    if "latency_ms" in baseline and "latency_ms" in candidate:
        b_lat, b_err = _parse_finite_non_negative(baseline["latency_ms"], "baseline.latency_ms")
        c_lat, c_err = _parse_finite_non_negative(candidate["latency_ms"], "candidate.latency_ms")
        if b_err:
            violations.append(b_err)
        if c_err:
            violations.append(c_err)
        if b_lat is not None and c_lat is not None:
            deltas["latency_ms_delta"] = round(c_lat - b_lat, 2)

    if "scanned_bytes" in baseline and "scanned_bytes" in candidate:
        b_sb, b_err = _parse_finite_non_negative(baseline["scanned_bytes"], "baseline.scanned_bytes")
        c_sb, c_err = _parse_finite_non_negative(candidate["scanned_bytes"], "candidate.scanned_bytes")
        if b_err:
            violations.append(b_err)
        if c_err:
            violations.append(c_err)
        if b_sb is not None and c_sb is not None:
            deltas["scanned_bytes_delta"] = int(c_sb) - int(b_sb)

    return violations, deltas


def run_sql_contract(
    *,
    file_path: str | Path,
    allow_accountadmin: bool = False,
    baseline_json: str | Path | None = None,
    candidate_json: str | Path | None = None,
    max_null_rate_delta: float = 0.02,
    max_row_pct_delta: float = 0.05,
    grain_keys: list[str] | None = None,
    max_join_fanout_ratio: float | None = None,
) -> dict[str, Any]:
    target = Path(file_path).expanduser()
    if not target.exists():
        return {"ok": False, "errors": [f"File not found: {target}"]}

    raw = target.read_text(encoding="utf-8")
    errors: list[str] = []
    warnings: list[str] = []
    isolation_tier = "tier3_readonly"

    nr_limit, nr_err = _parse_finite_non_negative(max_null_rate_delta, "max_null_rate_delta")
    if nr_err:
        errors.append(nr_err)
    row_limit, row_err = _parse_finite_non_negative(max_row_pct_delta, "max_row_pct_delta")
    if row_err:
        errors.append(row_err)

    sql_text = raw
    manifest: dict[str, Any] | None = None
    if target.suffix.lower() == ".json":
        try:
            loaded = json.loads(raw)
            if not isinstance(loaded, dict):
                return {"ok": False, "errors": ["Invalid JSON manifest: root must be an object"]}
            manifest = loaded
            sql_text = str(manifest.get("sql", ""))
        except Exception as exc:
            return {"ok": False, "errors": [f"Invalid JSON manifest: {exc}"]}

    if BANNED_AUTH_RE.search(sql_text) or BANNED_AUTH_RE.search(raw):
        errors.append("Banned non-PAT Snowflake authenticator detected (externalbrowser/oauth_authorization_code)")

    if ACCOUNTADMIN_RE.search(sql_text) and not allow_accountadmin:
        errors.append("ACCOUNTADMIN usage blocked without --allow-accountadmin")

    created_staging: set[str] = set()
    dropped_tables: set[str] = set()
    for m in DROP_TABLE_RE.finditer(sql_text):
        dropped_tables.add(_table_basename(m.group("name")))

    for m in CREATE_TABLE_RE.finditer(sql_text):
        kind = (m.group("kind") or "").upper()
        base = _table_basename(m.group("name"))
        if kind in {"TEMPORARY", "TEMP"}:
            if isolation_tier == "tier3_readonly":
                isolation_tier = "tier1_temporary"
        elif kind == "TRANSIENT":
            isolation_tier = "tier2_transient_or_clone"
            if base.startswith(("TMP_", "STG_")):
                created_staging.add(base)
        else:
            if base.startswith(("TMP_", "STG_")):
                isolation_tier = "tier2_transient_or_clone"
                created_staging.add(base)

    if CLONE_RE.search(sql_text) and isolation_tier == "tier3_readonly":
        isolation_tier = "tier2_transient_or_clone"

    orphans = sorted(created_staging - dropped_tables)
    if orphans:
        errors.append(f"Unpaired TMP_/STG_ table creation without DROP TABLE cleanup: {orphans}")

    allow_cross_join = bool(manifest.get("allow_cross_join", False)) if manifest is not None else False
    warnings.extend(_detect_static_fanout_hazards(sql_text, allow_cross_join=allow_cross_join))

    effective_grain_keys = _normalize_grain_keys(
        grain_keys if grain_keys is not None else (manifest.get("grain_keys") if manifest is not None else None)
    )

    fanout_explicit = max_join_fanout_ratio is not None or (
        manifest is not None and "max_join_fanout_ratio" in manifest
    )
    raw_max_fanout = (
        max_join_fanout_ratio
        if max_join_fanout_ratio is not None
        else (manifest["max_join_fanout_ratio"] if manifest is not None and "max_join_fanout_ratio" in manifest else 1.0)
    )
    effective_max_fanout, fanout_err = _parse_finite_non_negative(
        raw_max_fanout,
        "max_join_fanout_ratio",
        strictly_positive=True,
    )
    if fanout_err:
        errors.append(fanout_err)

    grain_law_sql: str | None = None
    if effective_grain_keys:
        target_expr = (
            str(manifest.get("target_table") or manifest.get("sql") or "TARGET_QUERY")
            if manifest is not None
            else (sql_text.strip() or "TARGET_QUERY")
        )
        grain_law_sql = _build_grain_law_sql(effective_grain_keys, target_expr)

    deltas: dict[str, Any] = {}
    if manifest is not None:
        if "baseline" in manifest and "candidate" in manifest:
            if nr_limit is not None and row_limit is not None:
                cmp_errs, deltas = _compare_outcome_manifests(
                    manifest["baseline"],
                    manifest["candidate"],
                    nr_limit,
                    row_limit,
                )
                errors.extend(cmp_errs)
            gf_errs, gf_deltas = _check_grain_and_fanout_metrics(
                manifest["candidate"],
                max_join_fanout_ratio=effective_max_fanout,
                label="Candidate",
                require_grain_metrics=bool(effective_grain_keys),
                require_fanout_metrics=fanout_explicit,
            )
            errors.extend(gf_errs)
            deltas.update(gf_deltas)
        else:
            if "pk_unique" in manifest and not bool(manifest["pk_unique"]):
                errors.append("Manifest failed PK grain uniqueness check")
            gf_errs, gf_deltas = _check_grain_and_fanout_metrics(
                manifest,
                max_join_fanout_ratio=effective_max_fanout,
                label="Candidate",
                require_grain_metrics=bool(effective_grain_keys),
                require_fanout_metrics=fanout_explicit,
            )
            errors.extend(gf_errs)
            deltas.update(gf_deltas)

    if baseline_json and candidate_json:
        try:
            b_data = json.loads(Path(baseline_json).expanduser().read_text(encoding="utf-8"))
            c_data = json.loads(Path(candidate_json).expanduser().read_text(encoding="utf-8"))
        except Exception as exc:
            errors.append(f"Invalid baseline/candidate JSON: {exc}")
        else:
            if nr_limit is not None and row_limit is not None:
                cmp_errs, deltas = _compare_outcome_manifests(
                    b_data,
                    c_data,
                    nr_limit,
                    row_limit,
                )
                errors.extend(cmp_errs)
            gf_errs, gf_deltas = _check_grain_and_fanout_metrics(
                c_data,
                max_join_fanout_ratio=effective_max_fanout,
                label="Candidate",
                require_grain_metrics=bool(effective_grain_keys),
                require_fanout_metrics=fanout_explicit,
            )
            errors.extend(gf_errs)
            deltas.update(gf_deltas)

    result: dict[str, Any] = {
        "ok": len(errors) == 0,
        "file": str(target),
        "isolation_tier": isolation_tier,
        "deltas": deltas,
        "errors": errors,
        "warnings": warnings,
    }
    if grain_law_sql is not None:
        result["grain_keys"] = effective_grain_keys
        result["grain_law_sql"] = grain_law_sql
    return result
