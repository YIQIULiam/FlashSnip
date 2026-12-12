"""Publish Qt images and clear only the verified Windows clipboard generation."""

from __future__ import annotations

import ctypes
import os
import sys
from collections.abc import Callable, Iterator
from contextlib import AbstractContextManager, contextmanager
from ctypes import wintypes
from dataclasses import dataclass
from time import monotonic_ns
from typing import Literal, Protocol
from uuid import uuid4

from PyQt6.QtCore import (
    QByteArray,
    QMimeData,
    QObject,
    Qt,
    QThread,
    QTimer,
    pyqtSignal,
    pyqtSlot,
)
from PyQt6.QtGui import QGuiApplication, QImage

if sys.platform == "win32":
    import pywintypes
    import win32clipboard
    import win32process

    _ERRORS = (OSError, RuntimeError, pywintypes.error, pywintypes.com_error)
else:
    _ERRORS = (OSError, RuntimeError)


_MARKER = "FlashSnip.CaptureToken.v1"
_OPT_OUT = (
    "ExcludeClipboardContentFromMonitorProcessing",
    "CanIncludeInClipboardHistory",
    "CanUploadToCloudClipboard",
)
_PASTE_MS = 400
_RETRY_MS = 50
_RETRIES = 3


def _image_mime(image: QImage, marker: bytes) -> QMimeData:
    mime = QMimeData()
    # Qt's Windows image converter offers CF_DIB (and CF_DIBV5 for alpha).
    mime.setImageData(image)
    for name, value in [(_MARKER, marker), *((name, bytes(4)) for name in _OPT_OUT)]:
        mime.setData(f'application/x-qt-windows-mime;value="{name}"', QByteArray(value))
    return mime


class _Busy(OSError):
    """The Windows clipboard could not be opened during this attempt."""


class _Port(Protocol):
    def opened(self) -> AbstractContextManager[None]: ...
    def sequence(self) -> int: ...
    def write(self, image: QImage, marker: bytes) -> bool: ...
    def qt_owns(self) -> bool: ...
    def matches(self, marker: bytes, known_sequence: int | None = None) -> bool: ...
    def render_common_formats(self) -> None: ...
    def empty(self) -> None: ...
    def listen(self, callback: Callable[[], None]) -> None: ...


class _Windows:
    def __init__(self) -> None:
        if sys.platform != "win32":
            raise OSError("截图剪贴板需要 Windows")
        application: QGuiApplication | None = QGuiApplication.instance()
        if application is None:
            raise RuntimeError("请先创建 Qt 应用")
        if not isinstance(application, QGuiApplication):
            raise TypeError("剪贴板需要 Qt GUI 应用")
        if QThread.currentThread() != application.thread():
            raise RuntimeError("请在 Qt 界面线程初始化剪贴板")
        qt = QGuiApplication.clipboard()
        if qt is None:
            raise OSError("Qt 剪贴板不可用")
        self.qt = qt
        self.marker_format = win32clipboard.RegisterClipboardFormat(_MARKER)
        self._get_owner = ctypes.WinDLL("user32", use_last_error=True).GetClipboardOwner
        self._get_owner.argtypes = []
        self._get_owner.restype = wintypes.HWND
        self._optional_formats = (
            win32clipboard.CF_BITMAP,
            win32clipboard.CF_DIBV5,
            *(
                win32clipboard.RegisterClipboardFormat(name)
                for name in ("image/png", "PNG", *_OPT_OUT)
            ),
        )

    @contextmanager
    def opened(self) -> Iterator[None]:
        try:
            win32clipboard.OpenClipboard()
        except pywintypes.error as exc:
            raise _Busy from exc
        try:
            yield
        finally:
            win32clipboard.CloseClipboard()

    def sequence(self) -> int:
        return int(win32clipboard.GetClipboardSequenceNumber()) & 0xFFFFFFFF

    def write(self, image: QImage, marker: bytes) -> bool:
        self.qt.setMimeData(_image_mime(image, marker))
        return self.qt_owns()

    def qt_owns(self) -> bool:
        return self.qt.ownsClipboard()

    def matches(self, marker: bytes, known_sequence: int | None = None) -> bool:
        # An unowned clipboard can retain rendered data after the OLE window
        # gives up ownership. Accept it only with *unbroken* proven sequence.
        ctypes.set_last_error(0)
        owner = self._get_owner()
        if not owner and (error := ctypes.get_last_error()):
            raise ctypes.WinError(error)
        if owner and win32process.GetWindowThreadProcessId(owner)[1] != os.getpid():
            return False
        if not owner and (not known_sequence or self.sequence() != known_sequence):
            return False
        if not win32clipboard.IsClipboardFormatAvailable(self.marker_format):
            return False
        token = win32clipboard.GetClipboardData(self.marker_format)
        # GlobalSize may include zero-filled allocator padding.
        return (
            isinstance(token, bytes)
            and token.startswith(marker)
            and not any(token[len(marker) :])
            and (bool(owner) or self.sequence() == known_sequence)
        )

    def render_common_formats(self) -> None:
        if not win32clipboard.IsClipboardFormatAvailable(win32clipboard.CF_DIB):
            raise OSError("剪贴板没有可粘贴的 DIB 图像")
        # Retrieve the handle without copying the bitmap into Python memory.
        if not win32clipboard.GetClipboardDataHandle(win32clipboard.CF_DIB):
            raise OSError("无法读取截图的 DIB 数据")
        # Flush only the common representations. OleFlushClipboard would encode
        # every installed Qt image writer. Reading another delayed format later
        # may change the serial; in that case the original receipt is retired.
        for fmt in self._optional_formats:
            if win32clipboard.IsClipboardFormatAvailable(fmt):
                try:
                    win32clipboard.GetClipboardDataHandle(fmt)
                except pywintypes.error:
                    continue  # A synthesized format may be unavailable to render.

    def empty(self) -> None:
        win32clipboard.EmptyClipboard()

    def listen(self, callback: Callable[[], None]) -> None:
        self.qt.dataChanged.connect(callback, Qt.ConnectionType.QueuedConnection)


@dataclass
class _Publication:
    image: QImage
    marker: bytes
    previous_sequence: int
    phase: Literal["write", "verify"] = "write"


@dataclass(frozen=True)
class _Receipt:
    marker: bytes
    sequence: int


class ClipboardManager(QObject):
    """GUI-thread coordinator. A generation is announced only after publication."""

    tracking = pyqtSignal(int, arguments=["generation"])
    armed = pyqtSignal(int, arguments=["generation"])
    disarmed = pyqtSignal(int, arguments=["generation"])
    cleared = pyqtSignal(int, arguments=["generation"])
    error = pyqtSignal(str, arguments=["message"])

    def __init__(
        self, parent: QObject | None = None, *, backend: _Port | None = None
    ) -> None:
        super().__init__()
        if parent is not None:
            QObject.setParent(self, parent)
        self._port = backend if backend is not None else _Windows()
        self._generation = 0
        self._pending: _Publication | None = None
        self._receipt: _Receipt | None = None
        self._tracking = False
        self._paste_deadline_ns: int | None = None
        self._timer: QTimer | None = None
        self._closed = False
        self._port.listen(self._changed)

    def _require_gui_thread(self) -> None:
        if QThread.currentThread() != self.thread():
            raise RuntimeError("剪贴板操作需要在 Qt 界面线程执行")

    def _cancel(self) -> None:
        if self._timer is not None:
            self._timer.stop()
            self._timer.deleteLater()
            self._timer = None
        self._pending = None
        self._receipt = None
        self._paste_deadline_ns = None
        if self._tracking:
            self._tracking = False
            self.disarmed.emit(self._generation)

    def _after(self, duration: int, callback: Callable[[], None]) -> None:
        timer = QTimer(self)
        timer.setSingleShot(True)
        timer.setTimerType(Qt.TimerType.PreciseTimer)
        generation = self._generation

        def dispatch() -> None:
            if (
                self._timer is timer
                and self._generation == generation
                and not self._closed
            ):
                self._timer = None
                timer.deleteLater()
                callback()

        timer.timeout.connect(dispatch)
        self._timer = timer
        timer.start(duration)

    def _retry(self, attempt: int, operation: Callable[[int], None]) -> None:
        if attempt < _RETRIES:
            self._after(_RETRY_MS, lambda: operation(attempt + 1))
        else:
            self._cancel()
            self.error.emit("剪贴板正在使用，操作已停止")

    @pyqtSlot(QImage)
    def publish(self, image: QImage) -> None:
        self._require_gui_thread()
        if self._closed or image.isNull():
            return
        self._cancel()
        self._generation += 1
        try:
            sequence = self._port.sequence()
        except _ERRORS:
            sequence = 0
        if not sequence:
            self.error.emit("无法验证剪贴板序列号")
            return
        self._pending = _Publication(QImage(image), uuid4().bytes, sequence)
        self._publish_attempt(0)

    def _publish_attempt(self, attempt: int) -> None:
        job = self._pending
        if job is None:
            return
        try:
            if job.phase == "write":
                # Avoid invoking Qt's own synchronous OLE retries on a clipboard
                # already known to be busy. Qt opens the clipboard itself.
                with self._port.opened():
                    if self._port.sequence() != job.previous_sequence:
                        self._cancel()
                        return
                if not self._port.write(job.image, job.marker):
                    if self._port.sequence() == job.previous_sequence:
                        raise _Busy
                    self._cancel()
                    return
                job.phase = "verify"
                self._tracking = True
                self.tracking.emit(self._generation)
                if self._pending is not job:
                    return
            if not self._port.qt_owns():
                self._cancel()
                return
            with self._port.opened():
                if not self._port.matches(job.marker):
                    self._cancel()
                    return
                self._port.render_common_formats()
                sequence = self._port.sequence()
                if not sequence:
                    raise OSError("无法验证剪贴板序列号")
                receipt = _Receipt(job.marker, sequence)
            if self._pending is not job or self._closed:
                return
            self._pending = None
            self._receipt = receipt
            self.armed.emit(self._generation)
            self._schedule_clear()
        except _Busy:
            self._retry(attempt, self._publish_attempt)
        except _ERRORS:
            self._cancel()
            self.error.emit("无法写入或验证截图剪贴板")

    @pyqtSlot()
    def _changed(self) -> None:
        if self._receipt is not None:
            try:
                if self._port.sequence() == self._receipt.sequence:
                    return
            except _ERRORS:
                pass
            self._cancel()

    @pyqtSlot(int)
    def note_paste(self, generation: int) -> None:
        self._require_gui_thread()
        if (
            generation != self._generation
            or not self._tracking
            or self._paste_deadline_ns is not None
        ):
            return
        self._paste_deadline_ns = monotonic_ns() + _PASTE_MS * 1_000_000
        self._changed()
        self._schedule_clear()

    def _schedule_clear(self) -> None:
        if (
            self._paste_deadline_ns is not None
            and self._receipt is not None
            and self._timer is None
        ):
            remaining = max(0, self._paste_deadline_ns - monotonic_ns())
            if remaining:
                self._after((remaining + 999_999) // 1_000_000, self._schedule_clear)
            else:
                self._clear_attempt(0)

    def _clear_attempt(self, attempt: int) -> None:
        receipt = self._receipt
        if receipt is None:
            return
        try:
            with self._port.opened():
                # Both comparisons are inside the same OS lock as EmptyClipboard.
                # Reading a delayed format can itself change the sequence.
                safe = (
                    self._port.sequence() == receipt.sequence
                    and self._port.matches(receipt.marker, receipt.sequence)
                    and self._port.sequence() == receipt.sequence
                    and self._receipt is receipt
                )
                if safe:
                    self._port.empty()
            generation = self._generation
            self._cancel()
            if safe:
                self.cleared.emit(generation)
        except _Busy:
            self._retry(attempt, self._clear_attempt)
        except _ERRORS:
            self._cancel()
            self.error.emit("未能清理截图剪贴板")

    @pyqtSlot()
    def close(self) -> None:
        self._require_gui_thread()
        self._closed = True
        self._cancel()
