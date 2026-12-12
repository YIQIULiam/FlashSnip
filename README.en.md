# FlashSnip

[![CI](https://github.com/YIQIULiam/FlashSnip/actions/workflows/ci.yml/badge.svg)](https://github.com/YIQIULiam/FlashSnip/actions/workflows/ci.yml)
[![Release](https://img.shields.io/github/v/release/YIQIULiam/FlashSnip?color=067e81)](https://github.com/YIQIULiam/FlashSnip/releases)
[![License: GPL-3.0](https://img.shields.io/badge/License-GPL_3.0-slate.svg)](LICENSE)
[![Platform: Windows 10/11](https://img.shields.io/badge/Platform-Windows_10%2F11-0078d4)](https://github.com/YIQIULiam/FlashSnip/releases)

[简体中文](README.md) | English

FlashSnip is a lightweight Windows system-tray region screenshot tool built for ephemeral sharing. Press **Ctrl+Shift+A** to drag-select any region across your monitors; releasing the mouse copies the image straight into the Windows clipboard. Once you paste it in your target app via **Ctrl+V** or **Shift+Insert**, FlashSnip automatically clears **that specific capture** from the clipboard ~400 ms later. Images stay purely in memory—zero screenshot files are ever written to disk.

![FlashSnip selection overlay, physical-pixel HUD, and tray menu preview](docs/capture.png)

## Getting Started

**Option 1 — Standalone Single-File EXE (Recommended)**

Download **`FlashSnip.exe`** (or `FlashSnip-v*-windows-x64.zip`) from [**GitHub Releases**](https://github.com/YIQIULiam/FlashSnip/releases) and double-click to launch. Once the cyan viewfinder icon appears in the Windows notification area, press **Ctrl+Shift+A** anywhere to snip. No Python installation required.

**Option 2 — Run from Source**

Requires Windows 10 or Windows 11 with Per-Monitor DPI Awareness V2 and Python 3.10+ (Python 3.12 shown below):

```powershell
py -3.12 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\pythonw.exe .\run.py
```

Launching a second copy in the same Windows user session exits silently so only one tray instance stays active. To inspect startup logs in a console, run `.\.venv\Scripts\python.exe .\run.py`.

## Controls

| Action | Shortcut / Menu |
| --- | --- |
| **Start selection** | Press **Ctrl+Shift+A**. A translucent dim overlay and crosshair cursor appear across all monitors. |
| **Capture to clipboard** | Left-drag across one or multiple monitors (live physical pixel dimensions appear beside the cursor), then release. |
| **Cancel selection** | Press **Esc**, right-click, or single-click without dragging. |
| **Paste & auto-clear** | Press **Ctrl+V** or **Shift+Insert** in the target app (~400 ms grace window before scrub). |
| **Pause / Resume** | Right-click the tray icon and toggle **暂停监听 / 恢复监听** (tray icon turns gray while paused). |
| **Quit** | Right-click the tray icon and choose **退出** (releases hooks and cancels any pending clear timer). |

## Auto-Clear Scope & Safety Guarantees

- **Timer starts on paste shortcut:** The ~400 ms countdown begins when **Ctrl+V** or **Shift+Insert** is pressed, giving the receiving app time to read the DIB bitmap. Context-menu pastes, toolbar buttons, or custom paste bindings do not trigger the timer; pressing Ctrl+V in a plain-text field still triggers the countdown.
- **Newer clipboard content is never overwritten:** Every capture is tagged with an unguessable per-capture marker. Before clearing, FlashSnip acquires the Windows clipboard lock and verifies the clipboard sequence number, owner process, and custom marker—if you copied text, files, or another image in the meantime, the scrub aborts safely.
- **Excluded from Windows Clipboard History & Cloud Sync:** Captures are published with Windows clipboard flags that exclude them from `Win+V` history and cloud clipboard sync ([Microsoft clipboard formats](https://learn.microsoft.com/en-us/windows/win32/dataxchg/clipboard-formats#cloud-clipboard-and-clipboard-history-formats)). Third-party clipboard managers may still record entries independently.

## Architecture Highlights

- **Per-Monitor DPI V2 physical coordinates:** DPI awareness is initialized before importing Qt, `mss`, or `pynput`. Each monitor gets its own frameless shade window while selection geometry is tracked in native Windows physical pixels (including negative coordinates left/above the primary monitor).
- **Compositor-clean capture:** Overlays hide and wait for the desktop compositor before `mss` reads pixels into an in-memory `QImage` / verified DIB bitmap.
- **Minimal hook footprint:** `pynput` callbacks signal the Qt GUI thread asynchronously without intercepting keystrokes or logging typed text; the paste listener is active only while an unpasted FlashSnip capture is waiting.

## Building a Single-File EXE Locally

```powershell
.\.venv\Scripts\python.exe -m pip install "PyInstaller>=6,<7"
$savedPath = $env:Path
try {
    $env:Path = "$PWD\.venv\Scripts;$env:SystemRoot\System32;$env:SystemRoot"
    .\.venv\Scripts\python.exe -m PyInstaller --onefile --windowed --name FlashSnip --paths src --manifest windows.manifest --hidden-import pynput.keyboard._win32 --hidden-import pynput.mouse._win32 --hidden-import pynput._util.win32 --hidden-import mss.windows --workpath build\windows-native run.py
} finally {
    $env:Path = $savedPath
}
```

## Running Tests

```powershell
.\.venv\Scripts\python.exe -m pip install pytest
.\.venv\Scripts\python.exe -m pytest -q
```

Tests cover multi-monitor negative-coordinate selections, cancellations, pixel integrity, repeated hotkey invocations, and clipboard sequence race conditions when newer content replaces a capture.

## License

FlashSnip is licensed under the GNU General Public License v3.0 (`GPL-3.0-only`), matching the open-source license of [PyQt6](https://www.riverbankcomputing.com/software/pyqt/intro). See [LICENSE](LICENSE).
