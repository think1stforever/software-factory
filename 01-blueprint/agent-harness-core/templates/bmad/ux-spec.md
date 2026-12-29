# UX & Behavior Spec: <Feature / Page Title>

- **Task Slug:** `<task-slug>`
- **Author Role:** Strictly Read-Only UI/UX Design (`github-copilot/claude-opus-5.5`, `thinking="high" | "xhigh"`)
- **Target App:** `org/web-app` | `analytics-ui` | `<app>`
- **Behavior Map Path:** `references/features/<page>.md` (keep <= 1-2 KB per page)

## 1. User Flows & Interaction States

| State | Trigger | Visible UI Elements | Expected Network / Route Behavior |
| :--- | :--- | :--- | :--- |
| `Loading` | Initial mount / filter change | Skeleton or spinner, disabled submit | Pending mocked/live API request |
| `Populated` | 200 OK with rows | Table/chart rendered, primary actions active | Valid schema payload |
| `Empty` | 200 OK with 0 rows | Clear empty-state message, no broken chart | Graceful empty handling |
| `Error` | 4xx/5xx or timeout | Inline alert banner, retry action | No uncaught exceptions |

## 2. Layout & Accessibility Contract

- **Hierarchy:** <primary KPI/header -> controls -> main canvas -> detail drawer/modal>
- **Responsive Breakpoints:** Desktop (`1440x900`) and compact (`1024x768`) without horizontal overflow.
- **Accessibility:** Keyboard focus order, aria labels on icon-only controls, modal Escape-key dismiss.

## 3. Scoped Playwright CDP Verification Invariants

- **SSO Bypass (Local Only):** Boot `web-app` with `REACT_APP_ENABLE_SSO=false` and deterministic hash-derived Vite port `3000 + (crc32(worktree_path) % 1000)`. Never persist real corporate SSO cookies or secrets.
- **Browser Isolation:** Run `playwright` MCP strictly with `--isolated` over CDP.
- **Temporal Safety Invariants:**
  - `0` `console.error` events across all flow transitions
  - `0` uncaught `pageerror` events
  - `0` unexpected `5xx` responses
  - Verified modal/drawer open and dismiss transitions

## 4. Visual Critique Checklist

- [ ] No overlapping labels, truncated KPIs, or broken table alignment
- [ ] All states (`Loading`, `Populated`, `Empty`, `Error`) verified via screenshot
