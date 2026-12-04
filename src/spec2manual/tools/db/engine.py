"""High-level database tool service used by tools, workflow and tests."""

from __future__ import annotations

import logging
from collections import defaultdict
from pathlib import Path
from typing import Any

from sqlalchemy import MetaData, Table, delete, text

from spec2manual.config import AppConfig
from spec2manual.errors import SandboxViolation, ToolError
from spec2manual.tools.db.backup import BackupInfo, DatabaseBackupManager, SqlAudit
from spec2manual.tools.db.models import (
    CheckSpec,
    DbCleanupInput,
    DbSchemaInput,
    DbSeedInput,
    DbTestInput,
    DbValidateInput,
    SeedSessionInfo,
)
from spec2manual.tools.db.sandbox import DbTarget, make_engine, resolve_target, test_connection
from spec2manual.tools.db.schema import introspect, schema_markdown
from spec2manual.tools.db.seed import SeedRunner, load_seed_plan, suggest_seed_plan
from spec2manual.tools.db.session import (
    SessionStore,
    mark_cleaned,
    restore_sqlite_snapshot,
)
from spec2manual.utils import atomic_write_json, atomic_write_text, ensure_dir, utc_now_iso

logger = logging.getLogger("spec2manual.db")


class DatabaseService:
    def __init__(
        self,
        config: AppConfig,
        *,
        session_dir: Path,
        run_dir: Path | None = None,
    ) -> None:
        self.config = config
        self.session_dir = session_dir
        self.run_dir = run_dir
        self.store = SessionStore(session_dir)
        self.audit = SqlAudit(run_dir, session_dir)

    # ------------------------------------------------------------------ target
    def target(
        self,
        *,
        dsn: str | None = None,
        environment: str | None = None,
        allow_writes: bool | None = None,
    ) -> DbTarget:
        return resolve_target(
            self.config,
            dsn=dsn,
            environment=environment,
            allow_writes=allow_writes,
        )

    # ------------------------------------------------------------------ backup
    def backup(self, *, label: str = "pre-task") -> BackupInfo:
        target = self.target(allow_writes=None)
        manager = DatabaseBackupManager(run_dir=self.run_dir or self.session_dir, audit=self.audit)
        info = manager.create(target, label=label)
        if self.run_dir:
            atomic_write_json(ensure_dir(self.run_dir / "artifacts") / "backup.json", info.model_dump())
        return info

    def restore_from_path(self, backup_path: str, manifest_path: str | None = None) -> dict[str, Any]:
        import json

        path = Path(backup_path).expanduser()
        if not path.is_absolute():
            path = (self.config.base_dir / path).resolve()
        manifest = Path(manifest_path).expanduser() if manifest_path else Path(str(path) + ".manifest.json")
        if not manifest.is_absolute():
            manifest = (self.config.base_dir / manifest).resolve()
        if manifest.exists():
            info = BackupInfo.model_validate(json.loads(manifest.read_text(encoding="utf-8")))
        else:
            target = self.target(allow_writes=True)
            suffix = path.suffix.lower()
            fmt = {
                ".db": "sqlite-file",
                ".dump": "pg-dump",
                ".sql": "mysql-dump",
                ".json": "mongo-json" if target.backend == "mongodb" else (
                    "redis-json" if target.backend == "redis" else "logical-sql-json"
                ),
            }.get(suffix)
            if not fmt:
                raise ToolError(f"无法从文件扩展名推断备份格式：{path}")
            info = BackupInfo(
                backup_id="manual-restore",
                label="manual",
                path=str(path),
                format=fmt,
                backend=target.backend,
                dsn_masked=target.masked_dsn,
            )
        return self.restore_backup(info)

    def restore_backup(self, info: BackupInfo | dict[str, Any]) -> dict[str, Any]:
        target = self.target(allow_writes=True)
        target.assert_writable()
        if isinstance(info, BackupInfo) and info.dsn_masked and info.dsn_masked != target.masked_dsn:
            raise SandboxViolation("恢复目标与备份记录的 DSN 不一致，拒绝执行。")
        manager = DatabaseBackupManager(run_dir=self.run_dir or self.session_dir, audit=self.audit)
        report = manager.restore(target, info)
        if self.run_dir:
            atomic_write_json(
                ensure_dir(self.run_dir / "artifacts") / "restore_report.json",
                {"restored_at": utc_now_iso(), **report},
            )
        return report

    def _nosql(self, target: DbTarget):
        from spec2manual.tools.db.nosql import NoSqlService

        return NoSqlService(
            self.config,
            target,
            session_store=self.store,
            run_dir=self.run_dir,
            audit=self.audit,
        )

    # ------------------------------------------------------------------ read
    def test(self, input: DbTestInput) -> dict[str, Any]:
        target = self.target(
            dsn=input.dsn, environment=input.environment, allow_writes=False
        )
        if target.is_nosql:
            return self._nosql(target).test(input)
        self.audit.record(action="test-connection", sql="SELECT 1", safe=True, reason="只读连接检查")
        engine = make_engine(target)
        try:
            info = test_connection(engine)
            schema = introspect(engine, include_ddl=False)
            return {
                "ok": True,
                "target": target.summary(),
                "server": info,
                "table_count": schema["table_count"],
                "tables": [table["name"] for table in schema["tables"]],
            }
        finally:
            engine.dispose()

    def schema(self, input: DbSchemaInput) -> dict[str, Any]:
        target = self.target(
            dsn=input.dsn, environment=input.environment, allow_writes=False
        )
        if target.is_nosql:
            schema = self._nosql(target).schema(input)
            if self.run_dir:
                artifact_dir = ensure_dir(self.run_dir / "artifacts")
                atomic_write_json(artifact_dir / "db_schema.json", schema)
                atomic_write_text(artifact_dir / "db_schema.md", schema_markdown(schema))
            return schema
        self.audit.record(action="introspect", sql="INFORMATION_SCHEMA/metadata", safe=True, reason="只读结构内省")
        engine = make_engine(target)
        try:
            schema = introspect(
                engine,
                include_ddl=input.include_ddl,
                include_row_counts=input.include_row_counts,
            )
            schema["target"] = target.summary()
            if self.run_dir:
                artifact_dir = ensure_dir(self.run_dir / "artifacts")
                atomic_write_json(artifact_dir / "db_schema.json", schema)
                atomic_write_text(artifact_dir / "db_schema.md", schema_markdown(schema))
            return schema
        finally:
            engine.dispose()

    def suggest_plan(self, *, environment: str | None = None) -> dict[str, Any]:
        target = self.target(environment=environment, allow_writes=False)
        self.audit.record(action="introspect", sql="INFORMATION_SCHEMA/metadata", safe=True, reason="只读结构内省")
        engine = make_engine(target)
        try:
            schema = introspect(engine, include_ddl=False)
            plan = suggest_seed_plan(schema, prefix=self.config.project_name[:8] or "QA")
            data = plan.model_dump()
            if self.run_dir:
                import yaml

                path = ensure_dir(self.run_dir / "artifacts") / "seed_rules.suggested.yaml"
                atomic_write_text(
                    path,
                    yaml.safe_dump(data, allow_unicode=True, sort_keys=False),
                )
            return {"plan": data, "tables": [table["name"] for table in schema["tables"]]}
        finally:
            engine.dispose()

    # ------------------------------------------------------------------ seed
    def seed(self, input: DbSeedInput) -> SeedSessionInfo:
        target = self.target(
            dsn=input.dsn,
            environment=input.environment,
            allow_writes=input.allow_writes,
        )
        target.assert_writable()
        if target.is_nosql:
            return self._nosql(target).seed(input)
        plan = None
        if input.plan is not None:
            plan = input.plan
        elif input.plan_path:
            path = Path(input.plan_path)
            if not path.is_absolute():
                path = (self.config.base_dir / path).resolve()
            plan = load_seed_plan(path)
        elif self.config.seed_plan_path:
            plan = load_seed_plan(self.config.seed_plan_path)
        if plan is None:
            raise ToolError(
                "未提供造数规则。",
                hint="使用 --seed-plan 指定 YAML，或在配置 project.seed_plan 中设置。",
            )
        if not plan.tables:
            raise ToolError("造数规则中没有任何表。")
        session_id = input.session_id or self.store.new_id()
        snapshot_dir = ensure_dir(
            self.config.resolve_path(self.config.database.snapshot_dir)
            if self.config.database.snapshot_dir
            else self.session_dir / "snapshots"
        )
        self.audit.record(
            action="seed",
            sql="SQLAlchemy parameterized INSERT",
            safe=True,
            reason="仅测试库写入；参数化插入，按主键记录用于清理",
            metadata={"session_id": session_id, "plan_tables": list(plan.tables)},
        )
        engine = make_engine(target)
        try:
            runner = SeedRunner(
                config=self.config,
                target=target,
                engine=engine,
                plan=plan,
                session_store=self.store,
                snapshot_dir=snapshot_dir,
            )
            info = runner.run(input=input, session_id=session_id)
            if self.run_dir and info.mode != "none":
                atomic_write_json(
                    ensure_dir(self.run_dir / "artifacts") / "seed_session.json",
                    info.model_dump(),
                )
            return info
        finally:
            engine.dispose()

    # ------------------------------------------------------------------ validate
    def validate(self, input: DbValidateInput) -> dict[str, Any]:

        target = self.target(
            dsn=input.dsn, environment=input.environment, allow_writes=False
        )
        if target.is_nosql:
            data = self._nosql(target).validate(input)
            if self.run_dir:
                atomic_write_json(
                    ensure_dir(self.run_dir / "artifacts") / "db_validation.json", data
                )
            return data
        engine = make_engine(target)
        results: list[dict[str, Any]] = []
        try:
            with engine.connect() as conn:
                for check in input.checks:
                    result = self._run_check(conn, check, target.config.max_rows)
                    results.append(result)
        finally:
            engine.dispose()
        passed = all(item["passed"] for item in results)
        payload = {
            "ok": passed,
            "target": target.summary(),
            "passed": passed,
            "checks": results,
        }
        if self.run_dir:
            atomic_write_json(
                ensure_dir(self.run_dir / "artifacts") / "db_validation.json", payload
            )
        return payload

    def _run_check(self, conn, check: CheckSpec, max_rows: int) -> dict[str, Any]:
        from spec2manual.tools.db.sandbox import SqlGuard

        result: dict[str, Any] = {
            "name": check.name,
            "sql": check.sql,
            "passed": False,
            "reason": "",
            "rows": [],
            "row_count": 0,
            "elapsed_ms": 0,
        }
        try:
            safe_sql = SqlGuard.ensure_readonly(check.sql)
            self.audit.record(action="validate", sql=safe_sql, safe=True, reason="SQL 安全审查通过（只读）")
            import time

            started = time.monotonic()
            rows = conn.execute(text(safe_sql), check.params).mappings().all()
            result["elapsed_ms"] = int((time.monotonic() - started) * 1000)
            limited = [dict(row) for row in rows[:max_rows]]
            result["rows"] = _jsonable(limited)
            result["row_count"] = len(rows)
            if check.expect.min_rows is not None and len(rows) < check.expect.min_rows:
                result["reason"] = f"期望至少 {check.expect.min_rows} 行，实际 {len(rows)} 行。"
                return result
            if check.expect.max_rows is not None and len(rows) > check.expect.max_rows:
                result["reason"] = f"期望至多 {check.expect.max_rows} 行，实际 {len(rows)} 行。"
                return result
            if check.expect.first_row:
                if not rows:
                    result["reason"] = "查询无结果，无法检查首行字段。"
                    return result
                first = dict(rows[0])
                mismatches = []
                for key, expected in check.expect.first_row.items():
                    actual = first.get(key)
                    if not _values_equal(actual, expected):
                        mismatches.append(f"{key}: 期望 {expected!r}，实际 {actual!r}")
                if mismatches:
                    result["reason"] = "；".join(mismatches)
                    return result
            result["passed"] = True
            result["reason"] = "通过"
            return result
        except Exception as exc:
            result["reason"] = f"{type(exc).__name__}: {exc}"
            self.audit.record(action="validate", sql=check.sql, safe=False, reason=str(exc))
            return result

    # ------------------------------------------------------------------ cleanup
    def cleanup(self, input: DbCleanupInput) -> dict[str, Any]:
        try:
            info = self.store.load(input.session_id)
        except FileNotFoundError as exc:
            raise ToolError(str(exc)) from exc
        if info.cleaned_at:
            return {
                "already_cleaned": True,
                "session_id": info.session_id,
                "mode": info.mode,
                "tables": info.tables,
                "cleaned_at": info.cleaned_at,
                "deleted": {},
            }
        target = self.target(
            dsn=input.dsn,
            environment=input.environment or info.environment,
            allow_writes=True,
        )
        target.assert_writable()
        if target.is_nosql:
            report = self._nosql(target).cleanup(input)
            report = {"target": target.summary(), "mode": "journal", **report}
            mark_cleaned(info, self.store)
            if self.run_dir:
                atomic_write_json(
                    ensure_dir(self.run_dir / "artifacts") / "cleanup_report.json", report
                )
            self.audit.record(
                action="cleanup-nosql",
                sql="MongoDB delete_many / Redis delete",
                safe=True,
                reason="按记录的 _id/key 清理注入数据",
                metadata={"session_id": info.session_id, "deleted": report.get("deleted", {})},
            )
            return report
        if info.dsn_masked != target.masked_dsn:
            raise SandboxViolation(
                "清理目标与造数会话的 DSN 不一致，拒绝执行。",
                hint=f"会话 DSN：{info.dsn_masked}，当前：{target.masked_dsn}",
            )
        deleted: dict[str, int] = {}
        mode = info.mode
        if mode == "snapshot" and info.snapshot_path:
            snapshot = Path(info.snapshot_path).resolve()
            allowed_dirs = [self.session_dir.resolve()]
            if self.config.database.snapshot_dir:
                allowed_dirs.append(self.config.resolve_path(self.config.database.snapshot_dir))
            if not any(snapshot == d or d in snapshot.parents for d in allowed_dirs):
                raise SandboxViolation(f"快照路径越界，拒绝恢复：{snapshot}")
            if not target.is_sqlite:
                raise SandboxViolation("快照回滚仅支持 SQLite。")
            engine = make_engine(target)
            engine.dispose()
            restore_sqlite_snapshot(target, snapshot)
            try:
                snapshot.unlink(missing_ok=True)
            except OSError:
                pass
            deleted = {"__snapshot_restored__": 1}
        else:
            deleted = self._delete_journaled_rows(target, info)
        mark_cleaned(info, self.store)
        report = {
            "session_id": info.session_id,
            "mode": mode,
            "deleted": deleted,
            "cleaned_at": info.cleaned_at,
            "target": target.summary(),
        }
        self.audit.record(
            action="cleanup-seed",
            sql="parameterized DELETE by recorded primary keys",
            safe=True,
            reason="按会话主键清理注入数据（或恢复 SQLite 快照）",
            metadata={"session_id": info.session_id, "deleted": deleted},
        )
        if self.run_dir:
            atomic_write_json(
                ensure_dir(self.run_dir / "artifacts") / "cleanup_report.json", report
            )
        return report

    def _delete_journaled_rows(self, target: DbTarget, info: SeedSessionInfo) -> dict[str, int]:
        grouped: dict[str, list[Any]] = defaultdict(list)
        for item in info.inserts:
            if item.get("pk_column") and item.get("pk") is not None:
                grouped[item["table"]].append(item["pk"])
        if not grouped:
            raise ToolError("会话没有可定位的主键，无法按日志清理；请在造数时启用 SQLite 快照。")
        engine = make_engine(target)
        metadata = MetaData()
        deleted: dict[str, int] = {}
        try:
            with engine.begin() as conn:
                from spec2manual.tools.db.sandbox import SqlGuard

                for table_name, pks in grouped.items():
                    table = Table(table_name, metadata, autoload_with=engine)
                    pk = next(iter(table.primary_key.columns), None)
                    if pk is None:
                        raise ToolError(f"表 {table_name} 没有主键，无法安全清理。")
                    statement = delete(table).where(pk.in_(pks))
                    safe_sql = SqlGuard.ensure_conditional_write(
                        str(statement.compile(dialect=engine.dialect)), action="DELETE"
                    )
                    self.audit.record(
                        action="cleanup-delete",
                        sql=safe_sql,
                        safe=True,
                        reason="按记录主键的条件删除，已通过 SQL 安全审查",
                        metadata={"table": table_name, "pk_count": len(pks)},
                    )
                    result = conn.execute(statement)
                    deleted[table_name] = int(result.rowcount or 0)
        finally:
            engine.dispose()
        return deleted

    def sessions(self, limit: int = 20) -> list[SeedSessionInfo]:
        return self.store.list(limit=limit)

    def write_run_artifacts(self) -> None:
        if not self.run_dir:
            return
        sessions = [item.model_dump() for item in self.sessions(limit=100)]
        atomic_write_json(ensure_dir(self.run_dir / "artifacts") / "db_sessions.json", sessions)


def _values_equal(actual: Any, expected: Any) -> bool:
    if actual == expected:
        return True
    if actual is None or expected is None:
        return False
    return str(actual) == str(expected)


def _jsonable(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    def convert(value: Any) -> Any:
        if isinstance(value, (str, int, float, bool)) or value is None:
            return value
        if isinstance(value, bytes):
            return f"<{len(value)} bytes>"
        return str(value)

    return [{key: convert(value) for key, value in row.items()} for row in rows]
