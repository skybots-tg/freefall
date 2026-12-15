"""What is on screen, by name: windows and their elements from Windows UI Automation.

The planner (`brain/plan.py`) shows this list to the model next to the
screenshot, so a plan can say `click "Отправить"` instead of pixels, and
then finds those elements again without the model: by name, in tens of
milliseconds, while it waits for a dialog to open or checks the result.

Privacy: only windows that are visible on the captured display are read,
and only elements on screen, so the list names nothing the screenshot does
not already show.

`WindowsScreen` needs comtypes (a Windows-only dependency). Without it, or
on another system, `make_screen()` returns None and the planner is not used.
"""
from __future__ import annotations

import asyncio
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field

from ..types import DisplayGeometry

MAX_WINDOWS = 3  # windows whose elements are read, topmost first
MAX_ELEMENTS = 200
MAX_TITLES = 12
MAX_TEXT = 120


@dataclass
class UIElement:
    name: str
    role: str  # button, edit, listitem, text, menuitem, ...
    rect: tuple[float, float, float, float]  # left, top, right, bottom in global screen pixels
    value: str = ""
    enabled: bool = True
    window: str = ""  # title of its top-level window

    @property
    def center(self) -> tuple[float, float]:
        left, top, right, bottom = self.rect
        return (left + right) / 2, (top + bottom) / 2


@dataclass
class ScreenElements:
    windows: list[str]  # titles of the visible top-level windows, topmost first
    elements: list[UIElement] = field(default_factory=list)
    foreground: str = ""
    read_ms: float = 0.0

    def lines(self) -> list[str]:
        """The list as the model sees it: windows, then their elements indented."""
        out: list[str] = []
        by_window: dict[str, list[UIElement]] = {}
        for e in self.elements:
            by_window.setdefault(e.window, []).append(e)
        for title in self.windows:
            mark = "  (active)" if title == self.foreground else ""
            out.append(f'window "{_clip(title)}"{mark}')
            for e in by_window.pop(title, []):
                out.append("  " + describe(e))
        for title, els in by_window.items():  # elements of windows not in the title list
            out.append(f'window "{_clip(title)}"')
            out.extend("  " + describe(e) for e in els)
        return out


def _clip(text: str) -> str:
    text = " ".join(text.split())
    return text if len(text) <= MAX_TEXT else text[: MAX_TEXT - 1] + "…"


def describe(e: UIElement) -> str:
    s = f'{e.role} "{_clip(e.name)}"'
    if e.value and e.value != e.name:
        s += f' = "{_clip(e.value)}"'
    if not e.enabled:
        s += " (disabled)"
    return s


# UI Automation ids, from UIAutomationClient.h.
_NAME, _CONTROL_TYPE, _RECT, _ENABLED, _OFFSCREEN, _VALUE = 30005, 30003, 30001, 30010, 30022, 30045
_ROLES = {
    50000: "button", 50001: "calendar", 50002: "checkbox", 50003: "combobox", 50004: "edit", 50005: "link",
    50006: "image", 50007: "listitem", 50008: "list", 50009: "menu", 50010: "menubar", 50011: "menuitem",
    50012: "progressbar", 50013: "radiobutton", 50014: "scrollbar", 50015: "slider", 50016: "spinner",
    50017: "statusbar", 50018: "tab", 50019: "tabitem", 50020: "text", 50021: "toolbar", 50022: "tooltip",
    50023: "tree", 50024: "treeitem", 50025: "custom", 50026: "group", 50027: "dataitem", 50028: "datagrid",
    50029: "dataitem", 50030: "document", 50031: "splitbutton", 50032: "window", 50033: "pane",
    50034: "header", 50035: "headeritem", 50036: "table", 50037: "titlebar", 50038: "separator",
    50040: "appbar",
}
# Containers say little on their own; they are listed only when they carry a name worth reading.
_SKIP_ROLES = {"scrollbar", "separator", "titlebar", "tooltip", "image"}
_TREE_CHILDREN, _TREE_DESCENDANTS = 2, 4


class WindowsScreen:
    """Reads UI Automation on one thread of its own: COM objects stay on the
    thread that made them, and a read never blocks the event loop."""

    def __init__(self, display: DisplayGeometry | None = None, max_windows: int = MAX_WINDOWS,
                 max_elements: int = MAX_ELEMENTS):
        self.display = display
        self.max_windows = max_windows
        self.max_elements = max_elements
        self._pool = ThreadPoolExecutor(1, thread_name_prefix="freefall-uia")
        self._uia = None
        self._cache = None

    def _start(self) -> None:
        import comtypes
        import comtypes.client

        comtypes.CoInitialize()  # this thread; a second call is harmless
        comtypes.client.GetModule("UIAutomationCore.dll")
        from comtypes.gen import UIAutomationClient as U

        self._uia = comtypes.client.CreateObject(U.CUIAutomation, interface=U.IUIAutomation)
        cache = self._uia.CreateCacheRequest()
        for prop in (_NAME, _CONTROL_TYPE, _RECT, _ENABLED, _OFFSCREEN, _VALUE):
            cache.AddProperty(prop)
        self._cache = cache

    def _on_display(self, rect) -> bool:
        if rect[2] - rect[0] < 2 or rect[3] - rect[1] < 2:
            return False
        d = self.display
        if d is None:
            return True
        cx, cy = (rect[0] + rect[2]) / 2, (rect[1] + rect[3]) / 2
        return d.x <= cx < d.x + d.width_pt and d.y <= cy < d.y + d.height_pt

    def _read(self) -> ScreenElements:
        t0 = time.perf_counter()
        if self._uia is None:
            self._start()
        uia, cache = self._uia, self._cache
        view = uia.ControlViewCondition
        tops = uia.GetRootElement().FindAllBuildCache(_TREE_CHILDREN, view, cache)
        windows = []
        for i in range(tops.Length):
            w = tops.GetElement(i)
            r = w.CachedBoundingRectangle
            rect = (r.left, r.top, r.right, r.bottom)
            title = (w.CachedName or "").strip()
            if not title or w.CachedIsOffscreen or not self._on_display(rect):
                continue
            windows.append((title, w))
        foreground = ""
        try:
            import ctypes

            hwnd = ctypes.windll.user32.GetForegroundWindow()
            if hwnd:
                foreground = (uia.ElementFromHandle(hwnd).CurrentName or "").strip()
        except Exception:
            pass
        order = sorted(windows, key=lambda tw: tw[0] != foreground)  # the active window first, then z-order
        elements: list[UIElement] = []
        for title, w in order[: self.max_windows]:
            found = w.FindAllBuildCache(_TREE_DESCENDANTS, view, cache)
            for i in range(found.Length):
                if len(elements) >= self.max_elements:
                    break
                e = found.GetElement(i)
                role = _ROLES.get(e.CachedControlType, "custom")
                name = " ".join((e.CachedName or "").split())
                value = ""
                try:
                    v = e.GetCachedPropertyValue(_VALUE)
                    value = " ".join(str(v).split()) if isinstance(v, str) else ""
                except Exception:
                    pass
                if role in _SKIP_ROLES or not (name or (role in {"edit", "combobox", "document"})):
                    continue
                r = e.CachedBoundingRectangle
                rect = (float(r.left), float(r.top), float(r.right), float(r.bottom))
                if e.CachedIsOffscreen or not self._on_display(rect):
                    continue
                elements.append(UIElement(name=name, role=role, rect=rect, value=value,
                                          enabled=bool(e.CachedIsEnabled), window=title))
        return ScreenElements(windows=[t for t, _ in windows][:MAX_TITLES], elements=elements,
                              foreground=foreground, read_ms=(time.perf_counter() - t0) * 1000)

    async def snapshot(self) -> ScreenElements | None:
        loop = asyncio.get_running_loop()
        try:
            return await loop.run_in_executor(self._pool, self._read)
        except Exception:
            return None

    def close(self) -> None:
        self._pool.shutdown(wait=False)


def make_screen(display: DisplayGeometry | None = None):
    """The element reader for this computer, or None where there is none."""
    if sys.platform != "win32":
        return None
    try:
        import comtypes  # noqa: F401
    except ImportError:
        return None
    return WindowsScreen(display)
