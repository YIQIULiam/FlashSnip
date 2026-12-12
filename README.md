# FlashSnip

[![CI](https://github.com/YIQIULiam/FlashSnip/actions/workflows/ci.yml/badge.svg)](https://github.com/YIQIULiam/FlashSnip/actions/workflows/ci.yml)
[![Release](https://img.shields.io/github/v/release/YIQIULiam/FlashSnip?color=067e81)](https://github.com/YIQIULiam/FlashSnip/releases)
[![License: GPL-3.0](https://img.shields.io/badge/License-GPL_3.0-slate.svg)](LICENSE)
[![Platform: Windows 10/11](https://img.shields.io/badge/Platform-Windows_10%2F11-0078d4)](https://github.com/YIQIULiam/FlashSnip/releases)

简体中文 | [English](README.en.md)

FlashSnip 是 Windows 桌面的托盘截图工具。按 **Ctrl+Shift+A** 框选，松开鼠标后，选区就会复制到系统剪贴板。到目标应用按 **Ctrl+V** 或 **Shift+Insert**，FlashSnip 会在约 400 毫秒后尝试清理这一次截图。程序在内存中处理图像，不生成截图文件。

![FlashSnip 框选遮罩、实时像素尺寸提示与托盘菜单示意](docs/capture.png)

## 开始使用

**方式一：下载单文件 EXE（推荐普通用户）**

前往 [**GitHub Releases**](https://github.com/YIQIULiam/FlashSnip/releases) 下载 `FlashSnip.exe`（或 `FlashSnip-v*-windows-x64.zip`），双击即可启动并驻留右下角系统托盘，无需安装 Python。

**方式二：从源码运行**

从 GitHub 下载源码并解压，或克隆仓库。在包含 `run.py` 的项目根目录打开 PowerShell。需要支持逐显示器 DPI V2 的 Windows 10 或 Windows 11 图形桌面，以及 Python 3.10 或更高版本。下面以 Python 3.12 为例。

```powershell
py -3.12 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\pythonw.exe .\run.py
```

通知区域出现青色框选图标时即可截图。若图标被折叠，点击任务栏右侧的隐藏图标箭头。同一 Windows 会话中重复启动只会保留一个实例。排查启动问题时，可运行 `.\.venv\Scripts\python.exe .\run.py`，在终端查看错误。

## 截图、粘贴与退出

| 操作 | 方式 |
| --- | --- |
| 开始框选 | 按 **Ctrl+Shift+A**。各显示器上会出现半透明遮罩和十字光标。 |
| 完成截图 | 按住鼠标左键拖动，可跨显示器选取。选区旁显示实际像素宽高。松开左键后复制。 |
| 放弃选区 | 按 **Esc** 或点击鼠标右键。单击左键而未拖动也会取消。 |
| 粘贴一次 | 在支持图片的目标应用中按 **Ctrl+V** 或 **Shift+Insert**。 |
| 暂停或恢复 | 右键托盘图标选择「暂停监听」或「恢复监听」。暂停期间图标呈灰色。 |
| 退出程序 | 右键托盘图标选择「退出」。程序释放快捷键监听并取消尚未完成的清理计时。 |

## 自动清理的范围

**计时从粘贴快捷键开始。** 目标应用有约 400 毫秒读取图像。FlashSnip 能识别按键，接收方是否成功插入图片仍由该应用决定。例如，在纯文本框中按 Ctrl+V 也会触发计时。读取特别慢的应用可能错过这次截图。右键菜单粘贴、工具栏按钮或其他组合键不会启动计时。

**新复制的内容优先。** 每张截图带有独立的随机标记。清理前，程序持有 Windows 剪贴板锁，同时检查剪贴板序列号、所有者进程及标记。若在等待期间复制了文字、文件或另一张图，旧任务会失效。遇到其他程序占用剪贴板，每隔 50 毫秒重试，最多重试三次。仍然繁忙时，程序停止本次操作并通过托盘提示。

**清理的范围是当前系统剪贴板。** 发布截图时，程序会请求 Windows 将该条目排除在剪贴板历史记录和云同步之外。第三方管理器可能自行保存内容，目标应用也可以保留已经粘贴的图片。[Windows 剪贴板格式说明](https://learn.microsoft.com/en-us/windows/win32/dataxchg/clipboard-formats#cloud-clipboard-and-clipboard-history-formats)

有些应用会请求额外的图像格式。如果 Windows 在生成该格式时更新了剪贴板序列号，FlashSnip 也会保留当前内容。这条保护与用户中途复制其他内容时相同。[Windows 剪贴板序列号](https://learn.microsoft.com/en-us/windows/win32/api/winuser/nf-winuser-getclipboardsequencenumber)

## 实现细节

- 启动时先启用逐显示器 DPI 感知 V2，再创建 Qt 应用。每块屏幕有独立遮罩，选区统一用 Windows 物理像素描述，可覆盖位于主显示器左侧或上方的负坐标。框选期间若屏幕布局发生变化，此次选择会取消。
- 松开鼠标后，程序先隐藏遮罩，等待桌面合成器刷新，再由 mss 读取该矩形。QImage 持有像素副本，Qt 和 Windows OLE 将图像发布到剪贴板，并验证可读取的 DIB 位图。
- pynput 的键盘回调通过排队的 Qt 信号通知界面线程。截图快捷键与粘贴快捷键使用独立监听器，只有存在待清理截图时才启用后者。监听不拦截原按键，也不保存输入文本。

## 打包单文件 EXE

在 Windows 的项目根目录使用前面的虚拟环境构建。下面的 PowerShell 命令包含逐显示器 DPI 清单及 pynput 动态加载的 Windows 后端。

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

上述命令临时限定打包进程的 DLL 搜索路径，完成后恢复当前终端的路径。双击生成的 `dist\FlashSnip.exe` 即可启动，启动时无需控制台窗口。更新前请先从托盘退出旧实例。[PyInstaller 命令行参数](https://pyinstaller.org/en/stable/usage.html)

## 测试

```powershell
.\.venv\Scripts\python.exe -m pip install pytest
.\.venv\Scripts\python.exe -m pytest -q
```

测试覆盖跨屏选区、取消操作、像素颜色与内存复制、快捷键重复触发，以及新内容替换截图时的清理竞态。测试以模拟事件和剪贴板后端验证行为。

## 许可证

FlashSnip 源码采用 GNU GPL 第 3 版（`GPL-3.0-only`）。PyQt6 的开源版本也采用 GPL 第 3 版。[项目许可证](LICENSE) · [Riverbank 的 PyQt 许可说明](https://www.riverbankcomputing.com/software/pyqt/intro)

## 源码目录

```text
flashsnip/
├── README.md
├── requirements.txt
├── run.py
├── windows.manifest
├── pytest.ini
├── src/
│   └── flashsnip/
│       ├── __init__.py
│       ├── main.py            # DPI 初始化和单实例入口
│       ├── tray.py            # 通知区图标和菜单
│       ├── controller.py      # 框选、复制与清理的生命周期
│       ├── shortcuts.py       # 全局截图与粘贴快捷键
│       ├── native_display.py  # Windows 物理坐标和窗口定位
│       ├── overlay.py         # 多显示器遮罩和鼠标框选
│       ├── capture.py         # 区域截屏和像素转换
│       └── clipboard.py       # 剪贴板发布、身份核验和定时清理
└── tests/
    ├── test_capture.py
    ├── test_clipboard.py
    ├── test_controller.py
    ├── test_display.py
    └── test_shortcuts.py
```
