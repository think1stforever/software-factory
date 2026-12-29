from __future__ import annotations

import ctypes
import time
from typing import Iterable

kCGHIDEventTap = 0

kCGEventLeftMouseDown = 1
kCGEventLeftMouseUp = 2
kCGEventRightMouseDown = 3
kCGEventRightMouseUp = 4
kCGEventMouseMoved = 5
kCGEventLeftMouseDragged = 6
kCGEventRightMouseDragged = 7
kCGEventKeyDown = 10
kCGEventKeyUp = 11
kCGEventScrollWheel = 22
kCGEventOtherMouseDown = 25
kCGEventOtherMouseUp = 26
kCGEventOtherMouseDragged = 27

kCGMouseButtonLeft = 0
kCGMouseButtonRight = 1
kCGMouseButtonCenter = 2

kCGMouseEventClickState = 1
kCGScrollEventUnitLine = 1
kCGScrollEventUnitPixel = 0

kCGEventFlagMaskAlphaShift = 1 << 16
kCGEventFlagMaskShift = 1 << 17
kCGEventFlagMaskControl = 1 << 18
kCGEventFlagMaskAlternate = 1 << 19
kCGEventFlagMaskCommand = 1 << 20

kCGWindowListOptionOnScreenOnly = 1 << 0
kCGWindowListExcludeDesktopElements = 1 << 4
kCGNullWindowID = 0

kCFStringEncodingUTF8 = 0x08000100
kCFNumberSInt64Type = 4
kCFNumberFloat64Type = 6


class CGPoint(ctypes.Structure):
    _fields_ = [("x", ctypes.c_double), ("y", ctypes.c_double)]


_cg = ctypes.cdll.LoadLibrary(
    "/System/Library/Frameworks/CoreGraphics.framework/CoreGraphics"
)
_cf = ctypes.cdll.LoadLibrary(
    "/System/Library/Frameworks/CoreFoundation.framework/CoreFoundation"
)
_ax = ctypes.cdll.LoadLibrary(
    "/System/Library/Frameworks/ApplicationServices.framework/ApplicationServices"
)

_ax.AXIsProcessTrusted.restype = ctypes.c_bool

_cf.CFRelease.argtypes = [ctypes.c_void_p]
_cf.CFArrayGetCount.argtypes = [ctypes.c_void_p]
_cf.CFArrayGetCount.restype = ctypes.c_long
_cf.CFArrayGetValueAtIndex.argtypes = [ctypes.c_void_p, ctypes.c_long]
_cf.CFArrayGetValueAtIndex.restype = ctypes.c_void_p
_cf.CFDictionaryGetValue.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
_cf.CFDictionaryGetValue.restype = ctypes.c_void_p
_cf.CFStringCreateWithCString.argtypes = [
    ctypes.c_void_p,
    ctypes.c_char_p,
    ctypes.c_uint32,
]
_cf.CFStringCreateWithCString.restype = ctypes.c_void_p
_cf.CFStringGetCString.argtypes = [
    ctypes.c_void_p,
    ctypes.c_char_p,
    ctypes.c_long,
    ctypes.c_uint32,
]
_cf.CFStringGetCString.restype = ctypes.c_bool
_cf.CFNumberGetValue.argtypes = [ctypes.c_void_p, ctypes.c_long, ctypes.c_void_p]
_cf.CFNumberGetValue.restype = ctypes.c_bool

_cg.CGMainDisplayID.restype = ctypes.c_uint32
_cg.CGDisplayPixelsWide.argtypes = [ctypes.c_uint32]
_cg.CGDisplayPixelsWide.restype = ctypes.c_size_t
_cg.CGDisplayPixelsHigh.argtypes = [ctypes.c_uint32]
_cg.CGDisplayPixelsHigh.restype = ctypes.c_size_t

_cg.CGEventCreate.argtypes = [ctypes.c_void_p]
_cg.CGEventCreate.restype = ctypes.c_void_p
_cg.CGEventGetLocation.argtypes = [ctypes.c_void_p]
_cg.CGEventGetLocation.restype = CGPoint
_cg.CGEventPost.argtypes = [ctypes.c_uint32, ctypes.c_void_p]

_cg.CGEventCreateMouseEvent.argtypes = [
    ctypes.c_void_p,
    ctypes.c_uint32,
    CGPoint,
    ctypes.c_uint32,
]
_cg.CGEventCreateMouseEvent.restype = ctypes.c_void_p
_cg.CGEventSetIntegerValueField.argtypes = [
    ctypes.c_void_p,
    ctypes.c_uint32,
    ctypes.c_int64,
]

_cg.CGEventCreateScrollWheelEvent.argtypes = [
    ctypes.c_void_p,
    ctypes.c_uint32,
    ctypes.c_uint32,
    ctypes.c_int32,
    ctypes.c_int32,
]
_cg.CGEventCreateScrollWheelEvent.restype = ctypes.c_void_p

_cg.CGEventCreateKeyboardEvent.argtypes = [
    ctypes.c_void_p,
    ctypes.c_uint16,
    ctypes.c_bool,
]
_cg.CGEventCreateKeyboardEvent.restype = ctypes.c_void_p
_cg.CGEventSetFlags.argtypes = [ctypes.c_void_p, ctypes.c_uint64]
_cg.CGEventKeyboardSetUnicodeString.argtypes = [
    ctypes.c_void_p,
    ctypes.c_size_t,
    ctypes.POINTER(ctypes.c_uint16),
]

_cg.CGWindowListCopyWindowInfo.argtypes = [ctypes.c_uint32, ctypes.c_uint32]
_cg.CGWindowListCopyWindowInfo.restype = ctypes.c_void_p


MODIFIER_FLAGS: dict[str, int] = {
    "cmd": kCGEventFlagMaskCommand,
    "command": kCGEventFlagMaskCommand,
    "super": kCGEventFlagMaskCommand,
    "shift": kCGEventFlagMaskShift,
    "alt": kCGEventFlagMaskAlternate,
    "option": kCGEventFlagMaskAlternate,
    "opt": kCGEventFlagMaskAlternate,
    "ctrl": kCGEventFlagMaskControl,
    "control": kCGEventFlagMaskControl,
    "capslock": kCGEventFlagMaskAlphaShift,
}

KEYCODES: dict[str, int] = {
    "a": 0x00, "s": 0x01, "d": 0x02, "f": 0x03, "h": 0x04, "g": 0x05,
    "z": 0x06, "x": 0x07, "c": 0x08, "v": 0x09, "b": 0x0B, "q": 0x0C,
    "w": 0x0D, "e": 0x0E, "r": 0x0F, "y": 0x10, "t": 0x11, "1": 0x12,
    "2": 0x13, "3": 0x14, "4": 0x15, "6": 0x16, "5": 0x17, "=": 0x18,
    "9": 0x19, "7": 0x1A, "-": 0x1B, "8": 0x1C, "0": 0x1D, "]": 0x1E,
    "o": 0x1F, "u": 0x20, "[": 0x21, "i": 0x22, "p": 0x23, "return": 0x24,
    "enter": 0x24, "l": 0x25, "j": 0x26, "'": 0x27, "k": 0x28, ";": 0x29,
    "\\": 0x2A, ",": 0x2B, "/": 0x2C, "n": 0x2D, "m": 0x2E, ".": 0x2F,
    "tab": 0x30, "space": 0x31, "`": 0x32, "backspace": 0x33, "delete": 0x33,
    "escape": 0x35, "esc": 0x35, "cmd": 0x37, "command": 0x37, "shift": 0x38,
    "capslock": 0x39, "option": 0x3A, "alt": 0x3A, "ctrl": 0x3B, "control": 0x3B,
    "forwarddelete": 0x75, "home": 0x73, "end": 0x77, "pageup": 0x74,
    "pagedown": 0x79, "left": 0x7B, "right": 0x7C, "down": 0x7D, "up": 0x7E,
    "f1": 0x7A, "f2": 0x78, "f3": 0x63, "f4": 0x76, "f5": 0x60, "f6": 0x61,
    "f7": 0x62, "f8": 0x64, "f9": 0x65, "f10": 0x6D, "f11": 0x67, "f12": 0x6F,
}


def is_accessibility_trusted() -> bool:
    return bool(_ax.AXIsProcessTrusted())


def require_accessibility() -> None:
    if not is_accessibility_trusted():
        raise PermissionError(
            "Accessibility permission is not granted to the host process running Agent Harness."
        )


def screen_size() -> tuple[int, int]:
    display_id = _cg.CGMainDisplayID()
    return int(_cg.CGDisplayPixelsWide(display_id)), int(_cg.CGDisplayPixelsHigh(display_id))


def mouse_position() -> tuple[float, float]:
    ev = _cg.CGEventCreate(None)
    try:
        pt = _cg.CGEventGetLocation(ev)
        return float(pt.x), float(pt.y)
    finally:
        if ev:
            _cf.CFRelease(ev)


def _post_and_release(event: ctypes.c_void_p) -> None:
    if not event:
        raise RuntimeError("CoreGraphics failed to allocate CGEvent.")
    try:
        _cg.CGEventPost(kCGHIDEventTap, event)
    finally:
        _cf.CFRelease(event)


def move_mouse(x: float, y: float) -> tuple[float, float]:
    require_accessibility()
    pt = CGPoint(float(x), float(y))
    ev = _cg.CGEventCreateMouseEvent(None, kCGEventMouseMoved, pt, kCGMouseButtonLeft)
    _post_and_release(ev)
    return float(x), float(y)


def click_mouse(
    x: float,
    y: float,
    *,
    button: str = "left",
    clicks: int = 1,
    interval: float = 0.05,
) -> dict:
    require_accessibility()
    button_map = {
        "left": (kCGEventLeftMouseDown, kCGEventLeftMouseUp, kCGMouseButtonLeft),
        "right": (kCGEventRightMouseDown, kCGEventRightMouseUp, kCGMouseButtonRight),
        "center": (kCGEventOtherMouseDown, kCGEventOtherMouseUp, kCGMouseButtonCenter),
        "middle": (kCGEventOtherMouseDown, kCGEventOtherMouseUp, kCGMouseButtonCenter),
    }
    key = button.lower()
    if key not in button_map:
        raise ValueError(f"Unsupported mouse button {button!r}; expected left, right, or middle.")
    down_type, up_type, cg_button = button_map[key]
    pt = CGPoint(float(x), float(y))

    move_mouse(x, y)
    for click_index in range(1, max(1, clicks) + 1):
        down_ev = _cg.CGEventCreateMouseEvent(None, down_type, pt, cg_button)
        _cg.CGEventSetIntegerValueField(down_ev, kCGMouseEventClickState, click_index)
        _post_and_release(down_ev)

        up_ev = _cg.CGEventCreateMouseEvent(None, up_type, pt, cg_button)
        _cg.CGEventSetIntegerValueField(up_ev, kCGMouseEventClickState, click_index)
        _post_and_release(up_ev)

        if click_index < clicks and interval > 0:
            time.sleep(interval)

    return {"x": float(x), "y": float(y), "button": key, "clicks": max(1, clicks)}


def drag_mouse(
    x1: float,
    y1: float,
    x2: float,
    y2: float,
    *,
    button: str = "left",
    duration: float = 0.25,
    steps: int = 15,
) -> dict:
    require_accessibility()
    button_map = {
        "left": (kCGEventLeftMouseDown, kCGEventLeftMouseDragged, kCGEventLeftMouseUp, kCGMouseButtonLeft),
        "right": (kCGEventRightMouseDown, kCGEventRightMouseDragged, kCGEventRightMouseUp, kCGMouseButtonRight),
        "middle": (kCGEventOtherMouseDown, kCGEventOtherMouseDragged, kCGEventOtherMouseUp, kCGMouseButtonCenter),
    }
    key = button.lower()
    if key not in button_map:
        raise ValueError(f"Unsupported drag button {button!r}; expected left, right, or middle.")
    down_type, drag_type, up_type, cg_button = button_map[key]

    start = CGPoint(float(x1), float(y1))
    end = CGPoint(float(x2), float(y2))
    move_mouse(x1, y1)
    _post_and_release(_cg.CGEventCreateMouseEvent(None, down_type, start, cg_button))

    step_count = max(1, steps)
    sleep_per_step = max(0.0, duration) / step_count
    for step in range(1, step_count + 1):
        ratio = step / step_count
        pt = CGPoint(x1 + (x2 - x1) * ratio, y1 + (y2 - y1) * ratio)
        _post_and_release(_cg.CGEventCreateMouseEvent(None, drag_type, pt, cg_button))
        if sleep_per_step > 0:
            time.sleep(sleep_per_step)

    _post_and_release(_cg.CGEventCreateMouseEvent(None, up_type, end, cg_button))
    return {"from": (float(x1), float(y1)), "to": (float(x2), float(y2)), "button": key}


def scroll_mouse(
    dy: int = 0,
    dx: int = 0,
    *,
    x: float | None = None,
    y: float | None = None,
    unit: str = "line",
) -> dict:
    require_accessibility()
    if x is not None and y is not None:
        move_mouse(x, y)
    cg_unit = kCGScrollEventUnitPixel if unit == "pixel" else kCGScrollEventUnitLine
    ev = _cg.CGEventCreateScrollWheelEvent(None, cg_unit, 2, int(dy), int(dx))
    _post_and_release(ev)
    return {"dx": int(dx), "dy": int(dy), "unit": unit}


def press_key(key: str, *, modifiers: Iterable[str] = ()) -> dict:
    require_accessibility()
    normalized = key.lower()
    if normalized not in KEYCODES:
        raise ValueError(f"Unknown key {key!r}. Supported keys include: {sorted(KEYCODES)[:20]} ...")
    flags = 0
    mod_list: list[str] = []
    for mod in modifiers:
        mod_key = mod.lower()
        if mod_key not in MODIFIER_FLAGS:
            raise ValueError(f"Unknown modifier {mod!r}. Expected one of {sorted(MODIFIER_FLAGS)}.")
        flags |= MODIFIER_FLAGS[mod_key]
        mod_list.append(mod_key)

    keycode = KEYCODES[normalized]
    down_ev = _cg.CGEventCreateKeyboardEvent(None, keycode, True)
    if flags:
        _cg.CGEventSetFlags(down_ev, flags)
    _post_and_release(down_ev)

    up_ev = _cg.CGEventCreateKeyboardEvent(None, keycode, False)
    if flags:
        _cg.CGEventSetFlags(up_ev, flags)
    _post_and_release(up_ev)
    return {"key": normalized, "modifiers": mod_list}


def hotkey(*keys: str) -> dict:
    if not keys:
        raise ValueError("hotkey() requires at least one key.")
    if len(keys) == 1:
        return press_key(keys[0])
    return press_key(keys[-1], modifiers=keys[:-1])


def type_text(text: str, *, delay: float = 0.005) -> dict:
    require_accessibility()
    for ch in text:
        if ch == "\n":
            press_key("return")
        elif ch == "\t":
            press_key("tab")
        else:
            utf16 = ch.encode("utf-16-le")
            units = (ctypes.c_uint16 * (len(utf16) // 2)).from_buffer_copy(utf16)
            down_ev = _cg.CGEventCreateKeyboardEvent(None, 0, True)
            _cg.CGEventKeyboardSetUnicodeString(down_ev, len(units), units)
            _post_and_release(down_ev)

            up_ev = _cg.CGEventCreateKeyboardEvent(None, 0, False)
            _cg.CGEventKeyboardSetUnicodeString(up_ev, len(units), units)
            _post_and_release(up_ev)
        if delay > 0:
            time.sleep(delay)
    return {"typed_chars": len(text)}


def _cfstr(text: str) -> ctypes.c_void_p:
    return _cf.CFStringCreateWithCString(None, text.encode("utf-8"), kCFStringEncodingUTF8)


def _cfstr_to_py(ptr: ctypes.c_void_p) -> str:
    if not ptr:
        return ""
    buf = ctypes.create_string_buffer(2048)
    if _cf.CFStringGetCString(ptr, buf, len(buf), kCFStringEncodingUTF8):
        return buf.value.decode("utf-8", errors="replace")
    return ""


def _cfnum_to_int(ptr: ctypes.c_void_p) -> int:
    if not ptr:
        return 0
    val = ctypes.c_int64(0)
    if _cf.CFNumberGetValue(ptr, kCFNumberSInt64Type, ctypes.byref(val)):
        return int(val.value)
    return 0


def _cfnum_to_float(ptr: ctypes.c_void_p) -> float:
    if not ptr:
        return 0.0
    val = ctypes.c_double(0.0)
    if _cf.CFNumberGetValue(ptr, kCFNumberFloat64Type, ctypes.byref(val)):
        return float(val.value)
    return 0.0


def list_windows(*, on_screen_only: bool = True) -> list[dict]:
    options = kCGWindowListExcludeDesktopElements
    if on_screen_only:
        options |= kCGWindowListOptionOnScreenOnly

    arr = _cg.CGWindowListCopyWindowInfo(options, kCGNullWindowID)
    if not arr:
        return []

    keys = {name: _cfstr(name) for name in (
        "kCGWindowOwnerName",
        "kCGWindowName",
        "kCGWindowNumber",
        "kCGWindowOwnerPID",
        "kCGWindowLayer",
        "kCGWindowBounds",
        "X",
        "Y",
        "Width",
        "Height",
    )}

    windows: list[dict] = []
    try:
        count = _cf.CFArrayGetCount(arr)
        for idx in range(count):
            d = _cf.CFArrayGetValueAtIndex(arr, idx)
            layer = _cfnum_to_int(_cf.CFDictionaryGetValue(d, keys["kCGWindowLayer"]))
            if layer != 0:
                continue
            owner = _cfstr_to_py(_cf.CFDictionaryGetValue(d, keys["kCGWindowOwnerName"]))
            title = _cfstr_to_py(_cf.CFDictionaryGetValue(d, keys["kCGWindowName"]))
            wid = _cfnum_to_int(_cf.CFDictionaryGetValue(d, keys["kCGWindowNumber"]))
            pid = _cfnum_to_int(_cf.CFDictionaryGetValue(d, keys["kCGWindowOwnerPID"]))
            bounds_dict = _cf.CFDictionaryGetValue(d, keys["kCGWindowBounds"])
            bounds = {}
            if bounds_dict:
                bounds = {
                    "x": _cfnum_to_float(_cf.CFDictionaryGetValue(bounds_dict, keys["X"])),
                    "y": _cfnum_to_float(_cf.CFDictionaryGetValue(bounds_dict, keys["Y"])),
                    "width": _cfnum_to_float(_cf.CFDictionaryGetValue(bounds_dict, keys["Width"])),
                    "height": _cfnum_to_float(_cf.CFDictionaryGetValue(bounds_dict, keys["Height"])),
                }
            if bounds.get("width", 0) <= 1 or bounds.get("height", 0) <= 1:
                continue
            windows.append({
                "id": wid,
                "pid": pid,
                "app": owner,
                "title": title,
                "bounds": bounds,
            })
    finally:
        for ptr in keys.values():
            if ptr:
                _cf.CFRelease(ptr)
        _cf.CFRelease(arr)
    return windows
