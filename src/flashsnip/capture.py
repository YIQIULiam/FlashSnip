"""Copy the selected physical pixels to an opaque, Qt-owned image in memory."""

from mss import MSS
from PyQt6.QtGui import QImage

from .native_display import PhysicalRect


def grab_region(rect: PhysicalRect) -> QImage:
    if rect.width < 1 or rect.height < 1:
        raise ValueError("选区为空。")
    with MSS() as grabber:
        shot = grabber.grab(rect.as_mss())
        if (shot.width, shot.height) != (rect.width, rect.height):
            raise RuntimeError("显示器布局已变化，请重新框选。")
        # GDI supplies BGRX. Its fourth byte is padding, not an alpha channel.
        source = QImage(
            shot.raw,
            shot.width,
            shot.height,
            shot.width * 4,
            QImage.Format.Format_RGB32,
        )
        image: QImage = source.convertToFormat(QImage.Format.Format_RGB888)
    if image.isNull():
        raise MemoryError("创建截图所需的内存不足。")
    return image
