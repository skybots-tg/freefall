"""Plan mode: one request writes the steps, the runner finds elements by name."""
import asyncio
import io

from PIL import Image

from freefall.act.executor import Executor
from freefall.act.quartz import DryRunBackend
from freefall.act.uia import ScreenElements, UIElement
from freefall.brain import Brain, BrainConfig
from freefall.brain.plan import Planner, Step, _same_stem, find, parse_plan_line, shows
from freefall.capture.ring import FrameRing
from freefall.clock import SessionClock
from freefall.commands import LineParser, Rejected
from freefall.decide.fake import FakeDecider
from freefall.providers.fake import FakeProvider
from freefall.safety.gate import SafetyGate
from freefall.safety.killswitch import KillSwitch
from freefall.types import DisplayGeometry, Frame

DISPLAY = DisplayGeometry(1, 0, 0, 1280, 720, 1.0)


def jpeg() -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", (1280, 720), "white").save(buf, "JPEG")
    return buf.getvalue()


class FakeScreen:
    """Windows and elements that change when the runner clicks."""

    def __init__(self, windows, elements, on_click=None):
        self.windows = windows
        self.elements = elements
        self.on_click = on_click
        self.reads = 0

    async def snapshot(self):
        self.reads += 1
        return ScreenElements(windows=list(self.windows), elements=list(self.elements),
                              foreground=self.windows[0] if self.windows else "")


def make(script, screen, **cfg):
    clock = SessionClock()
    ring = FrameRing()
    ring.push(Frame(jpeg(), 1280, 720, clock.now(), display=DISPLAY, changed=True))
    ks = KillSwitch()
    provider = FakeProvider(script=script, chunk=40)
    decider = FakeDecider({"risk": 0, "step_done": 0.9})
    executor = Executor(DryRunBackend(), clock, ks)
    brain = Brain(
        provider=provider, decider=decider, ring=ring, executor=executor, gate=SafetyGate(decider), clock=clock,
        killswitch=ks, config=BrainConfig(**{"max_turns": 3, "dry_run": False, "early_done_threshold": None, **cfg}),
        printer=lambda msg: None,
    )
    clicks = []
    real = executor.execute

    async def execute(cmd, frame):
        res = await real(cmd, frame)
        if cmd.verb == "click":
            clicks.append((cmd.args["x"], cmd.args["y"]))
            if screen.on_click:
                screen.on_click(cmd.args["x"], cmd.args["y"])
        return res

    executor.execute = execute
    planner = Planner(brain, screen, find_timeout_s=0.2, wait_timeout_s=0.5, poll_s=0.01)
    planner.other_window_s = 0.1
    planner.still_s = 0.15
    return planner, provider, clicks


def el(name, role="button", rect=(100, 100, 200, 140), window="Окно", value=""):
    return UIElement(name=name, role=role, rect=rect, value=value, window=window)


def test_plan_lines():
    p = LineParser(width=1280, height=720)
    s = parse_plan_line('fill "Сообщение" "Буду в 7"', p)
    assert isinstance(s, Step) and (s.verb, s.target, s.text) == ("fill", "Сообщение", "Буду в 7")
    assert parse_plan_line('1. click "Мария Петрова"', p).target == "Мария Петрова"
    assert parse_plan_line("look", p).verb == "look"
    assert parse_plan_line("press enter", p).cmd.args["keys"] == ["return"]
    assert parse_plan_line("wait 500", p).cmd.args["ms"] == 500  # a number is the old wait
    assert isinstance(parse_plan_line('fill "x"', p), Rejected)
    assert parse_plan_line("Here is the plan:", p) is None


def test_find_prefers_exact_names_roles_and_the_active_window():
    screen = ScreenElements(
        windows=["Мессенджер", "Другое"], foreground="Мессенджер",
        elements=[el("Мария Петрова — профиль", "text", window="Мессенджер"),
                  el("Мария Петрова", "listitem", window="Мессенджер"),
                  el("Мария Петрова", "listitem", window="Другое"),
                  el("Сообщение", "edit", window="Мессенджер"),
                  el("Отправить", "button", window="Мессенджер", value="")],
    )
    e = find(screen, "мария петрова", {"listitem"})
    assert e.role == "listitem" and e.window == "Мессенджер"
    assert find(screen, "Сообщение:", {"edit"}).role == "edit"  # punctuation does not matter
    assert find(screen, "Удалить", {"button"}) is None
    off = ScreenElements(windows=["Окно"], elements=[UIElement("Сохранить", "button", (0, 0, 9, 9), enabled=False)])
    assert find(off, "Сохранить", {"button"}) is None
    assert find(off, "Сохранить", {"button"}, enabled=False) is not None


def test_a_message_in_its_input_box_is_not_sent():
    typed = ScreenElements(windows=["Чат"], elements=[el("Сообщение", "edit", value="Буду в 7")])
    assert shows(typed, "Буду в 7") and not shows(typed, "Буду в 7", text_only=True)
    sent = ScreenElements(windows=["Чат"], elements=[el("Буду в 7", "text")])
    assert shows(sent, "Буду в 7", text_only=True)
    assert shows(ScreenElements(windows=["report.txt — Блокнот"]), "report.txt", text_only=True)


def test_window_titles_with_the_same_stem():
    assert _same_stem("Сохранение", "Сохранить как")
    assert not _same_stem("Открытие", "Сохранить как")


def test_one_request_closes_a_dialog():
    screen = FakeScreen(["Обновление программы", "Документ1 — Word"],
                        [el("Закрыть", rect=(1200, 380, 1240, 410), window="Обновление программы"),
                         el("Установить", window="Обновление программы")])

    def on_click(x, y):
        screen.windows.remove("Обновление программы")
        screen.elements = []

    screen.on_click = on_click
    planner, provider, clicks = make(['click "Закрыть"\ngone "Обновление программы"\ndone "Закрыла"\n'], screen)
    result = asyncio.run(planner.run("закрой окно обновления"))
    assert result.status == "done" and result.summary == "Закрыла" and result.turns == 1
    assert clicks == [(1220, 395)]  # the element's center, in screenshot pixels
    ctx = provider.calls[0]["messages"][1].content
    assert 'window "Обновление программы"' in ctx and 'button "Закрыть"' in ctx


def test_a_failed_step_asks_again_with_the_reason():
    screen = FakeScreen(["Окно"], [el("Позже")])
    planner, provider, clicks = make(['click "Нет такой кнопки"\ndone "x"\n', 'click "Позже"\ndone "ok"\n'], screen)
    result = asyncio.run(planner.run("t"))
    assert result.status == "done" and result.turns == 2 and len(clicks) == 1
    second = provider.calls[1]["messages"][1].content
    assert "The last plan stopped" in second and "Нет такой кнопки" in second


def test_a_plan_that_proved_its_result_needs_no_done():
    screen = FakeScreen(["Безымянный — Блокнот"], [el("Сохранить")])

    def on_click(x, y):
        screen.windows = ["report.txt — Блокнот"]

    screen.on_click = on_click
    planner, provider, _ = make(['click "Сохранить"\ncheck "report.txt"\n'], screen)
    result = asyncio.run(planner.run("t"))
    assert result.status == "done" and len(provider.calls) == 1


def test_wait_takes_a_new_window_with_a_similar_title_and_gives_up_on_another():
    screen = FakeScreen(["Блокнот"], [el("Файл", "menuitem", window="Блокнот")])

    def opens(title):
        def on_click(x, y):
            screen.windows = [title, "Блокнот"]
        return on_click

    screen.on_click = opens("Сохранение")
    planner, provider, _ = make(['click "Файл"\nwait "Сохранить как"\ndone "ok"\n'], screen)
    assert asyncio.run(planner.run("t")).status == "done"

    screen = FakeScreen(["Блокнот"], [el("Файл", "menuitem", window="Блокнот")])
    screen.on_click = opens("Печать")
    planner, provider, _ = make(['click "Файл"\nwait "Сохранить как"\ndone "ok"\n', 'done "stop"\n'], screen)
    result = asyncio.run(planner.run("t"))
    assert len(provider.calls) == 2
    assert 'a window "Печать" opened instead' in provider.calls[1]["messages"][1].content


def test_fill_clicks_selects_all_and_types():
    screen = FakeScreen(["Чат"], [el("Сообщение", "edit", rect=(400, 600, 800, 640), window="Чат")])
    planner, provider, clicks = make(['fill "Сообщение" "Буду в 7"\ndone "ok"\n'], screen)
    result = asyncio.run(planner.run("t"))
    ran = [t.command for t in result.timings]
    assert ran[:3] == ['click "Сообщение"', "press ctrl+a", 'type "Буду в 7"'] and clicks == [(600, 620)]


def test_a_wait_on_a_still_screen_ends_early():
    screen = FakeScreen(["Мессенджер"], [el("Мария Петрова", "listitem", window="Мессенджер")])
    planner, provider, _ = make(['wait "Выберите чат"\ndone "x"\n', 'done "ok"\n'], screen)
    planner.wait_timeout_s = 5.0
    planner.still_s = 0.2
    t0 = planner.b.clock.now()
    result = asyncio.run(planner.run("t"))
    assert result.status == "done" and planner.b.clock.now() - t0 < 2.0
    assert "stopped changing" in provider.calls[1]["messages"][1].content


def test_a_wait_for_a_window_reads_only_titles():
    class TitledScreen(FakeScreen):
        titles_read = 0

        async def titles(self):
            self.titles_read += 1
            return ScreenElements(windows=list(self.windows), foreground=self.windows[0])

    screen = TitledScreen(["Блокнот"], [el("Файл", "menuitem", window="Блокнот")])

    def on_click(x, y):
        screen.windows = ["Сохранение", "Блокнот"]

    screen.on_click = on_click
    planner, provider, _ = make(['click "Файл"\nwait "Сохранить как"\ndone "ok"\n'], screen)
    reads_before = screen.reads
    assert asyncio.run(planner.run("t")).status == "done"
    assert screen.titles_read >= 1
    assert screen.reads - reads_before == 2  # the plan's list and the click's find: the wait read no app
