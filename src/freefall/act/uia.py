"""What is on screen, by name: windows and their elements from Windows UI Automation.

The planner (`brain/plan.py`) shows this list to the model next to the
screenshot, so a plan can say `click "Отправить"` instead of pixels, and
then finds those elements again without the model: by name, in tens of
milliseconds, while it waits for a dialog to open or checks the result.

Privacy: the list names nothing the screenshot does not show. Windows are
taken in Windows' own z-order, and left out when they are minimized, cloaked
(another virtual desktop, a suspended app), click-through, kept out of screen
capture (Freefall's own panel and overlay) or on another display; an element
is listed only where it is on screen and not under a window above its own.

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
    50023: "tree", 50024: "treeitem", 50025: "custom", 50026: "group", 50027: "thumb", 50028: "datagrid",
    50029: "dataitem", 50030: "document", 50031: "splitbutton", 50032: "window", 50033: "pane",
    50034: "header", 50035: "headeritem", 50036: "table", 50037: "titlebar", 50038: "separator",
    50040: "appbar",
}
# Containers say little on their own; they are listed only when they carry a name worth reading.
_SKIP_ROLES = {"scrollbar", "thumb", "separator", "titlebar", "menubar", "tooltip", "image"}
_TREE_DESCENDANTS = 4


@dataclass
class TopWindow:
    hwnd: int
    title: str
    rect: tuple[float, float, float, float]


def _inside(x: float, y: float, rect) -> bool:
    return rect[0] <= x < rect[2] and rect[1] <= y < rect[3]


def _covered(x: float, y: float, above: list[TopWindow]) -> bool:
    return any(_inside(x, y, w.rect) for w in above)


def _probes(rect) -> list[tuple[float, float]]:
    """The center and four points near the corners: a window shows if any of them does."""
    left, top, right, bottom = rect
    dx, dy = (right - left) * 0.1, (bottom - top) * 0.1
    return [((left + right) / 2, (top + bottom) / 2), (left + dx, top + dy), (right - dx, top + dy),
            (left + dx, bottom - dy), (right - dx, bottom - dy)]


def visible_windows(stack: list[TopWindow]) -> list[tuple[TopWindow, list[TopWindow]]]:
    """Windows (topmost first) that are not wholly under the ones above them,
    each with the windows above it."""
    out = []
    for i, w in enumerate(stack):
        above = stack[:i]
        if any(not _covered(x, y, above) for x, y in _probes(w.rect)):
            out.append((w, above))
    return out


_WS_EX_TRANSPARENT = 0x20
_DWMWA_CLOAKED = 14


def window_stack() -> list[TopWindow]:
    """Titled top-level windows that are on screen, topmost first."""
    import ctypes
    from ctypes import wintypes

    user32 = ctypes.windll.user32
    dwm = ctypes.windll.dwmapi
    user32.GetWindowTextLengthW.argtypes = [wintypes.HWND]
    user32.GetWindowTextW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
    user32.IsWindowVisible.argtypes = [wintypes.HWND]
    user32.IsIconic.argtypes = [wintypes.HWND]
    user32.GetWindowRect.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.RECT)]
    user32.GetWindowLongPtrW.argtypes = [wintypes.HWND, ctypes.c_int]
    user32.GetWindowLongPtrW.restype = ctypes.c_ssize_t
    user32.GetWindowDisplayAffinity.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
    dwm.DwmGetWindowAttribute.argtypes = [wintypes.HWND, wintypes.DWORD, ctypes.c_void_p, wintypes.DWORD]

    hwnds: list[int] = []
    proc = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)(
        lambda h, _: hwnds.append(h) or True)
    user32.EnumWindows(proc, 0)  # z-order, topmost first

    stack = []
    for h in hwnds:
        if not user32.IsWindowVisible(h) or user32.IsIconic(h):
            continue
        if user32.GetWindowLongPtrW(h, -20) & _WS_EX_TRANSPARENT:  # click-through
            continue
        cloaked = ctypes.c_int(0)
        if dwm.DwmGetWindowAttribute(h, _DWMWA_CLOAKED, ctypes.byref(cloaked), 4) == 0 and cloaked.value:
            continue
        affinity = wintypes.DWORD(0)
        if user32.GetWindowDisplayAffinity(h, ctypes.byref(affinity)) and affinity.value:
            continue  # kept out of screen capture: the screenshot does not show it
        n = user32.GetWindowTextLengthW(h)
        if n <= 0:
            continue
        buf = ctypes.create_unicode_buffer(n + 1)
        user32.GetWindowTextW(h, buf, n + 1)
        title = buf.value.strip()
        r = wintypes.RECT()
        if not title or not user32.GetWindowRect(h, ctypes.byref(r)):
            continue
        if r.right - r.left < 2 or r.bottom - r.top < 2:
            continue
        stack.append(TopWindow(int(h), title, (float(r.left), float(r.top), float(r.right), float(r.bottom))))
    return stack


def preload() -> None:
    """Import comtypes and its UI Automation wrapper ahead of the first read
    (about 0.3 s the first time)."""
    import comtypes.client

    comtypes.client.GetModule("UIAutomationCore.dll")
    from comtypes.gen import UIAutomationClient  # noqa: F401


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
        cache.AutomationElementMode = 0  # properties only, no live references back into the app
        self._cache = cache
        # Ask the app only for what is on screen: a long list's hidden rows never cross over.
        self._condition = self._uia.CreateAndCondition(
            self._uia.ControlViewCondition, self._uia.CreatePropertyCondition(_OFFSCREEN, False))

    def _on_display(self, rect) -> bool:
        if rect[2] - rect[0] < 2 or rect[3] - rect[1] < 2:
            return False
        d = self.display
        if d is None:
            return True
        cx, cy = (rect[0] + rect[2]) / 2, (rect[1] + rect[3]) / 2
        return d.x <= cx < d.x + d.width_pt and d.y <= cy < d.y + d.height_pt

    def _windows(self) -> list[TopWindow]:
        return [w for w in window_stack() if self._on_display(w.rect)]

    def _read(self) -> ScreenElements:
        import ctypes

        t0 = time.perf_counter()
        if self._uia is None:
            self._start()
        uia, cache = self._uia, self._cache
        shown = visible_windows(self._windows())
        fg = ctypes.windll.user32.GetForegroundWindow() or 0
        foreground = next((w.title for w, _ in shown if w.hwnd == fg), "")
        order = sorted(shown, key=lambda wa: wa[0].hwnd != fg)  # the active window first, then z-order
        elements: list[UIElement] = []
        for w, above in order[: self.max_windows]:
            try:
                found = uia.ElementFromHandle(w.hwnd).FindAllBuildCache(_TREE_DESCENDANTS, self._condition, cache)
            except Exception:
                continue  # the window closed meanwhile, or its app does not answer
            items = []
            for i in range(found.Length):
                e = found.GetElement(i)
                r = e.CachedBoundingRectangle
                items.append((e, _ROLES.get(e.CachedControlType, "custom"),
                              (float(r.left), float(r.top), float(r.right), float(r.bottom))))
            # What sits in a scroll bar is its arrows and thumb; a menu in the title bar's
            # row is the window's system menu. Tabs drawn into the title bar are kept.
            scrollbars = [rect for _, role, rect in items if role == "scrollbar"]
            titlebars = [rect for _, role, rect in items if role == "titlebar"]
            for e, role, rect in items:
                if len(elements) >= self.max_elements:
                    break
                cx, cy = (rect[0] + rect[2]) / 2, (rect[1] + rect[3]) / 2
                if any(_inside(cx, cy, sb) for sb in scrollbars):
                    continue
                if role in {"menuitem", "menubar"} and any(tb[1] <= cy < tb[3] for tb in titlebars):
                    continue
                name = " ".join((e.CachedName or "").split())
                if role in _SKIP_ROLES or not (name or (role in {"edit", "combobox", "document"})):
                    continue
                if e.CachedIsOffscreen or not self._on_display(rect):
                    continue
                if not _inside(cx, cy, w.rect) or _covered(cx, cy, above):
                    continue  # scrolled out of its window, or under a window above it
                value = ""
                try:
                    v = e.GetCachedPropertyValue(_VALUE)
                    value = " ".join(v.split()) if isinstance(v, str) else ""
                except Exception:
                    pass
                elements.append(UIElement(name=name, role=role, rect=rect, value=value,
                                          enabled=bool(e.CachedIsEnabled), window=w.title))
        return ScreenElements(windows=[w.title for w, _ in shown][:MAX_TITLES], elements=elements,
                              foreground=foreground, read_ms=(time.perf_counter() - t0) * 1000)

    async def titles(self) -> ScreenElements | None:
        """Only the window titles: a few milliseconds, against tens to hundreds
        for a full read, which waits on every app it reads."""
        import ctypes

        try:
            t0 = time.perf_counter()
            shown = visible_windows(self._windows())
            fg = ctypes.windll.user32.GetForegroundWindow() or 0
            return ScreenElements(windows=[w.title for w, _ in shown][:MAX_TITLES],
                                  foreground=next((w.title for w, _ in shown if w.hwnd == fg), ""),
                                  read_ms=(time.perf_counter() - t0) * 1000)
        except Exception:
            return None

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
