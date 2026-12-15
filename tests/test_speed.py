"""Waiting for the screen after an action, and what counts as a change."""
import asyncio
import io
import time

from PIL import Image, ImageDraw

from freefall.act.executor import Executor
from freefall.act.quartz import DryRunBackend
from freefall.brain import Brain, BrainConfig
from freefall.capture.capturer import Capturer
from freefall.capture.gate import ChangeGate
from freefall.capture.ring import FrameRing
from freefall.clock import SessionClock
from freefall.decide.fake import FakeDecider
from freefall.providers.anthropic import build_payload
from freefall.providers.base import Message
from freefall.providers.fake import FakeProvider
from freefall.safety.gate import SafetyGate
from freefall.safety.killswitch import KillSwitch
from freefall.types import DisplayGeometry, Frame

DISPLAY = DisplayGeometry(1, 0, 0, 1280, 720, 1.0)


def jpeg(color: str) -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", (1280, 720), color).save(buf, "JPEG")
    return buf.getvalue()


def make(script, **cfg):
    clock = SessionClock()
    ring = FrameRing()
    ring.push(Frame(jpeg("red"), 1280, 720, clock.now(), display=DISPLAY, changed=True))
    ks = KillSwitch()
    provider = FakeProvider(script=script, chunk=50)
    decider = FakeDecider({"risk": 0, "step_done": 0.9})
    brain = Brain(
        provider=provider, decider=decider, ring=ring, executor=Executor(DryRunBackend(), clock, ks),
        gate=SafetyGate(decider), clock=clock, killswitch=ks,
        config=BrainConfig(**{"max_turns": 3, "dry_run": False, "early_done_threshold": None, **cfg}),
        printer=lambda msg: None,
    )
    return brain, provider, ring, clock


def test_gate_sees_a_typed_letter_but_not_a_blinking_caret():
    white = Image.new("RGB", (1280, 720), "white")
    gate = ChangeGate()
    assert gate.check(white, 0.0)[:2] == (True, True)
    caret = white.copy()
    ImageDraw.Draw(caret).line((600, 300, 600, 312), fill="black")
    assert gate.check(caret, 0.1)[:2] == (False, False)
    letter = white.copy()
    ImageDraw.Draw(letter).text((600, 300), "W", fill="black")
    keep, changed, score = gate.check(letter, 0.2)
    assert keep and changed and score < gate.threshold  # the mean alone would have missed it


def test_ring_boost_reaches_the_capturer():
    class Backend:
        name = "test"

        def grab(self, display, max_edge):
            return Image.new("RGB", (64, 36))

    ring = FrameRing()
    cap = Capturer(Backend(), DISPLAY, SessionClock(), ring, fps=4)
    ring.boost(1.0)
    assert cap._boost_until > time.monotonic() + 0.5
    FrameRing().boost(1.0)  # no capturer: nothing happens


def test_settle_ends_once_the_screen_reacted_and_went_still():
    brain, provider, ring, clock = make(["click 10 10\n", 'done "x"\n'], app_response_timeout_s=2.0,
                                        settle_quiet_s=0.05)

    async def go():
        async def app():  # the app answers the click 50 ms later
            while brain._last_dispatch_t is None:
                await asyncio.sleep(0.005)
            await asyncio.sleep(0.05)
            ring.push(Frame(jpeg("blue"), 1280, 720, clock.now(), display=DISPLAY, changed=True))

        asyncio.create_task(app())
        t0 = time.monotonic()
        result = await brain.run("t")
        return result, time.monotonic() - t0

    result, took = asyncio.run(go())
    assert result.status == "done" and result.turns == 2
    assert took < 1.0  # not the 2 s limit, and no second wait after done


def test_a_turn_that_did_not_act_waits_for_nothing():
    brain, provider, ring, clock = make(['say "hi"\n', 'done "x"\n'], app_response_timeout_s=2.0)
    t0 = time.monotonic()
    result = asyncio.run(brain.run("t"))
    assert result.status == "done" and time.monotonic() - t0 < 1.0


def test_inspect_zooms_into_the_frame_after_the_commands_that_follow_it():
    brain, provider, ring, clock = make(['inspect 0 0 100 100\nclick 10 10\n', 'done "x"\n'],
                                        app_response_timeout_s=0.3, settle_quiet_s=0.01)
    seen = []
    stream = provider.stream

    def spy(messages, *, images=(), **kw):
        seen.append(list(images))
        return stream(messages, images=images, **kw)

    provider.stream = spy

    async def go():
        async def app():
            while brain._last_dispatch_t is None:
                await asyncio.sleep(0.005)
            ring.push(Frame(jpeg("blue"), 1280, 720, clock.now(), display=DISPLAY, changed=True))

        asyncio.create_task(app())
        return await brain.run("t")

    asyncio.run(go())
    zoom = seen[1][1]
    r, g, b = Image.open(io.BytesIO(zoom.jpeg)).convert("RGB").getpixel((5, 5))
    assert b > 200 and r < 60  # blue: the screen after the click, not the red one before it
    assert "zoomed image" in provider.calls[1]["messages"][1].content


def test_fast_models_skip_thinking():
    msgs = [Message("system", "s"), Message("user", "u")]
    assert build_payload("claude-haiku-5-5", msgs, [], 600)["thinking"] == {"type": "disabled"}
    assert build_payload("claude-opus-5-5", msgs, [], 600)["output_config"] == {"effort": "low"}
    assert "thinking" not in build_payload("claude-opus-4-8", msgs, [], 600)


def test_text_typed_after_a_click_waits_for_the_screen_to_react():
    brain, provider, ring, clock = make(['click 10 10 # open the chat\ntype "hi"\n', 'done "x"\n'],
                                        app_response_timeout_s=0.5)
    opened = []

    async def go():
        async def app():  # the chat opens 120 ms after the click
            while brain._last_dispatch_t is None:
                await asyncio.sleep(0.005)
            await asyncio.sleep(0.12)
            opened.append(clock.now())
            ring.push(Frame(jpeg("blue"), 1280, 720, clock.now(), display=DISPLAY, changed=True))

        asyncio.create_task(app())
        return await brain.run("t")

    result = asyncio.run(go())
    typed = next(t for t in result.timings if t.command.startswith("type"))
    assert opened and typed.dispatched_t > opened[0]
    ctx = provider.calls[1]["messages"][1].content
    assert "click 10 10 # open the chat (ok" in ctx  # the note comes back to the model


def test_a_note_never_reaches_the_command():
    from freefall.commands import parse_line

    c = parse_line("click 840 265 # close button", width=1280, height=720)
    assert c.raw == "click 840 265" and c.why == "close button" and c.args["x"] == 840
    t = parse_line('type "a # b" # name field')
    assert t.args["text"] == "a # b" and t.why == "name field"
    assert parse_line('type "a # b"').args["text"] == "a # b"
    assert parse_line("press ctrl+s # save").args["keys"] == ["control", "s"]
    e = parse_line('press enter # send message "Буду в 7"')
    assert e.raw == "press enter" and e.why == 'send message "Буду в 7"'
    assert parse_line("type see # 5").args["text"] == "see # 5"  # unquoted text keeps its #
    assert parse_line("type issue #12").args["text"] == "issue #12"


def test_the_risk_check_reads_commands_not_notes():
    """Notes are the model's words: a note like "delete draft" must not make
    the keyword risk check flag the commands that follow."""
    brain, provider, ring, clock = make(['click 10 10 # delete the old draft\nclick 20 20\n', 'done "x"\n'])
    seen = []
    real = brain.gate.assess

    async def spy(cmd, frame=None, context=""):
        seen.append(context)
        return await real(cmd, frame, context)

    brain.gate.assess = spy
    asyncio.run(brain.run("t"))
    assert seen and all("delete" not in c for c in seen)
    assert "click 10 10 # delete the old draft" in provider.calls[1]["messages"][1].content
