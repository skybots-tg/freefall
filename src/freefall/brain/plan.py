"""Plan mode: one model request writes the steps, a local runner carries them out.

The screenshot loop asks the model after every few commands (about 1 s a
time). Here the model sees the screenshot and the UI Automation element list
once and writes the whole plan by element names:

    click "Мария Петрова"
    fill "Сообщение" "Буду в 7"
    press enter
    check "Буду в 7"
    done "Отправила Марии: Буду в 7"

The runner finds each element by name (`act/uia.py`), waits for windows that
are still opening (`wait "Сохранение"`), checks the result locally, and asks
the model again only when a step fails, when the plan says `look`, or when
the plan ends without `done`. Every action still goes through the brain's
`_dispatch`: the safety gate, confirmations, the overlay and the logs are the
same as in the loop.
"""
from __future__ import annotations

import asyncio
import re
from dataclasses import dataclass

from ..act.mapping import Mapping
from ..act.uia import ScreenElements, UIElement
from ..clock import ActionTiming
from ..commands import MUTATING, Command, LineParser, Rejected, quote
from ..providers.base import Message
from ..types import Frame
from .loop import REACTS, Brain, RunResult

PLAN_PROMPT = """You operate a Windows computer for the user. You get a screenshot and the list of windows and UI elements on screen (from Windows UI Automation).
Reply with a plan: the steps that finish the task, one per line. No prose, no numbering, no markdown.
A fast local runner carries the steps out. It finds elements by name, waits for them and checks the result, and comes back to you only when a step fails or you write look.

Steps:
click "NAME"            click the element with this name (button, list item, link, tab, menu item, field)
double "NAME"           double-click it
fill "NAME" "TEXT"      click a text field and replace its text with TEXT
type "TEXT"             type into the element that has focus
press KEYS              for example press enter, press ctrl+s, press alt+f4, press win
open "APP"              start an app from the Start menu by its name
wait "NAME"             wait until a window or element with this name is on screen
gone "NAME"             wait until it is no longer on screen
check "TEXT"            the plan fails unless a window title or an element on screen shows TEXT
look                    stop and get a new screenshot; use it when the next steps depend on what you will see
click X Y               click a point of the screenshot, only for what the list does not name
scroll X Y DX DY
done "SUMMARY"          the task is complete
say "TEXT"              tell the user something, for example what you need from them

How to plan:
- Use the names from the list for what is on screen now. For a window or dialog that will open, use the name it will most likely have, and write wait "NAME" before acting on it.
- Prefer reliable shortcuts: ctrl+s saves, ctrl+l focuses a browser address bar, enter submits a field.
- End every plan with how to see that it worked (check "TEXT", or gone "NAME" for a window that must close) and then done "SUMMARY". Only stop without done to look.
- When you are given a failed step, look at the new screenshot and list, and plan from there. Do not repeat what already worked.
- Never send, delete, buy, post or submit anything the user did not clearly ask for.
"""

NAMED = {"click", "double", "fill", "wait", "gone", "check", "open"}
_QUOTED = re.compile(r'"((?:[^"\\]|\\.)*)"')
_NAMED_LINE = re.compile(r'^(click|double|fill|wait|gone|check|open)\s+(".*)$', re.I)
# Roles each kind of step prefers when several elements share a name.
_CLICKABLE = {"button", "listitem", "link", "menuitem", "tabitem", "treeitem", "checkbox", "radiobutton",
              "splitbutton", "dataitem", "headeritem", "combobox"}
_FIELDS = {"edit", "combobox", "document"}


@dataclass
class Step:
    verb: str  # a NAMED verb, "look", or "cmd"
    raw: str
    target: str = ""
    text: str = ""
    cmd: Command | None = None


def _unescape(s: str) -> str:
    return re.sub(r"\\(.)", r"\1", s)


def parse_plan_line(line: str, parser: LineParser) -> Step | Rejected | None:
    s = line.strip().strip("`").strip()
    s = re.sub(r"^\s*(?:[-*•>]+\s*|\d+[.)]\s+)", "", s)
    if not s or s.startswith("#") or s.startswith("//"):
        return None
    if s.lower() == "look":
        return Step("look", "look")
    m = _NAMED_LINE.match(s)
    if m:
        verb = m.group(1).lower()
        parts = [_unescape(p) for p in _QUOTED.findall(m.group(2))]
        if not parts or not parts[0].strip():
            return Rejected(raw=s, reason=f'{verb} needs a "NAME"')
        if verb == "fill":
            if len(parts) < 2:
                return Rejected(raw=s, reason='fill needs "NAME" "TEXT"')
            return Step("fill", s, target=parts[0].strip(), text=parts[1])
        return Step(verb, s, target=parts[0].strip())
    parsed = parser.feed(s + "\n")
    if not parsed:
        return None
    p = parsed[0]
    if isinstance(p, Rejected):
        return p
    return Step("cmd", p.raw, cmd=p)


# ----------------------------------------------------------------- matching
_PUNCT = re.compile(r"[\s …:;,.!?«»\"'()\[\]]+")


def norm(text: str) -> str:
    t = (text or "").casefold().replace("ё", "е").replace("&", "")
    return _PUNCT.sub(" ", t).strip()


def _score(name: str, target: str) -> int:
    n = norm(name)
    if not n or not target:
        return 0
    if n == target:
        return 100
    if n.startswith(target):
        return 80
    if target in n:
        return 60
    if len(n) >= 3 and n in target:
        return 40
    return 0


def find(screen: ScreenElements | None, target: str, prefer: set[str], *, enabled: bool = True) -> UIElement | None:
    """The element a plan means by `target`: the best name match, then the
    preferred role, then the active window, then windows higher up."""
    if screen is None:
        return None
    t = norm(target)
    order = {title: i for i, title in enumerate(screen.windows)}
    best, best_key = None, None
    for e in screen.elements:
        s = _score(e.name, t)
        if not s or (enabled and not e.enabled):
            continue
        key = (s, e.role in prefer, e.window == screen.foreground, -order.get(e.window, 99))
        if best_key is None or key > best_key:
            best, best_key = e, key
    return best


def _same_stem(a: str, b: str, n: int = 5) -> bool:
    """First words share a stem: "Сохранить как" and "Сохранение"."""
    wa, wb = (norm(a).split() or [""])[0], (norm(b).split() or [""])[0]
    k = 0
    while k < min(len(wa), len(wb)) and wa[k] == wb[k]:
        k += 1
    return k >= n


def shows(screen: ScreenElements | None, target: str, *, text_only: bool = False) -> bool:
    """A window title or element shows `target`. `text_only`: not what is
    typed into fields, so a message waiting in its input box is not "sent"."""
    if screen is None:
        return False
    t = norm(target)
    if any(t in norm(title) for title in screen.windows):
        return True
    for e in screen.elements:
        if t in norm(e.name):
            return True
        if not text_only and e.value and t in norm(e.value):
            return True
        if text_only and e.value and e.role not in _FIELDS and t in norm(e.value):
            return True
    return False


# ------------------------------------------------------------------- runner
@dataclass
class Outcome:
    kind: str  # done | failed | look | end | stopped
    detail: str = ""


class Planner:
    def __init__(self, brain: Brain, screen, *, find_timeout_s: float = 3.0, wait_timeout_s: float = 6.0,
                 poll_s: float = 0.05):
        self.b = brain
        self.screen = screen  # async snapshot() -> ScreenElements | None
        self.find_timeout_s = find_timeout_s
        self.wait_timeout_s = wait_timeout_s
        self.poll_s = poll_s
        self._prev_t: float | None = None  # last click or key press, for the wait before the next action
        self._index = 0
        self._known: set[str] = set()  # window titles seen before the current wait
        # A window that opened and is not the one a wait names: give up on that wait after this long.
        self.other_window_s = 1.2
        # Neither the element list nor the screenshot changed for this long: what a step waits for
        # is not coming. A loading page keeps changing (its spinner), so it is not cut short.
        self.still_s = 1.5

    # --------------------------------------------------------------- model
    def _context(self, task: str, frame: Frame, screen: ScreenElements | None, failure: str | None) -> str:
        b = self.b
        parts = [f"Task: {task}", f"Screenshot: {frame.width}x{frame.height} pixels, attached."]
        if screen is not None:
            parts.append('On screen (from UI Automation; "(active)" marks the window with focus):')
            parts.extend(screen.lines() or ["(no named elements)"])
        else:
            parts.append("No element list this time: use the screenshot.")
        if b.confirmed:
            parts.append("Done so far: " + "; ".join(b.confirmed[-12:]))
        if failure:
            parts.append(f"The last plan stopped: {failure}")
        if b.cfg.dry_run:
            parts.append("Dry run: nothing really happens and the screen will not change.")
        parts.append("Write the plan.")
        return "\n".join(parts)

    async def _snapshot(self) -> ScreenElements | None:
        return await self.screen.snapshot()

    async def _titles(self) -> ScreenElements | None:
        """Window titles alone, where the reader can give them fast."""
        fn = getattr(self.screen, "titles", None)
        return await fn() if fn else None

    def _window_came(self, screen: ScreenElements | None, target: str) -> bool:
        """A window named `target` is up, or a new one whose title starts like it."""
        if screen is None:
            return False
        t = norm(target)
        if any(t in norm(title) for title in screen.windows):
            return True
        return any(_same_stem(w, target) for w in screen.windows if w not in self._known)

    # -------------------------------------------------------------- dispatch
    def _timing(self, plan_no: int, raw: str, frame: Frame, request_t: float) -> ActionTiming:
        self._index += 1
        now = self.b.clock.now()
        t = ActionTiming(turn=plan_no, index=self._index, command=raw, frame_t=frame.t, request_t=request_t,
                         line_start_t=now, line_done_t=now)
        self.b.print(f"cmd {plan_no}.{self._index}  {raw}")
        self.b._log("cmd", turn=plan_no, index=self._index, raw=raw)
        return t

    async def _act(self, cmd: Command, plan_no: int, request_t: float) -> str | None:
        """Run one command through the brain. None, or why it did not run."""
        b = self.b
        frame = b.ring.newest()
        if self._prev_t is not None and cmd.verb in MUTATING and cmd.verb != "wait" and not b.cfg.dry_run:
            await b._settle_between(self._prev_t)
            frame = b.ring.newest()
        timing = self._timing(plan_no, cmd.raw, frame, request_t)
        await b._dispatch(cmd, timing, frame)
        if timing.extra.get("verdict") == "deny":
            return f"{cmd.raw} was refused"
        if timing.extra.get("error"):
            return f"{cmd.raw} failed: {timing.extra['error']}"
        if cmd.verb in REACTS and not b.cfg.dry_run:
            self._prev_t = timing.dispatched_t
        elif cmd.verb in MUTATING:
            self._prev_t = None
        return None

    def _local(self, step: Step, plan_no: int, request_t: float, status: str) -> None:
        """Record a step the runner did itself (wait, gone, check) like an action."""
        b = self.b
        frame = b.ring.newest()
        t = self._timing(plan_no, step.raw, frame, request_t)
        t.dispatched_t = b.clock.now()
        t.extra["verdict"] = "allow"
        b.confirmed.append(f"{step.raw} ({status})")
        b._log("action", turn=plan_no, index=t.index, command=step.raw, verdict="allow", status=status, points=[])
        b.timings.append(t)

    def _still(self, screen: ScreenElements | None, state: dict) -> bool:
        """True once neither the list nor the screen changed for `still_s`."""
        sig = (tuple(screen.windows), tuple((e.name, e.value) for e in screen.elements)) if screen else None
        now = self.b.clock.now()
        if sig != state.get("sig"):
            state["sig"], state["since"] = sig, now
        changed = getattr(self.b.ring, "last_changed_t", None)
        since = max(state["since"], changed or 0.0)
        return now - since >= self.still_s

    async def _until(self, test, timeout: float):
        """Poll the element list until `test(screen)` is true; the last list and whether it was."""
        loop = asyncio.get_running_loop()
        end = loop.time() + timeout
        state: dict = {}
        while True:
            screen = await self._snapshot()
            if test(screen):
                return screen, True
            if loop.time() >= end or self.b.killswitch.stopped or self._still(screen, state):
                return screen, False
            await asyncio.sleep(self.poll_s)

    async def _wait_for(self, target: str) -> tuple[bool, str]:
        """Wait for a window or element named `target`. Window titles are
        guessed before the window exists: a new window whose title starts like
        the guess counts ("Сохранение" for "Сохранить как"), and a new window
        that stays and does not match ends the wait early."""
        loop = asyncio.get_running_loop()
        end = loop.time() + self.wait_timeout_s
        other: dict[str, float] = {}
        state: dict = {}
        while True:
            quick = await self._titles()  # most waits are for a window: no need to read every app
            if self._window_came(quick, target):
                self._known = set(quick.windows)
                return True, ""
            screen = await self._snapshot()
            if shows(screen, target) or self._window_came(screen, target):
                self._known = set(screen.windows)
                return True, ""
            new = [w for w in (screen.windows if screen else []) if w not in self._known]
            now = loop.time()
            for w in new:
                other.setdefault(w, now)
            stuck = [w for w, since in other.items() if w in new and now - since >= self.other_window_s]
            if stuck:
                self._known = set(screen.windows)
                return False, f"{quote(target)} never showed up; a window {quote(stuck[0])} opened instead"
            if now >= end or self.b.killswitch.stopped:
                return False, f"{quote(target)} never showed up"
            if self._still(screen, state):
                return False, f"{quote(target)} is not on screen, and the screen stopped changing"
            await asyncio.sleep(self.poll_s)

    def _element_cmd(self, verb: str, e: UIElement, raw: str) -> Command | None:
        frame = self.b.ring.newest()
        xy = Mapping.for_frame(frame).to_shot(*e.center)
        if xy is None:
            return None
        if verb == "double":
            return Command("double", {"x": xy[0], "y": xy[1]}, raw)
        return Command("click", {"x": xy[0], "y": xy[1], "button": "left", "count": 1}, raw)

    async def _named(self, step: Step, plan_no: int, request_t: float) -> Outcome | None:
        b = self.b
        dry = b.cfg.dry_run
        if step.verb in {"wait", "gone", "check"}:
            if dry:
                self._local(step, plan_no, request_t, "not checked: dry run")
                return None
            if step.verb == "wait":
                ok, why = await self._wait_for(step.target)
                if not ok:
                    self._local(step, plan_no, request_t, "failed")
                    return Outcome("failed", f"{step.raw}: {why}")
                self._local(step, plan_no, request_t, "ok")
                return None
            elif step.verb == "gone":
                _, ok = await self._until(lambda s: s is not None and not shows(s, step.target), self.wait_timeout_s)
            else:
                _, ok = await self._until(lambda s: shows(s, step.target, text_only=True), self.find_timeout_s)
            self._local(step, plan_no, request_t, "ok" if ok else "failed")
            if not ok:
                what = {"wait": "never showed up", "gone": "is still on screen", "check": "is not on screen"}[step.verb]
                return Outcome("failed", f"{step.raw}: {quote(step.target)} {what}")
            return None
        if step.verb == "open":
            for cmd in (Command("press", {"keys": ["cmd"]}, f"{step.raw}: press win"),
                        Command("type", {"text": step.target}, f"{step.raw}: type {quote(step.target)}"),
                        Command("press", {"keys": ["return"]}, f"{step.raw}: press enter")):
                why = await self._act(cmd, plan_no, request_t)
                if why:
                    return Outcome("failed", why)
            return None
        prefer = _FIELDS if step.verb == "fill" else _CLICKABLE
        screen, ok = await self._until(lambda s: find(s, step.target, prefer) is not None,
                                       0.0 if dry else self.find_timeout_s)
        e = find(screen, step.target, prefer)
        if e is None:
            if dry:
                self._local(step, plan_no, request_t, "skipped: not on screen in a dry run")
                return None
            disabled = find(screen, step.target, prefer, enabled=False)
            why = "is disabled" if disabled else "is not on screen"
            self._local(step, plan_no, request_t, "failed")
            return Outcome("failed", f"{step.raw}: no element {quote(step.target)} ({why})")
        cmd = self._element_cmd("double" if step.verb == "double" else "click", e,
                                f"{step.verb} {quote(step.target)}" if step.verb != "fill" else f"click {quote(step.target)}")
        if cmd is None:
            self._local(step, plan_no, request_t, "failed")
            return Outcome("failed", f"{step.raw}: {quote(e.name)} is outside the captured screen")
        why = await self._act(cmd, plan_no, request_t)
        if why:
            return Outcome("failed", why)
        if step.verb == "fill":
            for c in (Command("press", {"keys": ["control", "a"]}, "press ctrl+a"),
                      Command("type", {"text": step.text}, f"type {quote(step.text)}")):
                why = await self._act(c, plan_no, request_t)
                if why:
                    return Outcome("failed", why)
        return None

    async def _step(self, step: Step | Rejected, plan_no: int, request_t: float) -> Outcome | None:
        b = self.b
        if b.killswitch.stopped or b.interrupted.is_set():
            return Outcome("stopped", b.killswitch.reason or "interrupted")
        if isinstance(step, Rejected):
            b.print(f"rejected: {step.raw!r} ({step.reason})")
            b._log("rejected", raw=step.raw, reason=step.reason)
            return Outcome("failed", f"rejected {step.raw!r}: {step.reason}")
        if step.verb == "look":
            return Outcome("look")
        if step.verb in NAMED:
            return await self._named(step, plan_no, request_t)
        cmd = step.cmd
        assert cmd is not None
        if cmd.verb == "done":
            frame = b.ring.newest()
            await b._dispatch(cmd, self._timing(plan_no, cmd.raw, frame, request_t), frame)
            return Outcome("done", cmd.args.get("text") or "done")
        why = await self._act(cmd, plan_no, request_t)
        return Outcome("failed", why) if why else None

    async def _plan(self, plan_no: int, failure: str | None) -> tuple[Outcome, int]:
        """Ask for a plan and run its steps as they stream in."""
        b = self.b
        screen = await self._snapshot()
        self._known = set(screen.windows) if screen else set()
        # The list can be ahead of the screenshots: take a frame grabbed after it was read.
        frame = await b.ring.fresh(b.clock.now()) or b.ring.newest()
        request_t = b.clock.now()
        context = self._context(b.task, frame, screen, failure)
        n_el = len(screen.elements) if screen else 0
        b.print(f"plan {plan_no}: frame #{frame.seq}, {n_el} elements read in "
                f"{screen.read_ms if screen else 0:.0f} ms -> {b.provider.name}")
        b._log("turn", turn=plan_no, frame_seq=frame.seq, frame_t=frame.t, request_t=request_t, context=context,
               elements=n_el, mode="plan")
        messages = [Message("system", PLAN_PROMPT), Message("user", context)]
        stream = b.provider.stream(messages, images=[frame], max_tokens=b.cfg.max_tokens)
        parser = LineParser(width=frame.width, height=frame.height, space=b.space)
        queue: asyncio.Queue = asyncio.Queue()
        text: list[str] = []

        async def produce() -> None:
            buf = ""
            try:
                async for chunk in stream:
                    text.append(chunk)
                    buf += chunk
                    while "\n" in buf:
                        line, buf = buf.split("\n", 1)
                        s = parse_plan_line(line, parser)
                        if s is not None:
                            queue.put_nowait(s)
                s = parse_plan_line(buf, parser)
                if s is not None:
                    queue.put_nowait(s)
            finally:
                queue.put_nowait(None)

        producer = asyncio.create_task(produce())
        outcome, n_steps = Outcome("end"), 0
        acted, proved = False, ""  # what the plan did, and the check that passed after it
        try:
            while True:
                step = await queue.get()
                if step is None:
                    break
                n_steps += 1
                result = await self._step(step, plan_no, request_t)
                if result is not None:
                    outcome = result
                    break
                if isinstance(step, Step):
                    if step.verb in {"check", "gone"}:
                        proved = step.raw
                    elif step.verb in {"click", "double", "fill", "open"} or (
                            step.cmd is not None and step.cmd.verb in MUTATING):
                        acted, proved = True, ""
        finally:
            if not producer.done():
                producer.cancel()
            await asyncio.gather(producer, return_exceptions=True)
            aclose = getattr(stream, "aclose", None)
            if aclose:
                try:
                    await aclose()
                except Exception:
                    pass
        if not producer.cancelled() and producer.exception() is not None:
            raise producer.exception()
        if outcome.kind == "end" and acted and proved and not b.cfg.dry_run:
            # The plan proved its result and only forgot to say done: no need to ask again.
            b.print(f"plan {plan_no} ended without done after {proved} passed: done")
            outcome = Outcome("done", f"{b.task}: {proved} passed")
        pt = getattr(b.provider, "timing", None)
        ttft = None
        if pt is not None and getattr(pt, "first_token_at", None) is not None:
            ttft = (pt.first_token_at - pt.request_start) * 1000
        b._log("turn_done", turn=plan_no, commands=n_steps, text="".join(text), ttft_ms=ttft,
               input_tokens=getattr(pt, "input_tokens", None), output_tokens=getattr(pt, "output_tokens", None))
        return outcome, n_steps

    async def run(self, task: str) -> RunResult:
        b = self.b
        b.task = task
        start = b.clock.now()
        if b.tasks.active() is None:
            b.tasks.add(task, activate=True)
        if await b.ring.wait_first(timeout=5.0) is None:
            return RunResult("error", error="no frames captured (Screen Recording permission?)")
        result = RunResult("max_turns")
        failure: str | None = None
        plan_no = 0
        while plan_no < b.cfg.max_turns:
            if b.killswitch.stopped:
                result.status, result.summary = "stopped", b.killswitch.reason or "stopped"
                break
            if b.clock.now() - start > b.cfg.max_seconds:
                result.status = "timeout"
                break
            plan_no += 1
            try:
                outcome, n = await self._plan(plan_no, failure)
            except Exception as exc:
                b.print(f"provider error: {type(exc).__name__}: {str(exc)[:300]}")
                b._log("provider_error", error=str(exc)[:500])
                result.status, result.error = "error", f"{type(exc).__name__}: {str(exc)[:300]}"
                break
            result.commands += n
            if outcome.kind == "done":
                result.status, result.summary = "done", outcome.detail
                break
            if outcome.kind == "stopped":
                result.status, result.summary = "stopped", outcome.detail
                break
            if n == 0:
                failure = "your reply had no steps. Reply with plan steps only."
            elif outcome.kind == "failed":
                failure = outcome.detail
                b.print(f"plan {plan_no} stopped: {failure}")
            else:
                failure = None  # look, or the plan ended without done: plan on from the new screen
            if self._prev_t is not None and not b.cfg.dry_run:
                await b._settle_between(self._prev_t)
                self._prev_t = None
            if b.cfg.dry_run and outcome.kind == "end":
                result.status, result.summary = "unverified", "dry run: the plan ran without done"
                break
        result.turns = plan_no
        released = b.executor.release_all()
        if released:
            b.print(f"released held input: {' '.join(e.describe() for e in released)}")
        result.timings = b.timings
        for t in b.timings:
            b._log("timing", **t.to_dict())
        b._log("run_done", status=result.status, summary=result.summary, turns=plan_no, commands=result.commands,
               error=result.error)
        return result
