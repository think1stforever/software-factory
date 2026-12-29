from __future__ import annotations

import json
import statistics
import sys
import time
from pathlib import Path
from typing import Any

import os

RUNNER_DIR = Path(__file__).resolve().parent
HARNESS_HOME = Path(os.environ.get("SF_HARNESS_HOME") or (Path.home() / ".software-factory")).expanduser().resolve()
SF_GATES_SRC = HARNESS_HOME / "sf-gates" / "src"
if SF_GATES_SRC.is_dir() and str(SF_GATES_SRC) not in sys.path:
    sys.path.insert(0, str(SF_GATES_SRC))

from sf_gates.decision_model import run_decision_triage

GOLDEN_PATH = RUNNER_DIR / "eval_glide_golden.jsonl"
REPORT_PATH = RUNNER_DIR / "glide9b-golden-eval-report.json"
CONFIG_PATH = Path(os.environ.get("SF_CONFIG_PATH") or (HARNESS_HOME / "sf-config.toml")).expanduser().resolve()


def _percentile(values: list[float], pct: float) -> float:
    if not values:
        return 0.0
    ordered = sorted(values)
    idx = min(len(ordered) - 1, max(0, int(round((pct / 100.0) * (len(ordered) - 1)))))
    return round(ordered[idx], 2)


def _calibrate_threshold(correct_confs: list[float], wrong_confs: list[float]) -> float:
    if not correct_confs:
        return 0.70
    min_correct = min(correct_confs)
    if wrong_confs:
        max_wrong = max(wrong_confs)
        if max_wrong < min_correct:
            return round(max(0.50, min(0.90, (max_wrong + min_correct) / 2.0)), 2)
    return round(max(0.50, min(0.85, min_correct - 0.03)), 2)


def main() -> int:
    cases = [
        json.loads(line)
        for line in GOLDEN_PATH.read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]
    rows: list[dict[str, Any]] = []
    per_mode: dict[str, dict[str, Any]] = {}
    total_tokens = 0
    latencies_ms: list[float] = []

    for case in cases:
        mode = case["mode"]
        payload = case["payload"]
        expected = case["expected"]
        t0 = time.perf_counter()
        res = run_decision_triage(
            mode,
            payload,
            config_path=CONFIG_PATH,
            force_escalate=True,
        )
        elapsed_ms = round((time.perf_counter() - t0) * 1000.0, 2)
        latencies_ms.append(elapsed_ms)
        tokens_used = int(res.get("tokens_used", 0))
        total_tokens += tokens_used
        decision = res["decision"]
        mismatches = {
            k: {"expected": v, "actual": decision.get(k)}
            for k, v in expected.items()
            if decision.get(k) != v
        }
        passed = not mismatches and res.get("backend") == "local_command_stdio" and tokens_used == 0
        bucket = per_mode.setdefault(
            mode,
            {
                "total": 0,
                "passed": 0,
                "latencies_ms": [],
                "correct_confs": [],
                "wrong_confs": [],
            },
        )
        bucket["total"] += 1
        bucket["latencies_ms"].append(elapsed_ms)
        conf = float(decision.get("confidence", 0.0))
        if passed:
            bucket["passed"] += 1
            bucket["correct_confs"].append(conf)
        else:
            bucket["wrong_confs"].append(conf)
        rows.append(
            {
                "id": case["id"],
                "mode": mode,
                "passed": passed,
                "backend": res.get("backend"),
                "tokens_used": tokens_used,
                "latency_ms": elapsed_ms,
                "confidence": conf,
                "decision": decision,
                "mismatches": mismatches,
            }
        )

    total_cases = len(rows)
    total_passed = sum(1 for r in rows if r["passed"])
    accuracy = round((total_passed / total_cases) if total_cases else 0.0, 4)

    calibrated_thresholds: dict[str, float] = {}
    mode_summary: dict[str, Any] = {}
    for mode, bucket in per_mode.items():
        threshold = _calibrate_threshold(bucket["correct_confs"], bucket["wrong_confs"])
        calibrated_thresholds[mode] = threshold
        mode_summary[mode] = {
            "total": bucket["total"],
            "passed": bucket["passed"],
            "accuracy": round(bucket["passed"] / bucket["total"], 4),
            "p50_ms": _percentile(bucket["latencies_ms"], 50.0),
            "p95_ms": _percentile(bucket["latencies_ms"], 95.0),
            "min_correct_confidence": round(min(bucket["correct_confs"]), 4) if bucket["correct_confs"] else None,
            "max_wrong_confidence": round(max(bucket["wrong_confs"]), 4) if bucket["wrong_confs"] else None,
            "calibrated_threshold": threshold,
        }

    report = {
        "total_cases": total_cases,
        "passed": total_passed,
        "failed": total_cases - total_passed,
        "accuracy": accuracy,
        "total_tokens_used": total_tokens,
        "p50_ms": _percentile(latencies_ms, 50.0),
        "p95_ms": _percentile(latencies_ms, 95.0),
        "mean_ms": round(statistics.mean(latencies_ms), 2) if latencies_ms else 0.0,
        "calibrated_mode_thresholds": calibrated_thresholds,
        "per_mode": mode_summary,
        "failures": [r for r in rows if not r["passed"]],
        "rows": rows,
    }
    REPORT_PATH.write_text(json.dumps(report, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    summary_out = {k: v for k, v in report.items() if k != "rows"}
    sys.stdout.write(json.dumps(summary_out, indent=2, ensure_ascii=False) + "\n")
    if total_tokens != 0:
        return 2
    if total_passed < total_cases:
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
