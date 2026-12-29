import asyncio
import concurrent.futures
import http.client
import json
import math
import os
import time
import urllib.parse
from typing import Any

DEFAULT_URL = "http://127.0.0.1:11435/v1/systemone"
DEFAULT_HEALTH_URL = "http://127.0.0.1:11435/health"
LOOPBACK_HOSTS = frozenset({"127.0.0.1", "localhost", "::1"})
MAX_CONCURRENCY = 4


def _parse_loopback_http(url: str) -> tuple[str, int, str]:
    parsed = urllib.parse.urlsplit(url)
    host = (parsed.hostname or "").lower()
    if parsed.scheme != "http" or host not in LOOPBACK_HOSTS:
        raise ValueError("glide_decide only permits loopback http URLs")
    port = parsed.port if parsed.port is not None else 80
    path = parsed.path or "/"
    if parsed.query:
        path = f"{path}?{parsed.query}"
    return host, port, path


def _scrub_json_value(value: Any) -> Any:
    if isinstance(value, float):
        if math.isnan(value) or math.isinf(value):
            return None
        return value
    if isinstance(value, dict):
        return {str(k): _scrub_json_value(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_scrub_json_value(v) for v in value]
    if isinstance(value, (str, int, bool)) or value is None:
        return value
    return str(value)


def _find_longest_string_path(obj: Any, path: tuple[Any, ...] = ()) -> tuple[int, tuple[Any, ...] | None]:
    best_len = -1
    best_path: tuple[Any, ...] | None = None
    if isinstance(obj, str):
        return len(obj), path
    if isinstance(obj, dict):
        for k, v in obj.items():
            cand_len, cand_path = _find_longest_string_path(v, path + (k,))
            if cand_len > best_len:
                best_len = cand_len
                best_path = cand_path
    elif isinstance(obj, list):
        for idx, v in enumerate(obj):
            cand_len, cand_path = _find_longest_string_path(v, path + (idx,))
            if cand_len > best_len:
                best_len = cand_len
                best_path = cand_path
    return best_len, best_path


def _set_at_path(obj: Any, path: tuple[Any, ...], new_value: Any) -> None:
    cur = obj
    for key in path[:-1]:
        cur = cur[key]
    cur[path[-1]] = new_value


def _get_at_path(obj: Any, path: tuple[Any, ...]) -> Any:
    cur = obj
    for key in path:
        cur = cur[key]
    return cur


def _cap_state(state: dict[str, Any], max_state_chars: int) -> tuple[dict[str, Any], bool]:
    clean = _scrub_json_value(state if isinstance(state, dict) else {"value": state})
    if not isinstance(clean, dict):
        clean = {"value": clean}
    limit = max(64, int(max_state_chars))
    serialized = json.dumps(clean, ensure_ascii=False, separators=(",", ":"))
    if len(serialized) <= limit:
        return clean, False
    truncated = True
    for _ in range(64):
        serialized = json.dumps(clean, ensure_ascii=False, separators=(",", ":"))
        excess = len(serialized) - limit
        if excess <= 0:
            return clean, truncated
        str_len, str_path = _find_longest_string_path(clean)
        if str_path is None or str_len <= 16:
            break
        old_val = _get_at_path(clean, str_path)
        target_len = max(16, str_len - excess - 3)
        if target_len >= str_len:
            target_len = max(16, str_len // 2)
        _set_at_path(clean, str_path, old_val[:target_len] + "...")
    serialized = json.dumps(clean, ensure_ascii=False, separators=(",", ":"))
    if len(serialized) > limit:
        return {"truncated_state": serialized[: max(32, limit - 24)]}, True
    return clean, truncated


def _resolve_health_url(url: str | None) -> str:
    if not url:
        return os.environ.get("GLIDE_DECIDE_HEALTH_URL") or DEFAULT_HEALTH_URL
    parsed = urllib.parse.urlsplit(url)
    host, port, path = _parse_loopback_http(url)
    if path.endswith("/health"):
        return f"http://{host}:{port}{path}"
    return f"http://{host}:{port}/health"


def _resolve_ask_url(url: str | None) -> str:
    return url or os.environ.get("GLIDE_DECIDE_URL") or DEFAULT_URL


def status(url: str | None = None, timeout: float = 2.0) -> dict[str, Any]:
    target = _resolve_health_url(url)
    host, port, path = _parse_loopback_http(target)
    started = time.perf_counter()
    conn: http.client.HTTPConnection | None = None
    try:
        conn = http.client.HTTPConnection(host, port, timeout=float(timeout))
        conn.request("GET", path, headers={"Accept": "application/json", "Connection": "close"})
        resp = conn.getresponse()
        raw_body = resp.read().decode("utf-8", errors="replace")
        elapsed_ms = round((time.perf_counter() - started) * 1000.0, 2)
        if 300 <= resp.status < 400:
            return {
                "ok": False,
                "status": resp.status,
                "host": host,
                "port": port,
                "latency_ms": elapsed_ms,
                "error": "redirect_rejected",
            }
        parsed_body: Any = None
        if raw_body:
            try:
                parsed_body = json.loads(raw_body)
            except Exception:
                parsed_body = raw_body[:200]
        return {
            "ok": resp.status == 200,
            "status": resp.status,
            "host": host,
            "port": port,
            "latency_ms": elapsed_ms,
            "detail": parsed_body,
        }
    except Exception as exc:
        elapsed_ms = round((time.perf_counter() - started) * 1000.0, 2)
        return {
            "ok": False,
            "status": None,
            "host": host,
            "port": port,
            "latency_ms": elapsed_ms,
            "error": str(exc),
        }
    finally:
        if conn is not None:
            try:
                conn.close()
            except Exception:
                pass


def ask_sync(
    state: dict[str, Any],
    questions: dict[str, Any],
    *,
    url: str | None = None,
    timeout: float = 6.0,
    max_state_chars: int = 3200,
) -> dict[str, Any]:
    target = _resolve_ask_url(url)
    host, port, path = _parse_loopback_http(target)
    clean_state, was_truncated = _cap_state(state, max_state_chars)
    clean_questions = _scrub_json_value(questions)
    body_bytes = json.dumps(
        {"state": clean_state, "questions": clean_questions},
        ensure_ascii=False,
        separators=(",", ":"),
    ).encode("utf-8")
    started = time.perf_counter()
    conn: http.client.HTTPConnection | None = None
    try:
        conn = http.client.HTTPConnection(host, port, timeout=float(timeout))
        conn.request(
            "POST",
            path,
            body=body_bytes,
            headers={
                "Content-Type": "application/json",
                "Accept": "application/json",
                "Connection": "close",
            },
        )
        resp = conn.getresponse()
        raw_body = resp.read().decode("utf-8", errors="replace")
        elapsed_ms = (time.perf_counter() - started) * 1000.0
        if 300 <= resp.status < 400:
            raise RuntimeError(f"glide_decide rejected redirect status {resp.status}")
        if resp.status != 200:
            raise RuntimeError(f"glide_decide HTTP {resp.status}: {raw_body[:300]}")
        parsed = json.loads(raw_body)
        if not isinstance(parsed, dict):
            raise RuntimeError("glide_decide received non-object JSON response")
        answers = parsed.get("answers")
        if not isinstance(answers, dict):
            answers = {}
        if isinstance(clean_questions, dict) and len(clean_questions) > 0:
            for q_key in clean_questions:
                ans_entry = answers.get(q_key)
                if not isinstance(ans_entry, dict):
                    raise RuntimeError(f"glide_decide missing valid answer for {q_key!r}")
                raw_choice = ans_entry.get("choice")
                if not isinstance(raw_choice, str) or not raw_choice.strip():
                    raise RuntimeError(f"glide_decide missing valid answer for {q_key!r}")
                probs_map = ans_entry.get("probabilities")
                raw_prob = (
                    probs_map.get(raw_choice, ans_entry.get("confidence"))
                    if isinstance(probs_map, dict)
                    else ans_entry.get("confidence")
                )
                if (
                    isinstance(raw_prob, bool)
                    or not isinstance(raw_prob, (int, float))
                    or not math.isfinite(float(raw_prob))
                    or not (0.0 <= float(raw_prob) <= 1.0)
                ):
                    raise RuntimeError(f"glide_decide missing valid answer for {q_key!r}")
        usage = parsed.get("usage")
        if not isinstance(usage, dict):
            usage = {}
        choices = {
            k: v.get("choice")
            for k, v in answers.items()
            if isinstance(v, dict)
        }
        probabilities = {
            k: round(
                float(
                    (v.get("probabilities") or {}).get(
                        v.get("choice"),
                        v.get("confidence", 0.0),
                    )
                ),
                4,
            )
            for k, v in answers.items()
            if isinstance(v, dict)
        }
        return {
            "ok": True,
            "choices": choices,
            "probabilities": probabilities,
            "answers": answers,
            "input_tokens": int(usage.get("input_tokens", 0)),
            "output_tokens": int(usage.get("output_tokens", 0)),
            "latency_ms": round(elapsed_ms, 2),
            "state_truncated": was_truncated,
        }
    finally:
        if conn is not None:
            try:
                conn.close()
            except Exception:
                pass


async def ask(
    state: dict[str, Any],
    questions: dict[str, Any],
    *,
    url: str | None = None,
    timeout: float = 6.0,
    max_state_chars: int = 3200,
) -> dict[str, Any]:
    return await asyncio.to_thread(
        ask_sync,
        state,
        questions,
        url=url,
        timeout=timeout,
        max_state_chars=max_state_chars,
    )


def _batch_sync(
    items: list[dict[str, Any]],
    questions: dict[str, Any],
    *,
    max_concurrency: int = 4,
    url: str | None = None,
    timeout: float = 6.0,
    max_state_chars: int = 2400,
) -> dict[str, Any]:
    target = _resolve_ask_url(url)
    _parse_loopback_http(target)
    workers = max(1, min(MAX_CONCURRENCY, int(max_concurrency)))
    started = time.perf_counter()
    results: list[dict[str, Any]] = [{} for _ in range(len(items))]

    def _run_one(idx: int, item: dict[str, Any]) -> tuple[int, dict[str, Any]]:
        try:
            res = ask_sync(
                item,
                questions,
                url=target,
                timeout=timeout,
                max_state_chars=max_state_chars,
            )
            return idx, res
        except Exception as exc:
            return idx, {
                "ok": False,
                "choices": {},
                "probabilities": {},
                "answers": {},
                "input_tokens": 0,
                "output_tokens": 0,
                "latency_ms": 0.0,
                "state_truncated": False,
                "error": str(exc),
            }

    if items:
        with concurrent.futures.ThreadPoolExecutor(max_workers=min(workers, len(items))) as pool:
            futures = [pool.submit(_run_one, idx, item) for idx, item in enumerate(items)]
            for fut in concurrent.futures.as_completed(futures):
                idx, res = fut.result()
                results[idx] = res

    wall_ms = round((time.perf_counter() - started) * 1000.0, 2)
    all_ok = all(bool(r.get("ok")) for r in results)
    local_input_tokens = sum(int(r.get("input_tokens", 0)) for r in results)
    local_output_tokens = sum(int(r.get("output_tokens", 0)) for r in results)
    total_raw_chars = sum(
        len(json.dumps(_scrub_json_value(it), ensure_ascii=False, separators=(",", ":")))
        for it in items
    )
    compact_results_chars = sum(
        len(json.dumps(r.get("choices") or {}, ensure_ascii=False, separators=(",", ":")))
        for r in results
    )
    estimated_agent_tokens_saved = max(0, (total_raw_chars - compact_results_chars) // 4)
    return {
        "ok": all_ok,
        "count": len(items),
        "wall_ms": wall_ms,
        "local_input_tokens": local_input_tokens,
        "local_output_tokens": local_output_tokens,
        "estimated_agent_tokens_saved": estimated_agent_tokens_saved,
        "results": results,
    }


async def batch(
    items: list[dict[str, Any]],
    questions: dict[str, Any],
    *,
    max_concurrency: int = 4,
    url: str | None = None,
    timeout: float = 6.0,
    max_state_chars: int = 2400,
) -> dict[str, Any]:
    return await asyncio.to_thread(
        _batch_sync,
        items,
        questions,
        max_concurrency=max_concurrency,
        url=url,
        timeout=timeout,
        max_state_chars=max_state_chars,
    )


async def filter_items(
    items: list[dict[str, Any]],
    *,
    question_key: str = "keep",
    instructions: str = "Select items relevant to the task.",
    criteria: dict[str, str] | None = None,
    keep_choices: list[str] | set[str] | tuple[str, ...] = ("keep", "urgent", "relevant", "true"),
    min_probability: float = 0.60,
    max_concurrency: int = 4,
    url: str | None = None,
    timeout: float = 6.0,
) -> dict[str, Any]:
    effective_criteria = criteria or {
        "keep": "Item is directly relevant, urgent, or actionable for the task.",
        "drop": "Item is noise, routine chatter, or irrelevant to the task.",
    }
    questions = {
        question_key: {
            "type": "choice",
            "instructions": instructions,
            "criteria": effective_criteria,
        }
    }
    batch_res = await batch(
        items,
        questions,
        max_concurrency=max_concurrency,
        url=url,
        timeout=timeout,
    )
    allowed_choices = {str(c).lower() for c in keep_choices}
    kept: list[dict[str, Any]] = []
    unclassified: list[dict[str, Any]] = []
    raw_chars_total = 0
    kept_chars_total = 0
    dropped_chars_total = 0
    dropped_count = 0
    failed_count = 0
    for item, res in zip(items, batch_res["results"]):
        serialized_item = json.dumps(_scrub_json_value(item), ensure_ascii=False, separators=(",", ":"))
        raw_chars_total += len(serialized_item)
        if not res.get("ok"):
            failed_count += 1
            failed_entry = dict(item) if isinstance(item, dict) else {"value": item}
            failed_entry["_glide_error"] = str(res.get("error") or "classification_failed")
            unclassified.append(failed_entry)
            continue
        choice = (res.get("choices") or {}).get(question_key)
        prob = float((res.get("probabilities") or {}).get(question_key, 0.0))
        if (
            choice is not None
            and str(choice).lower() in allowed_choices
            and prob >= float(min_probability)
        ):
            enriched = dict(item) if isinstance(item, dict) else {"value": item}
            enriched["_glide_choice"] = choice
            enriched["_glide_prob"] = round(prob, 4)
            kept.append(enriched)
            kept_chars_total += len(serialized_item)
        else:
            dropped_count += 1
            dropped_chars_total += len(serialized_item)
    context_tokens_saved_est = max(0, dropped_chars_total // 4)
    return {
        "ok": batch_res["ok"],
        "kept": kept,
        "unclassified": unclassified,
        "total_items": len(items),
        "kept_count": len(kept),
        "dropped_count": dropped_count,
        "failed_count": failed_count,
        "raw_chars_total": raw_chars_total,
        "kept_chars_total": kept_chars_total,
        "context_tokens_saved_est": context_tokens_saved_est,
        "wall_ms": batch_res["wall_ms"],
        "local_input_tokens": batch_res["local_input_tokens"],
        "local_output_tokens": batch_res["local_output_tokens"],
    }


async def run(
    state_json: str = "{}",
    questions_json: str = "{}",
    check_status: bool = False,
) -> dict[str, Any]:
    if check_status:
        return status()
    state = json.loads(state_json) if state_json else {}
    questions = json.loads(questions_json) if questions_json else {}
    return await ask(state, questions)


__all__ = [
    "DEFAULT_HEALTH_URL",
    "DEFAULT_URL",
    "ask",
    "ask_sync",
    "batch",
    "filter_items",
    "run",
    "status",
]
