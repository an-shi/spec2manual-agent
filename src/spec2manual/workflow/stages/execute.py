"""Stage 3: drive the real UI, capture annotated evidence, validate DB state."""

from __future__ import annotations

import logging
from pathlib import Path

from spec2manual.automation.browser import PlaywrightExecutor
from spec2manual.automation.desktop import DesktopExecutor
from spec2manual.env_manager import EnvironmentHandle, EnvironmentManager
from spec2manual.errors import WorkflowError
from spec2manual.tools.db.models import CheckSpec, DbValidateInput
from spec2manual.tools.screenshot.service import ScreenshotService
from spec2manual.utils import atomic_write_json, ensure_dir, render_template, utc_now_iso
from spec2manual.workflow.context import RunContext
from spec2manual.workflow.models import ExecutionEvidence, OperationPath, StepEvidence
from spec2manual.workflow.planner import load_operation_path
from spec2manual.workflow.stages.base import StageResult, WorkflowStage

logger = logging.getLogger("spec2manual.workflow.execute")


class ExecuteStage(WorkflowStage):
    name = "execute"
    title = "自动化操作与截图标注"

    def run(self, ctx: RunContext) -> StageResult:
        config = ctx.config
        base_url = ctx.base_url()
        operation_path = Path(ctx.state.artifacts.get("operation_path_yaml", ""))
        if not operation_path.exists():
            raise WorkflowError("缺少操作路径产物，请先完成 align 阶段。")
        operation = load_operation_path(operation_path)
        ctx.logger.info("加载操作路径：%s（%s 个步骤）", operation.name, len(operation.steps))

        screenshot_service = ScreenshotService(config.screenshot, run_dir=ctx.run_dir)

        def progress(step, index, total):
            ctx.checkpoint()
            ctx.emit_progress(
                self.name,
                f"[{index}/{total}] {step.title}",
                step_id=step.id,
                action=step.action,
            )

        operation_context = {
            "base_url": base_url,
            "test_data": ctx.test_data(),
            "test_title": ctx.test_title(),
            "project": config.project_name,
            "run_id": ctx.state.run_id,
        }
        is_desktop = bool(config.target.program) or config.target.type == "desktop"
        evidence: ExecutionEvidence
        mode = "web"
        if is_desktop:
            mode = "desktop"
            ctx.emit_progress(self.name, "桌面程序截图与操作")
            executor = DesktopExecutor(
                config,
                run_dir=ctx.run_dir,
                screenshot_service=screenshot_service,
                interactive_takeover=ctx.interactive,
                progress=progress,
            )
            evidence = executor.execute(operation, operation_context)
            evidence.warnings.append("桌面模式仅支持截屏，以及显式坐标/键鼠动作；未执行 DOM 选择器。")
        elif base_url:
            handle = EnvironmentHandle.from_dict(ctx.state.environment)
            manager = EnvironmentManager(config, ctx.run_dir)
            if not manager.health(handle):
                raise WorkflowError(
                    f"目标服务未响应：{handle.health_url}",
                    hint="可运行 `spec2manual resume <run-id> --from-stage environment --force` 重新启动环境。",
                )
            executor = PlaywrightExecutor(
                config,
                run_dir=ctx.run_dir,
                screenshot_service=screenshot_service,
                interactive_takeover=ctx.interactive,
                progress=progress,
            )
            try:
                evidence = executor.execute(operation, operation_context, base_url=base_url)
            except Exception as exc:
                raise WorkflowError(
                    f"浏览器自动化执行失败：{exc}",
                    hint="运行 `spec2manual setup --browsers` 安装浏览器，或检查目标页面是否可访问。",
                ) from exc
        else:
            mode = "source-only"
            ctx.logger.warning("未配置运行入口，进入源码静态证据模式。")
            evidence = self._source_only_evidence(operation)

        self._run_validations(ctx, operation, operation_context, evidence)

        # Optional vision review: explicitly degrades when no vision model exists.
        if config.automation.vision_verify:
            if not ctx.llm.router.vision_available():
                evidence.warnings.append(
                    "视觉复核已开启，但当前没有支持图片的可用模型；已安全降级为可用文本证据。"
                )
            elif ctx.llm.available:
                self._vision_review(ctx, evidence)

        evidence.mode = mode
        execution_path = ensure_dir(ctx.artifacts_dir) / "execution.json"
        atomic_write_json(execution_path, evidence.model_dump())
        failed = [step for step in evidence.steps if step.status in {"failed", "blocked"}]
        if failed:
            ctx.logger.warning("有 %s 个步骤失败/阻塞，已保留证据并继续生成手册。", len(failed))
        elif mode == "web":
            ctx.logger.info("全部 %s 个操作步骤执行成功。", len(evidence.steps))

        context = {
            "execution_summary": {
                "mode": mode,
                "steps": len(evidence.steps),
                "passed": len(evidence.passed_steps()),
                "failed": len(failed),
                "pass_ratio": evidence.pass_ratio(),
                "screenshots": len([s for s in evidence.steps if s.annotated_screenshot]),
                "validation_passed": evidence.validation_passed,
                "finished_at": evidence.finished_at,
            }
        }
        ctx.update_context(**context)
        return StageResult(
            artifacts={
                "execution_json": str(execution_path),
                "evidence_dir": str(ctx.evidence_dir),
            },
            warnings=evidence.warnings,
            context=context,
        )

    def _source_only_evidence(self, operation: OperationPath) -> ExecutionEvidence:
        evidence = ExecutionEvidence(
            operation=operation.name,
            started_at=utc_now_iso(),
            base_url="",
        )
        evidence.warnings.append(
            "未提供可运行系统入口（--url / --program / target.start_command），已生成源码静态模式手册；"
            "截图与页面交互需要补充运行入口后重跑。"
        )
        for index, step in enumerate(operation.steps, start=1):
            evidence.steps.append(
                StepEvidence(
                    index=index,
                    id=step.id,
                    title=step.title,
                    feature=step.feature,
                    action=step.action,
                    status="skipped",
                    include_in_manual=False,
                    result_summary="源码静态模式：未启动系统，未执行页面操作。",
                    page_text="源码静态分析",
                )
            )
        return evidence

    def _run_validations(
        self,
        ctx: RunContext,
        operation: OperationPath,
        operation_context: dict,
        evidence: ExecutionEvidence,
    ) -> None:
        config = ctx.config
        if not (operation.validations and config.database.enabled and config.database.dsn):
            return
        ctx.emit_progress(self.name, "执行数据库状态校验")
        checks: list[CheckSpec] = []
        for check in operation.validations:
            try:
                rendered = render_template(check.model_dump(), operation_context)
                checks.append(CheckSpec.model_validate(rendered))
            except Exception as exc:
                checks.append(
                    CheckSpec(
                        name=check.name,
                        sql="SELECT 1 WHERE 1 = 0",
                        expect={"min_rows": 1},
                    )
                )
                ctx.logger.warning("校验条件模板渲染失败：%s", exc)
        try:
            db = ctx.db_service()
            validation = db.validate(
                DbValidateInput(
                    checks=checks,
                    dsn=ctx.state.database.get("dsn"),
                    environment=ctx.state.database.get("environment"),
                )
            )
            evidence.validations = validation.get("checks", [])
            evidence.validation_passed = bool(validation.get("passed"))
            if not evidence.validation_passed:
                evidence.warnings.append("数据库状态校验存在未通过项，请查看手册附录。")
        except Exception as exc:
            evidence.warnings.append(f"数据库校验执行失败：{exc}")
            ctx.logger.warning("数据库校验失败：%s", exc)

    def _vision_review(self, ctx: RunContext, evidence) -> None:
        images = [
            Path(step.annotated_screenshot)
            for step in evidence.steps
            if step.annotated_screenshot and step.include_in_manual
        ][:2]
        if not images:
            return
        ctx.emit_progress(self.name, "调用视觉模型复核关键页面")
        prompt = (
            "这是一份软件操作手册的自动截图。请用 2-3 句中文指出页面是否包含明显的错误提示、"
            "空白页或与操作步骤不一致的地方；若没有异常，请回答“未发现明显异常”。"
        )
        try:
            response = ctx.llm.complete_text(
                "vision",
                system="你是严谨的软件验收审查员，只描述截图中可见的事实。",
                user=prompt,
                images=images[:1],
            )
            if response:
                for step in evidence.steps:
                    if step.annotated_screenshot:
                        step.notes.append(f"视觉复核：{response.text.strip()[:400]}")
                        break
            else:
                evidence.warnings.append("视觉模型不可用，页面语义已降级为 DOM 文本分析。")
        except Exception as exc:
            evidence.warnings.append(f"视觉复核失败（已安全降级）：{exc}")
