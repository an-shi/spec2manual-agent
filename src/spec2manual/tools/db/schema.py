"""Read-only database introspection with portable DDL reconstruction."""

from __future__ import annotations

from typing import Any

from sqlalchemy import MetaData, Table, func, inspect, select
from sqlalchemy.engine import Engine
from sqlalchemy.schema import CreateTable

from spec2manual.utils import utc_now_iso

INTERNAL_TABLES = {"sqlite_sequence", "sqlite_stat1", "alembic_version", "flyway_schema_history"}


def _quote_identifier(engine: Engine, name: str) -> str:
    return engine.dialect.identifier_preparer.quote(name)


def _sqlite_ddl(engine: Engine, tables: list[str]) -> dict[str, str]:
    ddl: dict[str, str] = {}
    with engine.connect() as conn:
        for table in tables:
            row = conn.exec_driver_sql(
                "SELECT sql FROM sqlite_master WHERE type='table' AND name=?", (table,)
            ).first()
            if row and row[0]:
                ddl[table] = str(row[0]).strip() + ";"
            indexes = conn.exec_driver_sql(
                "SELECT sql FROM sqlite_master WHERE type='index' AND tbl_name=? AND sql IS NOT NULL",
                (table,),
            ).fetchall()
            for idx in indexes:
                if idx[0]:
                    ddl[table] += "\n" + str(idx[0]).strip() + ";"
    return ddl


def _show_create(engine: Engine, tables: list[str]) -> dict[str, str]:
    ddl: dict[str, str] = {}
    with engine.connect() as conn:
        for table in tables:
            quoted = _quote_identifier(engine, table)
            try:
                row = conn.exec_driver_sql(f"SHOW CREATE TABLE {quoted}").first()
                if row and len(row) > 1:
                    ddl[table] = str(row[1]).strip() + ";"
            except Exception:
                continue
    return ddl


def _compiled_ddl(engine: Engine, tables: list[str]) -> dict[str, str]:
    metadata = MetaData()
    ddl: dict[str, str] = {}
    for table_name in tables:
        try:
            table = Table(table_name, metadata, autoload_with=engine)
            ddl[table_name] = str(CreateTable(table).compile(dialect=engine.dialect)).strip() + ";"
        except Exception:
            continue
    return ddl


def build_ddl(engine: Engine, tables: list[str]) -> dict[str, str]:
    dialect = engine.dialect.name
    if dialect == "sqlite":
        return _sqlite_ddl(engine, tables)
    if dialect in {"mysql", "mariadb"}:
        result = _show_create(engine, tables)
        if result:
            return result
    return _compiled_ddl(engine, tables)


def introspect(engine: Engine, *, include_ddl: bool = True, include_row_counts: bool = False) -> dict[str, Any]:
    inspector = inspect(engine)
    table_names = [
        name for name in inspector.get_table_names() if name not in INTERNAL_TABLES
    ][:200]
    tables: list[dict[str, Any]] = []
    for name in table_names:
        try:
            columns = []
            for column in inspector.get_columns(name):
                columns.append(
                    {
                        "name": column.get("name"),
                        "type": str(column.get("type") or ""),
                        "nullable": bool(column.get("nullable", True)),
                        "default": str(column.get("default")) if column.get("default") is not None else None,
                        "primary_key": False,
                    }
                )
            pk = inspector.get_pk_constraint(name).get("constrained_columns") or []
            pk_set = set(pk)
            for column in columns:
                column["primary_key"] = column["name"] in pk_set
            fks = []
            for fk in inspector.get_foreign_keys(name):
                fks.append(
                    {
                        "columns": fk.get("constrained_columns") or [],
                        "referred_table": fk.get("referred_table"),
                        "referred_columns": fk.get("referred_columns") or [],
                        "name": fk.get("name"),
                    }
                )
            indexes = []
            try:
                for index in inspector.get_indexes(name):
                    indexes.append(
                        {
                            "name": index.get("name"),
                            "columns": index.get("column_names") or [],
                            "unique": bool(index.get("unique", False)),
                        }
                    )
            except Exception:
                pass
            row_count = None
            if include_row_counts:
                try:
                    table = Table(name, MetaData(), autoload_with=engine)
                    with engine.connect() as conn:
                        row_count = int(conn.execute(select(func.count()).select_from(table)).scalar_one())
                except Exception:
                    row_count = None
            tables.append(
                {
                    "name": name,
                    "columns": columns,
                    "primary_key": pk,
                    "foreign_keys": fks,
                    "indexes": indexes,
                    "row_count": row_count,
                }
            )
        except Exception as exc:
            tables.append({"name": name, "error": str(exc), "columns": []})

    ddl = build_ddl(engine, table_names) if include_ddl else {}
    return {
        "dialect": engine.dialect.name,
        "version": engine.dialect.server_version_info,
        "generated_at": utc_now_iso(),
        "tables": tables,
        "ddl": ddl,
        "table_count": len(tables),
    }


def schema_markdown(schema: dict[str, Any]) -> str:
    lines = [f"# 数据库结构（{schema.get('dialect')}）", ""]
    for table in schema.get("tables", []):
        lines.append(f"## {table['name']}")
        lines.append("")
        lines.append("| 字段 | 类型 | 可空 | 主键 | 默认值 |")
        lines.append("| --- | --- | --- | --- | --- |")
        for column in table.get("columns", []):
            lines.append(
                f"| {column.get('name')} | {column.get('type')} | "
                f"{'是' if column.get('nullable') else '否'} | "
                f"{'是' if column.get('primary_key') else ''} | "
                f"{column.get('default') or ''} |"
            )
        for fk in table.get("foreign_keys", []):
            lines.append(
                f"\n- 外键：{', '.join(fk['columns'])} → "
                f"{fk['referred_table']}({', '.join(fk['referred_columns'])})"
            )
        lines.append("")
    if schema.get("ddl"):
        lines.append("## DDL")
        lines.append("")
        for table, ddl in schema["ddl"].items():
            lines.append(f"### {table}")
            lines.append("```sql")
            lines.append(ddl)
            lines.append("```")
    return "\n".join(lines)
