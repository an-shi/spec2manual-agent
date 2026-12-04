"""Business-rule-driven test data generation with deterministic rollback journal."""

from __future__ import annotations

import decimal
import logging
import random
import re
import uuid
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any

import yaml
from sqlalchemy import Table, insert, inspect, select
from sqlalchemy.engine import Engine
from sqlalchemy.exc import IntegrityError
from sqlalchemy.sql.sqltypes import Boolean, Date, DateTime, Float, Integer, Numeric, String, Text

from spec2manual.config import AppConfig
from spec2manual.errors import ToolError
from spec2manual.tools.db.models import (
    ColumnRule,
    DbSeedInput,
    SeedPlan,
    SeedSessionInfo,
    TableRule,
)
from spec2manual.tools.db.sandbox import DbTarget
from spec2manual.tools.db.session import (
    SessionStore,
    create_sqlite_snapshot,
    finish_session,
)
from spec2manual.utils import utc_now_iso

logger = logging.getLogger("spec2manual.db.seed")

SENSITIVE_HINTS = ("password", "passwd", "pwd", "secret", "token", "salt")
CHINESE_SURNAMES = "赵钱孙李周吴郑王冯陈褚卫蒋沈韩杨朱秦尤许何吕施张孔曹严华金魏陶姜"
CHINESE_GIVEN = ["子涵", "一诺", "欣怡", "梓轩", "雨桐", "浩然", "思远", "嘉怡", "俊杰", "诗涵"]
TASK_VERBS = ["整理", "核对", "提交", "复盘", "评审", "补充", "确认", "更新"]
TASK_OBJECTS = ["客户资料", "验收清单", "周报数据", "流程说明", "培训材料", "需求文档"]
REMARKS = [
    "由自动化验收流程生成，用于验证页面与数据结构。",
    "请负责人按计划完成，并在完成后同步结果。",
    "模拟真实业务场景的测试数据，任务结束后将自动清理。",
]


@dataclass
class ColumnGeneration:
    value: Any
    column: str
    sensitive: bool = False


@dataclass
class InsertRecord:
    table: str
    pk_column: str | None
    pk_value: Any
    alias: str = ""
    preview: dict[str, Any] = field(default_factory=dict)
    values: dict[str, Any] = field(default_factory=dict)


class SeedRunner:
    def __init__(
        self,
        *,
        config: AppConfig,
        target: DbTarget,
        engine: Engine,
        plan: SeedPlan,
        session_store: SessionStore,
        snapshot_dir: Path,
        seed: int | None = None,
    ) -> None:
        self.config = config
        self.target = target
        self.engine = engine
        self.plan = plan
        self.store = session_store
        self.snapshot_dir = snapshot_dir
        self.rng = random.Random(seed if seed is not None else plan.seed)
        self._tables: dict[str, Table] = {}
        self._alias_rows: dict[str, dict[str, Any]] = {}
        self._records: list[InsertRecord] = []
        self._warnings: list[str] = []
        self._global_seq = 0

    def _table(self, name: str) -> Table:
        if name not in self._tables:
            if name not in inspect(self.engine).get_table_names():
                raise ToolError(f"数据表不存在：{name}")
            self._tables[name] = Table(name, self._metadata(), autoload_with=self.engine)
        return self._tables[name]

    def _metadata(self):
        from sqlalchemy import MetaData

        if not hasattr(self, "_meta"):
            self._meta = MetaData()
        return self._meta

    def _ordered_tables(self) -> list[str]:
        planned = list(self.plan.tables)
        parents: dict[str, set[str]] = {name: set() for name in planned}
        for name in planned:
            table = self._table(name)
            for fk in table.foreign_keys:
                parent = fk.column.table.name
                if parent in parents and parent != name:
                    parents[name].add(parent)
        result: list[str] = []
        remaining = dict(parents)
        while remaining:
            ready = sorted(n for n, ps in remaining.items() if not (ps & set(remaining)))
            if not ready:
                # Cycle: deterministic fallback, explicit FK generation may still work
                # if values are supplied; warn instead of failing hard.
                self._warnings.append(
                    f"检测到外键循环依赖：{sorted(remaining)}，按配置顺序生成。"
                )
                ready = sorted(remaining)
            for name in ready:
                result.append(name)
                remaining.pop(name, None)
        return result

    def run(self, *, input: DbSeedInput, session_id: str) -> SeedSessionInfo:
        self.target.assert_writable()
        info = SeedSessionInfo(
            session_id=session_id,
            dsn_masked=self.target.masked_dsn,
            environment=self.target.environment,
            mode="none",
            started_at=utc_now_iso(),
            warnings=[],
        )
        if input.dry_run:
            preview = self._preview()
            info.tables = preview["tables"]
            info.aliases = preview["aliases"]
            info.warnings.extend(preview["warnings"])
            info.mode = "none"
            info.finished_at = utc_now_iso()
            self.store.save(info)
            return info

        snapshot_path = None
        mode = self.config.database.snapshot_mode
        if input.snapshot and self.target.is_sqlite and mode in {"auto", "snapshot"}:
            snapshot_path = create_sqlite_snapshot(self.target, self.snapshot_dir, session_id)
            if snapshot_path:
                info.mode = "snapshot"
                info.snapshot_path = str(snapshot_path)
        if info.mode == "none":
            info.mode = "journal"

        try:
            with self.engine.connect() as conn:
                transaction = conn.begin()
                try:
                    for table_name in self._ordered_tables():
                        rule = self.plan.tables[table_name]
                        self._seed_table(conn, table_name, rule)
                    transaction.commit()
                except Exception:
                    transaction.rollback()
                    raise
        except Exception as exc:
            # A failed generation must not leave half data behind. SQLite gets
            # a full snapshot restore, external DBs rely on the transaction.
            if snapshot_path:
                import contextlib

                from spec2manual.tools.db.session import restore_sqlite_snapshot

                self.engine.dispose()
                with contextlib.suppress(Exception):
                    restore_sqlite_snapshot(self.target, snapshot_path)
            raise ToolError(
                f"测试数据生成失败，事务已回滚：{type(exc).__name__}: {exc}",
                hint="检查 seed_rules.yaml 中必填字段、外键引用和唯一约束。",
            ) from exc

        counts: dict[str, int] = defaultdict(int)
        for record in self._records:
            counts[record.table] += 1
        info.tables = dict(counts)
        info.aliases = self._alias_rows
        info.inserts = [
            {
                "table": r.table,
                "pk_column": r.pk_column,
                "pk": r.pk_value,
                "alias": r.alias,
                "preview": r.preview,
            }
            for r in self._records
        ]
        info.warnings = list(self._warnings)
        finish_session(info, self.store)
        return info

    def _preview(self) -> dict[str, Any]:
        tables: dict[str, int] = {}
        aliases: dict[str, dict[str, Any]] = {}
        for table_name in self._ordered_tables():
            rule = self.plan.tables[table_name]
            tables[table_name] = rule.count
            if rule.alias:
                aliases[rule.alias] = {"__dry_run__": True, "table": table_name, "count": rule.count}
        return {"tables": tables, "aliases": aliases, "warnings": list(self._warnings)}

    # ------------------------------------------------------------------ generation
    def _seed_table(self, conn, table_name: str, rule: TableRule) -> None:
        table = self._table(table_name)
        for row_index in range(rule.count):
            self._global_seq += 1
            inserted = self._insert_with_retry(conn, table, rule, row_index)
            self._records.append(inserted)
            row = inserted.values.copy()
            row[inserted.pk_column] = inserted.pk_value if inserted.pk_column is not None else None
            alias = rule.alias or table_name
            if alias not in self._alias_rows:
                self._alias_rows[alias] = row
            if rule.alias:
                self._alias_rows[f"{rule.alias}_{row_index + 1}"] = row
            # A table name alias is useful when a child FK points at a parent
            # that was not given an explicit alias.
            self._alias_rows.setdefault(table_name, row)

    def _insert_with_retry(self, conn, table: Table, rule: TableRule, row_index: int) -> InsertRecord:
        attempts = 4
        last_error: Exception | None = None
        for attempt in range(attempts):
            seq = self._global_seq + (attempt * 1000)
            values: dict[str, Any] = {}
            try:
                for column in table.columns:
                    if column.name in rule.columns:
                        generated = self._generate(column.name, rule.columns[column.name], column, seq)
                        if generated.value is not None:
                            values[column.name] = generated.value
                        continue
                    if self._should_skip(column):
                        continue
                    generated = self._generate(column.name, ColumnRule(generator="auto"), column, seq)
                    if generated.value is not None:
                        values[column.name] = generated.value
                with conn.begin_nested():
                    result = conn.execute(insert(table).values(**values))
                pk_column = self._pk_column(table)
                pk_value = None
                if pk_column is not None:
                    try:
                        pk_value = result.inserted_primary_key[0]
                    except Exception:
                        pk_value = values.get(pk_column.name)
                preview = {
                    k: self._redact_value(k, v)
                    for k, v in values.items()
                }
                if pk_column is not None and pk_column.name not in preview:
                    preview[pk_column.name] = pk_value
                return InsertRecord(
                    table=table.name,
                    pk_column=pk_column.name if pk_column is not None else None,
                    pk_value=pk_value,
                    alias=rule.alias or table.name,
                    preview=preview,
                    values=dict(values),
                )
            except IntegrityError as exc:
                last_error = exc
                logger.debug("唯一约束冲突，重试 %s 行 %s（第 %s 次）", table.name, row_index, attempt + 1)
                continue
        raise ToolError(
            f"生成表 {table.name} 第 {row_index + 1} 行时违反唯一/非空约束：{last_error}",
            hint="为唯一字段使用 pattern/email 等带 {seq} 的生成器，或补充明确规则。",
        )

    @staticmethod
    def _pk_column(table: Table):
        return next(iter(table.primary_key.columns), None) if table.primary_key else None

    @staticmethod
    def _should_skip(column) -> bool:
        if column.primary_key and (column.autoincrement is True or column.autoincrement == "auto"):
            return True
        if column.nullable:
            return True
        if column.server_default is not None or column.default is not None:
            return True
        return False

    def _generate(self, name: str, rule: ColumnRule, column, seq: int) -> ColumnGeneration:
        generator = rule.generator.lower()
        if generator in {"auto", ""}:
            value = self._auto_value(name, column, seq)
        elif generator in {"constant", "const", "fixed"}:
            value = rule.value
        elif generator in {"pattern", "template"}:
            template = str(rule.value if rule.value is not None else "")
            value = template.format(
                seq=seq,
                n=seq,
                prefix=rule.prefix or self.plan.prefix,
                suffix=rule.suffix,
            )
        elif generator in {"choice", "enum", "random_choice"}:
            if not rule.values:
                raise ToolError(f"{column.table.name}.{name} 使用 choice 但未提供 values。")
            value = self.rng.choice(rule.values)
        elif generator in {"int", "integer", "number"}:
            low = int(rule.min if rule.min is not None else 1)
            high = int(rule.max if rule.max is not None else 999)
            value = self.rng.randint(min(low, high), max(low, high))
        elif generator in {"float", "decimal"}:
            low = float(rule.min if rule.min is not None else 0.0)
            high = float(rule.max if rule.max is not None else 999.0)
            value = round(self.rng.uniform(low, high), 2)
        elif generator in {"bool", "boolean"}:
            value = self.rng.choice([True, False])
        elif generator in {"date"}:
            value = self._date_range(rule)
        elif generator in {"datetime", "now"}:
            value = datetime.now().replace(microsecond=0) if generator == "now" else datetime.now().replace(microsecond=0) - timedelta(
                days=self.rng.randint(0, 30)
            )
        elif generator in {"email"}:
            value = f"{rule.prefix or 'qa'}{seq}@example.test"
        elif generator in {"phone", "mobile"}:
            value = f"138{seq:08d}"[:11]
        elif generator in {"uuid", "guid"}:
            value = str(uuid.uuid4())
        elif generator in {"sequence", "seq"}:
            value = seq
        elif generator in {"reference", "ref", "foreign_key"}:
            if not rule.alias:
                raise ToolError(f"{column.table.name}.{name} 的 reference 规则必须指定 alias。")
            row = self._alias_rows.get(rule.alias)
            if row is None:
                raise ToolError(
                    f"无法解析外键引用 {rule.alias}.{rule.column}（表 {column.table.name}.{name}）。",
                    hint="确保被引用表在 seed_rules.yaml 中先出现，并设置 alias。",
                )
            value = row.get(rule.column)
            if value is None:
                raise ToolError(f"外键引用 {rule.alias}.{rule.column} 为空值。")
        else:
            raise ToolError(f"未知生成器 {rule.generator!r}（字段 {column.table.name}.{name}）。")

        value = self._coerce(column, value, seq)
        sensitive = any(hint in name.lower() for hint in SENSITIVE_HINTS)
        return ColumnGeneration(value=value, column=name, sensitive=sensitive)

    def _auto_value(self, name: str, column, seq: int) -> Any:
        lower = name.lower()
        if lower in {"id", "pk", "uid"}:
            pk = self._pk_column(column.table)
            if pk and pk.name == name and column.autoincrement is True:
                return None
            return seq
        if lower.endswith("_id") or lower == "parent_id":
            fk = next(iter(column.foreign_keys), None)
            if fk is not None:
                parent_table = fk.column.table.name
                parent_pk = fk.column.name
                row = self._alias_rows.get(parent_table)
                if row is None:
                    row = self._first_existing_row(parent_table)
                if row is not None:
                    return row.get(parent_pk)
                self._warnings.append(
                    f"字段 {column.table.name}.{name} 无可引用父行，使用 NULL/默认值；请补充 reference 规则。"
                )
                return None
        if lower in {"username", "login", "account", "user_name"}:
            return f"{self.plan.prefix.lower()}_{seq}"
        if any(hint in lower for hint in ("password", "passwd", "pwd")):
            return "Demo@12345"
        if lower in {"email", "mail"}:
            return f"{self.plan.prefix.lower()}{seq}@example.test"
        if any(hint in lower for hint in ("phone", "mobile", "tel")):
            return f"138{seq:08d}"[:11]
        if "display_name" in lower or lower in {"name", "real_name", "full_name", "username_cn"}:
            surname = self.rng.choice(CHINESE_SURNAMES)
            return surname + self.rng.choice(CHINESE_GIVEN)
        if any(hint in lower for hint in ("title", "subject", "name")):
            return f"{self.rng.choice(TASK_VERBS)}{self.rng.choice(TASK_OBJECTS)}-{seq}"
        if any(hint in lower for hint in ("desc", "remark", "note", "content", "summary")):
            return self.rng.choice(REMARKS)
        if lower in {"status", "state"}:
            return "active"
        if lower in {"priority", "level"}:
            return self.rng.choice(["low", "medium", "high"])
        if lower in {"role", "type", "category", "kind"}:
            return "member"
        if any(hint in lower for hint in ("created_at", "updated_at", "created", "updated", "time")):
            return datetime.now().replace(microsecond=0)
        if any(hint in lower for hint in ("url", "link", "website")):
            return "https://example.test/item/" + str(seq)
        if any(hint in lower for hint in ("code", "no", "number", "sn")):
            return f"QA{seq:06d}"
        if any(hint in lower for hint in ("amount", "price", "score", "count", "qty", "quantity")):
            return self.rng.randint(1, 999)
        return f"{self.plan.prefix}-{column.table.name}-{seq}"

    def _first_existing_row(self, table_name: str) -> dict[str, Any] | None:
        try:
            table = self._table(table_name)
            with self.engine.connect() as conn:
                row = conn.execute(select(table).limit(1)).mappings().first()
                return dict(row) if row else None
        except Exception:
            return None

    def _date_range(self, rule: ColumnRule) -> date:
        if isinstance(rule.min, (date, datetime)):
            start = rule.min.date() if isinstance(rule.min, datetime) else rule.min
        elif rule.min:
            start = date.fromisoformat(str(rule.min))
        else:
            start = date.today() - timedelta(days=30)
        if isinstance(rule.max, (date, datetime)):
            end = rule.max.date() if isinstance(rule.max, datetime) else rule.max
        elif rule.max:
            end = date.fromisoformat(str(rule.max))
        else:
            end = start + timedelta(days=30)
        days = max(0, (end - start).days)
        return start + timedelta(days=self.rng.randint(0, days))

    def _coerce(self, column, value: Any, seq: int) -> Any:
        if value is None:
            return None
        try:
            if isinstance(column.type, Boolean):
                if isinstance(value, str):
                    return value.lower() in {"1", "true", "yes", "y", "on"}
                return bool(value)
            if isinstance(column.type, Integer):
                return int(value)
            if isinstance(column.type, Numeric):
                return decimal.Decimal(str(value))
            if isinstance(column.type, Float):
                return float(value)
            if isinstance(column.type, DateTime):
                if isinstance(value, datetime):
                    return value
                if isinstance(value, date):
                    return datetime.combine(value, datetime.min.time())
                return datetime.fromisoformat(str(value).replace("Z", "+00:00"))
            if isinstance(column.type, Date):
                if isinstance(value, datetime):
                    return value.date()
                if isinstance(value, date):
                    return value
                return date.fromisoformat(str(value)[:10])
            if isinstance(column.type, (String, Text)):
                text_value = str(value)
                length = getattr(column.type, "length", None)
                if length and len(text_value) > length:
                    text_value = text_value[:length]
                return text_value
        except (TypeError, ValueError, decimal.InvalidOperation) as exc:
            raise ToolError(
                f"字段 {column.table.name}.{column.name} 的值 {value!r} 无法转换为 {column.type}: {exc}"
            ) from exc
        return value

    @staticmethod
    def _redact_value(column: str, value: Any) -> Any:
        if any(hint in column.lower() for hint in SENSITIVE_HINTS):
            return "***"
        if isinstance(value, (date, datetime)):
            return value.isoformat()
        if isinstance(value, decimal.Decimal):
            return str(value)
        return value


def load_seed_plan(path: Path) -> SeedPlan:
    if not path.exists():
        raise ToolError(f"造数规则文件不存在：{path}")
    try:
        data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
        return SeedPlan.model_validate(data)
    except Exception as exc:
        raise ToolError(f"造数规则解析失败：{path}：{exc}") from exc


def suggest_seed_plan(schema: dict[str, Any], *, prefix: str = "QA") -> SeedPlan:
    """Derive a conservative plan from DDL; callers may persist and refine it."""
    tables: dict[str, TableRule] = {}
    fk_aliases: dict[str, str] = {}
    for table in schema.get("tables", []):
        name = table.get("name")
        if not name:
            continue
        alias = re.sub(r"[^A-Za-z0-9_]", "_", name.lower()) or f"tbl_{len(tables)}"
        fk_aliases[name] = alias
    for table in schema.get("tables", []):
        name = table.get("name")
        if not name:
            continue
        columns: dict[str, ColumnRule] = {}
        for column in table.get("columns", []):
            if not column.get("nullable") and not column.get("primary_key"):
                columns[column["name"]] = ColumnRule(generator="auto")
        tables[name] = TableRule(alias=fk_aliases[name], count=1, columns=columns)
    # Rewrite auto FK columns into explicit references where the parent is planned.
    for table in schema.get("tables", []):
        name = table.get("name")
        if name not in tables:
            continue
        for fk in table.get("foreign_keys", []):
            parent = fk.get("referred_table")
            if parent in tables and fk.get("columns"):
                child_col = fk["columns"][0]
                tables[name].columns[child_col] = ColumnRule(
                    generator="reference",
                    alias=tables[parent].alias,
                    column=(fk.get("referred_columns") or ["id"])[0],
                )
    return SeedPlan(prefix=prefix, tables=tables)
