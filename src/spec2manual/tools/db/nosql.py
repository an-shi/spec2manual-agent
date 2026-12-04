"""MongoDB / Redis adapters for the native database tools.

Operations are intentionally conservative: test/schema/seed/validate/cleanup are
implemented for test databases; full backup/restore is handled by
``DatabaseBackupManager``. Optional drivers are installed via extras.
"""

from __future__ import annotations

import random
import re
from datetime import datetime
from pathlib import Path
from typing import Any

from spec2manual.config import AppConfig
from spec2manual.errors import SandboxViolation, ToolError
from spec2manual.tools.db.backup import SqlAudit
from spec2manual.tools.db.models import (
    CheckSpec,
    DbCleanupInput,
    DbSchemaInput,
    DbSeedInput,
    DbTestInput,
    DbValidateInput,
    SeedPlan,
    SeedSessionInfo,
    TableRule,
)
from spec2manual.tools.db.sandbox import DbTarget
from spec2manual.tools.db.seed import load_seed_plan
from spec2manual.tools.db.session import SessionStore, finish_session, mark_cleaned
from spec2manual.utils import ensure_dir, utc_now_iso

SENSITIVE_HINTS = ("password", "passwd", "pwd", "secret", "token", "salt")


class NoSqlService:
    def __init__(
        self,
        config: AppConfig,
        target: DbTarget,
        *,
        session_store: SessionStore,
        run_dir: Path | None = None,
        audit: SqlAudit | None = None,
    ) -> None:
        self.config = config
        self.target = target
        self.store = session_store
        self.run_dir = run_dir
        self.audit = audit
        self.rng = random.Random(self.config.workflow.seed)

    def test(self, input: DbTestInput) -> dict[str, Any]:
        if self.target.backend == "mongodb":
            client = self._mongo()
            try:
                client.admin.command("ping")
                names = client[self.target.database].list_collection_names()
                version = client.server_info().get("version", "")
            finally:
                client.close()
            return {
                "ok": True,
                "target": self.target.summary(),
                "server": {"dialect": "mongodb", "version": version, "driver": "pymongo"},
                "table_count": len(names),
                "tables": names,
            }
        client = self._redis()
        try:
            client.ping()
            version = client.info().get("redis_version", "")
            keys = client.dbsize()
        finally:
            client.close()
        return {
            "ok": True,
            "target": self.target.summary(),
            "server": {"dialect": "redis", "version": version, "driver": "redis-py"},
            "table_count": 1,
            "tables": [f"redis-db-{self.target.database}"],
            "key_count": keys,
        }

    def schema(self, input: DbSchemaInput) -> dict[str, Any]:
        if self.target.backend == "mongodb":
            client = self._mongo()
            try:
                db = client[self.target.database]
                tables = []
                for name in db.list_collection_names()[:200]:
                    sample = list(db[name].find({}).limit(20))
                    fields: dict[str, str] = {}
                    for doc in sample:
                        for key, value in doc.items():
                            fields.setdefault(key, type(value).__name__)
                    tables.append(
                        {
                            "name": name,
                            "columns": [
                                {"name": key, "type": value, "nullable": True, "default": None, "primary_key": key == "_id"}
                                for key, value in fields.items()
                            ],
                            "primary_key": ["_id"],
                            "foreign_keys": [],
                            "indexes": [],
                            "row_count": db[name].count_documents({}) if input.include_row_counts else None,
                        }
                    )
                return {
                    "dialect": "mongodb",
                    "version": None,
                    "generated_at": utc_now_iso(),
                    "tables": tables,
                    "ddl": {},
                    "table_count": len(tables),
                    "target": self.target.summary(),
                }
            finally:
                client.close()
        client = self._redis()
        try:
            keys = []
            types: dict[str, int] = {}
            for index, key in enumerate(client.scan_iter("*")):
                if index >= 100:
                    break
                kind = client.type(key)
                types[kind] = types.get(kind, 0) + 1
                keys.append({"key": key, "type": kind})
            return {
                "dialect": "redis",
                "version": client.info().get("redis_version", ""),
                "generated_at": utc_now_iso(),
                "tables": [
                    {
                        "name": f"redis-db-{self.target.database}",
                        "columns": [
                            {"name": "key", "type": "string", "nullable": False, "default": None, "primary_key": True},
                            {"name": "type", "type": "string", "nullable": False, "default": None, "primary_key": False},
                        ],
                        "primary_key": ["key"],
                        "foreign_keys": [],
                        "indexes": [],
                        "row_count": client.dbsize(),
                    }
                ],
                "ddl": {},
                "table_count": 1,
                "keyspace_sample": keys,
                "types": types,
                "target": self.target.summary(),
            }
        finally:
            client.close()

    def suggest_plan(self) -> dict[str, Any]:
        if self.target.backend == "mongodb":
            client = self._mongo()
            try:
                names = client[self.target.database].list_collection_names()
            finally:
                client.close()
            tables = {
                name: {"alias": re.sub(r"[^A-Za-z0-9_]", "_", name.lower()) or "collection", "count": 1}
                for name in names[:30]
            }
            return {"plan": SeedPlan(prefix="QA", tables=tables).model_dump(), "tables": names}
        return {
            "plan": SeedPlan(prefix="QA", tables={"cache": {"alias": "cache", "count": 1}}).model_dump(),
            "tables": [f"redis-db-{self.target.database}"],
            "note": "Redis 造数使用 key/hash 模板，建议手工编写规则。",
        }

    # ------------------------------------------------------------------ seed
    def seed(self, input: DbSeedInput) -> SeedSessionInfo:
        self.target.assert_writable()
        plan = input.plan
        if plan is None and input.plan_path:
            path = Path(input.plan_path)
            if not path.is_absolute():
                path = (self.config.base_dir / path).resolve()
            plan = load_seed_plan(path)
        if plan is None and self.config.seed_plan_path:
            plan = load_seed_plan(self.config.seed_plan_path)
        if plan is None:
            raise ToolError("未提供造数规则。")
        session_id = input.session_id or self.store.new_id()
        if self.audit:
            self.audit.record(
                action="seed-nosql",
                sql="MongoDB/Redis driver insert",
                safe=True,
                reason="仅测试库写入；记录 _id/key 供后续清理",
                metadata={"session_id": session_id, "tables": list(plan.tables)},
            )
        if input.dry_run:
            info = SeedSessionInfo(
                session_id=session_id,
                dsn_masked=self.target.masked_dsn,
                environment=self.target.environment,
                mode="none",
                started_at=utc_now_iso(),
                tables={name: rule.count for name, rule in plan.tables.items()},
                aliases={},
                warnings=["dry-run：未写入非关系型数据库"],
            )
            info.finished_at = utc_now_iso()
            self.store.save(info)
            return info
        if self.target.backend == "mongodb":
            info = self._seed_mongo(plan, session_id)
        else:
            info = self._seed_redis(plan, session_id)
        finish_session(info, self.store)
        if self.run_dir:
            from spec2manual.utils import atomic_write_json

            atomic_write_json(ensure_dir(self.run_dir / "artifacts") / "seed_session.json", info.model_dump())
        return info

    def _seed_mongo(self, plan: SeedPlan, session_id: str) -> SeedSessionInfo:
        client = self._mongo()
        info = SeedSessionInfo(
            session_id=session_id,
            dsn_masked=self.target.masked_dsn,
            environment=self.target.environment,
            mode="journal",
            started_at=utc_now_iso(),
        )
        try:
            db = client[self.target.database]
            aliases: dict[str, dict[str, Any]] = {}
            seq = 0
            for table_name, rule in plan.tables.items():
                count = 0
                for row_index in range(rule.count):
                    seq += 1
                    doc = self._generate_doc(rule, seq, aliases)
                    doc.pop("_id", None)
                    result = db[table_name].insert_one(doc)
                    row = {**doc, "_id": str(result.inserted_id)}
                    alias = rule.alias or table_name
                    aliases.setdefault(alias, row)
                    aliases[f"{alias}_{row_index + 1}"] = row
                    aliases.setdefault(table_name, row)
                    info.inserts.append(
                        {
                            "table": table_name,
                            "pk_column": "_id",
                            "pk": str(result.inserted_id),
                            "alias": alias,
                            "preview": {
                                key: ("***" if any(h in key.lower() for h in SENSITIVE_HINTS) else value)
                                for key, value in doc.items()
                            },
                        }
                    )
                    count += 1
                info.tables[table_name] = count
            info.aliases = aliases
        finally:
            client.close()
        return info

    def _seed_redis(self, plan: SeedPlan, session_id: str) -> SeedSessionInfo:
        client = self._redis()
        info = SeedSessionInfo(
            session_id=session_id,
            dsn_masked=self.target.masked_dsn,
            environment=self.target.environment,
            mode="journal",
            started_at=utc_now_iso(),
        )
        try:
            aliases: dict[str, dict[str, Any]] = {}
            seq = 0
            for table_name, rule in plan.tables.items():
                count = 0
                for row_index in range(rule.count):
                    seq += 1
                    row = self._generate_doc(rule, seq, aliases)
                    key = f"{table_name}:{seq}"
                    client.hset(key, mapping={k: str(v) for k, v in row.items() if v is not None})
                    alias = rule.alias or table_name
                    row_with_key = {**row, "id": key, "key": key}
                    aliases.setdefault(alias, row_with_key)
                    aliases[f"{alias}_{row_index + 1}"] = row_with_key
                    aliases.setdefault(table_name, row_with_key)
                    info.inserts.append(
                        {
                            "table": table_name,
                            "pk_column": "key",
                            "pk": key,
                            "alias": alias,
                            "preview": {
                                k: ("***" if any(h in k.lower() for h in SENSITIVE_HINTS) else v)
                                for k, v in row.items()
                            },
                        }
                    )
                    count += 1
                info.tables[table_name] = count
            info.aliases = aliases
        finally:
            client.close()
        return info

    def _generate_doc(self, rule: TableRule, seq: int, aliases: dict[str, dict[str, Any]]) -> dict[str, Any]:
        doc: dict[str, Any] = {}
        for name, column in rule.columns.items():
            generator = column.generator.lower()
            if generator in {"constant", "const"}:
                value = column.value
            elif generator == "pattern":
                value = str(column.value or "").format(seq=seq, n=seq, prefix=column.prefix or "QA", suffix=column.suffix)
            elif generator in {"choice", "enum"}:
                value = self.rng.choice(column.values or ["qa"])
            elif generator in {"int", "integer"}:
                value = self.rng.randint(int(column.min or 1), int(column.max or 999))
            elif generator in {"bool", "boolean"}:
                value = self.rng.choice([True, False])
            elif generator in {"email"}:
                value = f"qa{seq}@example.test"
            elif generator in {"phone", "mobile"}:
                value = f"138{seq:08d}"[:11]
            elif generator in {"reference", "ref", "foreign_key"}:
                row = aliases.get(column.alias or "")
                if not row:
                    raise ToolError(f"无法解析非关系型引用 alias={column.alias!r}")
                value = row.get(column.column or "id")
            elif generator in {"sequence", "seq"}:
                value = seq
            elif generator in {"now", "datetime"}:
                value = datetime.now().replace(microsecond=0).isoformat()
            else:
                value = self._auto_value(name, seq)
            doc[name] = value
        if not doc:
            doc = {"name": f"QA-{seq}", "status": "active"}
        return doc

    @staticmethod
    def _auto_value(name: str, seq: int) -> Any:
        lower = name.lower()
        if "email" in lower:
            return f"qa{seq}@example.test"
        if "phone" in lower or "mobile" in lower:
            return f"138{seq:08d}"[:11]
        if "username" in lower or lower in {"login", "account"}:
            return f"qa_{seq}"
        if "status" in lower or "state" in lower:
            return "active"
        if "title" in lower or "name" in lower:
            return f"QA 演示数据-{seq}"
        if "desc" in lower or "remark" in lower:
            return "由 Spec2Manual 非关系型造数生成"
        return f"QA-{seq}"

    # ------------------------------------------------------------------ validate
    def validate(self, input: DbValidateInput) -> dict[str, Any]:
        results = [self._check(check) for check in input.checks]
        return {
            "ok": all(item["passed"] for item in results),
            "target": self.target.summary(),
            "passed": all(item["passed"] for item in results),
            "checks": results,
        }

    def _check(self, check: CheckSpec) -> dict[str, Any]:
        result = {"name": check.name, "passed": False, "reason": "", "rows": [], "row_count": 0}
        try:
            if self.target.backend == "mongodb":
                if not check.collection:
                    raise ToolError("MongoDB 校验需要 collection 字段。")
                client = self._mongo()
                try:
                    collection = client[self.target.database][check.collection]
                    rows = list(collection.find(check.filter or {}).limit(self.config.database.max_rows))
                    count = collection.count_documents(check.filter or {})
                finally:
                    client.close()
                result["rows"] = [{k: str(v) for k, v in row.items()} for row in rows[:20]]
                result["row_count"] = count
                if check.expect.min_rows is not None and count < check.expect.min_rows:
                    result["reason"] = f"期望至少 {check.expect.min_rows} 行，实际 {count}"
                    return result
                if check.expect.max_rows is not None and count > check.expect.max_rows:
                    result["reason"] = f"期望至多 {check.expect.max_rows} 行，实际 {count}"
                    return result
                if check.expect.first_row:
                    if not rows:
                        result["reason"] = "查询无结果"
                        return result
                    for key, expected in check.expect.first_row.items():
                        actual = str(rows[0].get(key))
                        if actual != str(expected):
                            result["reason"] = f"{key}: 期望 {expected!r}，实际 {actual!r}"
                            return result
                result["passed"] = True
                result["reason"] = "通过"
                return result
            client = self._redis()
            try:
                pattern = check.collection or "*"
                keys = list(client.scan_iter(pattern))
                count = len(keys)
                result["row_count"] = count
                result["rows"] = [{"key": key} for key in keys[:20]]
            finally:
                client.close()
            if check.expect.min_rows is not None and count < check.expect.min_rows:
                result["reason"] = f"期望至少 {check.expect.min_rows} 个 key，实际 {count}"
                return result
            result["passed"] = True
            result["reason"] = "通过"
            return result
        except Exception as exc:
            result["reason"] = f"{type(exc).__name__}: {exc}"
            return result

    # ------------------------------------------------------------------ cleanup
    def cleanup(self, input: DbCleanupInput) -> dict[str, Any]:
        info = self.store.load(input.session_id)
        if info.dsn_masked != self.target.masked_dsn:
            raise SandboxViolation("清理目标与造数会话的 DSN 不一致，拒绝执行。")
        if info.cleaned_at:
            return {"already_cleaned": True, "session_id": info.session_id, "deleted": {}}
        if self.target.backend == "mongodb":
            from bson import ObjectId

            client = self._mongo()
            deleted = {}
            try:
                db = client[self.target.database]
                grouped: dict[str, list] = {}
                for item in info.inserts:
                    value = item.get("pk")
                    if value:
                        try:
                            value = ObjectId(value)
                        except Exception:
                            pass
                        grouped.setdefault(item["table"], []).append(value)
                for table, ids in grouped.items():
                    result = db[table].delete_many({"_id": {"$in": ids}})
                    deleted[table] = result.deleted_count
            finally:
                client.close()
        else:
            client = self._redis()
            try:
                keys = [item["pk"] for item in info.inserts if item.get("pk")]
                deleted = {"keys": client.delete(*keys) if keys else 0}
            finally:
                client.close()
        mark_cleaned(info, self.store)
        return {"session_id": info.session_id, "deleted": deleted, "mode": "journal"}

    # ------------------------------------------------------------------ clients
    def _mongo(self):
        try:
            from pymongo import MongoClient
        except ImportError as exc:
            raise SandboxViolation(
                "MongoDB 操作需要安装 pymongo：pip install -e \".[mongodb]\""
            ) from exc
        return MongoClient(self.target.dsn, serverSelectionTimeoutMS=5000)

    def _redis(self):
        try:
            import redis
        except ImportError as exc:
            raise SandboxViolation("Redis 操作需要安装 redis-py：pip install -e \".[redis]\"") from exc
        return redis.Redis.from_url(self.target.dsn, decode_responses=True)
