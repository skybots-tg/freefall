"""The UI Automation list: which windows count as on screen, and how the model sees them."""
import sys

from freefall.act import uia
from freefall.act.uia import ScreenElements, TopWindow, UIElement, describe, visible_windows


def win(title, rect):
    return TopWindow(hwnd=hash(title) & 0xFFFF, title=title, rect=rect)


def test_a_window_wholly_under_others_is_left_out():
    top = win("Сверху", (0, 0, 1000, 800))
    under = win("Под ним", (100, 100, 500, 500))  # every probe point is under the top window
    peeks = win("Выглядывает", (900, 100, 1400, 600))  # its right part shows
    shown = visible_windows([top, under, peeks])
    assert [w.title for w, _ in shown] == ["Сверху", "Выглядывает"]
    assert [w.title for w in dict((w.title, a) for w, a in shown)["Выглядывает"]] == ["Сверху", "Под ним"]


def test_covered_points():
    above = [win("A", (0, 0, 100, 100))]
    assert uia._covered(50, 50, above) and not uia._covered(150, 50, above)
    assert not uia._covered(100, 50, above)  # the right and bottom edges are outside


def test_lines_put_the_active_window_mark_and_values():
    screen = ScreenElements(
        windows=["Чат", "Блокнот"], foreground="Чат",
        elements=[UIElement("Сообщение", "edit", (0, 0, 9, 9), value="Буду в 7", window="Чат"),
                  UIElement("Удалить", "button", (0, 0, 9, 9), enabled=False, window="Блокнот")],
    )
    assert screen.lines() == ['window "Чат"  (active)', '  edit "Сообщение" = "Буду в 7"',
                              'window "Блокнот"', '  button "Удалить" (disabled)']
    assert describe(UIElement("x" * 300, "text", (0, 0, 1, 1))).endswith('…"')


def test_no_reader_off_windows(monkeypatch):
    monkeypatch.setattr(sys, "platform", "darwin")
    assert uia.make_screen() is None


def test_roles_of_scroll_parts_are_skipped():
    assert uia._ROLES[50027] == "thumb" and {"thumb", "scrollbar", "menubar"} <= uia._SKIP_ROLES
