"""`freefall run --events`: the JSON-lines protocol the Windows app speaks."""
from __future__ import annotations

import asyncio
import io
import json
import os
import sys
import threading
from types import SimpleNamespace

from freefall.act.events import OSEvent
from freefall.clock import SessionClock
from freefall.events import AppControl, EventPrinter, EventStream, estimate_usd, event_points


def _lines(buf: io.StringIO) -> list[dict]:
    return [json.loads(line) for line in buf.getvalue().splitlines() if line.strip()]


def test_stream_writes_ascii_json_lines_and_counts_tokens():
    out = io.StringIO()
    ev = EventStream(SessionClock(), out)
    ev.emit("log", msg="Привет ✓")
    ev.write({"t": 1.0, "type": "turn_done", "input_tokens": 1800, "output_tokens": 40})
    ev.write({"t": 2.0, "type": "turn_done", "input_tokens": 200, "output_tokens": 10})
    raw = out.getvalue()
    assert raw.isascii()  # survives any pipe encoding on Windows
    recs = _lines(out)
    assert recs[0]["type"] == "log" and recs[0]["msg"] == "Привет ✓"
    assert (ev.tokens_in, ev.tokens_out) == (2000, 50)


def test_printer_sends_human_lines_to_stderr_and_as_log_events():
    out, err = io.StringIO(), io.StringIO()
    clock = SessionClock()
    p = EventPrinter(clock, EventStream(clock, out), err)
    p("turn 1: hello")
    p.raw("table row")
    assert "turn 1: hello" in err.getvalue() and "table row" in err.getvalue()
    assert [r["msg"] for r in _lines(out)] == ["turn 1: hello"]  # raw tables stay off stdout


def test_cost_estimate_uses_known_prices():
    # gemini-3.1-flash-lite: $0.25 / 1M in, $1.50 / 1M out
    assert estimate_usd("openrouter:google/gemini-3.1-flash-lite", 2_000_000, 1_000_000) == 2.0
    assert estimate_usd("openai:gpt-6-luna", 1_000_000, 0) == 0.1
    assert estimate_usd("openrouter:anthropic/claude-haiku-5.5", 1_000_000, 1_000_000) == 0.6
    assert estimate_usd("anthropic:claude-sonnet-5-5", 1_000_000, 0) == 2.0
    assert estimate_usd("openrouter:some/unknown-model", 1000, 10) is None


def test_event_points_keeps_pointer_positions_in_order():
    evs = [
        OSEvent("mouse_move", 10, 20),
        OSEvent("mouse_down", 10, 20),
        OSEvent("mouse_up", 10, 20),
        OSEvent("key_down", keycode=1, key="a"),
        OSEvent("mouse_drag", 30.25, 40),
        OSEvent("scroll", 5, 6, dy=-3),
        OSEvent("mouse_move"),  # at the cursor: no point
    ]
    assert event_points(evs) == [[10.0, 20.0], [30.2, 40.0], [5.0, 6.0]]


def test_control_stop_confirm_and_eof():
    out = io.StringIO()
    stops: list[str] = []
    r, w = os.pipe()
    inp = os.fdopen(r, "r", encoding="utf-8")
    writer = os.fdopen(w, "w", encoding="utf-8")
    ctl = AppControl(EventStream(SessionClock(), out), on_stop=stops.append, inp=inp, confirm_timeout_s=5).start()

    async def scenario():
        cmd = SimpleNamespace(verb="press", args={"key": "f4", "mods": ["option"]}, raw="press option+f4",
                              as_written="press option+f4")
        verdict = SimpleNamespace(reason="closes the window")
        task = asyncio.ensure_future(ctl.confirm(cmd, verdict))
        for _ in range(100):  # wait for the request to reach stdout
            await asyncio.sleep(0.01)
            reqs = [x for x in _lines(out) if x["type"] == "confirm_request"]
            if reqs:
                break
        assert reqs and reqs[0]["reason"] == "closes the window"
        writer.write(json.dumps({"type": "confirm", "id": reqs[0]["id"], "ok": True}) + "\n")
        writer.flush()
        assert await asyncio.wait_for(task, 2) is True

        second = asyncio.ensure_future(ctl.confirm(cmd, verdict))
        await asyncio.sleep(0.05)
        writer.write('{"type": "stop", "reason": "user pressed Stop"}\n')
        writer.flush()
        assert await asyncio.wait_for(second, 2) is False  # a stop denies what is pending

    asyncio.run(scenario())
    assert stops == ["user pressed Stop"]
    writer.close()  # the app went away
    ctl._thread.join(2)
    assert stops[-1] == "app closed"


def test_control_reports_garbage():
    out = io.StringIO()
    ctl = AppControl(EventStream(SessionClock(), out), on_stop=lambda _r: None, inp=io.StringIO())
    ctl.handle("not json")
    ctl.handle('{"type": "dance"}')
    assert [r["type"] for r in _lines(out)] == ["control_error", "control_error"]


def test_run_events_end_to_end(monkeypatch, tmp_path, capsys):
    """A scripted dry run speaks the protocol: ready, cmd, action, result."""
    from PIL import Image

    from freefall.capture.gate import downscale
    from freefall.cli import main
    from freefall.types import DisplayGeometry

    screen = Image.new("RGB", (320, 200), "white")

    class Backend:
        name = "synthetic"

        def grab(self, display, max_edge):
            return downscale(screen, max_edge)

    monkeypatch.setattr("freefall.capture.displays.pick_display", lambda _: DisplayGeometry(1, 0, 0, 320, 200, 1))
    monkeypatch.setattr("freefall.capture.backends.make_backend", lambda *_a, **_k: Backend())
    r, w = os.pipe()  # stdin stays open for the whole run, like the app's pipe
    monkeypatch.setattr(sys, "stdin", os.fdopen(r, "r", encoding="utf-8"))
    monkeypatch.setenv("USERPROFILE", str(tmp_path))
    monkeypatch.setenv("HOME", str(tmp_path))
    try:
        code = main(["run", "--provider", "fake:demo", "--decider", "local", "--text", "hi", "--events",
                     "--no-tap", "--runs-dir", str(tmp_path / "runs")])
    finally:
        os.close(w)
    cap = capsys.readouterr()
    recs = [json.loads(x) for x in cap.out.splitlines()]  # stdout is JSON only
    types = [x["type"] for x in recs]
    assert code == 0
    assert types[0] == "log" and "ready" in types and "cmd" in types and "action" in types
    assert types[-1] == "result"
    res = recs[-1]
    assert res["status"] == "done" and res["commands"] >= 1 and res["log"].endswith(".jsonl")
    assert "Per-action clocks" in cap.err  # the human report went to stderr
    first_cmd = next(x for x in recs if x["type"] == "cmd")
    assert {"turn", "index", "raw"} <= first_cmd.keys()
    assert all({"verdict", "status", "points"} <= x.keys() for x in recs if x["type"] == "action")


def test_live_events_need_yes_live(capsys):
    from freefall.cli import main

    assert main(["run", "--live", "--events", "--provider", "openai:gpt-test", "--text", "hi"]) == 2
    assert "--yes-live" in capsys.readouterr().err


def test_threads_do_not_leak_after_eof():
    before = threading.active_count()
    ctl = AppControl(EventStream(SessionClock(), io.StringIO()), on_stop=lambda _r: None, inp=io.StringIO("")).start()
    ctl._thread.join(2)
    assert threading.active_count() <= before


def _fake_screen(monkeypatch, tmp_path):
    from PIL import Image

    from freefall.capture.gate import downscale
    from freefall.types import DisplayGeometry

    screen = Image.new("RGB", (320, 200), "white")

    class Backend:
        name = "synthetic"

        def grab(self, display, max_edge):
            return downscale(screen, max_edge)

    monkeypatch.setattr("freefall.capture.displays.pick_display", lambda _: DisplayGeometry(1, 0, 0, 320, 200, 1))
    monkeypatch.setattr("freefall.capture.backends.make_backend", lambda *_a, **_k: Backend())
    monkeypatch.setenv("USERPROFILE", str(tmp_path))
    monkeypatch.setenv("HOME", str(tmp_path))


def test_wait_task_runs_the_task_the_app_sends_later(monkeypatch, tmp_path, capsys):
    """The app starts the brain while the user types, then sends the task."""
    from freefall.cli import main

    _fake_screen(monkeypatch, tmp_path)
    r, w = os.pipe()
    monkeypatch.setattr(sys, "stdin", os.fdopen(r, "r", encoding="utf-8"))
    os.write(w, b'\n{"type": "task", "text": "hi", "live": false}\n')
    try:
        code = main(["run", "--provider", "fake:demo", "--decider", "local", "--events", "--wait-task",
                     "--no-tap", "--runs-dir", str(tmp_path / "runs")])
    finally:
        os.close(w)
    recs = [json.loads(x) for x in capsys.readouterr().out.splitlines()]
    assert code == 0
    assert "ready" in [x["type"] for x in recs] and recs[-1]["type"] == "result"
    assert recs[-1]["status"] == "done"


def test_wait_task_ends_quietly_when_no_task_comes(monkeypatch, tmp_path, capsys):
    from freefall.cli import main

    _fake_screen(monkeypatch, tmp_path)
    for feed in ["", '{"type": "stop"}\n']:
        monkeypatch.setattr(sys, "stdin", io.StringIO(feed))
        assert main(["run", "--provider", "fake:demo", "--events", "--wait-task", "--no-tap",
                     "--runs-dir", str(tmp_path / "runs")]) == 0
        assert capsys.readouterr().out == ""  # nothing for the app to show


def test_wait_task_takes_no_text(capsys):
    from freefall.cli import main

    assert main(["run", "--events", "--wait-task", "--text", "hi", "--provider", "fake:demo"]) == 2
    assert "--wait-task" in capsys.readouterr().err


def test_a_live_task_through_wait_task_still_refuses_a_scripted_model(monkeypatch, tmp_path, capsys):
    from freefall.cli import main

    _fake_screen(monkeypatch, tmp_path)
    monkeypatch.setattr(sys, "stdin", io.StringIO('{"type": "task", "text": "hi", "live": true}\n'))
    assert main(["run", "--provider", "fake:demo", "--events", "--wait-task", "--no-tap"]) == 2
    assert "refusing --live" in capsys.readouterr().out
