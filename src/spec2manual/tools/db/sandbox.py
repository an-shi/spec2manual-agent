"""Database sandbox and SQL risk interception.

Security model:
* Writes are opt-in twice: ``allow_writes=true`` AND ``environment`` in the
  test/QA allowlist.
* SQLite files must live under explicitly allowed roots and must not look like
  production files.
* Network databases must match host + database allowlists.
* Raw SQL never reaches a write path. Seeding uses SQLAlchemy parameterized
  inserts; validation only permits read-only SELECT/WITH statements.
"""

from __future__ import annotations

import fnmatch
import re
from dataclasses import dataclass
from pathlib import Path, PureWindowsPath
from typing import Any
from urllib.parse import unquote, urlsplit

from sqlalchemy import create_engine, text
from sqlalchemy.engine import Engine, make_url

from spec2manual.config import AppConfig, DatabaseConfig
from spec2manual.errors import SandboxViolation, SqlGuardError

ALLOWED_ENVIRONMENTS = {"test", "testing", "qa", "ci"}
PRODUCTION_MARKERS = ("prod", "production", "live", "prd")


def mask_dsn(dsn: str) -> str:
    if not dsn:
        return ""
    if dsn.startswith("sqlite:///"):
        return dsn
    try:
        url = make_url(dsn)
        if url.password:
            masked = url.set(password="***").render_as_string(hide_password=False)
            return masked.replace("%2A%2A%2A", "***").replace("%2a%2a%2a", "***")
        return url.render_as_string(hide_password=False)
    except Exception:
        return re.sub(r"://([^:/@]+):([^@]+)@", r"://\1:***@", dsn)


@dataclass
class DbTarget:
    dsn: str
    environment: str
    allow_writes: bool
    backend: str
    host: str
    database: str
    sqlite_path: Path | None
    masked_dsn: str
    config: DatabaseConfig

    @property
    def is_sqlite(self) -> bool:
        return self.backend == "sqlite"

    @property
    def is_nosql(self) -> bool:
        return self.backend in {"mongodb", "redis"}

    def assert_writable(self) -> None:
        if not self.allow_writes:
            raise SandboxViolation(
                "数据库写入被拒绝：未显式设置 allow_writes=true。",
                hint="种子数据与清理属于写操作，需要同时指定测试环境和 allow_writes=true。",
            )
        if self.environment not in ALLOWED_ENVIRONMENTS:
            raise SandboxViolation(
                f"数据库写入被拒绝：environment={self.environment!r} 不在测试环境白名单内。",
                hint=f"允许：{sorted(ALLOWED_ENVIRONMENTS)}；生产库必须只读或禁止连接。",
            )

    def summary(self) -> dict[str, Any]:
        return {
            "dsn": self.masked_dsn,
            "environment": self.environment,
            "allow_writes": self.allow_writes,
            "backend": self.backend,
            "host": self.host,
            "database": self.database,
            "sqlite_path": str(self.sqlite_path) if self.sqlite_path else None,
        }


def _windows_path_from_sqlite(raw: str) -> Path:
    # SQLAlchemy URL database component uses forward slashes even on Windows.
    raw = unquote(raw)
    if re.match(r"^[A-Za-z]:/", raw):
        return PureWindowsPath(raw)
    return Path(raw)


def _looks_sqlite_production(path: Path) -> bool:
    name = path.name.lower()
    parts = {p.lower() for p in path.parts}
    return any(marker in name for marker in PRODUCTION_MARKERS) or "production" in parts


def resolve_target(config: AppConfig, *, dsn: str | None = None, environment: str | None = None,
                   allow_writes: bool | None = None) -> DbTarget:
    db = config.database
    raw_dsn = dsn or db.dsn
    if not raw_dsn:
        raise SandboxViolation(
            "未配置数据库 DSN。",
            hint="在 spec2manual.yaml 的 database.dsn 中配置 SQLite/PostgreSQL/MySQL 测试库。",
        )
    env = (environment or db.environment or "").strip().lower()
    if env not in ALLOWED_ENVIRONMENTS:
        raise SandboxViolation(
            f"数据库环境 {env!r} 不在允许范围 {sorted(ALLOWED_ENVIRONMENTS)}。",
            hint="本工具只允许测试/QA 环境，拒绝生产环境连接。",
        )
    writes = db.allow_writes if allow_writes is None else allow_writes

    lower_dsn = raw_dsn.lower()
    if lower_dsn.startswith(("mongodb://", "mongodb+srv://", "redis://", "rediss://")):
        return _resolve_nosql_target(
            config, db, raw_dsn, env, writes, dsn_type="mongodb" if lower_dsn.startswith("mongodb") else "redis"
        )

    if lower_dsn.startswith("sqlite"):
        prefix = "sqlite:///"
        if not raw_dsn.startswith(prefix):
            raise SandboxViolation("仅支持 sqlite:/// 形式的 SQLite DSN。")
        raw_path = raw_dsn[len(prefix) :]
        if not raw_path or raw_path == ":memory:":
            raise SandboxViolation("出于安全与可回滚要求，禁止使用内存数据库。")
        path = Path(_windows_path_from_sqlite(raw_path))
        if not path.is_absolute():
            path = (config.base_dir / path).resolve()
        else:
            path = path.resolve()
        roots = [Path(root).resolve() for root in db.allowed_sqlite_roots] or [config.base_dir.resolve()]
        if not any(path == root or root in path.parents for root in roots):
            raise SandboxViolation(
                f"SQLite 文件 {path} 不在允许目录内。",
                hint=f"允许根目录：{[str(r) for r in roots]}；请调整 database.allowed_sqlite_roots。",
            )
        if _looks_sqlite_production(path):
            raise SandboxViolation(
                f"SQLite 文件名/路径包含生产标识：{path}",
                hint="请使用明确的测试库文件（如 demo.db / test_app.db）。",
            )
        if not path.exists():
            raise SandboxViolation(
                f"SQLite 文件不存在：{path}",
                hint="请先启动目标应用完成建库/建表，再执行内省或造数；工具不会隐式创建数据库。",
            )
        dsn_out = "sqlite:///" + path.as_posix()
        return DbTarget(
            dsn=dsn_out,
            environment=env,
            allow_writes=writes,
            backend="sqlite",
            host="",
            database=path.name,
            sqlite_path=path,
            masked_dsn=mask_dsn(dsn_out),
            config=db,
        )

    try:
        url = make_url(raw_dsn)
    except Exception as exc:
        raise SandboxViolation(f"无法解析数据库 DSN：{raw_dsn}") from exc
    backend = url.get_backend_name().lower()
    if backend in {"postgres", "postgresql"}:
        backend = "postgresql"
    if backend not in {"postgresql", "mysql", "mariadb", "oracle", "mssql"}:
        raise SandboxViolation(
            f"不支持的数据库类型 {backend!r}。",
            hint="支持 SQLite、PostgreSQL、MySQL/MariaDB、Oracle、SQL Server、MongoDB、Redis。",
        )
    host = (url.host or "localhost").lower()
    database = (url.database or "").lower()
    if not database:
        raise SandboxViolation("DSN 中缺少数据库名。")
    combined = f"{host}/{database}"
    if any(marker in combined for marker in PRODUCTION_MARKERS) and not any(
        marker in database for marker in ("test", "qa")
    ):
        raise SandboxViolation(
            f"目标 DSN 疑似生产库（{mask_dsn(raw_dsn)}），拒绝连接。",
            hint="生产库禁止接入；请使用独立测试库。",
        )
    if not db.allowed_hosts:
        raise SandboxViolation("未配置 database.allowed_hosts，网络数据库默认禁止连接。")
    if not db.allowed_databases:
        raise SandboxViolation("未配置 database.allowed_databases，网络数据库默认禁止连接。")
    if not any(fnmatch.fnmatch(host, pattern.lower()) for pattern in db.allowed_hosts):
        raise SandboxViolation(
            f"数据库主机 {host!r} 不在允许列表 {db.allowed_hosts} 内。"
        )
    if not any(fnmatch.fnmatch(database, pattern.lower()) for pattern in db.allowed_databases):
        raise SandboxViolation(
            f"数据库名 {database!r} 不在允许列表 {db.allowed_databases} 内。"
        )
    if writes:
        # Extra guard: even an allowed host must not be named production.
        if any(marker in host for marker in ("prod", "production")):
            raise SandboxViolation(f"主机 {host!r} 含生产标识，拒绝写入。")
    return DbTarget(
        dsn=raw_dsn,
        environment=env,
        allow_writes=writes,
        backend=backend,
        host=host,
        database=database,
        sqlite_path=None,
        masked_dsn=mask_dsn(raw_dsn),
        config=db,
    )


def _resolve_nosql_target(
    config: AppConfig,
    db: DatabaseConfig,
    raw_dsn: str,
    env: str,
    writes: bool,
    *,
    dsn_type: str,
) -> DbTarget:
    try:
        parsed = urlsplit(raw_dsn)
    except Exception as exc:
        raise SandboxViolation(f"无法解析非关系型数据库 DSN：{mask_dsn(raw_dsn)}") from exc
    host = (parsed.hostname or "localhost").lower()
    if dsn_type == "mongodb":
        database = unquote(parsed.path.lstrip("/")).split("/")[0].lower()
        if not database:
            raise SandboxViolation("MongoDB DSN 中缺少数据库名。")
    else:
        database = (parsed.path.lstrip("/") or "0").lower()
        if database not in db.allowed_redis_db_indices:
            raise SandboxViolation(
                f"Redis DB 索引 {database!r} 不在允许列表 {db.allowed_redis_db_indices} 内。"
            )
    if any(marker in f"{host}/{database}" for marker in PRODUCTION_MARKERS) and not any(
        marker in database for marker in ("test", "qa")
    ):
        raise SandboxViolation(f"目标 {dsn_type} 疑似生产库（{mask_dsn(raw_dsn)}），拒绝连接。")
    if not db.allowed_hosts or not any(
        fnmatch.fnmatch(host, pattern.lower()) for pattern in db.allowed_hosts
    ):
        raise SandboxViolation(
            f"{dsn_type} 主机 {host!r} 不在允许列表 {db.allowed_hosts} 内。"
        )
    if dsn_type == "mongodb" and db.allowed_databases and not any(
        fnmatch.fnmatch(database, pattern.lower()) for pattern in db.allowed_databases
    ):
        raise SandboxViolation(
            f"MongoDB 数据库 {database!r} 不在允许列表 {db.allowed_databases} 内。"
        )
    if writes and any(marker in host for marker in ("prod", "production")):
        raise SandboxViolation(f"主机 {host!r} 含生产标识，拒绝写入。")
    return DbTarget(
        dsn=raw_dsn,
        environment=env,
        allow_writes=writes,
        backend=dsn_type,
        host=host,
        database=database,
        sqlite_path=None,
        masked_dsn=mask_dsn(raw_dsn),
        config=db,
    )


def make_engine(target: DbTarget, *, echo: bool | None = None) -> Engine:
    kwargs: dict[str, Any] = {
        "pool_pre_ping": True,
        "future": True,
        "echo": target.config.echo_sql if echo is None else echo,
    }
    if target.is_sqlite:
        kwargs["connect_args"] = {"timeout": max(5, target.config.query_timeout_s)}
    elif target.backend == "postgresql":
        kwargs["connect_args"] = {"connect_timeout": target.config.connect_timeout_s}
    elif target.backend in {"mysql", "mariadb"}:
        kwargs["connect_args"] = {"connect_timeout": target.config.connect_timeout_s}
        kwargs["pool_recycle"] = 1800
    return create_engine(target.dsn, **kwargs)


def test_connection(engine: Engine) -> dict[str, Any]:
    with engine.connect() as conn:
        conn.execute(text("SELECT 1"))
        version = ""
        try:
            row = conn.exec_driver_sql("SELECT version()").first()
            version = str(row[0]) if row else ""
        except Exception:
            try:
                row = conn.exec_driver_sql("SELECT sqlite_version()").first()
                version = f"SQLite {row[0]}" if row else ""
            except Exception:
                version = engine.dialect.name
    return {
        "dialect": engine.dialect.name,
        "version": version,
        "driver": engine.dialect.driver,
    }


# --------------------------------------------------------------------------- SQL guard
_READ_ONLY_START = re.compile(r"^\s*(select|with)\b", re.IGNORECASE)
_FORBIDDEN_ANYWHERE = re.compile(
    r"\b(drop|truncate|alter|create\s+(?:table|database|user|role)|grant|revoke|"
    r"attach|detach|vacuum|reindex|load_file|into\s+outfile|into\s+dumpfile)\b",
    re.IGNORECASE,
)
_FORBIDDEN_READONLY = re.compile(
    r"\b(drop|truncate|alter|create\s+(?:table|database|user|role)|grant|revoke|"
    r"attach|detach|vacuum|reindex|load_file|insert|update|delete|merge|replace|"
    r"call|exec(?:ute)?|copy|into\s+outfile|into\s+dumpfile)\b",
    re.IGNORECASE,
)
_UNCONDITIONAL_WHERE = re.compile(
    r"\bwhere\s+(?:1\s*=\s*1|true|'[^']*'\s*=\s*'[^']*')\s*(?:;|$)", re.IGNORECASE
)


def _strip_sql_strings_and_comments(sql: str) -> tuple[str, bool]:
    out: list[str] = []
    i = 0
    in_single = False
    in_double = False
    had_comment = False
    while i < len(sql):
        ch = sql[i]
        nxt = sql[i + 1] if i + 1 < len(sql) else ""
        if in_single:
            if ch == "'" and nxt == "'":
                i += 2
                continue
            if ch == "'":
                in_single = False
            i += 1
            continue
        if in_double:
            if ch == '"':
                in_double = False
            i += 1
            continue
        if ch == "'":
            in_single = True
            out.append("''")
            i += 1
            continue
        if ch == '"':
            in_double = True
            out.append('""')
            i += 1
            continue
        if ch == "-" and nxt == "-":
            had_comment = True
            while i < len(sql) and sql[i] != "\n":
                i += 1
            continue
        if ch == "/" and nxt == "*":
            had_comment = True
            end = sql.find("*/", i + 2)
            i = len(sql) if end < 0 else end + 2
            continue
        out.append(ch)
        i += 1
    return "".join(out), had_comment


class SqlGuard:
    """Defense-in-depth checks. Raw SQL is only used for read-only validation."""

    @staticmethod
    def ensure_single_statement(sql: str) -> str:
        stripped, had_comment = _strip_sql_strings_and_comments(sql)
        if had_comment:
            raise SqlGuardError("SQL 中不允许注释，避免绕过风险检测。")
        body = stripped.strip().rstrip(";").strip()
        if ";" in body:
            raise SqlGuardError("不允许多条 SQL 语句。")
        if not body:
            raise SqlGuardError("SQL 为空。")
        return sql.strip().rstrip(";")

    @staticmethod
    def ensure_readonly(sql: str) -> str:
        clean = SqlGuard.ensure_single_statement(sql)
        normalized, _ = _strip_sql_strings_and_comments(clean)
        if not _READ_ONLY_START.match(normalized):
            raise SqlGuardError("仅允许 SELECT / WITH 只读查询。")
        match = _FORBIDDEN_READONLY.search(normalized)
        if match:
            raise SqlGuardError(f"检测到高风险 SQL 关键字：{match.group(0).upper()}")
        if re.search(r"\b(for\s+update|share\s+lock)\b", normalized, re.IGNORECASE):
            raise SqlGuardError("不允许锁定读（FOR UPDATE）。")
        if re.search(r"\bselect\b[\s\S]*\binto\b", normalized, re.IGNORECASE):
            raise SqlGuardError("只读查询不允许 SELECT INTO。")
        return clean

    @staticmethod
    def ensure_conditional_write(sql: str, *, action: str) -> str:
        """Used for audit/tests; production write path does not accept raw SQL."""
        clean = SqlGuard.ensure_single_statement(sql)
        normalized, _ = _strip_sql_strings_and_comments(clean)
        if match := _FORBIDDEN_ANYWHERE.search(normalized):
            raise SqlGuardError(f"检测到禁止的 SQL 关键字：{match.group(0).upper()}")
        upper = normalized.upper().strip()
        if action.upper() == "DELETE":
            if not upper.startswith("DELETE "):
                raise SqlGuardError("预期 DELETE 语句。")
            if " WHERE " not in upper:
                raise SqlGuardError("拒绝无条件 DELETE：必须包含 WHERE 条件。")
        elif action.upper() == "UPDATE":
            if not upper.startswith("UPDATE "):
                raise SqlGuardError("预期 UPDATE 语句。")
            if " WHERE " not in upper:
                raise SqlGuardError("拒绝无条件 UPDATE：必须包含 WHERE 条件。")
        else:
            raise SqlGuardError(f"不支持的写操作：{action}")
        if _UNCONDITIONAL_WHERE.search(normalized):
            raise SqlGuardError("拒绝恒真 WHERE 条件。")
        return clean
