# UI Feature Map: {{feature_name}}

## 1. Sub-features
- **{{sub_feature_1}}:** Brief user-visible capability and state transitions.
- **{{sub_feature_2}}:** Brief user-visible capability and state transitions.
- **Boundaries / Out of Scope:** Explicitly note adjacent surfaces not owned by this feature.

## 2. How to get to it (user POV)
1. Start at `{{entry_route_or_screen}}` as `{{user_role_or_auth_state}}`.
2. Navigate via `{{visible_nav_label_or_menu}}` -> `{{target_view_label}}`.
3. Confirm arrival by visible landmark (`{{expected_heading_or_empty_state}}`).

## 3. Driving it with control-<app> (ARIA / data-action-id)
- **Primary actions:** Prefer stable semantic locators (`role`, accessible `name`, or `data-action-id="<id>"`) over brittle CSS classes or positional indexes.
- **Locator map:**
  - `{{action_name}}`: `role=button[name="..."]` or `[data-action-id="..."]`
  - `{{input_name}}`: `role=textbox[name="..."]` or `[data-action-id="..."]`
  - `{{status_region}}`: `role=status` / `[data-state="..."]`
- **Deterministic assertion:** Verify DOM/ARIA state change and network/API settlement rather than fixed sleeps.

## 4. Gotchas & Settle Rules
- **Async settle rule:** Wait for in-flight requests, skeletons/spinners (`aria-busy="true"`), and debounced inputs to settle before asserting or clicking the next control.
- **Known gotchas:** Document modal focus traps, virtualized lists, optimistic UI rollbacks, keyboard shortcuts, or viewport-dependent responsive controls.
- **Reset / Clean state:** How to return the UI to a deterministic baseline between automated runs.
