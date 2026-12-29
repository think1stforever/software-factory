# Reference Integration: Teams & M365 Pre-Context Triage (`glide_ops.mjs`)

This optional reference module demonstrates how to place a local 4-slot loopback Fastino GLiDE-9B decision engine (`http://127.0.0.1:11435/v1/systemone`) in front of Microsoft Teams and M365 Mail unread/inbox feeds so noisy messages never enter the cloud LLM context window.

It lives under `04-architecture-docs-and-rfcs/reference-integrations/` rather than `01-blueprint/` to preserve the Software Factory **Zero-MCP-Bloat** invariant (`0` `*mcp*.json` files inside the core blueprint).

## Tools Pattern
- `triageItems({ items, focusTopic, minConfidence, includeNoise, onlyActionable, maxConcurrency, glideUrl })`: Standalone batch classifier using `node:http` (`agent: false`, strict loopback-only URL validation, `HTTP_PROXY` bypass, secret scrubbing across all fields, 4-slot concurrency clamp, fail-closed `HTTP 200` empty-answer guard with keyword fallback).
- `triageTeamsUnread(...)`: Wraps your `listChats` provider (`./teams_ops.mjs`) and filters unread Teams chats before returning compact previews to the agent.
- `triageM365Mail(...)`: Wraps your `searchMail` provider (`./m365_ops.mjs`) and filters inbox mail before returning compact previews to the agent.

## Security & Token-Hygiene Guarantees
- Loopback-only (`127.0.0.1`, `localhost`, `::1`) over `http:` — rejects non-loopback hosts and redirects.
- Redacts Bearer tokens, `sk-*`, `ghp_*`, `xox*`, inline credentials, and JWTs before local scoring and before returning previews.
- Fails closed on HTTP errors, timeouts, or `HTTP 200` responses missing valid `priority.choice` / finite `confidence` (`0..1`), falling back to deterministic keyword urgency preservation so outages are never silently dropped.
- Emits `tokenSavings` (`totalItems`, `keptItems`, `droppedItems`, `estimatedAgentTokensSaved`, `localInputTokens`, `localOutputTokens: 0`, `wallMs`).
