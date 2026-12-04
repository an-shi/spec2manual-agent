"""SQL audit trail and mandatory pre-task database backup/restore.

The workflow calls ``DatabaseBackupManager.create`` before any database
introspection or seeding. A failed backup raises ``BackupError`` and stops the
run before manual composition begins.
"""

from __future__ import annotations

import json
import os
import shutil
import sqlite3
import subprocess
from datetime import date, datetime, time
from decimal import Decimal
from pathlib import Path
from typing import Any

from pydantic import BaseModel, Field
from sqlalchemy import MetaData, delete, insert, select
from sqlalchemy.engine import make_url
from sqlalchemy.sql.sqltypes import Date, DateTime, Numeric, Time

from spec2manual.errors import BackupError
from spec2manual.tools.db.sandbox import DbTarget, SqlGuard, make_engine
from spec2manual.utils import atomic_write_json, ensure_dir, sha256_file, utc_now_iso

BACKUP_LABEL_SAFE = "pre-task"


class BackupInfo(BaseModel):
    backup_id: str
    label: str
    path: str
    format: str
    backend: str
    size_bytes: int = 0
    sha256: str = ""
    created_at: str = utc_now_iso()
    tables: list[str] = Field(default_factory=list)
    row_count: int = 0
    dsn_masked: str = ""
    warnings: list[str] = Field(default_factory=list)


class SqlAudit:
    """Append-only SQL decision trail; never stores full sensitive parameters."""

    def __init__(self, run_dir: Path | None, session_dir: Path | None = None) -> None:
        root = run_dir or session_dir
        self.path = (root / "artifacts" / "sql_audit.jsonl") if root else None
        if self.path:
            ensure_dir(self.path.parent)

    def record(
        self,
        *,
        action: str,
        sql: str,
        safe: bool,
        reason: str,
        metadata: dict[str, Any] | None = None,
    ) -> None:
        if not self.path:
            return
        payload = {
            "ts": utc_now_iso(),
            "action": action,
            "safe": safe,
            "reason": reason,
            "sql": sql[:4000],
            "metadata": metadata or {},
        }
        with self.path.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(payload, ensure_ascii=False, default=str) + "\n")


def _json_default(value: Any) -> Any:
    if isinstance(value, (datetime, date, time)):
        return value.isoformat()
    if isinstance(value, Decimal):
        return str(value)
    if isinstance(value, bytes):
        return {"__bytes__": value.hex()}
    return str(value)


def _restore_value(value: Any, column) -> Any:
    if value is None:
        return None
    try:
        if isinstance(column.type, DateTime):
            return datetime.fromisoformat(str(value))
        if isinstance(column.type, Date):
            return date.fromisoformat(str(value)[:10])
        if isinstance(column.type, Time):
            return time.fromisoformat(str(value))
        if isinstance(column.type, Numeric):
            return Decimal(str(value))
        return value
    except (TypeError, ValueError):
        return value


class DatabaseBackupManager:
    def __init__(self, *, run_dir: Path, audit: SqlAudit | None = None) -> None:
        self.run_dir = run_dir
        self.audit = audit
        self.backup_root = ensure_dir(run_dir / "backups")

    def create(self, target: DbTarget, *, label: str = BACKUP_LABEL_SAFE) -> BackupInfo:
        if target.backend == "mongodb":
            return self._create_mongo(target, label)
        if target.backend == "redis":
            return self._create_redis(target, label)
        if target.is_sqlite:
            return self._create_sqlite(target, label)
        native = self._create_native_dump(target, label)
        if native:
            return native
        return self._create_logical_sql(target, label)

    def restore(self, target: DbTarget, info: BackupInfo | dict[str, Any]) -> dict[str, Any]:
        if isinstance(info, dict):
            info = BackupInfo.model_validate(info)
        path = Path(info.path)
        if not path.exists():
            raise BackupError(f"备份文件不存在，无法恢复：{path}")
        if info.sha256 and sha256_file(path) != info.sha256:
            raise BackupError(f"备份文件校验失败（SHA256 不一致）：{path}")
        if self.audit:
            self.audit.record(
                action="restore-backup",
                sql=f"RESTORE FROM {path.name}",
                safe=True,
                reason="显式一键恢复任务开始前的整库备份",
                metadata={"backup_id": info.backup_id, "format": info.format},
            )
        if info.format == "sqlite-file":
            return self._restore_sqlite(target, path)
        if info.format == "pg-dump":
            return self._restore_pg(target, path)
        if info.format == "mysql-dump":
            return self._restore_mysql(target, path)
        if info.format == "logical-sql-json":
            return self._restore_logical_sql(target, path)
        if info.format == "mongo-json":
            return self._restore_mongo(target, path)
        if info.format == "redis-json":
            return self._restore_redis(target, path)
        raise BackupError(f"不支持的备份格式：{info.format}")

    # ------------------------------------------------------------------ SQLite
    def _create_sqlite(self, target: DbTarget, label: str) -> BackupInfo:
        if not target.sqlite_path or not target.sqlite_path.exists():
            raise BackupError(f"SQLite 数据库文件不存在，无法备份：{target.sqlite_path}")
        path = self.backup_root / f"{label}.db"
        source = sqlite3.connect(str(target.sqlite_path), timeout=30)
        dest = sqlite3.connect(str(path))
        try:
            source.backup(dest)
        except Exception as exc:
            raise BackupError(f"SQLite 整库备份失败：{exc}") from exc
        finally:
            dest.close()
            source.close()
        return self._finalize_info(target, path, label, "sqlite-file", tables=self._sqlite_tables(path))

    # ------------------------------------------------------------------ native dumps
    def _create_native_dump(self, target: DbTarget, label: str) -> BackupInfo | None:
        url = make_url(target.dsn)
        if target.backend == "postgresql" and shutil.which("pg_dump"):
            path = self.backup_root / f"{label}.dump"
            env = os.environ.copy()
            if url.password:
                env["PGPASSWORD"] = url.password
            command = [
                shutil.which("pg_dump") or "pg_dump",
                "--format=custom",
                "--no-owner",
                "--no-privileges",
                "--file", str(path),
                "--host", url.host or "localhost",
                "--port", str(url.port or 5432),
            ]
            if url.username:
                command += ["--username", url.username]
            command.append(url.database or "")
            try:
                result = subprocess.run(command, env=env, capture_output=True, timeout=600, check=False)
            except Exception as exc:
                self._safe_unlink(path)
                raise BackupError(f"pg_dump 执行失败：{exc}") from exc
            if result.returncode == 0 and path.exists():
                return self._finalize_info(target, path, label, "pg-dump")
            self._safe_unlink(path)
            if self.audit:
                self.audit.record(
                    action="backup-pg-dump",
                    sql="pg_dump",
                    safe=True,
                    reason=f"pg_dump 不可用或失败，回退逻辑备份：{result.stderr.decode(errors='ignore')[:300]}",
                )
        if target.backend in {"mysql", "mariadb"} and shutil.which("mysqldump"):
            path = self.backup_root / f"{label}.sql"
            env = os.environ.copy()
            if url.password:
                env["MYSQL_PWD"] = url.password
            command = [
                shutil.which("mysqldump") or "mysqldump",
                "--single-transaction",
                "--skip-lock-tables",
                "--routines",
                "--triggers",
                "--host", url.host or "localhost",
                "--port", str(url.port or 3306),
            ]
            if url.username:
                command += ["--user", url.username]
            command.append(url.database or "")
            try:
                with path.open("wb") as fh:
                    result = subprocess.run(
                        command, env=env, stdout=fh, stderr=subprocess.PIPE, timeout=600, check=False
                    )
            except Exception as exc:
                self._safe_unlink(path)
                raise BackupError(f"mysqldump 执行失败：{exc}") from exc
            if result.returncode == 0 and path.exists() and path.stat().st_size > 0:
                return self._finalize_info(target, path, label, "mysql-dump")
            self._safe_unlink(path)
            if self.audit:
                self.audit.record(
                    action="backup-mysqldump",
                    sql="mysqldump",
                    safe=True,
                    reason=f"mysqldump 不可用或失败，回退逻辑备份：{result.stderr.decode(errors='ignore')[:300]}",
                )
        return None

    def _finalize_info(
        self,
        target: DbTarget,
        path: Path,
        label: str,
        fmt: str,
        *,
        tables: list[str] | None = None,
        row_count: int = 0,
        warnings: list[str] | None = None,
    ) -> BackupInfo:
        if not path.exists() or path.stat().st_size <= 0:
            raise BackupError(f"备份文件写入失败：{path}")
        info = BackupInfo(
            backup_id=f"backup-{utc_now_iso().replace(':', '').replace('-', '')[:15]}",
            label=label,
            path=str(path.resolve()),
            format=fmt,
            backend=target.backend,
            size_bytes=path.stat().st_size,
            sha256=sha256_file(path),
            dsn_masked=target.masked_dsn,
            tables=tables or [],
            row_count=row_count,
            warnings=warnings or [],
        )
        atomic_write_json(path.with_suffix(path.suffix + ".manifest.json"), info.model_dump())
        if self.audit:
            self.audit.record(
                action="backup-created",
                sql=f"BACKUP {target.backend} -> {path.name}",
                safe=True,
                reason="任务开始前整库备份成功",
                metadata={"backup_id": info.backup_id, "sha256": info.sha256, "size": info.size_bytes},
            )
        return info

    # ------------------------------------------------------------------ logical SQL
    def _create_logical_sql(self, target: DbTarget, label: str) -> BackupInfo:
        engine = make_engine(target)
        path = self.backup_root / f"{label}.json"
        try:
            metadata = MetaData()
            metadata.reflect(bind=engine)
            table_names = [table.name for table in metadata.sorted_tables]
            payload: dict[str, Any] = {
                "kind": "logical-sql-json",
                "version": 1,
                "dsn": target.masked_dsn,
                "created_at": utc_now_iso(),
                "tables": [],
            }
            row_count = 0
            with engine.connect() as conn:
                for table in metadata.sorted_tables:
                    rows = []
                    try:
                        for row in conn.execute(select(table)).mappings():
                            rows.append({key: value for key, value in row.items()})
                    except Exception as exc:
                        raise BackupError(f"逻辑备份读取表 {table.name} 失败：{exc}") from exc
                    payload["tables"].append(
                        {
                            "name": table.name,
                            "columns": [column.name for column in table.columns],
                            "primary_key": [column.name for column in table.primary_key.columns],
                            "rows": rows,
                        }
                    )
                    row_count += len(rows)
            atomic_write_json(path, payload)
            return self._finalize_info(
                target, path, label, "logical-sql-json", tables=table_names, row_count=row_count
            )
        except BackupError:
            raise
        except Exception as exc:
            self._safe_unlink(path)
            raise BackupError(f"逻辑整库备份失败（{target.backend}）：{exc}") from exc
        finally:
            engine.dispose()

    def _restore_sqlite(self, target: DbTarget, path: Path) -> dict[str, Any]:
        if not target.sqlite_path:
            raise BackupError("SQLite 目标缺少文件路径。")
        source = sqlite3.connect(str(path))
        dest = sqlite3.connect(str(target.sqlite_path), timeout=30)
        try:
            source.backup(dest)
        except Exception as exc:
            raise BackupError(f"SQLite 恢复失败：{exc}") from exc
        finally:
            dest.close()
            source.close()
        return {"restored": True, "format": "sqlite-file", "path": str(target.sqlite_path), "backup": str(path)}

    def _restore_pg(self, target: DbTarget, path: Path) -> dict[str, Any]:
        url = make_url(target.dsn)
        exe = shutil.which("pg_restore")
        if not exe:
            raise BackupError("未安装 pg_restore，无法恢复 PostgreSQL 原生备份。")
        env = os.environ.copy()
        if url.password:
            env["PGPASSWORD"] = url.password
        command = [
            exe, "--clean", "--if-exists", "--no-owner", "--no-privileges",
            "--host", url.host or "localhost", "--port", str(url.port or 5432),
        ]
        if url.username:
            command += ["--username", url.username]
        command += ["--dbname", url.database or "", str(path)]
        result = subprocess.run(command, env=env, capture_output=True, timeout=600, check=False)
        if result.returncode != 0:
            raise BackupError(f"pg_restore 失败：{result.stderr.decode(errors='ignore')[:2000]}")
        return {"restored": True, "format": "pg-dump", "path": str(path)}

    def _restore_mysql(self, target: DbTarget, path: Path) -> dict[str, Any]:
        url = make_url(target.dsn)
        exe = shutil.which("mysql")
        if not exe:
            raise BackupError("未安装 mysql 客户端，无法恢复 MySQL 原生备份。")
        env = os.environ.copy()
        if url.password:
            env["MYSQL_PWD"] = url.password
        command = [exe, "--host", url.host or "localhost", "--port", str(url.port or 3306)]
        if url.username:
            command += ["--user", url.username]
        command.append(url.database or "")
        with path.open("rb") as fh:
            result = subprocess.run(command, env=env, stdin=fh, capture_output=True, timeout=600, check=False)
        if result.returncode != 0:
            raise BackupError(f"mysql 恢复失败：{result.stderr.decode(errors='ignore')[:2000]}")
        return {"restored": True, "format": "mysql-dump", "path": str(path)}

    def _restore_logical_sql(self, target: DbTarget, path: Path) -> dict[str, Any]:
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
        except Exception as exc:
            raise BackupError(f"逻辑备份文件损坏：{exc}") from exc
        engine = make_engine(target)
        try:
            metadata = MetaData()
            metadata.reflect(bind=engine)
            backup_tables = payload.get("tables", [])
            restored = 0
            with engine.begin() as conn:
                # Delete current rows by primary key (never unconditional DELETE).
                for table_data in reversed(backup_tables):
                    name = table_data["name"]
                    if name not in metadata.tables:
                        continue
                    table = metadata.tables[name]
                    pk = next(iter(table.primary_key.columns), None)
                    if pk is None:
                        raise BackupError(f"表 {name} 没有主键，无法安全恢复逻辑备份。")
                    current = [row[0] for row in conn.execute(select(pk))]
                    if current:
                        statement = delete(table).where(pk.in_(current))
                        safe_sql = SqlGuard.ensure_conditional_write(
                            str(statement.compile(dialect=engine.dialect)), action="DELETE"
                        )
                        if self.audit:
                            self.audit.record(
                                action="restore-delete",
                                sql=safe_sql,
                                safe=True,
                                reason="逻辑备份恢复前按主键条件删除，已通过 SQL 安全审查",
                                metadata={"table": name},
                            )
                        conn.execute(statement)
                for table_data in backup_tables:
                    name = table_data["name"]
                    if name not in metadata.tables:
                        continue
                    table = metadata.tables[name]
                    rows = table_data.get("rows", [])
                    if not rows:
                        continue
                    for row in rows:
                        converted = {
                            key: _restore_value(value, table.c[key])
                            for key, value in row.items()
                            if key in table.c
                        }
                        conn.execute(insert(table).values(**converted))
                    restored += len(rows)
            return {"restored": True, "format": "logical-sql-json", "rows": restored, "backup": str(path)}
        except BackupError:
            raise
        except Exception as exc:
            raise BackupError(f"逻辑备份恢复失败：{exc}") from exc
        finally:
            engine.dispose()

    # ------------------------------------------------------------------ Mongo / Redis
    def _create_mongo(self, target: DbTarget, label: str) -> BackupInfo:
        try:
            from bson.json_util import dumps as bson_dumps
            from pymongo import MongoClient
        except ImportError as exc:
            raise BackupError("MongoDB 备份需要安装 pymongo：pip install -e \".[mongodb]\"") from exc
        path = self.backup_root / f"{label}.mongo.json"
        payload: dict[str, Any] = {"kind": "mongo-json", "db": target.database, "collections": {}}
        client = MongoClient(target.dsn, serverSelectionTimeoutMS=5000)
        try:
            db = client[target.database]
            for name in db.list_collection_names():
                docs = list(db[name].find({}))
                payload["collections"][name] = json.loads(bson_dumps(docs))
            path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
            return self._finalize_info(
                target, path, label, "mongo-json", tables=list(payload["collections"]),
                row_count=sum(len(rows) for rows in payload["collections"].values()),
            )
        finally:
            client.close()

    def _restore_mongo(self, target: DbTarget, path: Path) -> dict[str, Any]:
        try:
            from bson.json_util import loads as bson_loads
            from pymongo import MongoClient
        except ImportError as exc:
            raise BackupError("MongoDB 恢复需要安装 pymongo。") from exc
        payload = json.loads(path.read_text(encoding="utf-8"))
        client = MongoClient(target.dsn, serverSelectionTimeoutMS=5000)
        try:
            db = client[target.database]
            for name, rows in payload.get("collections", {}).items():
                db[name].delete_many({})
                docs = bson_loads(json.dumps(rows))
                if docs:
                    db[name].insert_many(docs)
            return {"restored": True, "format": "mongo-json", "collections": len(payload.get("collections", {}))}
        finally:
            client.close()

    def _create_redis(self, target: DbTarget, label: str) -> BackupInfo:
        try:
            import redis
        except ImportError as exc:
            raise BackupError("Redis 备份需要安装 redis-py：pip install -e \".[redis]\"") from exc
        path = self.backup_root / f"{label}.redis.json"
        client = redis.Redis.from_url(target.dsn, decode_responses=True)
        try:
            client.ping()
            keys = list(client.scan_iter("*"))
            items = []
            for key in keys:
                kind = client.type(key)
                if kind == "string":
                    value = client.get(key)
                elif kind == "hash":
                    value = client.hgetall(key)
                elif kind == "list":
                    value = client.lrange(key, 0, -1)
                elif kind == "set":
                    value = list(client.smembers(key))
                elif kind == "zset":
                    value = client.zrange(key, 0, -1, withscores=True)
                else:
                    value = None
                items.append({"key": key, "type": kind, "value": value})
            payload = {"kind": "redis-json", "items": items}
            path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
            return self._finalize_info(
                target, path, label, "redis-json", tables=[target.database], row_count=len(items)
            )
        finally:
            client.close()

    def _restore_redis(self, target: DbTarget, path: Path) -> dict[str, Any]:
        try:
            import redis
        except ImportError as exc:
            raise BackupError("Redis 恢复需要安装 redis-py。") from exc
        payload = json.loads(path.read_text(encoding="utf-8"))
        client = redis.Redis.from_url(target.dsn, decode_responses=True)
        try:
            client.flushdb()
            for item in payload.get("items", []):
                key, kind, value = item["key"], item["type"], item.get("value")
                if kind == "string":
                    client.set(key, value)
                elif kind == "hash":
                    client.hset(key, mapping=value)
                elif kind == "list":
                    client.rpush(key, *value)
                elif kind == "set":
                    client.sadd(key, *value)
                elif kind == "zset":
                    client.zadd(key, {member: score for member, score in value})
            return {"restored": True, "format": "redis-json", "keys": len(payload.get("items", []))}
        finally:
            client.close()

    @staticmethod
    def _sqlite_tables(path: Path) -> list[str]:
        try:
            conn = sqlite3.connect(str(path))
            tables = [row[0] for row in conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'"
            )]
            conn.close()
            return tables
        except Exception:
            return []

    @staticmethod
    def _safe_unlink(path: Path) -> None:
        try:
            path.unlink(missing_ok=True)
        except OSError:
            pass
