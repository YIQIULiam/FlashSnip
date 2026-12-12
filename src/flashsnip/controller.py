"""Qt main-thread orchestration for selection, publication and one-shot cleanup."""

from __future__ import annotations

from collections.abc import Callable

from mss.exception import ScreenShotError
from PyQt6.QtCore import QObject, Qt, pyqtSignal, pyqtSlot
from PyQt6.QtGui import QImage

from .capture import grab_region
from .clipboard import ClipboardManager
from .native_display import PhysicalRect
from .overlay import SelectionOverlay
from .shortcuts import Shortcuts


class Controller(QObject):
    changed = pyqtSignal(arguments=[])
    warning = pyqtSignal(str, arguments=["message"])

    def __init__(
        self,
        keys: Shortcuts,
        overlay: SelectionOverlay,
        clipboard: ClipboardManager,
        *,
        capture: Callable[[PhysicalRect], QImage] = grab_region,
    ) -> None:
        super().__init__()
        self.keys = keys
        self.overlay = overlay
        self.clipboard = clipboard
        self.capture = capture
        self.paused = False
        self.selecting = False
        self.generation: int | None = None
        self.closed = False
        # pynput callbacks run on Windows hook threads. Never call Qt widgets there.
        keys.capture_requested.connect(
            self.start_selection, Qt.ConnectionType.QueuedConnection
        )
        keys.paste_requested.connect(self.pasted, Qt.ConnectionType.QueuedConnection)
        overlay.selected.connect(self.selected)
        overlay.cancelled.connect(self.cancelled)
        overlay.failed.connect(self.selection_failed)
        clipboard.tracking.connect(self.track_paste)
        clipboard.disarmed.connect(self.disarmed)
        clipboard.error.connect(self.warning)

    @property
    def status(self) -> str:
        if self.paused:
            return "已暂停监听"
        if self.selecting:
            return "正在框选"
        if self.generation is not None:
            return "已复制，等待粘贴"
        return "就绪 · Ctrl+Shift+A 截屏"

    @pyqtSlot()
    def start_selection(self) -> None:
        if self.closed or self.paused or self.selecting:
            return
        self.selecting = True
        self.changed.emit()
        try:
            self.overlay.start()
        except (RuntimeError, OSError, ValueError) as exc:
            self.overlay.cancel()
            self.selection_failed(str(exc))

    @pyqtSlot()
    def cancelled(self) -> None:
        self.selecting = False
        self.changed.emit()

    @pyqtSlot(str)
    def selection_failed(self, message: str) -> None:
        self.cancelled()
        if not self.closed:
            self.warning.emit(f"无法完成框选 · {message}")

    @pyqtSlot(object)
    def selected(self, rect: PhysicalRect) -> None:
        if self.closed or self.paused or not self.selecting:
            return
        self.selecting = False
        self.changed.emit()
        try:
            self.clipboard.publish(self.capture(rect))
        except (ScreenShotError, OSError, ValueError, MemoryError, RuntimeError) as exc:
            self.warning.emit(f"截图复制失败 · {exc}")

    @pyqtSlot(int)
    def track_paste(self, generation: int) -> None:
        if self.closed:
            return
        self.generation = generation
        try:
            self.keys.arm(generation)
        except (OSError, RuntimeError) as exc:
            self.generation = None
            self.keys.disarm()
            self.changed.emit()
            self.warning.emit(f"截图已复制，粘贴监听启动失败 · {exc}")
            return
        self.changed.emit()

    @pyqtSlot(int)
    def disarmed(self, generation: int) -> None:
        if self.generation == generation:
            self.generation = None
            self.keys.disarm()
            self.changed.emit()

    @pyqtSlot(int)
    def pasted(self, generation: int) -> None:
        if not self.closed and not self.paused and self.generation == generation:
            self.clipboard.note_paste(generation)

    @pyqtSlot()
    def toggle_pause(self) -> None:
        if self.closed:
            return
        try:
            if self.paused:
                self.keys.resume()
                self.paused = False
            else:
                self.paused = True
                self.keys.pause()
                self.overlay.cancel()
                self.selecting = False
        except (OSError, RuntimeError) as exc:
            self.warning.emit(f"切换监听状态失败 · {exc}")
        self.changed.emit()

    @pyqtSlot()
    def shutdown(self) -> None:
        if self.closed:
            return
        self.closed = True
        self.keys.shutdown()
        self.overlay.cancel()
        self.clipboard.close()
