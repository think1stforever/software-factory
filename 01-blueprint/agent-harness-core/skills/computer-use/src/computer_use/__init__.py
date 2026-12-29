from __future__ import annotations

import asyncio
import pathlib
import tempfile
import time
from typing import Iterable, Literal

from PIL import Image, ImageDraw

from ._quartz import (
    click_mouse,
    drag_mouse,
    hotkey as _hotkey,
    is_accessibility_trusted,
    list_windows,
    mouse_position,
    move_mouse,
    press_key as _press_key,
    screen_size,
    scroll_mouse,
    type_text as _type_text,
)

__all__ = [
    "status",
    "screen_size",
    "mouse_position",
    "screenshot",
    "move",
    "click",
    "double_click",
    "right_click",
    "drag",
    "scroll",
    "type_text",
    "press_key",
    "hotkey",
    "list_windows",
    "focus_app",
    "open_app",
    "get_clipboard",
    "set_clipboard",
    "run",
]


async def _exec(cmd: list[str], *, input_bytes: bytes | None = None) -> tuple[int, bytes, bytes]:
    proc = await asyncio.create_subprocess_exec(
        *cmd,
        stdin=asyncio.subprocess.PIPE if input_bytes is not None else asyncio.subprocess.DEVNULL,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )
    stdout, stderr = await proc.communicate(input=input_bytes)
    return int(proc.returncode or 0), stdout, stderr


def status() -> dict:
    width, height = screen_size()
    mx, my = mouse_position()
    return {
        "accessibility_trusted": is_accessibility_trusted(),
        "logical_screen": {"width": width, "height": height},
        "mouse_position": {"x": round(mx, 1), "y": round(my, 1)},
    }


def _draw_coordinate_grid(
    image: Image.Image,
    *,
    origin_x: int,
    origin_y: int,
    step: int,
) -> Image.Image:
    annotated = image.convert("RGBA")
    overlay = Image.new("RGBA", annotated.size, (0, 0, 0, 0))
    draw = ImageDraw.Draw(overlay)
    width, height = annotated.size

    for x in range(0, width, step):
        draw.line([(x, 0), (x, height)], fill=(255, 64, 64, 90), width=1)
        draw.text((x + 3, 3), str(origin_x + x), fill=(255, 255, 0, 230))

    for y in range(0, height, step):
        draw.line([(0, y), (width, y)], fill=(255, 64, 64, 90), width=1)
        draw.text((3, y + 3), str(origin_y + y), fill=(255, 255, 0, 230))

    return Image.alpha_composite(annotated, overlay).convert("RGB")


async def screenshot(
    path: str | None = None,
    *,
    region: tuple[int, int, int, int] | None = None,
    scale: Literal["logical", "native"] = "logical",
    grid: bool = False,
    grid_step: int = 100,
) -> dict:
    out_path = (
        pathlib.Path(path)
        if path
        else pathlib.Path(tempfile.gettempdir()) / f"harness_cu_{int(time.time() * 1000)}.png"
    )
    out_path.parent.mkdir(parents=True, exist_ok=True)

    cmd = ["/usr/sbin/screencapture", "-x"]
    if region is not None:
        rx, ry, rw, rh = region
        cmd.extend(["-R", f"{int(rx)},{int(ry)},{int(rw)},{int(rh)}"])
    cmd.append(str(out_path))

    rc, _, stderr = await _exec(cmd)
    if rc != 0 or not out_path.exists():
        raise RuntimeError(f"screencapture failed (rc={rc}): {stderr.decode('utf-8', 'replace').strip()}")

    logical_w, logical_h = screen_size()
    origin_x = int(region[0]) if region is not None else 0
    origin_y = int(region[1]) if region is not None else 0
    target_w = int(region[2]) if region is not None else logical_w
    target_h = int(region[3]) if region is not None else logical_h

    with Image.open(out_path) as im:
        native_w, native_h = im.size
        result_im = im.copy()

    if scale == "logical" and (native_w != target_w or native_h != target_h):
        result_im = result_im.resize((target_w, target_h), Image.Resampling.LANCZOS)

    if grid:
        result_im = _draw_coordinate_grid(
            result_im,
            origin_x=origin_x,
            origin_y=origin_y,
            step=max(25, int(grid_step)),
        )

    if scale == "logical" or grid:
        result_im.save(out_path, format="PNG")

    saved_w, saved_h = result_im.size
    return {
        "path": str(out_path),
        "saved_size": {"width": saved_w, "height": saved_h},
        "native_size": {"width": native_w, "height": native_h},
        "logical_screen": {"width": logical_w, "height": logical_h},
        "origin": {"x": origin_x, "y": origin_y},
        "scale": scale,
    }


def move(x: float, y: float) -> dict:
    nx, ny = move_mouse(x, y)
    return {"x": nx, "y": ny}


def click(
    x: float,
    y: float,
    *,
    button: str = "left",
    clicks: int = 1,
    interval: float = 0.05,
) -> dict:
    return click_mouse(x, y, button=button, clicks=clicks, interval=interval)


def double_click(x: float, y: float, *, button: str = "left") -> dict:
    return click_mouse(x, y, button=button, clicks=2)


def right_click(x: float, y: float) -> dict:
    return click_mouse(x, y, button="right", clicks=1)


def drag(
    x1: float,
    y1: float,
    x2: float,
    y2: float,
    *,
    button: str = "left",
    duration: float = 0.25,
    steps: int = 15,
) -> dict:
    return drag_mouse(x1, y1, x2, y2, button=button, duration=duration, steps=steps)


def scroll(
    dy: int = 0,
    dx: int = 0,
    *,
    x: float | None = None,
    y: float | None = None,
    unit: Literal["line", "pixel"] = "line",
) -> dict:
    return scroll_mouse(dy=dy, dx=dx, x=x, y=y, unit=unit)


def type_text(text: str, *, delay: float = 0.005) -> dict:
    return _type_text(text, delay=delay)


def press_key(key: str, *, modifiers: Iterable[str] = ()) -> dict:
    return _press_key(key, modifiers=modifiers)


def hotkey(*keys: str) -> dict:
    return _hotkey(*keys)


async def focus_app(name: str) -> dict:
    escaped = name.replace("\\", "\\\\").replace('"', '\\"')
    rc, _, stderr = await _exec([
        "/usr/bin/osascript",
        "-e",
        f'tell application "{escaped}" to activate',
    ])
    if rc != 0:
        raise RuntimeError(f"focus_app({name!r}) failed: {stderr.decode('utf-8', 'replace').strip()}")
    return {"focused": name}


async def open_app(name: str) -> dict:
    rc, _, stderr = await _exec(["/usr/bin/open", "-a", name])
    if rc != 0:
        raise RuntimeError(f"open_app({name!r}) failed: {stderr.decode('utf-8', 'replace').strip()}")
    return {"opened": name}


async def get_clipboard() -> str:
    rc, stdout, stderr = await _exec(["/usr/bin/pbpaste"])
    if rc != 0:
        raise RuntimeError(f"pbpaste failed: {stderr.decode('utf-8', 'replace').strip()}")
    return stdout.decode("utf-8", errors="replace")


async def set_clipboard(text: str) -> dict:
    rc, _, stderr = await _exec(["/usr/bin/pbcopy"], input_bytes=text.encode("utf-8"))
    if rc != 0:
        raise RuntimeError(f"pbcopy failed: {stderr.decode('utf-8', 'replace').strip()}")
    return {"copied_chars": len(text)}


async def run(action: str = "status") -> dict:
    if action == "status":
        return status()
    if action == "screenshot":
        return await screenshot()
    if action == "windows":
        return {"windows": list_windows()}
    raise ValueError(f"Unsupported action {action!r}; use status, screenshot, or windows, or call module functions directly.")
