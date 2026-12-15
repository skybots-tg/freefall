"""Display enumeration and cursor position: Quartz on macOS, Win32 on Windows.

On Windows the process is per-monitor DPI aware and every value is in
physical pixels of the virtual desktop, which Freefall uses as its points
(scale 1), so capture (mss) and injection (SendInput) agree exactly.
"""
from __future__ import annotations

import sys

from ..types import DisplayGeometry

IS_WINDOWS = sys.platform == "win32"


def _quartz():
    import Quartz  # noqa: N813

    return Quartz


def _win_list_displays() -> list[DisplayGeometry]:
    from .. import winapi

    out = [
        DisplayGeometry(
            display_id=m["id"], x=float(m["x"]), y=float(m["y"]),
            width_pt=float(m["width"]), height_pt=float(m["height"]), scale=1.0, is_main=m["primary"],
        )
        for m in winapi.monitors()
    ]
    out.sort(key=lambda d: (not d.is_main, d.x, d.y))
    return out


def list_displays() -> list[DisplayGeometry]:
    if IS_WINDOWS:
        return _win_list_displays()
    Q = _quartz()
    err, ids, count = Q.CGGetActiveDisplayList(16, None, None)
    if err:
        return []
    main = Q.CGMainDisplayID()
    out = []
    for did in list(ids)[:count]:
        b = Q.CGDisplayBounds(did)
        mode = Q.CGDisplayCopyDisplayMode(did)
        scale = 1.0
        if mode is not None and Q.CGDisplayModeGetWidth(mode):
            scale = Q.CGDisplayModeGetPixelWidth(mode) / Q.CGDisplayModeGetWidth(mode)
        out.append(
            DisplayGeometry(
                display_id=int(did),
                x=float(b.origin.x),
                y=float(b.origin.y),
                width_pt=float(b.size.width),
                height_pt=float(b.size.height),
                scale=float(scale),
                is_main=int(did) == int(main),
            )
        )
    out.sort(key=lambda d: (not d.is_main, d.x, d.y))
    return out


def cursor_position() -> tuple[float, float]:
    if IS_WINDOWS:
        from .. import winapi

        x, y = winapi.cursor_pos()
        return float(x), float(y)
    Q = _quartz()
    p = Q.CGEventGetLocation(Q.CGEventCreate(None))
    return float(p.x), float(p.y)


def display_at(x: float, y: float, displays: list[DisplayGeometry] | None = None) -> DisplayGeometry | None:
    for d in displays or list_displays():
        if d.x <= x < d.x + d.width_pt and d.y <= y < d.y + d.height_pt:
            return d
    return None


def pick_display(index: int = 0) -> DisplayGeometry:
    """index 0 = display under the cursor; 1..N = sorted list (main first)."""
    displays = list_displays()
    if not displays:
        raise RuntimeError("no active display: the screen is asleep or locked, wake it and retry")
    if index > 0:
        return displays[min(index, len(displays)) - 1]
    x, y = cursor_position()
    return display_at(x, y, displays) or displays[0]
