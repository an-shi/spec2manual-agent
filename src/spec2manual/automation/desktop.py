"""Minimal desktop executor: screenshots plus optional PyAutoGUI actions.

This is intentionally a thin extension point, not a full Windows UI automation
framework. It supports screenshot-only source/manual flows and simple coordinate
or keyboard actions when pyautogui is installed.
"""

from __future__ import annotations

import logging
import time
from pathlib import Path
from typing import Any

from spec2manual.config import AppConfig
from spec2manual.errors import StepFailed
from spec2manual.tools.screenshot.schema import header_annotations, normalize_annotations
from spec2manual.tools.screenshot.service import ScreenshotService
from spec2manual.utils import (
    atomic_write_json,
    clip_text,
    ensure_dir,
    one_line,
    render_template,
    safe_filename,
    utc_now_iso,
)
from spec2manual.workflow.models import ExecutionEvidence, OperationPath, OperationStep, StepEvidence

logger = logging.getLogger("spec2manual.automation.desktop")


class DesktopExecutor:
    def __init__(
        self,
        config: AppConfig,
        *,
        run_dir: Path,
        screenshot_service: ScreenshotService,
        interactive_takeover: bool = False,
        progress: Any = None,
    ) -> None:
        self.config = config
        self.run_dir = run_dir
        self.evidence_dir = ensure_dir(run_dir / "evidence")
        self.screenshots = screenshot_service
        self.interactive_takeover = interactive_takeover
        self.progress = progress

    def execute(self, operation: OperationPath, context: dict[str, Any], *, base_url: str = "") -> ExecutionEvidence:
        evidence = ExecutionEvidence(
            operation=operation.name,
            started_at=utc_now_iso(),
            base_url="desktop",
            warnings=[],
        )
        evidence.browser = {"engine": "desktop", "backend": "screen"}
        try:
            for index, step in enumerate(operation.steps, start=1):
                if self.progress:
                    self.progress(step, index, len(operation.steps))
                evidence.steps.append(self._run_step(step, index, context))
        finally:
            evidence.finished_at = utc_now_iso()
            atomic_write_json(self.evidence_dir / "execution.json", evidence.model_dump())
        return evidence

    def _run_step(self, step: OperationStep, index: int, ctx: dict[str, Any]) -> StepEvidence:
        started = time.monotonic()
        evidence = StepEvidence(
            index=index,
            id=step.id,
            title=step.title,
            feature=step.feature,
            action=step.action,
            started_at=utc_now_iso(),
            include_in_manual=step.include_in_manual,
            sensitive=step.sensitive,
            page_title=step.window_title or "桌面程序",
            page_text="桌面程序截图证据",
        )
        retries = max(0, step.retries if step.retries is not None else self.config.automation.step_retries)
        annotations = normalize_annotations(render_template(step.annotations, ctx))
        last_error = ""
        for attempt in range(retries + 1):
            try:
                self._perform(step, ctx)
                evidence.status = "passed"
                evidence.retries = attempt
                evidence.result_summary = step.description or "桌面操作执行成功"
                last_error = ""
                break
            except Exception as exc:
                last_error = str(exc)
                logger.warning("桌面步骤 %s 第 %s 次失败：%s", index, attempt + 1, exc)
                time.sleep(0.4)
                if attempt >= retries:
                    evidence.status = "failed"
                    evidence.error = clip_text(last_error, 1200)
        if step.sensitive:
            evidence.input_summary = "******"
        elif step.value is not None:
            evidence.input_summary = one_line(str(render_template(step.value, ctx)), 200)
        if step.capture:
            try:
                self._capture(step, index, evidence, annotations)
            except Exception as exc:
                evidence.notes.append(f"桌面截图失败：{clip_text(str(exc), 300)}")
                logger.warning("桌面截图失败：%s", exc)
        evidence.elapsed_ms = int((time.monotonic() - started) * 1000)
        atomic_write_json(
            self.evidence_dir / f"step-{index:02d}-{safe_filename(step.id, max_length=36)}.json",
            evidence.model_dump(),
        )
        return evidence

    def _perform(self, step: OperationStep, ctx: dict[str, Any]) -> None:
        action = step.action
        value = render_template(step.value, ctx) if step.value is not None else None
        if action in {"goto", "wait"}:
            time.sleep(max(0.1, (step.wait_ms or 500) / 1000))
            return
        if action == "screenshot":
            return
        if action in {"click", "fill", "select", "press", "hover", "wait_for", "assert_text", "assert_visible"}:
            raise StepFailed(
                step.id,
                f"桌面模式不支持 Web 选择器动作 {action!r}；请使用 desktop_click/desktop_type 或提供坐标。",
            )
        pyautogui = self._pyautogui()
        if action in {"desktop_click", "desktop_double_click"}:
            x, y = self._coordinates(step, ctx)
            pyautogui.click(x=x, y=y, clicks=2 if action.endswith("double_click") else 1)
        elif action == "desktop_type":
            self._type_text(str(value or ""))
        elif action == "desktop_hotkey":
            keys = step.keys or str(value or "").split("+")
            keys = [str(key).strip() for key in keys if str(key).strip()]
            if not keys:
                raise StepFailed(step.id, "desktop_hotkey 需要 keys 或 value（例如 ctrl+s）。")
            pyautogui.hotkey(*keys)
        elif action == "desktop_press":
            key = str(value or (step.keys[0] if step.keys else ""))
            if not key:
                raise StepFailed(step.id, "desktop_press 需要 value 或 keys。")
            pyautogui.press(key)
        elif action == "desktop_scroll":
            pyautogui.scroll(int(value or 500))
        else:
            raise StepFailed(step.id, f"不支持的桌面动作：{action}")
        if step.wait_ms:
            time.sleep(step.wait_ms / 1000)

    def _capture(self, step: OperationStep, index: int, evidence: StepEvidence, annotations: list[Any]) -> None:
        stem = f"step-{index:02d}-{safe_filename(step.id, max_length=36)}"
        output = self.evidence_dir / f"{stem}.png"
        payload = [item.model_dump(by_alias=True, exclude_none=True) for item in annotations]
        if not payload:
            payload = header_annotations(title=step.title, index=index, style=self.config.screenshot.style.model_dump())
        data = self.screenshots.capture_desktop(output, annotations=payload)
        evidence.screenshot = str(data.get("path") or output)
        evidence.annotated_screenshot = evidence.screenshot
        evidence.screenshot_backend = str(data.get("capturedBy", "native"))
        evidence.annotations_count = len(payload)
        evidence.notes.append("桌面截图证据；如需精确控件定位请补充操作路径坐标。")

    @staticmethod
    def _coordinates(step: OperationStep, ctx: dict[str, Any]) -> tuple[int, int]:
        if step.x is None or step.y is None:
            raise StepFailed(step.id, "desktop_click 需要显式 x/y 坐标。")
        return int(render_template(step.x, ctx)), int(render_template(step.y, ctx))

    @staticmethod
    def _pyautogui():
        try:
            import pyautogui

            return pyautogui
        except ImportError as exc:
            raise StepFailed(
                "desktop",
                "桌面键鼠动作需要安装 pyautogui：pip install -e \".[desktop]\"；纯截图路径无需安装。",
            ) from exc

    @staticmethod
    def _type_text(text: str) -> None:
        pyautogui = DesktopExecutor._pyautogui()
        try:
            import pyperclip

            pyperclip.copy(text)
            pyautogui.hotkey("ctrl", "v")
        except ImportError:
            if any(ord(ch) > 127 for ch in text):
                raise StepFailed(
                    "desktop",
                    "输入中文需要安装 pyperclip（或改用英文/剪贴板）；当前仅支持 ASCII 自动输入。",
                ) from None
            pyautogui.write(text, interval=0.03)
