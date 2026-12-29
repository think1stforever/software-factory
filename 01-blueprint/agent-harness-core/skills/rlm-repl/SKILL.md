---
name: rlm-repl
description: Stateful Python REPL execution loop (`sf-gates rlm-exec`) for extreme token efficiency and long-running multi-turn tasks. Use on EVERY code/data/log inspection turn instead of reading full files into context.
---

# RLM Stateful Python Turn Loop (Zero MCP Bloat)

> **Why RLM Exists**: Reading whole files into chat floods the LLM context window, degrades reasoning, and loses state during compaction—while MCP servers waste thousands of Turn-0 tokens on static tool schemas. Keeping raw data in a persistent disk-backed Python session (`sf-gates rlm-exec`) cuts token burn by 70–90% and makes multi-hour tasks compaction-proof.

To achieve extreme token efficiency and survive context compactions on long-running tasks, use `sf-gates rlm-exec` as your primary inspection, search, and state-checkpointing engine in every turn:

## 1. Core Turn Contract
- **Never dump raw files (`>120` lines) or large JSON outputs into the chat window.**
- Load, search, parse, and transform files inside the persistent RLM session (`--session-id <task-slug>`), printing only compact summaries or bounded line slices (`<= 2,400` chars).
- Persist reusable structured findings across turns and context compactions with `save_var("key", value)` and `checkpoint(step, done=[...], next_actions=[...])`.

## 2. Standard Commands
```sh
# 1. Inspect & search without flooding context
sf-gates rlm-exec --session-id auth-fix --cwd . --code "hits = grep_text('def validate_', 'src/auth.py'); save_var('hits', hits); len(hits)"

# 2. Read exact line window from saved line numbers
sf-gates rlm-exec --session-id auth-fix --cwd . --code "print(slice_lines('src/auth.py', hits[0]['line'] - 2, hits[0]['line'] + 20))"

# 3. Save long-running multi-turn progress checkpoint (survives compaction)
sf-gates rlm-exec --session-id auth-fix --code "checkpoint('wave-1-complete', done=['patched validator', 'added unit test'], next_actions=['run verify-diff'])"

# 4. Resume state after context compaction
sf-gates rlm-exec --session-id auth-fix --code "STATE.get('_checkpoint')"
```
