"""Stage 2: start target app, introspect DB, seed business data."""

from __future__ import annotations

import logging
from pathlib import Path

import yaml

from spec2manual.env_manager import EnvironmentHandle, EnvironmentManager
from spec2manual.errors import WorkflowError
from spec2manual.tools.db.models import DbCleanupInput, DbSchemaInput, DbSeedInput
from spec2manual.utils import atomic_write_json, atomic_write_text, ensure_dir
from spec2manual.workflow.context import RunContext
from spec2manual.workflow.stages.base import StageResult, WorkflowStage

logger = logging.getLogger("spec2manual.workflow.environment")


class EnvironmentStage(WorkflowStage):
    name = "environment"
    title = "环境启动与仿真造数"

    def run(self, ctx: RunContext) -> StageResult:
        ctx.checkpoint()
        config = ctx.config
        artifacts = ensure_dir(ctx.artifacts_dir)
        # If a previous environment in this state is still alive, stop it before
        # starting a clean one (force rerun / resume scenario).
        previous = ctx.state.environment
        if previous.get("running"):
            handle = EnvironmentHandle.from_dict(previous)
            if not handle.attached:
                try:
                    EnvironmentManager(config, ctx.run_dir).stop(handle)
                except Exception as exc:
                    ctx.logger.debug("停止旧环境失败：%s", exc)
            ctx.state.environment = {}

        target_configured = bool(
            config.target.start_command or config.target.base_url or config.target.program
        )
        handle = None
        if target_configured:
            ctx.emit_progress(
                self.name,
                "启动目标系统",
                command=config.target.start_command or config.target.program or config.target.base_url,
            )
            manager = EnvironmentManager(config, ctx.run_dir)
            handle = manager.start()
            ctx.state.environment = handle.to_dict()
            ctx.save()
        else:
            ctx.logger.warning("未提供运行入口，进入源码静态模式：不启动系统、不执行页面操作。")
            ctx.state.environment = {"mode": "source-only", "running": False}
            ctx.save()
        # A forced rerun of this stage must restore the previous seed snapshot
        # first; otherwise the new snapshot would capture already-seeded data
        # and final cleanup would not return to the original baseline.
        previous_seed = ctx.state.database.get("session_id")
        if previous_seed:
            try:
                ctx.db_service().cleanup(
                    DbCleanupInput(
                        session_id=previous_seed,
                        dsn=ctx.state.database.get("dsn") or None,
                        environment=ctx.state.database.get("environment") or "test",
                        allow_writes=True,
                    )
                )
                ctx.logger.info("已回滚上一次造数会话：%s", previous_seed)
            except Exception as exc:
                ctx.logger.warning("回滚上一次造数会话失败（继续）：%s", exc)
            ctx.state.database = {}
            ctx.save()
        env_payload = handle.to_dict() if handle else {"mode": "source-only", "running": False}
        env_artifact = artifacts / "environment.json"
        atomic_write_json(env_artifact, env_payload)
        if handle:
            ctx.logger.info("目标服务就绪：%s（pid=%s）", handle.base_url, handle.pid)
        else:
            ctx.logger.info("源码静态模式：跳过目标系统启动。")

        test_title = self._test_title(ctx)
        ctx.update_context(test_title=test_title)
        result = StageResult(
            artifacts={
                "environment_json": str(env_artifact),
            }
        )
        if handle:
            result.artifacts["target_app_log"] = str(handle.log_file)
        result.context["base_url"] = handle.base_url if handle else ""
        result.context["test_title"] = test_title

        if not config.database.enabled:
            result.warnings.append("数据库模块未启用，跳过造数。")
            return result
        if not config.database.dsn:
            result.warnings.append("未配置 database.dsn，跳过数据库内省与造数。")
            return result

        if config.database.require_confirmation and not config.database.confirmed_test_database:
            raise WorkflowError(
                "数据库操作尚未确认。为避免误操作生产库，任务不会开始。",
                hint="请确认目标为开发/测试库后使用 --confirm-test-db，或在配置中设置 confirmed_test_database=true。",
            )

        db = ctx.db_service()
        ctx.emit_progress(self.name, "备份整库（任务开始前强制步骤）")
        try:
            backup = db.backup(label="pre-task")
        except Exception as exc:
            raise WorkflowError(
                f"数据库整库备份失败，任务已中止：{exc}",
                hint="备份成功前不会进行数据库内省、造数或手册编写。请检查备份工具/权限/磁盘空间。",
            ) from exc
        ctx.state.database = {
            "backup_id": backup.backup_id,
            "backup_path": backup.path,
            "backup_format": backup.format,
            "backup_sha256": backup.sha256,
            "backup_size": backup.size_bytes,
            "backup_dsn_masked": backup.dsn_masked,
            "backup_created_at": backup.created_at,
            "dsn": config.database.resolved_dsn(config.base_dir),
            "environment": config.database.environment,
        }
        ctx.save()
        result.artifacts["backup_json"] = str(artifacts / "backup.json")
        ctx.emit_progress(
            self.name,
            f"整库备份完成：{backup.path}",
            backup_path=backup.path,
            backup_format=backup.format,
        )
        ctx.logger.warning("数据库备份文件：%s（%s，%s bytes）", backup.path, backup.format, backup.size_bytes)
        result.warnings.append(f"任务开始前整库备份：{backup.path}")

        db_enabled = True
        try:
            ctx.emit_progress(self.name, "读取真实数据库结构")
            schema = db.schema(DbSchemaInput(include_ddl=True, include_row_counts=False))
            result.artifacts["db_schema_json"] = str(artifacts / "db_schema.json")
            result.artifacts["db_schema_md"] = str(artifacts / "db_schema.md")
            ctx.logger.info("数据库结构：%s 张表", schema.get("table_count"))
        except Exception as exc:
            db_enabled = False
            result.warnings.append(f"数据库内省失败，跳过造数：{exc}")
            ctx.logger.warning("数据库内省失败：%s", exc)

        if not db_enabled:
            ctx.update_context(test_data={}, test_title=self._test_title(ctx))
            result.context.update({"test_data": {}, "test_title": self._test_title(ctx)})
            return result

        plan_path = self._seed_plan_path(ctx)
        if not plan_path:
            ctx.emit_progress(self.name, "推导测试数据规则")
            try:
                suggested = db.suggest_plan()
                data = suggested.get("plan") or {}
                if data.get("tables"):
                    plan_path = artifacts / "seed_rules.yaml"
                    atomic_write_text(plan_path, yaml.safe_dump(data, allow_unicode=True, sort_keys=False))
                    result.artifacts["seed_plan_yaml"] = str(plan_path)
                    result.warnings.append(
                        "未提供 seed_rules.yaml，已按真实库结构自动推导；建议人工复核字段业务含义。"
                    )
            except Exception as exc:
                result.warnings.append(f"自动推导造数规则失败：{exc}")
        if not plan_path:
            result.warnings.append("没有可用造数规则，跳过测试数据注入。")
            ctx.update_context(test_data={}, test_title=self._test_title(ctx))
            result.context.update({"test_data": {}, "test_title": self._test_title(ctx)})
            return result

        if not config.database.allow_writes:
            result.warnings.append("database.allow_writes=false，跳过测试数据写入。")
            return result

        session_id = f"{ctx.state.run_id}-seed-{ctx.state.stages['environment'].attempts}"
        ctx.emit_progress(self.name, "按业务规则生成测试数据", plan=str(plan_path))
        try:
            info = db.seed(
                DbSeedInput(
                    plan_path=str(plan_path),
                    session_id=session_id,
                    snapshot=True,
                )
            )
        except Exception as exc:
            raise WorkflowError(
                f"测试数据生成失败：{exc}",
                hint="检查 seed_rules.yaml、真实表约束与 database.allowed_sqlite_roots。",
            ) from exc
        ctx.state.database.update({
            "session_id": info.session_id,
            "dsn": config.database.resolved_dsn(config.base_dir),
            "environment": info.environment,
            "mode": info.mode,
            "tables": info.tables,
            "snapshot_path": info.snapshot_path,
            "allowed_writes": config.database.allow_writes,
        })
        ctx.save()
        test_title = self._test_title(ctx)
        context_update = {
            "test_data": info.aliases,
            "test_title": test_title,
            "seed_tables": info.tables,
        }
        ctx.update_context(**context_update)
        result.context.update(context_update)
        result.artifacts["seed_session"] = str(artifacts / "seed_session.json")
        ctx.logger.info(
            "造数完成：%s；会话 %s",
            ", ".join(f"{table}×{count}" for table, count in info.tables.items()),
            info.session_id,
        )
        return result

    @staticmethod
    def _test_title(ctx: RunContext) -> str:
        suffix = ctx.state.run_id[-6:].upper().replace("-", "")
        return f"验收任务-{suffix}"

    def _seed_plan_path(self, ctx: RunContext) -> Path | None:
        for key in ("seed_plan_yaml",):
            raw = ctx.state.artifacts.get(key)
            if raw and Path(raw).exists():
                return Path(raw)
        candidate = ctx.artifacts_dir / "seed_rules.yaml"
        if candidate.exists():
            return candidate
        configured = ctx.config.seed_plan_path
        if configured and configured.exists():
            return configured
        suggested = ctx.artifacts_dir / "seed_rules.suggested.yaml"
        if suggested.exists():
            return suggested
        return None
