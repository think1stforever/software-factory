from __future__ import annotations

import json
import math
import re
from pathlib import Path
from typing import Any

TIMECHART_OR_BIN_RE = re.compile(r"\b(timechart|align|bin)\b", re.IGNORECASE)
TZ_EXPLICIT_RE = re.compile(r"(America/Los_Angeles|UTC|timezone\s*[:=])", re.IGNORECASE)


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


def run_opal_contract(
    *,
    file_path: str | Path,
    min_rows: int = 1,
    max_latency_ms: float | None = None,
    grain_keys: list[str] | None = None,
    max_fanout_ratio: float | None = None,
) -> dict[str, Any]:
    target = Path(file_path).expanduser()
    if not target.exists():
        return {"ok": False, "errors": [f"File not found: {target}"]}

    raw = target.read_text(encoding="utf-8")
    errors: list[str] = []
    warnings: list[str] = []
    opal_text = raw
    manifest: dict[str, Any] | None = None

    min_rows_val, min_rows_err = _parse_nonneg_int(min_rows, "min_rows")
    if min_rows_err:
        errors.append(min_rows_err)

    max_latency_val: float | None = None
    if max_latency_ms is not None:
        max_latency_val, lat_err = _parse_nonneg_finite_number(max_latency_ms, "max_latency_ms")
        if lat_err:
            errors.append(lat_err)

    if target.suffix.lower() == ".json":
        try:
            loaded = json.loads(raw)
            if not isinstance(loaded, dict):
                return {"ok": False, "errors": ["Invalid JSON manifest: root must be an object"]}
            manifest = loaded
            opal_text = str(manifest.get("opal", manifest.get("query", "")))
        except Exception as exc:
            return {"ok": False, "errors": [f"Invalid JSON manifest: {exc}"]}

    uses_binning = TIMECHART_OR_BIN_RE.search(opal_text) is not None
    tz_in_manifest = bool(manifest and manifest.get("timezone") in {"America/Los_Angeles", "UTC"})
    has_tz = TZ_EXPLICIT_RE.search(opal_text) is not None or tz_in_manifest

    if uses_binning and not has_tz:
        errors.append(
            "OPAL query uses timechart/align/bin without explicit America/Los_Angeles or UTC timezone alignment"
        )

    raw_grain_keys = grain_keys if grain_keys is not None else (manifest.get("grain_keys") if manifest is not None else None)
    effective_grain_keys = [
        str(k).strip()
        for k in (raw_grain_keys or [])
        if str(k).strip()
    ]

    fanout_requested = max_fanout_ratio is not None or (
        manifest is not None and "max_fanout_ratio" in manifest
    )
    effective_max_fanout: float | None = None
    if max_fanout_ratio is not None:
        effective_max_fanout, fanout_err = _parse_nonneg_finite_number(
            max_fanout_ratio,
            "max_fanout_ratio",
            strictly_positive=True,
        )
        if fanout_err:
            errors.append(fanout_err)
    elif manifest is not None and "max_fanout_ratio" in manifest:
        effective_max_fanout, fanout_err = _parse_nonneg_finite_number(
            manifest["max_fanout_ratio"],
            "max_fanout_ratio",
            strictly_positive=True,
        )
        if fanout_err:
            errors.append(fanout_err)

    metrics: dict[str, Any] = {}
    if manifest is not None:
        columns = manifest.get("columns")
        if columns is not None and (not isinstance(columns, list) or len(columns) == 0):
            errors.append("OPAL result schema has empty columns")

        parsed_row_count: int | None = None
        if "row_count" in manifest:
            rc_num, rc_err = _parse_nonneg_int(manifest["row_count"], "row_count")
            if rc_err:
                errors.append(rc_err)
            elif rc_num is not None:
                parsed_row_count = rc_num
                metrics["row_count"] = parsed_row_count
                if min_rows_val is not None and parsed_row_count < min_rows_val:
                    errors.append(
                        f"OPAL result row_count {parsed_row_count} is below min_rows {min_rows_val}"
                    )

        if "latency_ms" in manifest:
            lat_num, lat_err = _parse_nonneg_finite_number(manifest["latency_ms"], "latency_ms")
            if lat_err:
                errors.append(lat_err)
            elif lat_num is not None:
                metrics["latency_ms"] = lat_num
                if max_latency_val is not None and lat_num > max_latency_val:
                    errors.append(f"OPAL query latency {lat_num}ms exceeds max {max_latency_val}ms")

        if "window" in manifest and not manifest["window"]:
            errors.append("OPAL manifest window assertion is empty")

        if "baseline_row_count" in manifest:
            b_num, b_err = _parse_nonneg_int(manifest["baseline_row_count"], "baseline_row_count")
            if b_err:
                errors.append(b_err)
            elif b_num is not None and parsed_row_count is not None:
                metrics["row_count_delta"] = parsed_row_count - b_num

        if effective_grain_keys or "distinct_grain_count" in manifest:
            if "row_count" not in manifest or "distinct_grain_count" not in manifest:
                errors.append(
                    "OPAL manifest missing required grain metrics (row_count and distinct_grain_count)"
                )
            else:
                dg_num, dg_err = _parse_nonneg_int(
                    manifest["distinct_grain_count"],
                    "distinct_grain_count",
                )
                if dg_err:
                    errors.append(dg_err)
                elif dg_num is not None and parsed_row_count is not None:
                    distinct_grain_count = dg_num
                    metrics["distinct_grain_count"] = distinct_grain_count
                    metrics["duplicate_grain_rows"] = parsed_row_count - distinct_grain_count
                    if distinct_grain_count > parsed_row_count:
                        errors.append(
                            f"OPAL manifest invalid grain metrics: distinct_grain_count ({distinct_grain_count}) > row_count ({parsed_row_count})"
                        )
                    elif distinct_grain_count < parsed_row_count:
                        errors.append(
                            f"OPAL result violates grain_keys uniqueness law: distinct_grain_count ({distinct_grain_count}) < row_count ({parsed_row_count})"
                        )

        ratio_present = [k for k in ("fanout_ratio", "join_fanout_ratio") if k in manifest]
        pre_present = [k for k in ("pre_join_row_count", "input_rows", "source_row_count") if k in manifest]
        explicit_post_present = [k for k in ("post_join_row_count", "output_rows") if k in manifest]
        all_post_present = [k for k in ("post_join_row_count", "output_rows", "row_count") if k in manifest]

        has_direct_ratio = bool(ratio_present)
        has_pre = bool(pre_present)
        has_explicit_post = bool(explicit_post_present)
        has_any_post = bool(all_post_present)

        if fanout_requested or has_pre or has_explicit_post or has_direct_ratio:
            direct_ratio: float | None = None
            direct_ratio_key = ratio_present[0] if ratio_present else "fanout_ratio"
            derived_ratio: float | None = None

            if has_direct_ratio:
                parsed_ratios: list[tuple[str, float]] = []
                for rk in ratio_present:
                    parsed_dr, dr_err = _parse_nonneg_finite_number(manifest[rk], rk)
                    if dr_err:
                        errors.append(dr_err)
                    elif parsed_dr is not None:
                        parsed_ratios.append((rk, parsed_dr))
                if parsed_ratios:
                    first_rk, first_rv = parsed_ratios[0]
                    if any(abs(rv - first_rv) > 1e-9 for _, rv in parsed_ratios[1:]):
                        detail = ", ".join(f"{rk}={rv}" for rk, rv in parsed_ratios)
                        errors.append(f"OPAL contradictory_fanout_ratio_aliases: {detail}")
                    else:
                        direct_ratio_key = first_rk
                        direct_ratio = first_rv

            if has_pre or has_explicit_post:
                if not (has_pre and has_any_post):
                    errors.append(
                        "OPAL incomplete_fanout_row_counts: both pre_join_row_count and post_join_row_count/row_count are required"
                    )
                else:
                    parsed_pre: list[tuple[str, int]] = []
                    for pk in pre_present:
                        pre_val, pre_err = _parse_nonneg_int(manifest[pk], pk)
                        if pre_err:
                            errors.append(pre_err)
                        elif pre_val is not None:
                            parsed_pre.append((pk, pre_val))
                    pre_num: int | None = None
                    if parsed_pre:
                        if len({v for _, v in parsed_pre}) > 1:
                            detail = ", ".join(f"{pk}={pv}" for pk, pv in parsed_pre)
                            errors.append(f"OPAL contradictory_row_count_aliases (pre_join_row_count): {detail}")
                        else:
                            pre_num = parsed_pre[0][1]

                    parsed_post: list[tuple[str, int]] = []
                    for qk in all_post_present:
                        if qk == "row_count":
                            if parsed_row_count is not None:
                                parsed_post.append(("row_count", parsed_row_count))
                        else:
                            post_val, post_err = _parse_nonneg_int(manifest[qk], qk)
                            if post_err:
                                errors.append(post_err)
                            elif post_val is not None:
                                parsed_post.append((qk, post_val))
                    post_count: int | None = None
                    if parsed_post:
                        if len({v for _, v in parsed_post}) > 1:
                            detail = ", ".join(f"{qk}={qv}" for qk, qv in parsed_post)
                            errors.append(f"OPAL contradictory_row_count_aliases (post_join_row_count): {detail}")
                        else:
                            post_count = parsed_post[0][1]

                    if pre_num is not None and post_count is not None:
                        if pre_num > 0:
                            try:
                                derived_ratio = post_count / pre_num
                            except OverflowError:
                                errors.append("OPAL fan-out ratio overflow from counts")
                                derived_ratio = None
                        elif post_count > 0:
                            derived_ratio = float("inf")
                        else:
                            derived_ratio = 0.0
            elif not has_direct_ratio and fanout_requested:
                errors.append(
                    "OPAL manifest missing required fan-out metrics (pre_join_row_count and row_count)"
                )

            if direct_ratio is not None and derived_ratio is not None:
                if not math.isfinite(derived_ratio) or abs(direct_ratio - derived_ratio) > 1e-6:
                    errors.append(
                        f"OPAL inconsistent_fanout_metrics: explicit {direct_ratio_key} ({direct_ratio}) != derived ratio ({derived_ratio})"
                    )

            authoritative_ratio = derived_ratio if (has_pre or has_explicit_post) else direct_ratio
            if authoritative_ratio is not None:
                metrics["fanout_ratio"] = (
                    round(authoritative_ratio, 6) if math.isfinite(authoritative_ratio) else "inf"
                )
                if effective_max_fanout is not None and authoritative_ratio > effective_max_fanout:
                    errors.append(
                        f"OPAL join/lookup fan-out ratio {authoritative_ratio:.4f} exceeds max {effective_max_fanout:.4f}"
                    )

    result: dict[str, Any] = {
        "ok": len(errors) == 0,
        "file": str(target),
        "uses_binning": uses_binning,
        "timezone_aligned": has_tz,
        "metrics": metrics,
        "errors": errors,
        "warnings": warnings,
    }
    if effective_grain_keys:
        result["grain_keys"] = effective_grain_keys
    return result
