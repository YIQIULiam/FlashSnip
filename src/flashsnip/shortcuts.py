"""Windows shortcut hooks. Native callbacks only match chords and emit Qt signals."""

from __future__ import annotations

import ctypes
import sys
from collections.abc import Callable, Mapping
from functools import partial
from threading import Event
from typing import Protocol, cast

from PyQt6.QtCore import QObject, pyqtSignal

_SHIFT, _CTRL, _ALT = 0x10, 0x11, 0x12
_LEFT_WIN, _RIGHT_WIN = 0x5B, 0x5C
_A, _V, _INSERT = 0x41, 0x56, 0x2D
_KEY_DOWN = frozenset({0x0100, 0x0104})  # WM_KEYDOWN / WM_SYSKEYDOWN
_KEY_UP = frozenset({0x0101, 0x0105})


class _KeyEvent(Protocol):
    @property
    def vkCode(self) -> int: ...


class _Listener(Protocol):
    def start(self) -> None: ...
    def wait(self) -> None: ...
    def stop(self) -> None: ...
    def join(self, timeout: float) -> None: ...


_Filter = Callable[[int, _KeyEvent], bool]
_Factory = Callable[[_Filter], _Listener]


def _listener(event_filter: _Filter) -> _Listener:
    if sys.platform != "win32":
        raise RuntimeError("FlashSnip 快捷键需要 Windows。")
    from pynput import keyboard

    return cast(
        _Listener, keyboard.Listener(win32_event_filter=event_filter, suppress=False)
    )


def _is_down(vk: int) -> bool:
    if sys.platform != "win32":
        raise RuntimeError("FlashSnip 快捷键需要 Windows。")
    # Only the high bit reports the current state; the low bit is unreliable.
    return bool(ctypes.windll.user32.GetAsyncKeyState(vk) & 0x8000)


class _Binding:
    def __init__(
        self,
        chords: Mapping[int, tuple[bool, bool]],
        emit: Callable[[], None],
        listener_factory: _Factory,
        key_down: Callable[[int], bool],
    ) -> None:
        self._chords = chords  # Trigger -> (requires Ctrl, requires Shift).
        self._emit = emit
        self._key_down = key_down
        self._stopped = Event()
        self._started = False
        # Avoid treating an already-held trigger's first auto-repeat as a new press.
        self._held = {key for key in chords if key_down(key)}
        self._listener = listener_factory(self._filter)

    def start(self) -> None:
        self._listener.start()
        self._started = True
        # pynput cannot stop a listener before the worker has entered its run loop.
        self._listener.wait()

    def stop(self) -> None:
        self._stopped.set()
        if self._started:
            self._listener.stop()
            self._listener.join(0.5)

    def _filter(self, message: int, data: _KeyEvent) -> bool:
        vk = data.vkCode
        if self._stopped.is_set() or vk not in self._chords:
            return False
        if message in _KEY_UP:
            self._held.discard(vk)
        elif message in _KEY_DOWN and vk not in self._held:
            self._held.add(vk)
            # Generic Ctrl/Shift cover either side, including a modifier held before
            # the hook was armed. A modifier lookup occurs only on a trigger press.
            modifiers = (self._key_down(_CTRL), self._key_down(_SHIFT))
            if modifiers == self._chords[vk] and not any(
                self._key_down(key) for key in (_ALT, _LEFT_WIN, _RIGHT_WIN)
            ):
                self._emit()
        # False skips pynput's translation to typed characters. With suppress=False
        # the native event still reaches the foreground application as usual.
        return False


class Shortcuts(QObject):
    """Call lifecycle methods on the GUI thread; connect signals to queued GUI slots."""

    capture_requested = pyqtSignal(arguments=[])
    paste_requested = pyqtSignal(int, arguments=["generation"])

    def __init__(
        self,
        parent: QObject | None = None,
        *,
        listener_factory: _Factory = _listener,
        key_down: Callable[[int], bool] = _is_down,
    ) -> None:
        super().__init__(parent)
        self._factory = listener_factory
        self._key_down = key_down
        self._capture: _Binding | None = None
        self._paste: _Binding | None = None
        self._token: int | None = None
        self._closed = False

    def start(self) -> None:
        self.resume()

    def resume(self) -> None:
        if self._closed or self._capture is not None:
            return
        try:
            self._capture = _Binding(
                {_A: (True, True)},
                self.capture_requested.emit,
                self._factory,
                self._key_down,
            )
            self._capture.start()
            if self._token is not None:
                self.arm(self._token)
        except Exception:
            self.pause()
            raise

    def pause(self) -> None:
        try:
            self._stop_paste()
        finally:
            if self._capture is not None:
                capture, self._capture = self._capture, None
                capture.stop()

    def arm(self, token: int) -> None:
        if self._closed or (self._paste is not None and token == self._token):
            return
        self._stop_paste()
        self._token = token
        if self._capture is not None:
            # Each binding closes over its own token. A queued notification from a
            # previous clipboard image can never acquire the next image's token.
            self._paste = _Binding(
                {_V: (True, False), _INSERT: (False, True)},
                partial(self.paste_requested.emit, token),
                self._factory,
                self._key_down,
            )
            try:
                self._paste.start()
            except Exception:
                self.disarm()
                raise

    def _stop_paste(self) -> None:
        if self._paste is not None:
            paste, self._paste = self._paste, None
            paste.stop()

    def disarm(self) -> None:
        self._token = None
        self._stop_paste()

    def shutdown(self) -> None:
        self._closed = True
        self._token = None
        self.pause()

    stop = shutdown
