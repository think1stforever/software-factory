# BMAD / GSD Wave Shared Context

- **Repository Dir:** `{{repo_dir}}`
- **Plan Dir:** `{{plan_dir}}`
- **Base Ref:** `{{base_ref}}`
- **Domain:** `{{domain}}`
- **Requested Tier:** `{{tier}}`
- **Task Brief:** `{{task_brief}}`

## Mandatory Invariants
- 100% local execution on your local machine. Zero cloud coding agents or sandboxes.
- **Zero comments whatsoever** in every code file you create or edit (`.py`, `.go`, `.sql`, `.js`, `.ts`, `.html`, `.css`, `.tf`, `.sh`, `.toml`, `.json`).
- Never use Apple CLT stubs (`/usr/bin/python3`, `xcode-select`, `xcrun`). Use `${USER_HOME}/.local/bin/git`, `${USER_HOME}/.local/bin/uv`, and `${USER_HOME}/.local/bin/sf-gates`.
- Never read or print `${USER_HOME}/Documents/secret things/`.
- Always emit required outputs via `await rlm.factory.emit(...)` before ending your turn.
