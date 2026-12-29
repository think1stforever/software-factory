---
name: glide-decide
description: Local zero-output-token decision and triage client for Fastino GLiDE-9B (http://127.0.0.1:11435/v1/systemone). Use whenever triaging or filtering Teams messages, emails, logs, transcripts, alerts, PR comments, or DOM snapshots before loading them into an LLM context window to cut agent token usage.
---

# glide-decide

Python-backed Agent Harness skill for fast, loopback-only structured classification and pre-filtering via local `llama-server` (`GLiDE-9B` at `http://127.0.0.1:11435/v1/systemone`, 0 output tokens, 4-slot KV-shared concurrency).

## Functions

- `glide_decide.status(url=None, timeout=2.0) -> dict`: non-raising `GET /health` check.
- `await glide_decide.ask(state, questions, *, url=None, timeout=6.0, max_state_chars=3200) -> dict`: single structured decision request (`choices`, `probabilities`, `answers`, `input_tokens`, `output_tokens`, `latency_ms`, `state_truncated`).
- `glide_decide.ask_sync(...) -> dict`: synchronous variant of `ask`.
- `await glide_decide.batch(items, questions, *, max_concurrency=4, url=None, timeout=6.0, max_state_chars=2400) -> dict`: parallel 4-slot fan-out preserving input order with `wall_ms`, `local_input_tokens`, `local_output_tokens`, and `estimated_agent_tokens_saved`.
- `await glide_decide.filter_items(items, *, question_key="keep", instructions=..., criteria=None, keep_choices=("keep", "urgent", "relevant", "true"), min_probability=0.60, max_concurrency=4, url=None, timeout=6.0) -> dict`: filters raw items locally and returns only `kept` items (with `_glide_choice` and `_glide_prob`) plus `context_tokens_saved_est` so dropped items never enter LLM context.
- `await glide_decide.run(state_json="{}", questions_json="{}", check_status=False) -> dict`: CLI / skill entrypoint.

## Examples

```python
health = glide_decide.status()

res = await glide_decide.ask(
    {"subject": "Prod DB pool exhausted", "sender": "oncall"},
    {
        "priority": {
            "type": "choice",
            "instructions": "Classify incident priority.",
            "criteria": {
                "urgent": "Production outage, security incident, or immediate blocker.",
                "routine": "FYI update, chatter, or non-urgent request.",
            },
        }
    },
)

batch_res = await glide_decide.batch(
    items,
    {
        "keep": {
            "type": "choice",
            "instructions": "Select items needing immediate engineering follow-up.",
            "criteria": {
                "keep": "Actionable engineering bug, outage, or blocker.",
                "drop": "Routine status update or social chatter.",
            },
        }
    },
    max_concurrency=4,
)

filtered = await glide_decide.filter_items(
    items,
    instructions="Keep only production incidents or direct engineering blockers.",
    min_probability=0.60,
)
kept_items = filtered["kept"]
```
