from __future__ import annotations

from pathlib import Path

import pytest

from spec2manual.config import AppConfig, DatabaseConfig
from spec2manual.errors import SandboxViolation, SqlGuardError
from spec2manual.tools.db.sandbox import SqlGuard, resolve_target


def _config(tmp_path: Path, **kwargs) -> AppConfig:
    config = AppConfig()
    config.set_base_dir(tmp_path)
    db = DatabaseConfig(**kwargs)
    config.database = db
    return config


def test_sql_guard_allows_readonly_and_conditional_writes():
    assert SqlGuard.ensure_readonly("SELECT * FROM users WHERE id = 1")
    assert SqlGuard.ensure_readonly("WITH x AS (SELECT 1 AS a) SELECT * FROM x")
    assert SqlGuard.ensure_conditional_write("DELETE FROM tasks WHERE id IN (1,2)", action="DELETE")
    assert SqlGuard.ensure_conditional_write("UPDATE tasks SET status='done' WHERE id=3", action="UPDATE")


@pytest.mark.parametrize(
    "sql",
    [
        "DROP TABLE users",
        "DELETE FROM users",
        "UPDATE users SET role='admin'",
        "TRUNCATE TABLE users",
        "SELECT 1; DROP TABLE users",
        "SELECT * FROM users FOR UPDATE",
        "SELECT 1 -- hidden",
        "ALTER TABLE users ADD COLUMN x TEXT",
        "WITH x AS (DELETE FROM users RETURNING *) SELECT * FROM x",
        "WITH x AS (UPDATE users SET role='admin' RETURNING *) SELECT * FROM x",
    ],
)
def test_sql_guard_rejects_danger(sql: str):
    with pytest.raises(SqlGuardError):
        SqlGuard.ensure_readonly(sql)


def test_sql_guard_rejects_tautological_delete():
    with pytest.raises(SqlGuardError):
        SqlGuard.ensure_conditional_write("DELETE FROM users WHERE 1=1", action="DELETE")


def test_sandbox_rejects_production_environment(tmp_path: Path):
    db = tmp_path / "test_app.db"
    db.write_bytes(b"")
    config = _config(tmp_path, dsn=f"sqlite:///{db.as_posix()}", environment="production", allow_writes=True,
                     allowed_sqlite_roots=[str(tmp_path)])
    with pytest.raises(SandboxViolation, match="环境"):
        resolve_target(config)


def test_sandbox_rejects_sqlite_outside_roots(tmp_path: Path):
    allowed = tmp_path / "allowed"
    allowed.mkdir()
    outside = tmp_path / "outside"
    outside.mkdir()
    db = outside / "test_app.db"
    db.write_bytes(b"")
    config = _config(tmp_path, dsn=f"sqlite:///{db.as_posix()}", environment="test", allow_writes=True,
                     allowed_sqlite_roots=[str(allowed)])
    with pytest.raises(SandboxViolation, match="允许目录"):
        resolve_target(config)


def test_sandbox_rejects_missing_sqlite_file(tmp_path: Path):
    config = _config(tmp_path, dsn=f"sqlite:///{(tmp_path / 'test_missing.db').as_posix()}",
                     environment="test", allow_writes=True, allowed_sqlite_roots=[str(tmp_path)])
    with pytest.raises(SandboxViolation, match="不存在"):
        resolve_target(config)


def test_sandbox_rejects_prod_named_sqlite(tmp_path: Path):
    db = tmp_path / "prod_app.db"
    db.write_bytes(b"")
    config = _config(tmp_path, dsn=f"sqlite:///{db.as_posix()}", environment="test", allow_writes=True,
                     allowed_sqlite_roots=[str(tmp_path)])
    with pytest.raises(SandboxViolation, match="生产"):
        resolve_target(config)


def test_sandbox_allows_test_sqlite(tmp_path: Path):
    db = tmp_path / "test_app.db"
    db.write_bytes(b"")
    config = _config(tmp_path, dsn=f"sqlite:///{db.as_posix()}", environment="test", allow_writes=True,
                     allowed_sqlite_roots=[str(tmp_path)])
    target = resolve_target(config)
    assert target.is_sqlite
    assert target.sqlite_path == db.resolve()
    assert target.allow_writes is True


def test_network_db_requires_allowlists(tmp_path: Path):
    config = _config(tmp_path, dsn="postgresql+psycopg://u:p@db.example.com/test_app",
                     environment="test", allow_writes=False, allowed_hosts=[], allowed_databases=[])
    with pytest.raises(SandboxViolation, match="allowed_hosts"):
        resolve_target(config)


def test_network_db_host_allowlist(tmp_path: Path):
    config = _config(
        tmp_path,
        dsn="postgresql+psycopg://u:p@db.internal/test_app",
        environment="test",
        allow_writes=False,
        allowed_hosts=["db.internal"],
        allowed_databases=["test_*"],
    )
    target = resolve_target(config)
    assert target.backend == "postgresql"
    assert target.allow_writes is False



def test_sandbox_detects_mongodb_and_redis_targets(tmp_path: Path):
    config = AppConfig()
    config.set_base_dir(tmp_path)
    config.database = DatabaseConfig(
        dsn="mongodb://user:secret@localhost:27017/test_app",
        environment="test",
        allow_writes=True,
        allowed_hosts=["localhost"],
        allowed_databases=["test_*"],
    )
    mongo = resolve_target(config)
    assert mongo.backend == "mongodb"
    assert mongo.database == "test_app"
    assert "secret" not in mongo.masked_dsn

    config.database = DatabaseConfig(
        dsn="redis://localhost:6379/0",
        environment="test",
        allow_writes=True,
        allowed_hosts=["localhost"],
        allowed_databases=["test_*"],
    )
    redis = resolve_target(config)
    assert redis.backend == "redis"
    assert redis.database == "0"


def test_sandbox_rejects_redis_production_and_unknown_index(tmp_path: Path):
    config = AppConfig()
    config.set_base_dir(tmp_path)
    config.database = DatabaseConfig(
        dsn="redis://prod-redis:6379/0",
        environment="test",
        allow_writes=True,
        allowed_hosts=["prod-redis"],
        allowed_databases=["*"],
    )
    with pytest.raises(SandboxViolation):
        resolve_target(config)

    config.database = DatabaseConfig(
        dsn="redis://localhost:6379/15",
        environment="test",
        allow_writes=False,
        allowed_hosts=["localhost"],
        allowed_databases=["*"],
        allowed_redis_db_indices=["0", "1"],
    )
    with pytest.raises(SandboxViolation, match="DB 索引"):
        resolve_target(config)
