from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass, field

import pytest
from PyQt6.QtCore import QEvent, QEventLoop, QPointF, Qt, QTimer
from PyQt6.QtGui import QImage, QKeyEvent, QMouseEvent
from PyQt6.QtWidgets import QApplication

from flashsnip import native_display as native
from flashsnip.native_display import Monitor, PhysicalRect
from flashsnip.overlay import SelectionOverlay, _Shade


def test_bounds_include_both_endpoints_and_support_negative_origins() -> None:
    monitor = PhysicalRect(-3840, -450, 0, 1710)
    corners = ((-1, 1709), (-3840, -450))
    assert monitor == PhysicalRect.between_pixels(*corners)
    assert monitor.as_mss() == {
        "left": -3840,
        "top": -450,
        "width": 3840,
        "height": 2160,
    }
    assert monitor.contains((-1, 1709)) and not monitor.contains((0, 1710))
    assert PhysicalRect.between_pixels((-1, 0), (1, 0)).height == 1
    with pytest.raises(ValueError):
        PhysicalRect(0, 0, 0, 100)


@dataclass
class FakeDisplay:
    monitors: tuple[Monitor, ...] = (
        Monitor("A", PhysicalRect(-150, -15, 0, 75)),
        Monitor("B", PhysicalRect(0, 0, 110, 75)),
    )
    point: tuple[int, int] = (-30, 15)
    foreground: int = 900
    activated: list[int] = field(default_factory=list)
    windows: dict[int, _Shade] = field(default_factory=dict)
    flushed: int = 0
    flush_error: bool = False
    escape: bool = False

    def activate(self, handle: int) -> None:
        self.foreground = handle
        self.activated.append(handle)

    def flush(self) -> None:
        assert all(not win.isVisible() for win in self.windows.values())
        self.flushed += 1
        if self.flush_error:
            raise OSError("composition unavailable")


@pytest.fixture
def desktop(
    monkeypatch: pytest.MonkeyPatch,
) -> Iterator[tuple[QApplication, SelectionOverlay, FakeDisplay]]:
    # Never show a test window on the workstation or open a desktop capture device.
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    app = QApplication.instance() or QApplication(
        ["test-display", "-platform", "offscreen"]
    )
    assert isinstance(app, QApplication)
    if app.platformName() != "offscreen":
        pytest.skip("Overlay tests require an isolated offscreen Qt platform")
    model = FakeDisplay()
    monkeypatch.setattr(native, "list_monitors", lambda: model.monitors)
    monkeypatch.setattr(native, "physical_cursor", lambda: model.point)
    monkeypatch.setattr(native, "escape_pressed", lambda: model.escape)
    monkeypatch.setattr(native, "foreground_window", lambda: model.foreground)
    monkeypatch.setattr(native, "try_activate", model.activate)
    monkeypatch.setattr(
        native, "window_visible", lambda hwnd: model.windows[hwnd].isVisible()
    )
    monkeypatch.setattr(native, "flush_compositor", model.flush)

    def ratio(layer: _Shade) -> float:
        return 1.5 if layer.monitor.device == "A" else 1.0

    def display(layer: _Shade, _screens: object) -> None:
        area = layer.monitor.bounds
        layer.resize(
            round(area.width / ratio(layer)), round(area.height / ratio(layer))
        )
        layer.show()
        model.windows[int(layer.winId())] = layer

    monkeypatch.setattr(_Shade, "display", display)
    monkeypatch.setattr(_Shade, "devicePixelRatioF", ratio)
    session = SelectionOverlay()
    session.start()
    try:
        yield app, session, model
    finally:
        session.cancel()
        app.processEvents()


def _render(widget: _Shade) -> QImage:
    """Render only the synthetic widget's paintEvent to process memory."""
    image = QImage(widget.size(), QImage.Format.Format_ARGB32_Premultiplied)
    image.fill(Qt.GlobalColor.transparent)
    widget.render(image)
    return image


def test_cross_monitor_drag_paints_both_dpis_and_hides_before_commit(
    desktop: tuple[QApplication, SelectionOverlay, FakeDisplay],
) -> None:
    app, session, model = desktop
    left, right = model.windows.values()
    captured: list[PhysicalRect] = []

    def receive(rect: PhysicalRect) -> None:
        assert model.flushed == 1 and not session.active
        captured.append(rect)

    session.selected.connect(receive)
    session.pointer(left, "press")
    model.point = (45, 45)
    session.pointer(
        left, "move"
    )  # Qt's source widget keeps the mouse grab across the seam.
    assert session.rectangle == PhysicalRect(-30, 15, 46, 46)
    left_render, right_render = _render(left), _render(right)
    assert (
        left_render.pixelColor(90, 30).alpha() < left_render.pixelColor(10, 30).alpha()
    )
    assert (
        right_render.pixelColor(7, 22).alpha() < right_render.pixelColor(75, 22).alpha()
    )
    session.pointer(left, "release")
    assert not captured and not left.isVisible() and not right.isVisible()
    app.processEvents()
    assert captured == [PhysicalRect(-30, 15, 46, 46)]
    assert model.activated[-1] == 900


@pytest.mark.parametrize("action", ["escape", "right", "click", "hotplug"])
def test_cancel_never_publishes_or_takes_focus_after_app_switch(
    desktop: tuple[QApplication, SelectionOverlay, FakeDisplay],
    action: str,
) -> None:
    app, session, model = desktop
    window = next(iter(model.windows.values()))
    cancelled: list[bool] = []
    captured: list[PhysicalRect] = []
    session.cancelled.connect(lambda: cancelled.append(True))
    session.selected.connect(captured.append)
    model.foreground = 901
    if action == "escape":
        app.sendEvent(
            window,
            QKeyEvent(
                QEvent.Type.KeyPress, Qt.Key.Key_Escape, Qt.KeyboardModifier.NoModifier
            ),
        )
    elif action == "right":
        button = Qt.MouseButton.RightButton
        app.sendEvent(
            window,
            QMouseEvent(
                QEvent.Type.MouseButtonPress,
                QPointF(5, 5),
                QPointF(5, 5),
                button,
                button,
                Qt.KeyboardModifier.NoModifier,
            ),
        )
    elif action == "click":
        session.pointer(window, "press")
        session.pointer(window, "release")
    else:
        session._layout_changed()
    app.processEvents()
    assert cancelled == [True] and not captured and model.flushed == 0
    assert model.foreground == 901 and not session.active


@pytest.mark.parametrize("problem", ["flush", "display-change", "still-visible"])
def test_unsettled_display_cannot_trigger_capture(
    desktop: tuple[QApplication, SelectionOverlay, FakeDisplay],
    monkeypatch: pytest.MonkeyPatch,
    problem: str,
) -> None:
    app, session, model = desktop
    window = next(iter(model.windows.values()))
    failed: list[str] = []
    cancelled: list[bool] = []
    captured: list[PhysicalRect] = []
    session.failed.connect(failed.append)
    session.selected.connect(captured.append)
    session.cancelled.connect(lambda: cancelled.append(True))
    session.pointer(window, "press")
    model.point = (40, 30)
    session.pointer(window, "release")
    if problem == "flush":
        model.flush_error = True
    elif problem == "display-change":
        model.monitors = model.monitors[:1]
    else:
        monkeypatch.setattr(native, "window_visible", lambda _hwnd: True)
    app.processEvents()
    assert not captured and not session.active
    assert cancelled == [True] if problem == "display-change" else len(failed) == 1


def test_escape_without_foreground_activation_or_first_click(
    desktop: tuple[QApplication, SelectionOverlay, FakeDisplay],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _app, session, model = desktop
    session.cancel()
    model.foreground = 901
    monkeypatch.setattr(
        native, "try_activate", lambda _hwnd: None
    )  # Windows denied activation.
    session.start()
    assert model.foreground == 901 and session.anchor is None
    loop = QEventLoop()
    cancelled: list[bool] = []
    session.cancelled.connect(lambda: cancelled.append(True))
    session.cancelled.connect(loop.quit)
    model.escape = True
    QTimer.singleShot(500, loop.quit)
    loop.exec()
    assert not session.active and cancelled == [True] and model.foreground == 901
    assert model.flushed == 0 and not session._escape_timer.isActive()


def test_abort_invalidates_queued_release_on_immediate_restart(
    desktop: tuple[QApplication, SelectionOverlay, FakeDisplay],
) -> None:
    app, session, model = desktop
    window = next(iter(model.windows.values()))
    selections: list[PhysicalRect] = []
    session.selected.connect(selections.append)
    session.pointer(window, "press")
    model.point = (10, 25)
    session.pointer(window, "release")
    session.cancel()
    session.start()
    app.processEvents()
    assert session.active and not selections and model.flushed == 0


def test_native_placement_compensates_for_a_client_border(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    target = PhysicalRect(-2560, -1440, 0, 0)
    replies = iter((PhysicalRect(-2559, -1439, -1, -1), target))
    calls: list[tuple[int, int, int, int]] = []

    class Windows:
        def SetWindowPos(
            self,
            hwnd: int,
            insert_after: object,
            x: int,
            y: int,
            width: int,
            height: int,
            flags: int,
        ) -> int:
            calls.append((x, y, width, height))
            return 1

    monkeypatch.setattr(native, "_user32", Windows)
    monkeypatch.setattr(native, "_client_bounds", lambda _hwnd: next(replies))
    native.cover_monitor(1, target)
    assert calls == [(-2560, -1440, 2560, 1440), (-2561, -1441, 2562, 1442)]
