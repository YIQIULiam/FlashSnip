"""Qt timer and clipboard transaction tests, with no access to the system clipboard."""

from __future__ import annotations

from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from time import monotonic_ns

import pytest
from PyQt6.QtCore import Qt
from PyQt6.QtGui import QImage
from PyQt6.QtTest import QSignalSpy
from PyQt6.QtWidgets import QApplication

from flashsnip import clipboard
from flashsnip.clipboard import ClipboardManager, _Busy, _image_mime


@pytest.fixture(scope="module")
def gui() -> QApplication:
    instance: QApplication | None = QApplication.instance()
    if instance is None:
        instance = QApplication(["flashsnip-test", "-platform", "offscreen"])
    assert isinstance(instance, QApplication)
    return instance


class MemoryClipboard:
    def __init__(self) -> None:
        self.serial = 10
        self.marker = b""
        self.our_process: bool | None = False
        self.ole_owner = False
        self.locked = False
        self.busy = 0
        self.busy_after_write = 0
        self.opens = 0
        self.writes = 0
        self.empties = 0
        self.materialized = False
        self.render_during_match = False
        self.changed: Callable[[], None] = lambda: None

    @contextmanager
    def opened(self) -> Iterator[None]:
        self.opens += 1
        if self.busy:
            self.busy -= 1
            raise _Busy
        assert not self.locked
        self.locked = True
        try:
            yield
        finally:
            self.locked = False

    def sequence(self) -> int:
        return self.serial

    def write(self, image: QImage, marker: bytes) -> bool:
        assert not self.locked and not image.isNull()
        self.writes += 1
        self.serial += 1
        self.marker = marker
        self.our_process = self.ole_owner = True
        self.materialized = False
        self.busy = self.busy_after_write
        return True

    def qt_owns(self) -> bool:
        return self.ole_owner

    def matches(self, marker: bytes, known_sequence: int | None = None) -> bool:
        assert self.locked
        if self.render_during_match:
            self.serial += 1
        same_owner = self.our_process is True or (
            self.our_process is None and self.serial == known_sequence
        )
        return same_owner and self.marker == marker

    def render_common_formats(self) -> None:
        assert self.ole_owner and self.locked
        self.serial += 1
        self.materialized = True

    def empty(self) -> None:
        assert self.locked and self.our_process is not False
        self.serial += 1
        self.empties += 1
        self.marker = b""
        self.our_process = self.ole_owner = False

    def listen(self, callback: Callable[[], None]) -> None:
        self.changed = callback

    def replace(self, *, notify: bool) -> None:
        self.serial += 1
        self.our_process = self.ole_owner = False
        self.marker = b"other content"
        if notify:
            self.changed()


@dataclass
class Session:
    port: MemoryClipboard
    manager: ClipboardManager
    image: QImage
    armed: list[int] = field(default_factory=list)
    disarmed: list[int] = field(default_factory=list)
    cleared: list[int] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)
    tracked: list[int] = field(default_factory=list)
    now_ns: int = 0

    def fire(self, expected_delay: int) -> None:
        """Advance a single real Qt timer deterministically."""
        timer = self.manager._timer
        assert timer is not None and timer.isActive() and timer.isSingleShot()
        assert timer.interval() == expected_delay
        assert timer.timerType() == Qt.TimerType.PreciseTimer
        self.now_ns += expected_delay * 1_000_000
        timer.stop()
        timer.timeout.emit()


@pytest.fixture
def session(gui: QApplication, monkeypatch: pytest.MonkeyPatch) -> Iterator[Session]:
    port = MemoryClipboard()
    manager = ClipboardManager(backend=port)
    image = QImage(6, 3, QImage.Format.Format_RGB32)
    image.fill(Qt.GlobalColor.green)
    state = Session(port, manager, image)
    monkeypatch.setattr(clipboard, "monotonic_ns", lambda: state.now_ns)
    manager.tracking.connect(state.tracked.append)
    manager.armed.connect(state.armed.append)
    manager.disarmed.connect(state.disarmed.append)
    manager.cleared.connect(state.cleared.append)
    manager.error.connect(state.errors.append)
    yield state
    manager.close()


def test_qt_payload_has_image_marker_and_windows_history_opt_out(
    session: Session,
) -> None:
    marker = b"unique test token"
    mime = _image_mime(session.image, marker)
    assert mime.hasImage() and mime.imageData() == session.image
    for name, data in (
        ("FlashSnip.CaptureToken.v1", marker),
        ("ExcludeClipboardContentFromMonitorProcessing", bytes(4)),
        ("CanIncludeInClipboardHistory", bytes(4)),
        ("CanUploadToCloudClipboard", bytes(4)),
    ):
        assert bytes(mime.data(f'application/x-qt-windows-mime;value="{name}"')) == data


def test_paste_clears_verified_image_once_after_400ms(session: Session) -> None:
    s = session
    s.manager.publish(s.image)
    assert s.port.materialized and s.armed == [1]
    s.port.changed()  # Queued notification from our own completed publication.
    s.manager.note_paste(1)
    timer = s.manager._timer
    s.manager.note_paste(1)
    assert s.manager._timer is timer and s.port.empties == 0
    s.fire(400)
    assert s.port.empties == 1 and s.cleared == s.disarmed == [1]
    s.manager.note_paste(1)
    assert s.manager._timer is None


def test_paste_during_verification_retry_keeps_original_deadline(
    session: Session,
) -> None:
    s = session
    s.port.busy_after_write = 1
    s.manager.publish(s.image)
    assert s.tracked == [1] and not s.armed
    s.manager.note_paste(1)
    s.fire(50)
    assert s.armed == [1] and s.port.empties == 0
    s.fire(350)
    assert s.cleared == [1]


@pytest.mark.parametrize("serial_changes", [False, True])
def test_unowned_data_requires_unbroken_proven_sequence(
    session: Session, serial_changes: bool
) -> None:
    s = session
    s.manager.publish(s.image)
    s.port.our_process = None
    if serial_changes:
        s.port.serial += 1
    s.manager.note_paste(1)
    if serial_changes:
        assert s.disarmed == [1] and s.manager._timer is None and s.port.empties == 0
    else:
        assert s.armed == [1]
        s.fire(400)
        assert s.cleared == [1]


@pytest.mark.parametrize("notify", [True, False])
def test_new_clipboard_after_paste_survives_even_without_change_event(
    session: Session,
    notify: bool,
) -> None:
    s = session
    s.manager.publish(s.image)
    s.manager.note_paste(1)
    s.port.replace(notify=notify)
    if not notify:
        s.fire(400)
    assert s.port.empties == 0 and s.disarmed == [1] and s.manager._timer is None


@pytest.mark.parametrize("change", ["marker", "owner", "during_read"])
def test_sequence_and_token_and_final_locked_recheck(
    session: Session, change: str
) -> None:
    s = session
    s.manager.publish(s.image)
    s.manager.note_paste(1)
    if change == "marker":
        s.port.marker = b"unrelated"
    elif change == "owner":
        s.port.our_process = False
    else:
        s.port.render_during_match = True
    s.fire(400)
    assert s.port.empties == 0 and s.cleared == [] and s.disarmed == [1]


def test_partial_publication_retries_without_replacing_other_clipboards(
    session: Session,
) -> None:
    s = session
    s.port.busy_after_write = 1
    s.manager.publish(s.image)
    assert s.armed == [] and s.port.writes == 1
    s.fire(50)
    assert s.armed == [1] and s.port.writes == 1
    s.port.busy = 1
    s.manager.publish(s.image)
    s.port.replace(notify=False)
    s.fire(50)
    assert s.port.writes == 1 and s.port.marker == b"other content"
    assert s.disarmed == [1] and s.armed == [1]


def test_early_gesture_and_foreign_write_while_verification_waits(
    session: Session,
) -> None:
    s = session
    s.port.busy_after_write = 1
    s.manager.publish(s.image)
    s.manager.note_paste(1)
    s.port.replace(notify=True)
    s.fire(50)
    assert s.armed == [] and s.disarmed == [1]
    assert s.port.writes == 1 and s.port.empties == 0 and s.manager._timer is None


def test_real_qt_event_loop_waits_for_paste_deadline(
    session: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    s = session
    monkeypatch.setattr(clipboard, "monotonic_ns", monotonic_ns)
    cleared = QSignalSpy(s.manager.cleared)
    times: list[int] = []
    s.manager.cleared.connect(lambda generation: times.append(monotonic_ns()))
    s.manager.publish(s.image)
    start = monotonic_ns()
    s.manager.note_paste(1)
    assert s.port.empties == 0
    assert cleared.wait(3000)
    assert times[0] - start >= 400_000_000
    assert s.cleared == s.disarmed == [1] and s.manager._timer is None


@pytest.mark.parametrize("locked_attempts,cleared", [(3, True), (4, False)])
def test_clear_retries_three_times_and_stops(
    session: Session, locked_attempts: int, cleared: bool
) -> None:
    s = session
    s.manager.publish(s.image)
    s.manager.note_paste(1)
    s.port.busy = locked_attempts
    before = s.port.opens
    s.fire(400)
    for _ in range(3):
        s.fire(50)
    assert s.port.opens - before == 4 and bool(s.cleared) is cleared
    assert bool(s.errors) is not cleared and s.manager._timer is None


def test_new_capture_and_close_invalidate_old_timers(session: Session) -> None:
    s = session
    s.manager.publish(s.image)
    first = s.port.marker
    s.manager.note_paste(1)
    previous = s.manager._timer
    assert previous is not None
    s.manager.publish(s.image)
    assert s.port.marker != first and s.armed == [1, 2]
    previous.timeout.emit()  # Simulate an already queued stale notification.
    s.manager.note_paste(1)
    assert s.manager._timer is None and s.port.empties == 0
    s.manager.note_paste(2)
    current = s.manager._timer
    assert current is not None
    s.manager.close()
    current.timeout.emit()
    assert s.port.empties == 0 and s.disarmed == [1, 2]
