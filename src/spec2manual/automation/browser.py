"""Playwright browser automation with retries, evidence and auto annotation."""

from __future__ import annotations

import logging
import os
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

from spec2manual.config import AppConfig
from spec2manual.errors import BrowserSetupError, StepFailed
from spec2manual.tools.screenshot.schema import (
    focus_annotations,
    header_annotations,
    normalize_annotations,
)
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

logger = logging.getLogger("spec2manual.automation")


def _configure_bundled_browser() -> None:
    if os.environ.get("PLAYWRIGHT_BROWSERS_PATH"):
        return
    if getattr(sys, "frozen", False):
        candidate = Path(sys._MEIPASS) / "ms-playwright"  # type: ignore[attr-defined]
        if candidate.exists():
            os.environ["PLAYWRIGHT_BROWSERS_PATH"] = str(candidate)


def install_chromium() -> bool:
    if getattr(sys, "frozen", False):
        return False
    logger.info("未检测到可用浏览器，开始自动下载 Playwright Chromium（首次约 1-2 分钟）…")
    try:
        result = subprocess.run(
            [sys.executable, "-m", "playwright", "install", "chromium"],
            timeout=900,
            check=False,
        )
        return result.returncode == 0
    except Exception as exc:
        logger.warning("自动安装 Chromium 失败：%s", exc)
        return False


class BrowserSession:
    def __init__(self, config: AppConfig) -> None:
        self.config = config
        self._playwright = None
        self.browser = None
        self.context = None
        self.page = None
        self.info: dict[str, Any] = {}

    def start(self) -> BrowserSession:
        _configure_bundled_browser()
        try:
            from playwright.sync_api import sync_playwright
        except ImportError as exc:
            raise BrowserSetupError("未安装 Playwright。请执行 `pip install -e .` 或 `spec2manual setup`。") from exc

        self._playwright = sync_playwright().start()
        channel_pref = self.config.automation.browser_channel.strip()
        attempts: list[dict[str, Any]] = []
        if channel_pref:
            attempts.append({"channel": channel_pref})
        else:
            attempts.append({})
            if sys.platform in {"win32", "darwin"}:
                attempts.append({"channel": "msedge"})
                attempts.append({"channel": "chrome"})
            else:
                attempts.append({"channel": "chrome"})

        last_error = ""
        for attempt in attempts + [{"__install__": True}]:
            if attempt.get("__install__"):
                if self.config.automation.auto_install_browser and install_chromium():
                    attempt = {}
                else:
                    break
            try:
                kwargs: dict[str, Any] = {"headless": self.config.automation.headless}
                if self.config.automation.slow_mo_ms:
                    kwargs["slow_mo"] = self.config.automation.slow_mo_ms
                if attempt.get("channel"):
                    kwargs["channel"] = attempt["channel"]
                logger.info(
                    "启动浏览器：%s",
                    attempt.get("channel") or "bundled chromium",
                )
                self.browser = self._playwright.chromium.launch(**kwargs)
                self.info = {
                    "engine": "chromium",
                    "channel": attempt.get("channel") or "bundled",
                    "headless": self.config.automation.headless,
                    "version": self.browser.version,
                }
                break
            except Exception as exc:
                last_error = str(exc)
                logger.debug("浏览器启动方式失败 %s：%s", attempt, clip_text(last_error, 300))
        if self.browser is None:
            raise BrowserSetupError(
                "无法启动浏览器。"
                + (f"最后错误：{clip_text(last_error, 500)}" if last_error else "")
            )

        context_kwargs: dict[str, Any] = {
            "viewport": {
                "width": self.config.automation.viewport_width,
                "height": self.config.automation.viewport_height,
            },
            "device_scale_factor": self.config.automation.device_scale_factor,
            "locale": self.config.automation.locale,
            "ignore_https_errors": True,
        }
        if self.config.automation.user_agent:
            context_kwargs["user_agent"] = self.config.automation.user_agent
        self.context = self.browser.new_context(**context_kwargs)
        self.page = self.context.new_page()
        self.page.set_default_timeout(self.config.automation.action_timeout_ms)
        self.page.set_default_navigation_timeout(self.config.automation.navigation_timeout_ms)
        return self

    def close(self) -> None:
        try:
            if self.context:
                self.context.close()
        except Exception:
            pass
        try:
            if self.browser:
                self.browser.close()
        except Exception:
            pass
        try:
            if self._playwright:
                self._playwright.stop()
        except Exception:
            pass
        self.context = None
        self.browser = None
        self.page = None
        self._playwright = None


class PlaywrightExecutor:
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
        self._browser: BrowserSession | None = None

    def execute(self, operation: OperationPath, context: dict[str, Any], *, base_url: str) -> ExecutionEvidence:
        evidence = ExecutionEvidence(
            operation=operation.name,
            started_at=utc_now_iso(),
            base_url=base_url,
        )
        self._browser = BrowserSession(self.config).start()
        page = self._browser.page
        assert page is not None
        evidence.browser = self._browser.info
        render_ctx = {**context, "base_url": base_url}
        try:
            for index, step in enumerate(operation.steps, start=1):
                if self.progress:
                    self.progress(step, index, len(operation.steps))
                step_evidence = self._run_step(page, step, index, render_ctx)
                evidence.steps.append(step_evidence)
                if step_evidence.page_url and step_evidence.page_url not in evidence.pages_visited:
                    evidence.pages_visited.append(step_evidence.page_url)
                if (
                    step_evidence.status in {"failed", "blocked"}
                    and not self.config.automation.continue_on_error
                ):
                    evidence.warnings.append(
                        f"步骤 {index} {step.title} 失败且配置为中断执行，后续步骤未运行。"
                    )
                    break
        finally:
            try:
                self._browser.close()
            finally:
                self._browser = None
                evidence.finished_at = utc_now_iso()
                atomic_write_json(self.evidence_dir / "execution.json", evidence.model_dump())
        return evidence

    # ------------------------------------------------------------------ steps
    def _run_step(self, page: Any, step: OperationStep, index: int, ctx: dict[str, Any]) -> StepEvidence:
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
        )
        retries = self.config.automation.step_retries if step.retries is None else max(0, step.retries)
        explicit_annotations = normalize_annotations(
            render_template(step.annotations, ctx), max_count=self.config.screenshot.max_annotations
        )
        for attempt in range(retries + 1):
            evidence.retries = attempt
            try:
                self._prepare_action(page, step, ctx, evidence)
                self._perform(page, step, ctx, evidence)
                if step.wait_ms:
                    page.wait_for_timeout(step.wait_ms)
                else:
                    page.wait_for_timeout(120)
                self._settle(page, step)
                evidence.status = "passed"
                evidence.result_summary = self._result_summary(step, ctx)
                break
            except Exception as exc:
                logger.warning(
                    "步骤 %s %s 第 %s/%s 次失败：%s",
                    index,
                    step.title,
                    attempt + 1,
                    retries + 1,
                    clip_text(str(exc), 500),
                )
                if attempt < retries:
                    page.wait_for_timeout(500)
                    continue
                if step.manual_takeover or self.config.automation.manual_takeover or self._looks_like_captcha(str(exc)):
                    took_over = self._manual_takeover(page, step, str(exc))
                    evidence.status = "passed" if took_over else "blocked"
                    evidence.error = clip_text(str(exc), 1000)
                    evidence.notes.append(
                        "已转人工接管并继续截图。" if took_over else "需要人工接管（验证码/高危确认），自动流程已标记卡点。"
                    )
                elif step.optional:
                    evidence.status = "skipped"
                    evidence.error = clip_text(str(exc), 1000)
                else:
                    evidence.status = "failed"
                    evidence.error = clip_text(str(exc), 1200)
        if not evidence.page_title:
            try:
                evidence.page_url = page.url
                evidence.page_title = page.title()
            except Exception:
                pass

        should_capture = step.capture and (
            self.config.automation.screenshot_after_each_step
            or step.action in {"goto", "screenshot"}
        )
        if should_capture:
            try:
                self._capture(page, step, index, evidence, explicit_annotations, ctx)
            except Exception as exc:
                evidence.notes.append(f"截图失败：{clip_text(str(exc), 300)}")
                logger.warning("步骤 %s 截图失败：%s", step.title, exc)
        evidence.elapsed_ms = int((time.monotonic() - started) * 1000)
        atomic_write_json(self.evidence_dir / f"step-{index:02d}-{safe_filename(step.id, max_length=40)}.json", evidence.model_dump())
        return evidence

    def _prepare_action(self, page: Any, step: OperationStep, ctx: dict, evidence: StepEvidence) -> dict[str, Any] | None:
        evidence.page_url = page.url
        try:
            evidence.page_title = page.title()
        except Exception:
            evidence.page_title = ""
        selector = self._render(step.selector, ctx)
        focus_selector = self._render(step.focus_selector, ctx) or selector
        bbox = None
        if focus_selector and step.action not in {"goto", "wait", "screenshot", "assert_text"}:
            try:
                locator = page.locator(selector or focus_selector).first
                locator.scroll_into_view_if_needed(timeout=2000)
                bbox = locator.bounding_box()
            except Exception:
                bbox = None
        if step.sensitive:
            evidence.input_summary = "******"
        elif step.value is not None:
            evidence.input_summary = one_line(str(render_template(step.value, ctx)), 200)
        return bbox

    def _perform(self, page: Any, step: OperationStep, ctx: dict, evidence: StepEvidence) -> None:
        action = step.action
        selector = self._render(step.selector, ctx)
        value = render_template(step.value, ctx)
        target = page.locator(selector).first if selector else None
        if action == "goto":
            url = self._render(step.url, ctx) if step.url else ""
            if not url:
                url = ctx["base_url"]
            page.goto(url, wait_until="domcontentloaded")
        elif action == "fill":
            self._require(selector, step)
            target.fill(str(value))
        elif action == "click":
            self._require(selector, step)
            target.click()
        elif action == "select":
            self._require(selector, step)
            target.select_option(str(value))
        elif action == "press":
            self._require(selector, step)
            target.press(str(value))
        elif action == "hover":
            self._require(selector, step)
            target.hover()
        elif action == "wait_for":
            self._require(selector, step)
            target.wait_for(state="visible")
        elif action == "assert_text":
            self._require(selector, step)
            expected = self._render(step.expect or step.value or "", ctx)
            actual = target.text_content() or ""
            if str(expected) not in actual:
                raise StepFailed(step.id, f"文本断言失败：期望包含 {expected!r}，实际 {clip_text(actual, 300)!r}")
        elif action == "assert_visible":
            self._require(selector, step)
            if not target.is_visible():
                raise StepFailed(step.id, f"元素不可见：{selector}")
        elif action == "screenshot":
            return
        elif action == "scroll":
            if target:
                target.scroll_into_view_if_needed()
            else:
                page.mouse.wheel(0, int(value or 600))
        elif action == "check":
            self._require(selector, step)
            target.check()
        elif action == "uncheck":
            self._require(selector, step)
            target.uncheck()
        elif action == "upload":
            self._require(selector, step)
            target.set_input_files(str(value))
        elif action == "wait":
            page.wait_for_timeout(int(value or step.wait_ms or 500))
        elif action == "evaluate":
            if not selector:
                raise StepFailed(step.id, "evaluate 需要 selector 作为表达式。")
            page.evaluate(selector)
        else:
            raise StepFailed(step.id, f"不支持的动作：{action}")
        evidence.page_url = page.url
        try:
            evidence.page_title = page.title()
        except Exception:
            pass

    def _settle(self, page: Any, step: OperationStep) -> None:
        if step.action in {"goto", "click"}:
            try:
                page.wait_for_load_state("domcontentloaded", timeout=3000)
            except Exception:
                pass
            page.wait_for_timeout(150)

    def _result_summary(self, step: OperationStep, ctx: dict) -> str:
        if step.description:
            return self._render(step.description, ctx)
        expect = self._render(step.expect, ctx) if step.expect else ""
        if expect:
            return f"断言通过：{expect}"
        return f"{step.action} 执行成功"

    @staticmethod
    def _render(value: Any, ctx: dict) -> Any:
        if value is None:
            return ""
        try:
            return render_template(value, ctx)
        except KeyError as exc:
            raise StepFailed("template", str(exc)) from exc

    @staticmethod
    def _require(selector: str, step: OperationStep) -> None:
        if not selector:
            raise StepFailed(step.id, "缺少 selector。")

    @staticmethod
    def _looks_like_captcha(message: str) -> bool:
        lower = message.lower()
        return any(token in lower for token in ("captcha", "验证码", "滑块", "human verification"))

    def _manual_takeover(self, page: Any, step: OperationStep, error: str) -> bool:
        if not self.interactive_takeover:
            return False
        if not sys.stdin.isatty():
            return False
        from rich.console import Console

        console = Console()
        console.print(
            f"\n[bold yellow]需要人工接管[/bold yellow]：{step.title}\n"
            f"原因：{one_line(error, 300)}\n请在已打开的浏览器窗口完成操作，然后回到终端按 Enter。"
        )
        try:
            input()
        except EOFError:
            return False
        return True

    # ------------------------------------------------------------------ capture
    def _capture(
        self,
        page: Any,
        step: OperationStep,
        index: int,
        evidence: StepEvidence,
        explicit_annotations: list[Any],
        ctx: dict[str, Any],
    ) -> None:
        stem = f"step-{index:02d}-{safe_filename(step.id, max_length=36)}"
        raw_path = self.evidence_dir / f"{stem}.raw.png"
        final_path = self.evidence_dir / f"{stem}.png"
        full_page = step.full_page if step.full_page is not None else self.config.automation.full_page_screenshot
        page.screenshot(path=str(raw_path), full_page=full_page, scale="css")
        evidence.screenshot = str(raw_path)
        annotations: list[dict[str, Any]] = []
        if explicit_annotations:
            annotations = [item.model_dump(by_alias=True, exclude_none=True) for item in explicit_annotations]
        else:
            annotations = self._auto_annotations(page, step, index, ctx)
        if annotations:
            annotated = self.screenshots.annotate(raw_path, final_path, annotations)
            evidence.annotated_screenshot = str(annotated["path"])
            evidence.screenshot_backend = str(annotated.get("capturedBy", ""))
            evidence.annotations_count = int(annotated.get("annotationsApplied") or 0)
        else:
            final_path.write_bytes(raw_path.read_bytes())
            evidence.annotated_screenshot = str(final_path)
            evidence.screenshot_backend = "native"
        evidence.screenshot = evidence.annotated_screenshot
        if raw_path.exists() and Path(evidence.annotated_screenshot) != raw_path:
            try:
                raw_path.unlink()
            except OSError:
                pass
        try:
            body = page.locator("body").inner_text(timeout=2000)
            evidence.page_text = clip_text(body, 1200)
        except Exception:
            evidence.page_text = ""
        evidence.dom_snapshot = {
            "url": page.url,
            "title": evidence.page_title,
            "text_excerpt": evidence.page_text,
        }

    def _auto_annotations(self, page: Any, step: OperationStep, index: int, ctx: dict[str, Any]) -> list[dict[str, Any]]:
        style = self.config.screenshot.style.model_dump()
        bbox = None
        try:
            focus_selector = self._render(step.focus_selector, ctx) if step.focus_selector else ""
            selector = self._render(step.selector, ctx) if step.selector else ""
            if focus_selector:
                locator = page.locator(focus_selector).first
                locator.scroll_into_view_if_needed(timeout=1500)
                bbox = locator.bounding_box()
            elif selector:
                locator = page.locator(selector).first
                bbox = locator.bounding_box()
        except Exception:
            bbox = None
        viewport = page.viewport_size or {"width": self.config.automation.viewport_width, "height": self.config.automation.viewport_height}
        if bbox and bbox.get("width", 0) > 0 and bbox.get("height", 0) > 0:
            return focus_annotations(
                bbox,
                index=index,
                title=step.title,
                style=style,
                max_width=viewport["width"],
                max_height=viewport["height"],
            )
        return header_annotations(title=step.title, index=index, style=style)
