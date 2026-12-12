"""One translucent Qt window per physical monitor, coordinated by one drag session."""

from __future__ import annotations

from typing import Literal

from PyQt6.QtCore import QObject, QPointF, QRectF, Qt, QThread, QTimer, pyqtSignal
from PyQt6.QtGui import (
    QCloseEvent,
    QColor,
    QKeyEvent,
    QMouseEvent,
    QPainter,
    QPaintEvent,
    QPen,
    QScreen,
)
from PyQt6.QtWidgets import QApplication, QWidget

from . import native_display as native
from .native_display import Monitor, PhysicalRect

Pixel = tuple[int, int]


def _device(name: str) -> str:
    # Depending on the Qt build, DISPLAY1 may be returned with a Win32 prefix.
    return name.rsplit("\\", 1)[-1].casefold()


class _Shade(QWidget):
    def __init__(self, monitor: Monitor, owner: SelectionOverlay) -> None:
        super().__init__(
            None,
            Qt.WindowType.Tool
            | Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowStaysOnTopHint,
        )
        self.monitor = monitor
        self.owner = owner
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setCursor(Qt.CursorShape.CrossCursor)
        self.setMouseTracking(True)

    def display(self, screens: list[QScreen]) -> None:
        bounds = self.monitor.bounds
        screen = next(
            (s for s in screens if _device(s.name()) == _device(self.monitor.device)),
            None,
        )
        if screen is None:
            # Windows Qt normally retains native screen origins even when it
            # scales a screen's size. Final placement is always native.
            screen = next(
                (
                    s
                    for s in screens
                    if (s.geometry().x(), s.geometry().y()) == (bounds.left, bounds.top)
                ),
                None,
            )
        if screen is not None:
            self.setScreen(screen)
            self.setGeometry(screen.geometry())
        self.show()
        native.cover_monitor(int(self.winId()), bounds)

    def paintEvent(self, event: QPaintEvent | None) -> None:
        painter = QPainter(self)
        try:
            painter.setCompositionMode(QPainter.CompositionMode.CompositionMode_Source)
            painter.fillRect(self.rect(), QColor(12, 20, 30, 104))
            rect = self.owner.rectangle
            if rect is None:
                return
            bounds = self.monitor.bounds
            # QPainter uses local DIPs, the data model and cursor use absolute
            # Windows pixels. Never multiply a Qt global coordinate by a DPR.
            dpr = self.devicePixelRatioF()
            local = QRectF(
                (rect.left - bounds.left) / dpr,
                (rect.top - bounds.top) / dpr,
                rect.width / dpr,
                rect.height / dpr,
            )
            if not local.intersects(QRectF(self.rect())):
                return
            # An alpha of one keeps the clear interior hit-testable on Windows.
            painter.fillRect(local, QColor(0, 0, 0, 1))
            painter.setCompositionMode(
                QPainter.CompositionMode.CompositionMode_SourceOver
            )
            pen = QPen(QColor("#57DEFF"))
            pen.setCosmetic(True)
            painter.setPen(pen)
            inset = 0.5 / dpr
            painter.drawRect(local.adjusted(inset, inset, -inset, -inset))
            tip = self.owner.tip
            if tip is not None and bounds.contains(tip):
                text = f"{rect.width} × {rect.height} px"
                metrics = painter.fontMetrics()
                w, h = metrics.horizontalAdvance(text) + 18, metrics.height() + 10
                x = min(
                    max(0.0, (tip[0] - bounds.left) / dpr + 15),
                    max(0, self.width() - w),
                )
                y = min(
                    max(0.0, (tip[1] - bounds.top) / dpr + 18),
                    max(0, self.height() - h),
                )
                label = QRectF(x, y, w, h)
                painter.fillRect(label, QColor("#14212D"))
                painter.setPen(QColor("#F3F9FC"))
                painter.drawText(QPointF(x + 9, y + 5 + metrics.ascent()), text)
        finally:
            painter.end()

    def mousePressEvent(self, event: QMouseEvent | None) -> None:
        if event is not None and event.button() == Qt.MouseButton.RightButton:
            self.owner.cancel()
        elif event is not None and event.button() == Qt.MouseButton.LeftButton:
            self.owner.pointer(self, "press")

    def mouseMoveEvent(self, event: QMouseEvent | None) -> None:
        if self.owner.anchor is not None:
            self.owner.pointer(self, "move")

    def mouseReleaseEvent(self, event: QMouseEvent | None) -> None:
        if event is not None and event.button() == Qt.MouseButton.LeftButton:
            self.owner.pointer(self, "release")

    def keyPressEvent(self, event: QKeyEvent | None) -> None:
        if event is not None and event.key() == Qt.Key.Key_Escape:
            self.owner.cancel()
        else:
            super().keyPressEvent(event)

    def closeEvent(self, event: QCloseEvent | None) -> None:
        if event is not None:
            event.ignore()
        self.owner.cancel()


class SelectionOverlay(QObject):
    """Single GUI-thread session. Signals fire only after every overlay has been hidden."""

    selected = pyqtSignal(object, arguments=["rectangle"])  # PhysicalRect ready for MSS
    cancelled = pyqtSignal(arguments=[])
    failed = pyqtSignal(str, arguments=["reason"])

    def __init__(self, parent: QObject | None = None) -> None:
        super().__init__(parent)
        app = QApplication.instance()
        if app is None:
            raise RuntimeError("请先创建 QApplication")
        if not isinstance(app, QApplication):
            raise TypeError("屏幕选择器需要 QApplication 实例")
        self._app = app
        self._phase: Literal["idle", "choosing", "settling"] = "idle"
        self._serial = 0
        self._previous_hwnd = 0
        self._monitors: tuple[Monitor, ...] = ()
        self._screens: list[QScreen] = []
        self._windows: list[_Shade] = []
        self._escape_timer = QTimer(self)
        self._escape_timer.setTimerType(Qt.TimerType.PreciseTimer)
        self._escape_timer.setInterval(16)
        self._escape_timer.timeout.connect(self._poll_escape)
        self.anchor: Pixel | None = None
        self.tip: Pixel | None = None
        self._app.screenAdded.connect(self._layout_changed)
        self._app.screenRemoved.connect(self._layout_changed)

    @property
    def active(self) -> bool:
        return self._phase != "idle"

    @property
    def rectangle(self) -> PhysicalRect | None:
        if self.anchor is None or self.tip is None:
            return None
        return PhysicalRect.between_pixels(self.anchor, self.tip)

    def start(self) -> None:
        if QThread.currentThread() != self._app.thread():
            raise RuntimeError("请在 GUI 主线程启动屏幕选择")
        if self.active:
            return
        self._monitors = native.list_monitors()
        self._previous_hwnd = native.foreground_window()
        first_point = native.physical_cursor()
        native.escape_pressed()  # Discard the transition bit from before this session.
        self._phase = "choosing"
        self._serial += 1
        try:
            self._screens = list(self._app.screens())
            for screen in self._screens:
                screen.geometryChanged.connect(self._layout_changed)
                screen.logicalDotsPerInchChanged.connect(self._layout_changed)
            for monitor in self._monitors:
                window = _Shade(monitor, self)
                self._windows.append(window)
                window.display(self._screens)
                if not self.active:
                    return
            target = next(
                (w for w in self._windows if w.monitor.bounds.contains(first_point)),
                self._windows[0],
            )
            if native.foreground_window() == self._previous_hwnd:
                native.try_activate(int(target.winId()))
                target.setFocus(Qt.FocusReason.ActiveWindowFocusReason)
            self._escape_timer.start()
        except (OSError, RuntimeError, ValueError):
            self._hide(restore=True)
            self._dispose()
            raise

    def pointer(
        self, window: _Shade, action: Literal["press", "move", "release"]
    ) -> None:
        if self._phase != "choosing" or window not in self._windows:
            return
        try:
            point = native.physical_cursor()
            if action == "press":
                self.anchor = point
                window.grabMouse()
            elif self.anchor is None:
                return
            self.tip = point
            if action == "release":
                if self.anchor == point:
                    self.cancel()
                    return
                rect = self.rectangle
                assert rect is not None
                self._phase = "settling"
                self._hide(restore=True)
                serial = self._serial
                # Leave the input dispatch before waiting for the hidden frame.
                QTimer.singleShot(0, lambda: self._commit(serial, rect))
            else:
                for shade in self._windows:
                    shade.update()
        except (OSError, RuntimeError, ValueError) as exc:
            self._failure(str(exc))

    def _commit(self, serial: int, rect: PhysicalRect) -> None:
        if self._phase != "settling" or serial != self._serial:
            return
        try:
            if native.list_monitors() != self._monitors:
                self._layout_changed()
                return
            if any(native.window_visible(int(w.winId())) for w in self._windows):
                raise OSError("选择遮罩仍可见，已取消本次截图")
            native.flush_compositor()
        except (OSError, RuntimeError, ValueError) as exc:
            self._failure(str(exc))
            return
        self._dispose()
        self.selected.emit(rect)

    def _hide(self, *, restore: bool) -> None:
        self._escape_timer.stop()
        grabbed = QWidget.mouseGrabber()
        if grabbed is not None and grabbed in self._windows:
            grabbed.releaseMouse()
        key_grab = QWidget.keyboardGrabber()
        if key_grab is not None and key_grab in self._windows:
            key_grab.releaseKeyboard()
        ids = {int(w.winId()) for w in self._windows}
        owned_focus = restore and native.foreground_window() in ids
        for window in self._windows:
            window.hide()
        if owned_focus and native.foreground_window() in ids | {0}:
            native.try_activate(self._previous_hwnd)

    def _dispose(self) -> None:
        self._phase = "idle"
        self.anchor = self.tip = None
        for screen in self._screens:
            try:
                screen.geometryChanged.disconnect(self._layout_changed)
                screen.logicalDotsPerInchChanged.disconnect(self._layout_changed)
            except (RuntimeError, TypeError):
                pass  # Qt can destroy a removed QScreen before sending the notification.
        self._screens.clear()
        for window in self._windows:
            window.deleteLater()
        self._windows.clear()

    def _failure(self, reason: str) -> None:
        self._hide(restore=True)
        self._dispose()
        self.failed.emit(reason)

    def _poll_escape(self) -> None:
        # Windows may refuse activation of every overlay. The monitor-specific
        # windows still cover the desktop and Esc must work before a mouse click.
        if self._phase == "choosing" and native.escape_pressed():
            self.cancel()

    def _layout_changed(self, *_: object) -> None:
        if self.active:
            self._hide(restore=False)
            self._dispose()
            self.cancelled.emit()

    def cancel(self) -> None:
        if self.active:
            self._hide(restore=True)
            self._dispose()
            self.cancelled.emit()
