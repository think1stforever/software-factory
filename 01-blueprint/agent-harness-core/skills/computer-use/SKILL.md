---
name: computer-use
disable-model-invocation: true
description: Full macOS desktop computer use using native CoreGraphics/Quartz events, screencapture, and AppKit/osascript. Capture screenshots (with logical coordinate info), move/click/double-click/right-click/drag/scroll the mouse, type text, press keys and hotkeys, focus apps, and inspect screen/window geometry. Use when a task requires controlling native macOS desktop applications or GUI elements outside a Playwright browser.
---

# Computer Use (macOS)

Direct macOS GUI automation via `ctypes` -> `CoreGraphics` / `ApplicationServices`, `/usr/sbin/screencapture`, and `/usr/bin/osascript`. Zero third-party native dependencies; uses macOS logical screen points (e.g. `1728x1117` on a 2× Retina `3456x2234` display).

## Prerequisites

Grant **Screen & System Audio Recording** and **Accessibility** in **System Settings -> Privacy & Security** to the host app running Agent Harness (e.g., `Terminal.app`).

Verify readiness:

```python
computer_use.status()
```

## Common Actions

```python
# 1. Capture screen and view it with attach_image
shot = await computer_use.screenshot()
await attach_image(shot["path"])

# Optional: capture a logical-point region (x, y, w, h) or draw a coordinate grid
shot = await computer_use.screenshot(region=(100, 100, 600, 400), grid=True)
await attach_image(shot["path"])

# 2. Mouse actions (all coordinates in logical screen points)
computer_use.move(500, 300)
computer_use.click(500, 300)
computer_use.double_click(500, 300)
computer_use.right_click(500, 300)
computer_use.drag(500, 300, 800, 300, duration=0.3)
computer_use.scroll(dy=-5)

# 3. Keyboard actions
computer_use.type_text("hello world")
computer_use.press_key("return")
computer_use.hotkey("cmd", "space")
computer_use.hotkey("cmd", "shift", "4")

# 4. Apps, clipboard, and windows
await computer_use.focus_app("Google Chrome")
await computer_use.open_app("Calculator")
computer_use.list_windows()
await computer_use.set_clipboard("text to paste")
await computer_use.get_clipboard()
```

## Coordinate System

- `computer_use.screen_size()` returns logical `(width, height)` in points.
- `screenshot()` saves the image resized by default to logical points (`scale="logical"`) so pixel `(x, y)` in the attached image matches `click(x, y)` 1:1. Pass `scale="native"` for full Retina resolution.
- When `grid=True`, a lightweight labeled coordinate grid is overlaid on the saved image to make clicking small targets accurate.
