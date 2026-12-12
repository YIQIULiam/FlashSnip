"""System tray UI. No main window or on-disk screenshots."""

from __future__ import annotations

import sys

from PyQt6.QtCore import QRectF, Qt
from PyQt6.QtGui import QAction, QColor, QGuiApplication, QIcon, QPainter, QPen, QPixmap
from PyQt6.QtWidgets import QApplication, QMenu, QSystemTrayIcon

from .clipboard import ClipboardManager
from .controller import Controller
from .overlay import SelectionOverlay
from .shortcuts import Shortcuts


def _icon(paused: bool) -> QIcon:
    pixmap = QPixmap(64, 64)
    pixmap.fill(Qt.GlobalColor.transparent)
    painter = QPainter(pixmap)
    try:
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor("#56606b" if paused else "#067e81"))
        painter.drawRoundedRect(QRectF(2, 2, 60, 60), 14, 14)
        painter.setPen(
            QPen(QColor("white"), 5, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap)
        )
        if paused:
            painter.drawLine(24, 20, 24, 44)
            painter.drawLine(40, 20, 40, 44)
        else:
            for x, y, dx, dy in (
                (17, 18, 9, 9),
                (47, 18, -9, 9),
                (17, 46, 9, -9),
                (47, 46, -9, -9),
            ):
                painter.drawLine(x, y, x + dx, y)
                painter.drawLine(x, y, x, y + dy)
    finally:
        painter.end()
    return QIcon(pixmap)


def run_tray() -> int:
    QGuiApplication.setHighDpiScaleFactorRoundingPolicy(
        Qt.HighDpiScaleFactorRoundingPolicy.PassThrough
    )
    app = QApplication(sys.argv)
    app.setApplicationName("FlashSnip")
    app.setQuitOnLastWindowClosed(False)
    if not QSystemTrayIcon.isSystemTrayAvailable():
        raise RuntimeError("当前桌面无法使用系统托盘。")

    keys = Shortcuts()
    controller = Controller(keys, SelectionOverlay(), ClipboardManager())
    tray = QSystemTrayIcon()
    icons = {False: _icon(False), True: _icon(True)}
    menu = QMenu()
    toggle = QAction("暂停监听", menu)
    toggle.triggered.connect(controller.toggle_pause)
    menu.addAction(toggle)
    menu.addSeparator()
    quit_action = QAction("退出", menu)
    quit_action.triggered.connect(app.quit)
    menu.addAction(quit_action)
    tray.setContextMenu(menu)

    def refresh() -> None:
        tray.setIcon(icons[controller.paused])
        tray.setToolTip("FlashSnip · " + controller.status)
        toggle.setText("恢复监听" if controller.paused else "暂停监听")

    def warn(message: str) -> None:
        tray.setToolTip("FlashSnip · " + message)
        tray.showMessage(
            "FlashSnip", message, QSystemTrayIcon.MessageIcon.Warning, 4000
        )

    controller.changed.connect(refresh)
    controller.warning.connect(warn)
    app.aboutToQuit.connect(controller.shutdown)
    refresh()
    tray.show()
    try:
        keys.start()
        return app.exec()
    finally:
        controller.shutdown()
        tray.hide()
