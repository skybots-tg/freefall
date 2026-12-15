"""Windows backends: key mapping, SendInput records and pointer math (no input
is sent), plus an opt-in live test that types into a real window.

The live test moves the real mouse and types for about two seconds, so it runs
only with FREEFALL_INPUT_TESTS=1 on an unlocked desktop.
"""
import asyncio
import os
import subprocess
import sys
from pathlib import Path

import pytest

pytestmark = pytest.mark.skipif(sys.platform != "win32", reason="Windows backends")

if sys.platform == "win32":
    from freefall import winapi
    from freefall.act.events import OSEvent
    from freefall.act.quartz import OUR_TAG
    from freefall.act.win32 import Win32Backend, live_backend


@pytest.fixture
def sent(monkeypatch):
    """Record SendInput batches instead of sending them."""
    batches = []
    monkeypatch.setattr(winapi, "send", lambda *inputs: batches.append(inputs))
    return batches


def keys(batches):
    out = []
    for batch in batches:
        for i in batch:
            if i.type == winapi.INPUT_KEYBOARD:
                up = bool(i.ki.dwFlags & winapi.KEYEVENTF_KEYUP)
                uni = bool(i.ki.dwFlags & winapi.KEYEVENTF_UNICODE)
                out.append(("u" if uni else "k", i.ki.wScan if uni else i.ki.wVk, "up" if up else "down"))
                assert i.ki.dwExtraInfo == OUR_TAG
    return out


def test_live_backend_is_sendinput():
    assert isinstance(live_backend(), Win32Backend)


def test_key_names_map_to_virtual_keys():
    b = Win32Backend()
    assert b.key_stroke("a") == (0x41, False, False)
    assert b.key_stroke("7") == (0x37, False, False)
    assert b.key_stroke("return") == (0x0D, False, False)
    assert b.key_stroke("cmd") == (0x5B, True, False)  # the Windows key
    assert b.key_stroke("option") == (0xA4, False, False)  # Alt
    assert b.key_stroke("control") == (0xA2, False, False)
    assert b.key_stroke("left") == (0x25, True, False)
    assert b.key_stroke("f5") == (0x74, False, False)
    with pytest.raises(ValueError):
        b.key_stroke("nosuchkey")


def test_shortcut_goes_down_and_up_in_order(sent):
    b = Win32Backend()
    for kind, key in (("key_down", "control"), ("key_down", "c"), ("key_up", "c"), ("key_up", "control")):
        b.post(OSEvent(kind, key=key, keycode=0))
    assert keys(sent) == [("k", 0xA2, "down"), ("k", 0x43, "down"), ("k", 0x43, "up"), ("k", 0xA2, "up")]


def test_fn_has_no_windows_key(sent):
    Win32Backend().post(OSEvent("key_down", key="fn", keycode=63))
    assert sent == []


def test_text_is_unicode_and_newline_is_enter(sent):
    Win32Backend().post(OSEvent("unicode", text="Ая\n😀"))
    got = keys(sent)
    assert got[:4] == [("u", ord("А"), "down"), ("u", ord("А"), "up"), ("u", ord("я"), "down"), ("u", ord("я"), "up")]
    assert got[4:6] == [("k", 0x0D, "down"), ("k", 0x0D, "up")]
    # A surrogate pair goes down as both halves, then up as both halves.
    hi, lo = 0xD83D, 0xDE00
    assert got[6:] == [("u", hi, "down"), ("u", lo, "down"), ("u", hi, "up"), ("u", lo, "up")]


@pytest.mark.parametrize("screen", [(0, 0, 2560, 1440), (-1920, -200, 4480, 1640)])
def test_absolute_move_lands_on_the_exact_pixel(monkeypatch, screen):
    monkeypatch.setattr(winapi, "virtual_screen", lambda: screen)
    left, top, width, height = screen
    for x, y in ((left, top), (left + 1, top + 1), (0, 0), (left + width - 1, top + height - 1), (1234, 567)):
        mi = winapi.absolute_move(x, y, OUR_TAG).mi
        # How Windows maps normalized coordinates back to pixels.
        assert (left + mi.dx * width // 65536, top + mi.dy * height // 65536) == (x, y)


def test_scroll_directions(sent, monkeypatch):
    b = Win32Backend()
    monkeypatch.setattr(b, "_move", lambda x, y: None)
    b.post(OSEvent("scroll", 10, 10, dx=0, dy=-3))  # CGEvent lines: negative = down
    b.post(OSEvent("scroll", 10, 10, dx=-2, dy=0))  # negative = right
    wheel, hwheel = sent[0][0].mi, sent[1][0].mi
    assert wheel.dwFlags == winapi.MOUSEEVENTF_WHEEL and ctypes_signed(wheel.mouseData) == -360
    assert hwheel.dwFlags == winapi.MOUSEEVENTF_HWHEEL and ctypes_signed(hwheel.mouseData) == 240


def ctypes_signed(v):
    return v - (1 << 32) if v >= 1 << 31 else v


def test_win32_hook_esc_twice_kills_and_ignores_our_own_keys():
    from freefall.act.interrupt import UserInputMonitor
    from freefall.safety.killswitch import KillSwitch

    mon = UserInputMonitor(KillSwitch())
    mon.handle_win32_key(0x1B, OUR_TAG, now=1.0)  # ours: ignored
    mon.handle_win32_key(0x1B, OUR_TAG, now=1.1)
    assert not mon.killswitch.stopped and mon.user_events == 0
    mon.handle_win32_key(53, 0, now=2.0)  # VK 53 is the "5" key, not Esc
    mon.handle_win32_key(53, 0, now=2.1)
    assert not mon.killswitch.stopped and mon.user_events == 2
    mon.handle_win32_key(0x1B, 0, now=3.0)
    mon.handle_win32_key(0x1B, 0, now=3.5)
    assert mon.killswitch.stopped and mon.killswitch.reason == "Esc pressed twice"


def test_hooks_install_and_stop():
    from freefall.act.interrupt import UserInputMonitor
    from freefall.safety.killswitch import KillSwitch

    mon = UserInputMonitor(KillSwitch()).start()
    try:
        assert mon.error is None and mon._thread_id
    finally:
        mon.stop()
    mon._thread.join(2)
    assert not mon._thread.is_alive()


# ------------------------------------------------------------------ live
FIXTURE = Path(__file__).with_name("_win_fixture.py")


@pytest.mark.skipif(os.environ.get("FREEFALL_INPUT_TESTS") != "1", reason="moves the real mouse: FREEFALL_INPUT_TESTS=1")
def test_live_input_reaches_a_real_window():
    from freefall.act.executor import Executor
    from freefall.act.interrupt import UserInputMonitor
    from freefall.clock import SessionClock
    from freefall.commands import parse_line
    from freefall.safety.killswitch import KillSwitch
    from freefall.types import DisplayGeometry, Frame

    left, top, width, height = winapi.virtual_screen()
    display = DisplayGeometry(0, float(left), float(top), float(width), float(height), 1.0)
    frame = Frame(b"", width, height, 0.0, display=display)  # screenshot px == desktop px - origin
    proc = subprocess.Popen([sys.executable, str(FIXTURE)], stdout=subprocess.PIPE, text=True, encoding="utf-8")
    start = winapi.cursor_pos()
    monitor = UserInputMonitor(KillSwitch()).start()
    try:
        rects = {}
        for line in proc.stdout:
            parts = line.split()
            if parts[0] == "RECT":
                rects[parts[1]] = tuple(map(int, parts[2:]))
            elif parts[0] == "READY":
                break
        center = {k: (x + w // 2 - left, y + h // 2 - top) for k, (x, y, w, h) in rects.items()}
        ex = Executor(Win32Backend(), SessionClock(), monitor.killswitch, live=True)

        def run(*lines):
            async def go():
                for line in lines:
                    res = await ex.execute(parse_line(line), frame)
                    assert res.error is None and res.injected, (line, res.error)
            asyncio.run(go())

        def result():
            line = proc.stdout.readline().rstrip("\n")
            assert line.startswith("RESULT "), line
            return line[len("RESULT "):]

        ex_, ey = center["entry"]
        run(f"click {ex_} {ey}", "press ctrl+a", 'type "Jev Привет ✓"', "press enter")
        got = result()
        # Every event we sent carried OUR_TAG; anything else is a person at the keyboard.
        assert monitor.user_events == 0, "someone used the mouse or keyboard during the test: rerun"
        assert got == "Jev Привет ✓"
        bx, by = center["button"]
        run(f"click {ex_} {ey}", "press end", "press shift+1", f"click {bx} {by}")
        got = result()
        assert monitor.user_events == 0, "someone used the mouse or keyboard during the test: rerun"
        assert got == "Jev Привет ✓!"
        # Esc twice from "the user" (untagged input) stops everything.
        esc = [winapi.key_input(winapi.VK_ESCAPE, up, False, 0) for up in (False, True)]
        winapi.send(*esc)
        winapi.send(*esc)
        for _ in range(50):
            if monitor.killswitch.stopped:
                break
            asyncio.run(asyncio.sleep(0.02))
        assert monitor.killswitch.stopped and monitor.killswitch.reason == "Esc pressed twice"
        res = asyncio.run(ex.execute(parse_line("press a"), frame))
        assert res.error == "stopped by kill switch" and not res.injected
    finally:
        monitor.stop()
        winapi.user32.SetCursorPos(*start)
        proc.kill()
        proc.wait(5)
