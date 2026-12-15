"""Listen-only input tap: real user input interrupts the agent, Esc x2 kills.

macOS: a CGEvent tap that never modifies or blocks events
(kCGEventTapOptionListenOnly). Needs Input Monitoring permission; without it
the tap cannot be created and we warn instead.
Windows: low-level keyboard and mouse hooks (WH_KEYBOARD_LL, WH_MOUSE_LL) that
always pass events on. They need no permission.
Our own injected events carry OUR_TAG and are ignored on both.
"""
from __future__ import annotations

import sys
import threading
import time
from typing import Callable

from ..safety.killswitch import KillSwitch
from .quartz import OUR_TAG

ESC_KEYCODE = 53
VK_ESCAPE = 0x1B


class UserInputMonitor:
    def __init__(
        self,
        killswitch: KillSwitch,
        on_user_input: Callable[[str], None] | None = None,
        on_kill: Callable[[], None] | None = None,
    ):
        self.killswitch = killswitch
        self.on_user_input = on_user_input
        self.on_kill = on_kill
        self.last_user_input: float | None = None  # time.monotonic
        self.user_events = 0
        self.error: str | None = None
        self._loop = None
        self._thread: threading.Thread | None = None
        self._ready = threading.Event()

    # Exposed for tests: feed a synthetic event description.
    def handle(self, kind: str, keycode: int | None, tagged: bool, now: float | None = None) -> None:
        if tagged:
            return
        now = time.monotonic() if now is None else now
        if kind == "key_down" and keycode == ESC_KEYCODE:
            if self.killswitch.on_escape(now) and self.on_kill:
                self.on_kill()
                return
        self.last_user_input = now
        self.user_events += 1
        if self.on_user_input:
            self.on_user_input(kind)

    def handle_win32_key(self, vk: int, extra_info: int, now: float | None = None) -> None:
        """A key-down from the Windows low-level hook. Virtual keys are offset so
        none collides with the macOS Esc code; Esc itself maps to it."""
        code = ESC_KEYCODE if vk == VK_ESCAPE else int(vk) | 0x10000
        self.handle("key_down", code, extra_info == OUR_TAG, now)

    def idle_for(self) -> float:
        if self.last_user_input is None:
            return float("inf")
        return time.monotonic() - self.last_user_input

    def _run_win32(self) -> None:
        try:
            from .. import winapi as w
        except Exception as exc:
            self.error = f"Win32 hooks unavailable: {exc}"
            self._ready.set()
            return
        mouse_kinds = {
            w.WM_LBUTTONDOWN: "mouse_down", w.WM_RBUTTONDOWN: "mouse_down", w.WM_MBUTTONDOWN: "mouse_down",
            w.WM_XBUTTONDOWN: "mouse_down", w.WM_MOUSEWHEEL: "scroll", w.WM_MOUSEHWHEEL: "scroll",
            w.WM_MOUSEMOVE: "mouse_move",
        }

        def on_key(n_code, w_param, l_param):
            if n_code == 0 and w_param in (w.WM_KEYDOWN, w.WM_SYSKEYDOWN):
                k = w.KBDLLHOOKSTRUCT.from_address(l_param)
                try:
                    self.handle_win32_key(k.vkCode, k.dwExtraInfo)
                except Exception:
                    pass
            return w.user32.CallNextHookEx(None, n_code, w_param, l_param)

        def on_mouse(n_code, w_param, l_param):
            kind = mouse_kinds.get(w_param) if n_code == 0 else None
            if kind:
                m = w.MSLLHOOKSTRUCT.from_address(l_param)
                try:
                    self.handle(kind, None, m.dwExtraInfo == OUR_TAG)
                except Exception:
                    pass
            return w.user32.CallNextHookEx(None, n_code, w_param, l_param)

        # Keep the ctypes callbacks alive as long as the hooks are installed.
        self._procs = (w.HOOKPROC(on_key), w.HOOKPROC(on_mouse))
        module = w.kernel32.GetModuleHandleW(None)
        hooks = [w.user32.SetWindowsHookExW(w.WH_KEYBOARD_LL, self._procs[0], module, 0),
                 w.user32.SetWindowsHookExW(w.WH_MOUSE_LL, self._procs[1], module, 0)]
        if not all(hooks):
            for h in hooks:
                if h:
                    w.user32.UnhookWindowsHookEx(h)
            self.error = "could not install the low-level input hooks"
            self._ready.set()
            return
        self._thread_id = w.kernel32.GetCurrentThreadId()
        self._ready.set()
        msg = w.wintypes.MSG()
        try:
            while w.user32.GetMessageW(w.ctypes.byref(msg), None, 0, 0) > 0:
                pass
        finally:
            for h in hooks:
                w.user32.UnhookWindowsHookEx(h)

    def _run(self) -> None:
        if sys.platform == "win32":
            self._run_win32()
            return
        try:
            import Quartz as Q
        except Exception as exc:
            self.error = f"pyobjc Quartz unavailable: {exc}"
            self._ready.set()
            return
        kinds = {
            Q.kCGEventKeyDown: "key_down",
            Q.kCGEventLeftMouseDown: "mouse_down",
            Q.kCGEventRightMouseDown: "mouse_down",
            Q.kCGEventOtherMouseDown: "mouse_down",
            Q.kCGEventScrollWheel: "scroll",
            Q.kCGEventMouseMoved: "mouse_move",
            Q.kCGEventLeftMouseDragged: "mouse_drag",
        }
        mask = 0
        for t in kinds:
            mask |= Q.CGEventMaskBit(t)
        holder: dict = {}

        def callback(proxy, etype, event, refcon):
            if etype in (Q.kCGEventTapDisabledByTimeout, Q.kCGEventTapDisabledByUserInput):
                if holder.get("tap") is not None:
                    Q.CGEventTapEnable(holder["tap"], True)
                return event
            kind = kinds.get(etype)
            if kind:
                tagged = Q.CGEventGetIntegerValueField(event, Q.kCGEventSourceUserData) == OUR_TAG
                keycode = (
                    Q.CGEventGetIntegerValueField(event, Q.kCGKeyboardEventKeycode) if kind == "key_down" else None
                )
                try:
                    self.handle(kind, keycode, tagged)
                except Exception:
                    pass
            return event

        tap = Q.CGEventTapCreate(
            Q.kCGSessionEventTap, Q.kCGHeadInsertEventTap, Q.kCGEventTapOptionListenOnly, mask, callback, None
        )
        if tap is None:
            self.error = "could not create event tap (grant Input Monitoring to your terminal app)"
            self._ready.set()
            return
        holder["tap"] = tap
        src = Q.CFMachPortCreateRunLoopSource(None, tap, 0)
        self._loop = Q.CFRunLoopGetCurrent()
        Q.CFRunLoopAddSource(self._loop, src, Q.kCFRunLoopCommonModes)
        Q.CGEventTapEnable(tap, True)
        self._ready.set()
        Q.CFRunLoopRun()

    def start(self) -> "UserInputMonitor":
        self._thread = threading.Thread(target=self._run, name="freefall-input-tap", daemon=True)
        self._thread.start()
        self._ready.wait(2.0)
        return self

    def stop(self) -> None:
        if sys.platform == "win32":
            tid = getattr(self, "_thread_id", None)
            if tid:
                from .. import winapi as w

                w.user32.PostThreadMessageW(tid, w.WM_QUIT, 0, 0)
                self._thread_id = None
            return
        if self._loop is not None:
            import Quartz as Q

            Q.CFRunLoopStop(self._loop)
            self._loop = None
