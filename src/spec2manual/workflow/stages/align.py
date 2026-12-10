"""Stage 1: parse PRD, index source, plan operation path, align coverage."""

from __future__ import annotations

import logging
from pathlib import Path
from typing import Any

import yaml

from spec2manual.errors import WorkflowError
from spec2manual.scanner.indexer import SourceIndexer, source_index_markdown
from spec2manual.scanner.models import SourceIndex
from spec2manual.scanner.prd import derive_prd_from_source, parse_prd, prd_markdown_summary
from spec2manual.tools.db.models import SeedPlan
from spec2manual.tools.db.seed import suggest_seed_plan
from spec2manual.utils import atomic_write_json, atomic_write_text, ensure_dir, utc_now_iso
from spec2manual.workflow.context import RunContext
from spec2manual.workflow.planner import (
    align,
    heuristic_operation_path,
    llm_operation_path,
    llm_seed_plan,
    load_operation_path,
    save_alignment,
    save_operation_path,
)
from spec2manual.workflow.stages.base import StageResult, WorkflowStage

logger = logging.getLogger("spec2manual.workflow.align")


class AlignStage(WorkflowStage):
    name = "align"
    title = "需求与源码对齐"

    def run(self, ctx: RunContext) -> StageResult:
        ctx.checkpoint()
        config = ctx.config
        artifacts = ensure_dir(ctx.artifacts_dir)
        prd_path = config.prd_path
        source_dir = config.source_dir
        if prd_path is not None and not prd_path.exists():
            raise WorkflowError(
                f"PRD 文件不存在：{prd_path}",
                hint="检查 project.prd，或只提供 --source 让系统从源码推断。",
            )
        if source_dir is not None and not source_dir.exists():
            raise WorkflowError(f"目标源码目录不存在：{source_dir}")
        if prd_path is None and source_dir is None:
            raise WorkflowError(
                "既没有 PRD，也没有源码目录。",
                hint="支持 PRD+URL、PRD+源码、仅源码三种输入模式中的至少一种。",
            )

        ctx.emit_progress(self.name, "索引源码结构", path=str(source_dir or "未提供"))
        if source_dir is not None:
            indexer = SourceIndexer(source_dir, project_name=config.project_name)
            index = indexer.build()
        else:
            indexer = SourceIndexer(Path.cwd(), project_name=config.project_name)
            index = SourceIndex(
                project_root="",
                project_name=config.project_name,
                generated_at=utc_now_iso(),
                warnings=["未提供源码目录；仅依据 PRD 与目标 URL/程序生成手册。"],
            )
        if source_dir is None:
            ctx.logger.warning("未提供源码目录，进入 PRD + URL/程序模式。")
        index_json = artifacts / "source_index.json"
        index_md = artifacts / "source_index.md"
        atomic_write_json(index_json, index.model_dump())
        atomic_write_text(index_md, source_index_markdown(index))
        ctx.logger.info(
            "源码索引：%s 个文件，%s 条路由，%s 张源码表",
            index.stats.get("file_count"),
            index.stats.get("route_count"),
            index.stats.get("table_count"),
        )

        ctx.checkpoint()
        ctx.emit_progress(self.name, "解析 PRD", path=str(prd_path or "从源码推断"))
        if prd_path is not None:
            prd = parse_prd(prd_path)
        else:
            prd = derive_prd_from_source(index, path="")
            ctx.logger.warning("未提供 PRD，已从源码索引推断功能点；业务含义需人工复核。")
        if not prd.features:
            ctx.logger.warning("PRD 未识别到功能点，后续手册质量可能受限。")
        prd_json = artifacts / "prd.json"
        prd_md = artifacts / "prd.md"
        if not prd.path:
            prd.path = str(prd_md)
        atomic_write_json(prd_json, prd.model_dump())
        atomic_write_text(prd_md, prd_markdown_summary(prd))

        # Seed plan: explicit file wins; otherwise persist a conservative suggestion.
        seed_plan_data: dict[str, Any] | None = None
        seed_plan_path = config.seed_plan_path
        seed_plan_artifact = artifacts / "seed_rules.yaml"
        if seed_plan_path:
            if not seed_plan_path.exists() and config.project.seed_plan:
                raise WorkflowError(f"造数规则不存在：{seed_plan_path}")
            if seed_plan_path.exists():
                try:
                    plan = SeedPlan.model_validate(yaml.safe_load(seed_plan_path.read_text(encoding="utf-8")) or {})
                except Exception as exc:
                    raise WorkflowError(f"造数规则无效：{seed_plan_path}：{exc}") from exc
                seed_plan_data = plan.model_dump()
                atomic_write_text(
                    seed_plan_artifact,
                    yaml.safe_dump(seed_plan_data, allow_unicode=True, sort_keys=False),
                )
                ctx.logger.info("使用造数规则：%s（%s 张表）", seed_plan_path.name, len(plan.tables))
        if seed_plan_data is None and index.tables:
            extracted = llm_seed_plan(ctx.llm, prd=prd, index=index, config=config)
            if extracted is not None:
                seed_plan_data = extracted.model_dump()
                seed_text = yaml.safe_dump(seed_plan_data, allow_unicode=True, sort_keys=False)
                atomic_write_text(seed_plan_artifact, seed_text)
                ctx.logger.info("已通过 extraction 阶段生成造数规则草案（%s 张表）。", len(extracted.tables))
        if seed_plan_data is None and index.tables:
            pseudo_schema = {
                "tables": [
                    {
                        "name": table.name,
                        "columns": [
                            {"name": column, "nullable": column.lower() not in {"id", "name", "title"}, "primary_key": column.lower() == "id"}
                            for column in table.columns
                        ],
                        "foreign_keys": [],
                    }
                    for table in index.tables
                ]
            }
            suggested = suggest_seed_plan(pseudo_schema, prefix="QA")
            seed_plan_data = suggested.model_dump()
            seed_text = yaml.safe_dump(seed_plan_data, allow_unicode=True, sort_keys=False)
            atomic_write_text(artifacts / "seed_rules.suggested.yaml", seed_text)
            atomic_write_text(seed_plan_artifact, seed_text)
            ctx.logger.info("已从源码 DDL 推导建议造数规则（阶段 2 将用真实库结构补强）。")

        # Operation path: manual file wins; otherwise LLM plan; otherwise safe smoke path.
        operation_generated = False
        operation_path_file = artifacts / "operation_path.yaml"
        configured = config.operation_path
        if configured:
            operation = load_operation_path(configured)
            ctx.logger.info("使用人工操作路径：%s", configured.name)
        else:
            ctx.checkpoint()
            ctx.emit_progress(self.name, "规划可执行操作路径")
            operation = llm_operation_path(
                ctx.llm,
                prd=prd,
                index=index,
                source_indexer=indexer,
                config=config,
            )
            operation_generated = True
            if operation is None:
                operation = heuristic_operation_path(prd, index)
                ctx.logger.warning("未获得可用 LLM 操作路径，已生成路由巡检路径，请人工复核。")
        save_operation_path(operation, operation_path_file)
        if operation_generated:
            save_operation_path(operation, artifacts / "operation_path.generated.yaml")

        alignment = align(
            prd=prd,
            index=index,
            operation=operation,
            seed_plan=seed_plan_data,
            operation_generated=operation_generated,
        )
        alignment_paths = save_alignment(alignment, artifacts)

        context = {
            "prd": prd.public_summary(),
            "source_index": index.public_summary(),
            "operation_path": str(operation_path_file),
            "operation_name": operation.name,
            "seed_plan": seed_plan_data,
            "alignment": alignment.model_dump(),
            "coverage_ratio": alignment.coverage_ratio(),
        }
        ctx.update_context(**context)
        ctx.logger.info("覆盖度：%.0f%%（%s 个功能点）", alignment.coverage_ratio() * 100, len(alignment.matrix))
        for gap in alignment.gaps[:5]:
            ctx.logger.warning("对齐缺口：%s", gap)

        result_artifacts = {
            "prd_json": str(prd_json),
            "prd_md": str(prd_md),
            "source_index_json": str(index_json),
            "source_index_md": str(index_md),
            "operation_path_yaml": str(operation_path_file),
            **alignment_paths,
        }
        if seed_plan_data:
            result_artifacts["seed_plan_yaml"] = str(seed_plan_artifact)
        return StageResult(artifacts=result_artifacts, warnings=alignment.gaps[:10], context=context)
