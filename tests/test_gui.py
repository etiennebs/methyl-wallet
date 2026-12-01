"""Borderless window chrome: drag-to-move, corner resize, minimise / close buttons, confetti, glass."""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
os.environ["SDL_AUDIODRIVER"] = "dummy"

import pygame  # noqa: E402

from methyl_wallet import gui  # noqa: E402
from methyl_wallet.term import Canvas  # noqa: E402


class FakeOsWindow:
    def __init__(self):
        self.position, self.size, self.minimized = (100, 100), (1280, 720), False

    def minimize(self):
        self.minimized = True


def make(monkeypatch):
    w = gui.Window(size=(1280, 720), headless=True)
    w.headless = False                      # exercise the pointer code with a fake OS window
    w.win = FakeOsWindow()
    mouse = {"pos": (0, 0)}
    monkeypatch.setattr(w, "_mouse_desktop", lambda: mouse["pos"])
    monkeypatch.setattr(pygame.display, "get_surface", lambda: w.surface)
    return w, mouse


def ev(kind, pos, button=1):
    if kind == "motion":
        return pygame.event.Event(pygame.MOUSEMOTION, pos=pos, rel=(0, 0), buttons=(1, 0, 0))
    t = pygame.MOUSEBUTTONDOWN if kind == "down" else pygame.MOUSEBUTTONUP
    return pygame.event.Event(t, pos=pos, button=button)


def test_drag_top_bar_moves_window(monkeypatch):
    w, mouse = make(monkeypatch)
    mouse["pos"] = (300, 110)
    w._map(ev("down", (200, 10)))
    mouse["pos"] = (450, 160)
    w._map(ev("motion", (350, 60)))
    assert w.win.position == (250, 150)
    w._map(ev("up", (350, 60)))
    mouse["pos"] = (900, 900)
    w._follow_drag()
    assert w.win.position == (250, 150) and w.drag is None


def test_click_below_top_bar_does_not_move(monkeypatch):
    w, mouse = make(monkeypatch)
    w._map(ev("down", (200, 300)))
    mouse["pos"] = (500, 500)
    w._map(ev("motion", (400, 400)))
    assert w.win.position == (100, 100)


def test_corner_resize_respects_minimum(monkeypatch):
    w, mouse = make(monkeypatch)
    mouse["pos"] = (1000, 1000)
    w._map(ev("down", (1275, 715)))
    mouse["pos"] = (1100, 1050)
    w._follow_drag()
    assert w.win.size == (1380, 770)
    mouse["pos"] = (0, 0)
    w._follow_drag()
    assert w.win.size == gui.MIN_SIZE


def test_minimise_and_close_buttons(monkeypatch):
    w, _ = make(monkeypatch)
    mini, close = w._buttons()
    assert mini.right <= close.left and close.right == 1280
    w._map(ev("down", mini.center))
    assert w._map(ev("up", mini.center)) is None and w.win.minimized
    w._map(ev("down", close.center))
    assert w._map(ev("up", (640, 400))) is None and not w.closed      # released elsewhere: cancelled
    w._map(ev("down", close.center))
    assert w._map(ev("up", close.center)) == "quit" and w.closed


def test_chrome_and_confetti_draw(monkeypatch):
    w, _ = make(monkeypatch)
    w.headless = True
    w.burst()
    assert w.confetti.active
    cv = Canvas(*w.size())
    w.draw(cv, chrome=True)
    w.confetti.draw(w.surface, now=10 ** 10)          # far future: every particle is gone
    assert not w.confetti.active


def test_glass_levels_headless_is_noop():
    w = gui.Window(size=(1280, 720), headless=True)
    assert w.set_glass("frost") is False and w.glass == "frost"
    assert w.set_glass("bogus") is False and w.glass == "off"
