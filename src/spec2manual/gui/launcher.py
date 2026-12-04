"""Choose the best available desktop shell.

Priority:
1. pywebview / WebView2 (modern HTML UI, Electron-like visuals)
2. PySide6 Widgets (optional fallback)
3. Tkinter (always available with CPython on Windows)
"""

from __future__ import annotations

import logging
import sys

logger = logging.getLogger("spec2manual.gui")


def launch(config_path: str | None = None, *, hide_console: bool = False) -> None:
    try:
        from spec2manual.gui.webui import launch as web_launch

        web_launch(config_path=config_path, hide_console=hide_console)
        return
    except Exception as exc:
        logger.warning("WebView2 桌面壳不可用，回退 PySide6：%s", exc)

    try:
        from spec2manual.gui.qt_app import launch as qt_launch

        qt_launch(config_path=config_path, hide_console=hide_console)
        return
    except Exception as exc:
        logger.warning("PySide6 桌面壳不可用，回退 Tkinter：%s", exc)

    try:
        from spec2manual.gui.app import launch as tk_launch

        tk_launch(config_path=config_path, hide_console=hide_console)
    except Exception as exc:
        print(f"无法启动桌面界面：{exc}", file=sys.stderr)
        print("请安装 pywebview（WebView2）或 PySide6-Essentials，或使用 spec2manual --help。", file=sys.stderr)


__all__ = ["launch"]
