"""Machine-readable run events for a host app (`freefall run --events`).

stdout carries one JSON object per line, nothing else: the human log goes to
stderr and is repeated as `log` events. stdin is the app's control channel,
one JSON object per line:

    {"type": "task", "text": "...", "live": false}
                                             the task, first line, with --wait-task
    {"type": "stop"}                         stop now (same as Esc twice)
    {"type": "confirm", "id": 3, "ok": true} answer a `confirm_request`

When stdin closes (the app quit or crashed) the run stops: an agent must not
keep driving the computer after the window that shows it is gone.

Events the app relies on (every telemetry event is mirrored too):

    ready           {pid, live, provider}
    cmd             {turn, index, raw}             a command line was parsed
    action          {turn, index, command, verdict, status, points}
                    points: [[x, y], ...] global screen pixels it touches
    confirm_request {id, command, reason}
    say             {text}
    log             {msg}
    result          {status, summary, turns, commands, error, tokens_in,
                     tokens_out, cost_usd, log}
"""
from __future__ import annotations

import asyncio
import itertools
import json
import sys
import threading
from collections.abc import Callable
from typing import Any, TextIO

from .clock import SessionClock


# Planner models priced outside the Live table ($ per 1M tokens, Anthropic list prices, 2026-11).
PLANNER_PRICES: dict[str, dict[str, float]] = {
    "claude-haiku-5-5": dict(in_image=0.10, out_text=0.50),
    "claude-sonnet-5-5": dict(in_image=2.00, out_text=10.00),
    "claude-opus-5-5": dict(in_image=4.00, out_text=20.00),
}


def model_price(spec: str) -> dict[str, float] | None:
    """$ per 1M tokens for a `vendor:model` spec, if the model is known."""
    from .live.base import PRICES

    model = spec.split(":", 1)[-1].strip()
    for name in (model, model.rsplit("/", 1)[-1]):
        if name in PRICES:
            return PRICES[name]
        dashed = name.replace(".", "-")  # OpenRouter writes claude-haiku-5.5
        if dashed in PLANNER_PRICES:
            return PLANNER_PRICES[dashed]
    return None


def estimate_usd(spec: str, tokens_in: int, tokens_out: int) -> float | None:
    """Rough cost of a run: screenshots are billed as input tokens."""
    p = model_price(spec)
    if p is None:
        return None
    return round(tokens_in * p["in_image"] / 1e6 + tokens_out * p["out_text"] / 1e6, 6)


class EventStream:
    """Writes events as JSON lines and tallies the model's token usage."""

    def __init__(self, clock: SessionClock, out: TextIO | None = None):
        self.clock = clock
        self.out = out or sys.stdout
        self._lock = threading.Lock()
        self.tokens_in = 0
        self.tokens_out = 0

    def emit(self, type_: str, **fields: Any) -> None:
        self.write({"t": round(self.clock.now(), 4), "type": type_, **fields})

    def write(self, rec: dict[str, Any]) -> None:
        if rec.get("type") == "turn_done":
            self.tokens_in += int(rec.get("input_tokens") or 0)
            self.tokens_out += int(rec.get("output_tokens") or 0)
        line = json.dumps(rec, default=str)  # ASCII only: safe in any pipe encoding
        with self._lock:
            try:
                self.out.write(line + "\n")
                self.out.flush()
            except (OSError, ValueError):
                pass  # the app went away; stdin EOF stops the run


class EventPrinter:
    """Printer replacement: human lines to stderr, each also sent as a `log` event."""

    def __init__(self, clock: SessionClock, events: EventStream, err: TextIO | None = None):
        self.clock = clock
        self.events = events
        self.err = err or sys.stderr

    def __call__(self, msg: str) -> None:
        self.raw(f"[{self.clock.now():7.3f}] {msg}")
        self.events.emit("log", msg=msg)

    def raw(self, msg: str) -> None:
        try:
            self.err.write(msg + "\n")
            self.err.flush()
        except (OSError, ValueError):
            pass


class AppControl:
    """Reads the app's commands from stdin on a thread and answers confirmations."""

    def __init__(self, events: EventStream, on_stop: Callable[[str], None], inp: TextIO | None = None,
                 confirm_timeout_s: float = 60.0):
        self.events = events
        self.on_stop = on_stop
        self.inp = inp or sys.stdin
        self.confirm_timeout_s = confirm_timeout_s
        self._ids = itertools.count(1)
        self._pending: dict[int, tuple[asyncio.AbstractEventLoop, asyncio.Future]] = {}
        self._lock = threading.Lock()
        self._thread: threading.Thread | None = None

    def start(self) -> "AppControl":
        self._thread = threading.Thread(target=self._read, name="freefall-app-control", daemon=True)
        self._thread.start()
        return self

    def _read(self) -> None:
        try:
            for line in self.inp:
                self.handle(line)
        except (OSError, ValueError):
            pass
        self.on_stop("app closed")
        self._answer_all(False)

    def handle(self, line: str) -> None:
        line = line.strip()
        if not line:
            return
        try:
            msg = json.loads(line)
        except json.JSONDecodeError:
            self.events.emit("control_error", error="not JSON", raw=line[:200])
            return
        kind = msg.get("type") if isinstance(msg, dict) else None
        if kind == "stop":
            self.on_stop(str(msg.get("reason") or "stopped in the app"))
            self._answer_all(False)
        elif kind == "confirm":
            self._answer(msg.get("id"), bool(msg.get("ok")))
        else:
            self.events.emit("control_error", error=f"unknown message type {kind!r}")

    def _answer(self, cid: Any, ok: bool) -> None:
        with self._lock:
            entry = self._pending.pop(cid, None) if isinstance(cid, int) else None
        if entry:
            loop, fut = entry
            loop.call_soon_threadsafe(lambda: fut.done() or fut.set_result(ok))

    def _answer_all(self, ok: bool) -> None:
        with self._lock:
            ids = list(self._pending)
        for cid in ids:
            self._answer(cid, ok)

    async def confirm(self, cmd, verdict) -> bool:
        """SafetyGate confirm callback: ask the app, deny on timeout."""
        from .safety.gate import describe_command

        cid = next(self._ids)
        loop = asyncio.get_running_loop()
        fut: asyncio.Future = loop.create_future()
        with self._lock:
            self._pending[cid] = (loop, fut)
        self.events.emit("confirm_request", id=cid, command=describe_command(cmd), reason=verdict.reason)
        try:
            return await asyncio.wait_for(fut, timeout=self.confirm_timeout_s)
        except asyncio.TimeoutError:
            self.events.emit("confirm_timeout", id=cid)
            return False
        finally:
            with self._lock:
                self._pending.pop(cid, None)


def event_points(events) -> list[list[float]]:
    """Screen points an action touches, in order, for the app's on-screen marker."""
    pts: list[list[float]] = []
    for e in events:
        if e.kind in {"mouse_move", "mouse_down", "mouse_up", "mouse_drag", "scroll"} and e.x is not None and e.y is not None:
            p = [round(float(e.x), 1), round(float(e.y), 1)]
            if not pts or pts[-1] != p:
                pts.append(p)
    return pts
