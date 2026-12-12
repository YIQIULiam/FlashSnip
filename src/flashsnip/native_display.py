"""Windows physical desktop geometry. Importing this module does not initialize Qt or MSS."""

from __future__ import annotations

import ctypes
import sys
from ctypes import wintypes
from dataclasses import dataclass
from functools import lru_cache


@dataclass(frozen=True)
class PhysicalRect:
    """Absolute physical pixels, including the left/top and excluding the right/bottom."""

    left: int
    top: int
    right: int
    bottom: int

    def __post_init__(self) -> None:
        if self.right <= self.left or self.bottom <= self.top:
            raise ValueError("像素区域不能为空")

    @property
    def width(self) -> int:
        return self.right - self.left

    @property
    def height(self) -> int:
        return self.bottom - self.top

    def as_mss(self) -> dict[str, int]:
        return {
            "left": self.left,
            "top": self.top,
            "width": self.width,
            "height": self.height,
        }

    def contains(self, point: tuple[int, int]) -> bool:
        x, y = point
        return self.left <= x < self.right and self.top <= y < self.bottom

    @classmethod
    def between_pixels(
        cls, start: tuple[int, int], end: tuple[int, int]
    ) -> PhysicalRect:
        # The cursor addresses pixels, including the last pixel on the outermost screen.
        x1, y1 = start
        x2, y2 = end
        return cls(min(x1, x2), min(y1, y2), max(x1, x2) + 1, max(y1, y2) + 1)


@dataclass(frozen=True)
class Monitor:
    device: str
    bounds: PhysicalRect


class _MonitorInfoEx(ctypes.Structure):
    _fields_ = [
        ("cbSize", wintypes.DWORD),
        ("rcMonitor", wintypes.RECT),
        ("rcWork", wintypes.RECT),
        ("dwFlags", wintypes.DWORD),
        ("szDevice", wintypes.WCHAR * 32),
    ]


@lru_cache(maxsize=1)
def _user32() -> ctypes.WinDLL:
    if sys.platform != "win32":
        raise OSError("此屏幕选择器需要 Windows 10 或更高版本")
    dll = ctypes.WinDLL("user32", use_last_error=True)
    ptr = ctypes.c_void_p
    hwnd = wintypes.HWND
    point = ctypes.POINTER(wintypes.POINT)
    signatures = {
        "GetPhysicalCursorPos": ([point], wintypes.BOOL),
        "GetAsyncKeyState": ([ctypes.c_int], ctypes.c_short),
        "GetMonitorInfoW": (
            [wintypes.HANDLE, ctypes.POINTER(_MonitorInfoEx)],
            wintypes.BOOL,
        ),
        "GetForegroundWindow": ([], hwnd),
        "IsWindowVisible": ([hwnd], wintypes.BOOL),
        "SetForegroundWindow": ([hwnd], wintypes.BOOL),
        "SetWindowPos": (
            [
                hwnd,
                hwnd,
                ctypes.c_int,
                ctypes.c_int,
                ctypes.c_int,
                ctypes.c_int,
                wintypes.UINT,
            ],
            wintypes.BOOL,
        ),
        "GetClientRect": ([hwnd, ctypes.POINTER(wintypes.RECT)], wintypes.BOOL),
        "ClientToScreen": ([hwnd, point], wintypes.BOOL),
        "SetProcessDpiAwarenessContext": ([ptr], wintypes.BOOL),
        "GetThreadDpiAwarenessContext": ([], ptr),
        "AreDpiAwarenessContextsEqual": ([ptr, ptr], wintypes.BOOL),
    }
    try:
        for name, (arguments, result) in signatures.items():
            function = getattr(dll, name)
            function.argtypes = arguments
            function.restype = result
    except AttributeError as exc:
        raise OSError(
            "需要支持逐显示器 DPI V2 的 Windows 10（1703 或更高版本）"
        ) from exc
    return dll


def enable_per_monitor_v2() -> None:
    """Set process-default PMv2 before Qt, MSS, HWND creation or worker startup."""
    api = _user32()
    v2 = ctypes.c_void_p(-4)  # DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2
    if api.SetProcessDpiAwarenessContext(v2):
        return
    error = ctypes.get_last_error()
    if error == 5 and api.AreDpiAwarenessContextsEqual(
        api.GetThreadDpiAwarenessContext(), v2
    ):
        return  # e.g. a packaged application whose manifest already sets PMv2
    raise OSError(error, "未能启用逐显示器 DPI V2，请在创建应用窗口前初始化")


def list_monitors() -> tuple[Monitor, ...]:
    api = _user32()
    callback_type = ctypes.WINFUNCTYPE(
        wintypes.BOOL,
        wintypes.HANDLE,
        wintypes.HDC,
        ctypes.POINTER(wintypes.RECT),
        wintypes.LPARAM,
    )
    monitors: list[Monitor] = []
    errors: list[OSError] = []

    def visit(handle: int, _hdc: int, _rect: object, _data: int) -> int:
        info = _MonitorInfoEx()
        info.cbSize = ctypes.sizeof(info)
        if not api.GetMonitorInfoW(handle, ctypes.byref(info)):
            errors.append(ctypes.WinError(ctypes.get_last_error()))
            return 0
        area = info.rcMonitor
        if area.left < area.right and area.top < area.bottom:
            bounds = PhysicalRect(area.left, area.top, area.right, area.bottom)
            monitors.append(Monitor(info.szDevice, bounds))
        return 1

    enumerate_monitors = api.EnumDisplayMonitors
    enumerate_monitors.argtypes = [
        wintypes.HDC,
        ctypes.POINTER(wintypes.RECT),
        callback_type,
        wintypes.LPARAM,
    ]
    enumerate_monitors.restype = wintypes.BOOL
    callback = callback_type(visit)
    if not enumerate_monitors(None, None, callback, 0):
        if errors:
            raise errors[0]
        raise ctypes.WinError(ctypes.get_last_error())
    if not monitors:
        raise OSError("未找到可用的显示器")
    return tuple(
        sorted(monitors, key=lambda mon: (mon.bounds.left, mon.bounds.top, mon.device))
    )


def physical_cursor() -> tuple[int, int]:
    point = wintypes.POINT()
    if not _user32().GetPhysicalCursorPos(ctypes.byref(point)):
        raise ctypes.WinError(ctypes.get_last_error())
    return point.x, point.y


def escape_pressed() -> bool:
    """Read only VK_ESCAPE while an interactive selection is visible."""
    state = _user32().GetAsyncKeyState(0x1B)
    return bool(state & 0x8001)  # currently held, or pressed since the previous poll


def _client_bounds(hwnd: int) -> PhysicalRect:
    origin = wintypes.POINT()
    client = wintypes.RECT()
    api = _user32()
    if not (
        api.GetClientRect(hwnd, ctypes.byref(client))
        and api.ClientToScreen(hwnd, ctypes.byref(origin))
    ):
        raise ctypes.WinError(ctypes.get_last_error())
    return PhysicalRect(
        origin.x, origin.y, origin.x + client.right, origin.y + client.bottom
    )


def cover_monitor(hwnd: int, bounds: PhysicalRect) -> None:
    """Place a frameless HWND in native screen pixels and verify its actual client area."""
    api = _user32()
    x, y, w, h = bounds.left, bounds.top, bounds.width, bounds.height
    for _ in range(2):
        if not api.SetWindowPos(hwnd, ctypes.c_void_p(-1), x, y, w, h, 0x0010 | 0x0200):
            raise ctypes.WinError(ctypes.get_last_error())
        actual = _client_bounds(hwnd)
        if actual == bounds:
            return
        # Some Qt/Windows combinations retain an invisible resize border.
        x += bounds.left - actual.left
        y += bounds.top - actual.top
        w += bounds.width - actual.width
        h += bounds.height - actual.height
    raise OSError("显示器布局已变化，请重新框选")


def foreground_window() -> int:
    return int(_user32().GetForegroundWindow() or 0)


def window_visible(hwnd: int) -> bool:
    return bool(_user32().IsWindowVisible(hwnd))


def try_activate(hwnd: int) -> None:
    if hwnd and window_visible(hwnd):
        _user32().SetForegroundWindow(hwnd)


def flush_compositor() -> None:
    flush = ctypes.WinDLL("dwmapi", use_last_error=True).DwmFlush
    flush.argtypes = []
    flush.restype = ctypes.c_long
    code = flush()
    if code < 0:
        raise OSError(f"等待屏幕合成失败（HRESULT 0x{code & 0xFFFFFFFF:08x}）")
