"""Registration of the built-in database tools."""

from __future__ import annotations

from spec2manual.tools.db.engine import DatabaseService
from spec2manual.tools.db.models import (
    DbBackupInput,
    DbCleanupInput,
    DbRestoreBackupInput,
    DbSchemaInput,
    DbSeedInput,
    DbSessionsInput,
    DbTestInput,
    DbValidateInput,
)
from spec2manual.tools.registry import ToolContext, ToolRegistry, ToolResult


def _service(ctx: ToolContext) -> DatabaseService:
    return DatabaseService(
        ctx.config,
        session_dir=ctx.session_dir,
        run_dir=ctx.run_dir,
    )


def register_db_tools(registry: ToolRegistry) -> None:
    @registry.register(
        name="db_test_connection",
        title="测试数据库连接",
        description="连接测试/QA 数据库并返回版本、表数量；受 DSN 沙箱白名单保护。",
        input_model=DbTestInput,
        tags=("db", "read"),
    )
    def db_test_connection(ctx: ToolContext, input: DbTestInput) -> ToolResult:
        data = _service(ctx).test(input)
        return ToolResult(ok=True, data=data, message="数据库连接正常。")

    @registry.register(
        name="db_backup",
        title="整库备份",
        description="在数据库操作前创建整库备份并返回备份文件路径；失败则任务不得开始。",
        input_model=DbBackupInput,
        tags=("db", "backup"),
        dangerous=False,
    )
    def db_backup(ctx: ToolContext, input: DbBackupInput) -> ToolResult:
        data = _service(ctx).backup(label=input.label)
        return ToolResult(
            ok=True,
            data=data.model_dump(),
            message=f"整库备份完成：{data.path}",
            artifacts=[data.path],
        )

    @registry.register(
        name="db_restore_backup",
        title="一键恢复整库备份",
        description="按备份 manifest 恢复测试库；需显式 allow_writes 且仅允许测试环境。",
        input_model=DbRestoreBackupInput,
        tags=("db", "backup", "write"),
        dangerous=True,
    )
    def db_restore_backup(ctx: ToolContext, input: DbRestoreBackupInput) -> ToolResult:
        data = _service(ctx).restore_from_path(input.backup_path, input.manifest_path)
        return ToolResult(
            ok=True,
            data=data,
            message="整库备份已恢复。",
            artifacts=[input.backup_path],
        )

    @registry.register(
        name="db_introspect_schema",
        title="读取数据库结构与 DDL",
        description="读取表、字段、主外键、索引与 DDL，用于需求对齐和造数规划。",
        input_model=DbSchemaInput,
        tags=("db", "read"),
    )
    def db_introspect_schema(ctx: ToolContext, input: DbSchemaInput) -> ToolResult:
        data = _service(ctx).schema(input)
        artifacts = []
        if ctx.run_dir:
            artifacts = [
                str(ctx.run_dir / "artifacts" / "db_schema.json"),
                str(ctx.run_dir / "artifacts" / "db_schema.md"),
            ]
        return ToolResult(
            ok=True,
            data=data,
            message=f"读取到 {data.get('table_count', 0)} 张表。",
            artifacts=artifacts,
        )

    @registry.register(
        name="db_suggest_seed_plan",
        title="建议造数规则",
        description="根据真实表结构推导保守的 seed_rules.yaml，可人工修订后复用。",
        input_model=DbTestInput,
        tags=("db", "read"),
    )
    def db_suggest_seed_plan(ctx: ToolContext, input: DbTestInput) -> ToolResult:
        data = _service(ctx).suggest_plan(environment=input.environment)
        artifacts = []
        if ctx.run_dir:
            artifacts.append(str(ctx.run_dir / "artifacts" / "seed_rules.suggested.yaml"))
        return ToolResult(ok=True, data=data, message="已生成建议造数规则。", artifacts=artifacts)

    @registry.register(
        name="db_seed_test_data",
        title="生成并注入测试数据",
        description=(
            "按 YAML 业务规则在测试库中按外键顺序插入数据，保存主键日志；"
            "SQLite 默认先建快照，任务结束可一键回滚。需要 allow_writes=true。"
        ),
        input_model=DbSeedInput,
        tags=("db", "write"),
        dangerous=True,
    )
    def db_seed_test_data(ctx: ToolContext, input: DbSeedInput) -> ToolResult:
        info = _service(ctx).seed(input)
        tables = ", ".join(f"{k}×{v}" for k, v in info.tables.items()) or "dry-run"
        return ToolResult(
            ok=True,
            data=info.model_dump(),
            message=f"造数完成（{info.mode}）：{tables}；会话 {info.session_id}",
            artifacts=[str(info.snapshot_path)] if info.snapshot_path else [],
        )

    @registry.register(
        name="db_validate",
        title="执行业务状态校验",
        description="执行 SELECT/WITH 只读校验并断言行数与首行字段；禁止写 SQL 与多条语句。",
        input_model=DbValidateInput,
        tags=("db", "read"),
    )
    def db_validate(ctx: ToolContext, input: DbValidateInput) -> ToolResult:
        data = _service(ctx).validate(input)
        return ToolResult(
            ok=bool(data["passed"]),
            data=data,
            message="全部校验通过。" if data["passed"] else "存在未通过的校验，请查看 checks。",
        )

    @registry.register(
        name="db_cleanup",
        title="回滚测试数据",
        description="按造数会话恢复 SQLite 快照，或按记录的主键安全删除注入数据。",
        input_model=DbCleanupInput,
        tags=("db", "write"),
        dangerous=True,
    )
    def db_cleanup(ctx: ToolContext, input: DbCleanupInput) -> ToolResult:
        data = _service(ctx).cleanup(input)
        return ToolResult(
            ok=True,
            data=data,
            message="测试数据已清理。" if not data.get("already_cleaned") else "会话此前已清理。",
            artifacts=[str(ctx.run_dir / "artifacts" / "cleanup_report.json")] if ctx.run_dir else [],
        )

    @registry.register(
        name="db_list_seed_sessions",
        title="列出造数会话",
        description="列出本地记录造数会话、快照与清理状态，便于断点续跑和审计。",
        input_model=DbSessionsInput,
        tags=("db", "read"),
    )
    def db_list_seed_sessions(ctx: ToolContext, input: DbSessionsInput) -> ToolResult:
        sessions = _service(ctx).sessions(limit=input.limit)
        return ToolResult(
            ok=True,
            data=[item.model_dump() for item in sessions],
            message=f"共 {len(sessions)} 个会话。",
        )
