"""Native desktop/window capture without external services."""

from __future__ import annotations

import ctypes
import logging
import sys
from pathlib import Path
from typing import Any

from PIL import ImageGrab

from spec2manual.errors import ToolError

logger = logging.getLogger("spec2manual.screenshot.native")


def enable_dpi_awareness() -> None:
    if sys.platform != "win32":
        return
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(2)  # per-monitor DPI aware
    except Exception:
        try:
            ctypes.windll.user32.SetProcessDPIAware()
        except Exception:
            pass


def capture_screen(
    output: Path,
    *,
    region: dict[str, float] | None = None,
    dpi_aware: bool = True,
) -> dict[str, Any]:
    if dpi_aware:
        enable_dpi_awareness()
    try:
        image = ImageGrab.grab(all_screens=True)
    except Exception as exc:
        raise ToolError(
            f"原生屏幕捕获失败：{exc}",
            hint="Linux 无桌面会话时仅支持浏览器截图；Windows/macOS 请确认已授权屏幕录制。",
        ) from exc
    if region:
        x = int(region.get("x", 0))
        y = int(region.get("y", 0))
        width = int(region.get("width", 0))
        height = int(region.get("height", 0))
        if width <= 0 or height <= 0:
            raise ToolError("region.width / region.height 必须大于 0。")
        image = image.crop((x, y, x + width, y + height))
    output.parent.mkdir(parents=True, exist_ok=True)
    image.convert("RGB").save(output, format="PNG")
    return {
        "path": str(output),
        "width": image.width,
        "height": image.height,
        "capturedBy": "native",
    }
