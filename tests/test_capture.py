"""Exercise MSS-to-Qt conversion with known pixels, without capturing a desktop."""

from collections.abc import Iterator
from contextlib import contextmanager
from types import SimpleNamespace

import pytest
from PyQt6.QtGui import QColor, QImage

from flashsnip import capture
from flashsnip.native_display import PhysicalRect


def test_bgrx_becomes_an_independent_opaque_image(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    rect = PhysicalRect(-3, -50, -1, -49)
    raw = bytearray([0, 0, 255, 0, 255, 0, 0, 64])
    calls = []

    class Camera:
        def grab(self, area: dict[str, int]) -> SimpleNamespace:
            calls.append(area)
            return SimpleNamespace(width=2, height=1, raw=raw)

    @contextmanager
    def camera() -> Iterator[Camera]:
        try:
            yield Camera()
        finally:
            raw[:] = bytes(len(raw))

    monkeypatch.setattr(capture, "MSS", camera)
    image = capture.grab_region(rect)
    assert calls == [{"left": -3, "top": -50, "width": 2, "height": 1}]
    assert image.format() == QImage.Format.Format_RGB888
    assert image.size().width() == 2 and image.size().height() == 1
    assert image.pixelColor(0, 0) == QColor("red")
    assert image.pixelColor(1, 0) == QColor("blue")


def test_layout_change_aborts_before_publishing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    @contextmanager
    def camera() -> Iterator[SimpleNamespace]:
        yield SimpleNamespace(grab=lambda _: SimpleNamespace(width=5, height=1))

    monkeypatch.setattr(capture, "MSS", camera)
    with pytest.raises(RuntimeError, match="布局"):
        capture.grab_region(PhysicalRect(0, 0, 4, 1))
