"""Initialize Windows DPI awareness before importing Qt, mss or pynput."""

from __future__ import annotations

import sys


def _error(message: str) -> None:
    if sys.stderr is not None:
        print(f"FlashSnip · {message}", file=sys.stderr)
    elif sys.platform == "win32":
        import ctypes

        ctypes.windll.user32.MessageBoxW(None, message, "FlashSnip", 0x10)


def main() -> int:
    if sys.platform != "win32":
        _error("需要 Windows 10 或 Windows 11 桌面环境。")
        return 1
    try:
        from .native_display import enable_per_monitor_v2

        enable_per_monitor_v2()
        import win32api
        import win32event
        import winerror

        handle = win32event.CreateMutex(None, False, r"Local\FlashSnip.SingleInstance.1")
        try:
            if win32api.GetLastError() == winerror.ERROR_ALREADY_EXISTS:
                return 0
            from .tray import run_tray

            return run_tray()
        finally:
            handle.Close()
    except Exception as exc:  # noqa: BLE001 - GUI entry point is the final error boundary.
        # pythonw has no terminal. Surface startup errors, including pywintypes.error.
        _error(str(exc))
        return 1
