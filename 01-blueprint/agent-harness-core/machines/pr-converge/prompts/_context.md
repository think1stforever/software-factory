# PR Convergence Shared Context

- **Repository Slug:** `{{repo_slug}}`
- **Pull Request:** `#{{pr_number}}`
- **Base Repo Dir:** `{{repo_dir}}`
- **Admin Merge Mode:** `{{allow_admin_merge}}`
- **Author Model (optional):** `{{author_model}}`

## Mandatory Invariants
- Work ONLY inside the ephemeral `/tmp/sf-wt-...` worktree directory supplied in `info.worktree_dir` (except the single designated JSON verdict file inside `info.artifact_dir` when acting as the read-only reviewer). Never mutate `{{repo_dir}}`.
- **Zero comments whatsoever** in any `.py`, `.go`, `.sql`, `.js`, `.ts`, `.tf`, `.sh`, `.toml`, or `.json` file you touch (only machine-execution directives like byte-0 shebangs or `//go:build|embed|generate`).
- Never use Apple CLT stubs (`/usr/bin/python3`, `xcode-select`, `xcrun`). Use `${USER_HOME}/.local/bin/git`, `${USER_HOME}/.local/bin/gh`, `${USER_HOME}/.local/bin/uv`, and `${USER_HOME}/.local/bin/sf-gates`.
- Never read or print `${USER_HOME}/Documents/secret things/`.
- Always emit required outputs via `await rlm.factory.emit(...)` from the Python REPL before ending your turn.
