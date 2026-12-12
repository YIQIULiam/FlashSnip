"""Drive the tray workflow with Qt events and synthetic hardware and clipboard ports."""

from __future__ import annotations

from collections.abc import Callable
from threading import Thread, get_ident
from typing import cast

import pytest
from PyQt6.QtCore import QObject, pyqtSignal
from PyQt6.QtGui import QImage
from PyQt6.QtWidgets import QApplication

from flashsnip.clipboard import ClipboardManager
from flashsnip.controller import Controller
from flashsnip.native_display import PhysicalRect
from flashsnip.overlay import SelectionOverlay
from flashsnip.shortcuts import Shortcuts


class Keys(QObject):
    capture_requested = pyqtSignal()
    paste_requested = pyqtSignal(int)

    def __init__(self) -> None:
        super().__init__()
        self.token: int | None = None
        self.paused = False
        self.closed = False

    def pause(self) -> None:
        self.paused = True

    def resume(self) -> None:
        self.paused = False

    def arm(self, token: int) -> None:
        self.token = token

    def disarm(self) -> None:
        self.token = None

    def shutdown(self) -> None:
        self.closed = True


class Overlay(QObject):
    selected = pyqtSignal(object)
    cancelled = pyqtSignal()
    failed = pyqtSignal(str)

    def __init__(self) -> None:
        super().__init__()
        self.starts: list[int] = []

    def start(self) -> None:
        self.starts.append(get_ident())

    def cancel(self) -> None:
        self.cancelled.emit()


class Clipboard(QObject):
    tracking = pyqtSignal(int)
    disarmed = pyqtSignal(int)
    error = pyqtSignal(str)

    def __init__(self) -> None:
        super().__init__()
        self.images: list[QImage] = []
        self.pastes: list[tuple[int, int]] = []
        self.closed = False

    def publish(self, image: QImage) -> None:
        if self.images:
            self.disarmed.emit(len(self.images))
        self.images.append(image)
        self.tracking.emit(len(self.images))

    def note_paste(self, generation: int) -> None:
        self.pastes.append((generation, get_ident()))

    def close(self) -> None:
        self.closed = True


@pytest.fixture
def app() -> QApplication:
    instance = QApplication.instance() or QApplication(
        ["flashsnip-controller", "-platform", "offscreen"]
    )
    assert isinstance(instance, QApplication)
    return instance


@pytest.fixture
def ports(app: QApplication) -> tuple[Controller, Keys, Overlay, Clipboard]:
    keys, overlay, clipboard = Keys(), Overlay(), Clipboard()
    controller = Controller(
        cast(Shortcuts, keys),
        cast(SelectionOverlay, overlay),
        cast(ClipboardManager, clipboard),
        capture=lambda rect: QImage(
            rect.width, rect.height, QImage.Format.Format_RGB32
        ),
    )
    return controller, keys, overlay, clipboard


def _on_worker(emit: Callable[[], None]) -> None:
    worker = Thread(target=emit)
    worker.start()
    worker.join(1)
    assert not worker.is_alive()


def test_hook_signals_are_queued_to_the_main_thread_and_bound_to_one_capture(
    app: QApplication,
    ports: tuple[Controller, Keys, Overlay, Clipboard],
) -> None:
    controller, keys, overlay, clipboard = ports
    _on_worker(keys.capture_requested.emit)
    assert not overlay.starts
    app.processEvents()
    controller.start_selection()
    assert overlay.starts == [get_ident()]

    rect = PhysicalRect(-8, -1, 7, 21)
    overlay.selected.emit(rect)
    assert not controller.selecting and keys.token == 1
    assert clipboard.images[0].width() == 15 and clipboard.images[0].height() == 22
    _on_worker(lambda: keys.paste_requested.emit(1))
    controller.start_selection()
    overlay.selected.emit(rect)
    assert keys.token == 2
    _on_worker(lambda: keys.paste_requested.emit(2))
    assert not clipboard.pastes
    app.processEvents()
    assert clipboard.pastes == [(2, get_ident())]
    clipboard.disarmed.emit(2)
    assert keys.token is controller.generation is None


def test_pause_resume_cancel_and_shutdown_ignore_obsolete_events(
    app: QApplication,
    ports: tuple[Controller, Keys, Overlay, Clipboard],
) -> None:
    controller, keys, overlay, clipboard = ports
    controller.start_selection()
    controller.toggle_pause()
    assert keys.paused and not controller.selecting
    keys.capture_requested.emit()
    app.processEvents()
    rect = PhysicalRect(0, 0, 1, 2)
    overlay.selected.emit(rect)
    assert clipboard.images == [] and len(overlay.starts) == 1
    controller.toggle_pause()
    assert not keys.paused
    controller.start_selection()
    overlay.selected.emit(rect)
    assert len(clipboard.images) == 1
    keys.paste_requested.emit(1)
    controller.shutdown()
    controller.shutdown()
    app.processEvents()
    assert clipboard.closed and keys.closed and not clipboard.pastes


def test_hook_failure_surfaces_warning_and_releases_generation(
    monkeypatch: pytest.MonkeyPatch,
    ports: tuple[Controller, Keys, Overlay, Clipboard],
) -> None:
    controller, keys, overlay, clipboard = ports
    messages: list[str] = []
    controller.warning.connect(messages.append)

    def fail(_generation: int) -> None:
        raise RuntimeError("hook unavailable")

    monkeypatch.setattr(keys, "arm", fail)
    controller.start_selection()
    overlay.selected.emit(PhysicalRect(0, 0, 1, 2))
    assert keys.token is controller.generation is None
    assert "hook unavailable" in messages[0] and len(clipboard.images) == 1


def test_tray_menu_can_pause_resume_and_quit(
    monkeypatch: pytest.MonkeyPatch, app: QApplication
) -> None:
    from PyQt6.QtCore import QTimer
    from PyQt6.QtWidgets import QMenu, QSystemTrayIcon

    from flashsnip import tray

    keys, clipboard = Keys(), Clipboard()
    icons: list[QSystemTrayIcon] = []
    observations: list[tuple[str, bool, str]] = []
    errors: list[Exception] = []

    class TestTray(QSystemTrayIcon):
        @staticmethod
        def isSystemTrayAvailable() -> bool:
            return True

        def show(self) -> None:
            # No system tray is contacted by the offscreen test.
            icons.append(self)

    def drive_menu() -> None:
        menu = icons[0].contextMenu()
        assert isinstance(menu, QMenu)
        toggle, _, quit_action = menu.actions()
        observations.append((toggle.text(), keys.paused, icons[0].toolTip()))
        toggle.trigger()
        observations.append((toggle.text(), keys.paused, icons[0].toolTip()))
        toggle.trigger()
        observations.append((toggle.text(), keys.paused, icons[0].toolTip()))
        quit_action.trigger()

    def run_actions() -> None:
        try:
            drive_menu()
        except Exception as exc:  # noqa: BLE001 - return Qt callback errors to pytest.
            errors.append(exc)
            app.quit()

    monkeypatch.setattr(tray, "QApplication", lambda _: app)
    monkeypatch.setattr(tray, "QSystemTrayIcon", TestTray)
    monkeypatch.setattr(tray, "Shortcuts", lambda: keys)
    monkeypatch.setattr(
        keys, "start", lambda: QTimer.singleShot(0, run_actions), raising=False
    )
    monkeypatch.setattr(tray, "ClipboardManager", lambda: clipboard)
    monkeypatch.setattr(tray, "SelectionOverlay", Overlay)
    # Provide a finite test run even if an action stops requesting app.quit().
    guard = QTimer()
    guard.setSingleShot(True)
    guard.timeout.connect(app.quit)
    guard.start(1500)
    try:
        assert tray.run_tray() == 0
        assert guard.isActive()
    finally:
        guard.stop()
    assert not errors
    assert [(label, paused) for label, paused, _ in observations] == [
        ("暂停监听", False),
        ("恢复监听", True),
        ("暂停监听", False),
    ]
    assert "已暂停监听" in observations[1][2]
    assert keys.closed and clipboard.closed
