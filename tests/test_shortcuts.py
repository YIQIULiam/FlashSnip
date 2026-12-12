"""Simulated Win32 messages; these tests never install a system keyboard hook."""

from __future__ import annotations

import sys
from collections.abc import Callable
from dataclasses import dataclass
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from PyQt6.QtCore import Qt

from flashsnip.shortcuts import Shortcuts, _Filter, _KeyEvent, _listener

CTRL, SHIFT, ALT, LEFT_WIN, RIGHT_WIN = 0x11, 0x10, 0x12, 0x5B, 0x5C
A, V, INSERT = 0x41, 0x56, 0x2D
DOWN, UP, SYSTEM_DOWN, SYSTEM_UP = 0x100, 0x101, 0x104, 0x105


@dataclass(frozen=True)
class Message:
    vkCode: int


class FakeListener:
    def __init__(self, event_filter: _Filter) -> None:
        self.filter = event_filter
        self.started = False
        self.stopped = False
        self.joined = False

    def start(self) -> None:
        assert not self.started
        self.started = True

    def wait(self) -> None:
        assert self.started

    def stop(self) -> None:
        self.stopped = True

    def join(self, timeout: float) -> None:
        assert self.stopped and timeout > 0
        self.joined = True

    def key(self, vk: int, code: int = DOWN) -> None:
        # False hides the event from pynput's character callbacks.
        assert self.filter(code, Message(vk)) is False


class Keyboard:
    def __init__(self) -> None:
        self.held: set[int] = set()
        self.queries: list[int] = []
        self.listeners: list[FakeListener] = []

    def state(self, vk: int) -> bool:
        self.queries.append(vk)
        return vk in self.held

    def factory(self, event_filter: _Filter) -> FakeListener:
        listener = FakeListener(event_filter)
        self.listeners.append(listener)
        return listener


@pytest.fixture
def controls() -> tuple[Shortcuts, Keyboard]:
    keyboard = Keyboard()
    return Shortcuts(
        listener_factory=keyboard.factory, key_down=keyboard.state
    ), keyboard


def test_capture_chord_ignores_repeats_unrelated_keys_and_extra_modifiers(
    controls: tuple[Shortcuts, Keyboard],
) -> None:
    hooks, keyboard = controls
    captures: list[bool] = []
    hooks.capture_requested.connect(
        lambda: captures.append(True), Qt.ConnectionType.DirectConnection
    )
    hooks.start()
    hooks.start()
    assert len(keyboard.listeners) == 1
    capture = keyboard.listeners[0]
    keyboard.queries.clear()
    capture.key(0x43)
    capture.key(V)
    capture.key(INSERT)
    assert not keyboard.queries
    for modifiers in ({CTRL}, {SHIFT}, {ALT, SHIFT, CTRL}, {RIGHT_WIN, SHIFT, CTRL}):
        keyboard.held = modifiers
        capture.key(A)
        capture.key(A, UP)
    assert not captures
    keyboard.held = {SHIFT, CTRL}
    capture.key(A)
    capture.key(A)
    capture.key(A, UP)
    capture.key(A)
    assert captures == [True, True]
    hooks.shutdown()
    assert capture.joined


def test_armed_paste_matches_both_chords_and_tags_the_image_at_event_time(
    controls: tuple[Shortcuts, Keyboard],
) -> None:
    hooks, keyboard = controls
    pasted: list[int] = []
    hooks.paste_requested.connect(pasted.append, Qt.ConnectionType.DirectConnection)
    keyboard.held = {CTRL}  # The modifier was pressed before the paste hook existed.
    hooks.arm(14)
    assert not keyboard.listeners
    hooks.start()
    old = keyboard.listeners[1]
    hooks.arm(14)
    assert len(keyboard.listeners) == 2
    old.key(V)
    old.key(V)
    old.key(V, UP)
    assert pasted == [14]
    hooks.arm(15)
    current = keyboard.listeners[2]
    assert old.stopped and old.joined
    old.key(V)  # Even an in-flight old-hook event can't be retagged.
    keyboard.held = {SHIFT, CTRL}
    current.key(V)
    current.key(V, UP)
    keyboard.held = {SHIFT}
    current.key(INSERT, SYSTEM_DOWN)
    current.key(INSERT, SYSTEM_UP)
    assert pasted == [14, 15]
    hooks.disarm()
    assert current.joined and not keyboard.listeners[0].stopped
    current.key(INSERT)
    assert pasted == [14, 15]
    hooks.shutdown()


def test_held_trigger_pause_disarm_and_irreversible_shutdown(
    controls: tuple[Shortcuts, Keyboard],
) -> None:
    hooks, keyboard = controls
    pasted: list[int] = []
    hooks.paste_requested.connect(pasted.append, Qt.ConnectionType.DirectConnection)
    hooks.start()
    keyboard.held = {V, CTRL}
    hooks.arm(8)
    hot = keyboard.listeners[1]
    hot.key(V)
    assert not pasted
    keyboard.held = {CTRL}
    hot.key(V, UP)
    hot.key(V)
    assert pasted == [8]
    hooks.pause()
    assert all(listener.joined for listener in keyboard.listeners)
    hooks.resume()
    assert len(keyboard.listeners) == 4
    keyboard.listeners[-1].key(V)
    assert pasted == [8, 8]
    hooks.pause()
    hooks.arm(9)
    hooks.disarm()
    hooks.resume()
    assert len(keyboard.listeners) == 5
    hooks.stop()
    hooks.arm(10)
    hooks.resume()
    hooks.shutdown()
    assert len(keyboard.listeners) == 5 and all(
        item.joined for item in keyboard.listeners
    )


def test_start_failure_can_be_retried_without_losing_the_original_error() -> None:
    class FailingStart(FakeListener):
        def start(self) -> None:
            raise OSError("test backend unavailable")

    factories: list[Callable[[_Filter], FakeListener]] = [FailingStart, FakeListener]
    hooks = Shortcuts(
        listener_factory=lambda callback: factories.pop(0)(callback),
        key_down=lambda _: False,
    )
    with pytest.raises(OSError, match="test backend unavailable"):
        hooks.start()
    hooks.start()
    hooks.shutdown()


def test_native_factory_requests_a_non_suppressing_win32_filter(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    constructor = Mock()
    monkeypatch.setattr(sys, "platform", "win32")
    monkeypatch.setitem(
        sys.modules,
        "pynput",
        SimpleNamespace(keyboard=SimpleNamespace(Listener=constructor)),
    )

    def filtered(message: int, event: _KeyEvent) -> bool:
        return False

    _listener(filtered)
    constructor.assert_called_once_with(win32_event_filter=filtered, suppress=False)
