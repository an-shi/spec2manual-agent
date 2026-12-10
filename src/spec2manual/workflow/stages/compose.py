"""Stage 4: synthesize two manuals and export Markdown + DOCX."""

from __future__ import annotations

import json
import logging

from spec2manual.compose.exporter import export_manual
from spec2manual.compose.manuals import build_narratives, compose_manuals
from spec2manual.errors import WorkflowError
from spec2manual.scanner.models import AlignmentResult, PrdDocument, SourceIndex
from spec2manual.utils import atomic_write_json, atomic_write_text, ensure_dir, utc_now_iso
from spec2manual.workflow.context import RunContext
from spec2manual.workflow.models import ExecutionEvidence
from spec2manual.workflow.planner import load_operation_path
from spec2manual.workflow.stages.base import StageResult, WorkflowStage

logger = logging.getLogger("spec2manual.workflow.compose")


class ComposeStage(WorkflowStage):
    name = "compose"
    title = "双手册合成与导出"

    def run(self, ctx: RunContext) -> StageResult:
        ctx.checkpoint()
        config = ctx.config
        artifacts = ctx.artifacts_dir
        required = {
            "prd_json": artifacts / "prd.json",
            "source_index_json": artifacts / "source_index.json",
            "alignment_json": artifacts / "alignment.json",
            "operation_path_yaml": artifacts / "operation_path.yaml",
            "execution_json": artifacts / "execution.json",
        }
        missing = [name for name, path in required.items() if not path.exists()]
        if missing:
            raise WorkflowError(
                f"缺少合成手册所需产物：{', '.join(missing)}",
                hint="请按顺序完成 align / environment / execute 阶段，或使用 resume。",
            )
        prd = PrdDocument.model_validate(json.loads(required["prd_json"].read_text(encoding="utf-8")))
        source_index = SourceIndex.model_validate(json.loads(required["source_index_json"].read_text(encoding="utf-8")))
        alignment = AlignmentResult.model_validate(json.loads(required["alignment_json"].read_text(encoding="utf-8")))
        operation = load_operation_path(required["operation_path_yaml"])
        evidence = ExecutionEvidence.model_validate(json.loads(required["execution_json"].read_text(encoding="utf-8")))

        ctx.emit_progress(self.name, "生成用户手册与培训手册叙事")
        narratives = build_narratives(
            ctx.llm,
            prd=prd,
            source_index=source_index,
            alignment=alignment,
            operation=operation,
            evidence=evidence,
            config=config,
        )
        atomic_write_json(artifacts / "narratives.json", narratives.model_dump())

        ctx.checkpoint()
        ctx.emit_progress(self.name, "排版 Markdown 与 DOCX")
        output_dir = ensure_dir(ctx.output_dir)
        user_doc, training_doc = compose_manuals(
            config=config,
            prd=prd,
            source_index=source_index,
            alignment=alignment,
            operation=operation,
            evidence=evidence,
            narratives=narratives,
            output_dir=output_dir,
            test_data=ctx.test_data(),
            run_id=ctx.state.run_id,
        )
        user_outputs = export_manual(
            user_doc,
            output_dir,
            config=config,
            basename=config.output.user_manual_name,
        )
        training_outputs = export_manual(
            training_doc,
            output_dir,
            config=config,
            basename=config.output.training_manual_name,
        )
        manifest = {
            "generated_at": utc_now_iso(),
            "project": config.project_name,
            "run_id": ctx.state.run_id,
            "user_manual": user_outputs,
            "training_manual": training_outputs,
            "evidence_dir": str(ctx.evidence_dir),
            "coverage_ratio": alignment.coverage_ratio(),
            "validation_passed": evidence.validation_passed,
        }
        atomic_write_json(output_dir / "manifest.json", manifest)
        readme = self._delivery_readme(config, manifest, evidence)
        atomic_write_text(output_dir / "交付说明.md", readme)

        ctx.logger.info("用户手册：%s", user_outputs)
        ctx.logger.info("培训手册：%s", training_outputs)
        artifacts_map = {
            "user_manual_md": user_outputs.get("md", ""),
            "user_manual_docx": user_outputs.get("docx", ""),
            "training_manual_md": training_outputs.get("md", ""),
            "training_manual_docx": training_outputs.get("docx", ""),
            "manifest": str(output_dir / "manifest.json"),
            "narratives": str(artifacts / "narratives.json"),
            "output_dir": str(output_dir),
        }
        context = {
            "outputs": {
                "user_manual": user_outputs,
                "training_manual": training_outputs,
                "summary": str(output_dir / "交付说明.md"),
            }
        }
        ctx.update_context(**context)
        return StageResult(artifacts=artifacts_map, context=context)

    @staticmethod
    def _delivery_readme(config, manifest, evidence) -> str:
        user = manifest["user_manual"]
        training = manifest["training_manual"]
        return "\n".join(
            [
                f"# {config.project_name} · 交付说明",
                "",
                f"- 运行编号：`{manifest['run_id']}`",
                f"- 生成时间：{manifest['generated_at']}",
                f"- 功能覆盖率：{manifest['coverage_ratio'] * 100:.0f}%",
                f"- 操作通过率：{evidence.pass_ratio() * 100:.0f}%",
                f"- 数据库校验：{'通过' if manifest.get('validation_passed') else '未通过/未执行'}",
                "",
                "## 交付物",
                "",
                f"- 用户操作手册（Markdown）：`{user.get('md', '')}`",
                f"- 用户操作手册（Word）：`{user.get('docx', '')}`",
                f"- 培训手册（Markdown）：`{training.get('md', '')}`",
                f"- 培训手册（Word）：`{training.get('docx', '')}`",
                f"- 操作截图：`{manifest['evidence_dir']}`",
                "",
                "## 复核建议",
                "",
                "1. 使用 Word 打开 DOCX，检查目录、页码与图片排版；建议另存为 PDF 归档。",
                "2. 对照 PRD 抽查每个功能点的截图与字段说明，补充自动流程未覆盖的边界情况。",
                "3. 发布前确认截图中不含真实客户隐私数据；测试数据默认已按运行配置回滚。",
                "",
                "> 本文件由 Spec2Manual Agent 自动生成。",
                "",
            ]
        )
