"""Live input injection on Windows with SendInput. Only used with --live.

The same OSEvent stream the Quartz backend posts on macOS. Key names map to
Windows virtual keys (`cmd` is the Windows key, `option` is Alt, `control` is
Ctrl). Letters and digits use their fixed virtual keys, so shortcuts such as
ctrl+c work on any keyboard layout; punctuation goes through the foreground
window's layout. Text is typed as Unicode, so it needs no layout at all.

Every event we send carries OUR_TAG in dwExtraInfo so the low-level hooks in
`interrupt.py` can tell agent input from user input. Windows refuses input to
windows of a process with higher integrity (an app run as administrator) and
to secure desktops (UAC, lock screen): SendInput then raises.
"""
from __future__ import annotations

import time

from .events import OSEvent
from .quartz import OUR_TAG

# Key name (act/keys.py) -> (virtual key, extended).
VK_NAMED: dict[str, tuple[int, bool]] = {
    "return": (0x0D, False), "tab": (0x09, False), "space": (0x20, False), "delete": (0x08, False),
    "escape": (0x1B, False), "forwarddelete": (0x2E, True), "home": (0x24, True), "end": (0x23, True),
    "pageup": (0x21, True), "pagedown": (0x22, True), "left": (0x25, True), "up": (0x26, True),
    "right": (0x27, True), "down": (0x28, True), "help": (0x2D, True),  # Help sits where Insert is
    "capslock": (0x14, False),
    "volumeup": (0xAF, True), "volumedown": (0xAE, True), "mute": (0xAD, True),
    "cmd": (0x5B, True), "rightcmd": (0x5C, True),
    "shift": (0xA0, False), "rightshift": (0xA1, False),
    "option": (0xA4, False), "rightoption": (0xA5, True),
    "control": (0xA2, False), "rightcontrol": (0xA3, True),
    **{f"f{i}": (0x6F + i, False) for i in range(1, 13)},
}
# Punctuation on a US layout, used when the active layout cannot type it.
VK_US_PUNCT: dict[str, tuple[int, int]] = {
    "=": (0xBB, 0), "+": (0xBB, 1), "-": (0xBD, 0), "]": (0xDD, 0), "[": (0xDB, 0), "'": (0xDE, 0),
    ";": (0xBA, 0), "\\": (0xDC, 0), ",": (0xBC, 0), "/": (0xBF, 0), ".": (0xBE, 0), "`": (0xC0, 0),
}
VK_SHIFT = 0xA0
NO_VK = {"fn"}  # no Windows virtual key: the fn key never reaches the OS


class Win32Backend:
    name = "sendinput"

    def __init__(self) -> None:
        from .. import winapi

        winapi.ensure_dpi_aware()
        self.w = winapi
        self.buttons_down: set[str] = set()
        self.down_keys: dict[str, tuple[int, bool, bool]] = {}  # key -> (vk, extended, added shift)

    # ----------------------------------------------------------- keys
    def key_stroke(self, key: str) -> tuple[int, bool, bool]:
        """(virtual key, extended, needs shift) for a key name. Raises
        ValueError when the key has no virtual key on Windows."""
        if key in VK_NAMED:
            vk, ext = VK_NAMED[key]
            return vk, ext, False
        if len(key) == 1:
            if "a" <= key <= "z":
                return ord(key.upper()), False, False
            if "0" <= key <= "9":
                return ord(key), False, False
            hit = self.w.vk_for_char(key)
            if hit is not None and not hit[1] & 0b110:  # needs neither Ctrl nor Alt (AltGr)
                return hit[0], False, bool(hit[1] & 1)
            if key in VK_US_PUNCT:
                vk, shift = VK_US_PUNCT[key]
                return vk, False, bool(shift)
        raise ValueError(f"unavailable key on Windows: {key}")

    def _key(self, vk: int, ext: bool, up: bool):
        return self.w.key_input(vk, up, ext, OUR_TAG)

    def _press_key(self, key: str, down: bool) -> None:
        if key in NO_VK:
            return
        if down:
            vk, ext, shift = self.down_keys.get(key) or self.key_stroke(key)
            add_shift = shift and not any(k in self.down_keys for k in ("shift", "rightshift"))
            seq = ([self._key(VK_SHIFT, False, False)] if add_shift else []) + [self._key(vk, ext, False)]
            self.w.send(*seq)
            self.down_keys[key] = (vk, ext, add_shift)
            return
        # A key goes up with the virtual key it went down with.
        vk, ext, add_shift = self.down_keys.pop(key, None) or (*self.key_stroke(key)[:2], False)
        seq = [self._key(vk, ext, True)] + ([self._key(VK_SHIFT, False, True)] if add_shift else [])
        self.w.send(*seq)

    def _type(self, text: str) -> None:
        w = self.w
        for ch in text.replace("\r\n", "\n"):
            if ch == "\n":
                w.send(self._key(0x0D, False, False), self._key(0x0D, False, True))
            elif ch == "\t":
                w.send(self._key(0x09, False, False), self._key(0x09, False, True))
            elif ch != "\r":
                units = ch.encode("utf-16-le")
                codes = [int.from_bytes(units[i : i + 2], "little") for i in range(0, len(units), 2)]
                w.send(*[w.unicode_input(c, False, OUR_TAG) for c in codes],
                       *[w.unicode_input(c, True, OUR_TAG) for c in codes])

    # ---------------------------------------------------------- mouse
    def _move(self, x: float, y: float) -> None:
        w = self.w
        w.send(w.absolute_move(x, y, OUR_TAG))
        cx, cy = w.cursor_pos()
        if (cx, cy) != (round(x), round(y)):  # rounding at the virtual desktop edge
            w.user32.SetCursorPos(int(round(x)), int(round(y)))

    _BUTTONS = {
        "left": (0x0002, 0x0004),
        "right": (0x0008, 0x0010),
        "middle": (0x0020, 0x0040),
    }

    def post(self, e: OSEvent) -> None:
        w = self.w
        if e.kind == "sleep":
            time.sleep(e.ms / 1000.0)
            return
        if e.kind in {"mouse_move", "mouse_drag"}:
            if e.x is not None:
                self._move(e.x, e.y)
            return
        if e.kind in {"mouse_down", "mouse_up"}:
            if e.x is not None:
                self._move(e.x, e.y)
            down_f, up_f = self._BUTTONS[e.button]
            if e.kind == "mouse_down":
                self.buttons_down.add(e.button)
                w.send(w.mouse_input(down_f, OUR_TAG))
            else:
                self.buttons_down.discard(e.button)
                w.send(w.mouse_input(up_f, OUR_TAG))
            return
        if e.kind in {"key_down", "key_up"}:
            self._press_key(e.key, e.kind == "key_down")
            return
        if e.kind == "unicode":
            self._type(e.text or "")
            time.sleep(0.004)
            return
        if e.kind == "scroll":
            if e.x is not None:
                self._move(e.x, e.y)
            # OSEvent lines follow CGEvent: dy > 0 scrolls up, dx < 0 scrolls right.
            # Windows wheel: positive scrolls up; positive horizontal scrolls right.
            if e.dy:
                w.send(w.mouse_input(w.MOUSEEVENTF_WHEEL, OUR_TAG, data=e.dy * w.WHEEL_DELTA))
            if e.dx:
                w.send(w.mouse_input(w.MOUSEEVENTF_HWHEEL, OUR_TAG, data=-e.dx * w.WHEEL_DELTA))
            return
        raise ValueError(f"unknown event kind {e.kind}")


def live_backend():
    """The live input backend for this platform."""
    import sys

    if sys.platform == "win32":
        return Win32Backend()
    from .quartz import QuartzBackend

    return QuartzBackend()
