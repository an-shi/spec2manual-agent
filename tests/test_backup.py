from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest

from spec2manual.config import AppConfig, DatabaseConfig
from spec2manual.errors import BackupError
from spec2manual.tools.db.backup import DatabaseBackupManager, SqlAudit
from spec2manual.tools.db.sandbox import resolve_target

SCHEMA = """
CREATE TABLE users(id INTEGER PRIMARY KEY AUTOINCREMENT, username TEXT NOT NULL);
CREATE TABLE tasks(id INTEGER PRIMARY KEY AUTOINCREMENT, title TEXT NOT NULL);
"""


def _target(tmp_path: Path, db_name: str = "test_app.db"):
    path = tmp_path / db_name
    with sqlite3.connect(path) as conn:
        conn.executescript(SCHEMA)
        conn.execute("INSERT INTO users(username) VALUES ('before')")
        conn.execute("INSERT INTO tasks(title) VALUES ('baseline')")
    config = AppConfig()
    config.set_base_dir(tmp_path)
    config.database = DatabaseConfig(
        dsn="sqlite:///" + path.as_posix(),
        environment="test",
        allow_writes=True,
        allowed_sqlite_roots=[str(tmp_path)],
    )
    return config, resolve_target(config), path


def test_sqlite_full_backup_and_restore(tmp_path: Path):
    _, target, db_path = _target(tmp_path)
    manager = DatabaseBackupManager(run_dir=tmp_path / "run", audit=SqlAudit(tmp_path / "run"))
    info = manager.create(target)
    assert info.format == "sqlite-file"
    assert Path(info.path).exists()
    assert info.sha256
    assert "users" in info.tables

    with sqlite3.connect(db_path) as conn:
        conn.execute("INSERT INTO users(username) VALUES ('after')")
        conn.execute("INSERT INTO tasks(title) VALUES ('temporary')")
        conn.commit()
        assert conn.execute("SELECT COUNT(*) FROM users").fetchone()[0] == 2

    report = manager.restore(target, info)
    assert report["restored"] is True
    with sqlite3.connect(db_path) as conn:
        assert conn.execute("SELECT COUNT(*) FROM users").fetchone()[0] == 1
        assert conn.execute("SELECT COUNT(*) FROM tasks").fetchone()[0] == 1
        assert conn.execute("SELECT username FROM users").fetchone()[0] == "before"


def test_backup_fails_for_missing_sqlite_file(tmp_path: Path):
    config = AppConfig()
    config.set_base_dir(tmp_path)
    path = tmp_path / "test_missing.db"
    path.write_bytes(b"")
    config.database = DatabaseConfig(
        dsn="sqlite:///" + path.as_posix(),
        environment="test",
        allow_writes=True,
        allowed_sqlite_roots=[str(tmp_path)],
    )
    target = resolve_target(config)
    path.unlink()
    manager = DatabaseBackupManager(run_dir=tmp_path / "run")
    with pytest.raises(BackupError):
        manager.create(target)


def test_backup_checksum_tamper_is_rejected(tmp_path: Path):
    _, target, _ = _target(tmp_path)
    manager = DatabaseBackupManager(run_dir=tmp_path / "run")
    info = manager.create(target)
    info.sha256 = "0" * 64
    with pytest.raises(BackupError, match="SHA256"):
        manager.restore(target, info)


def test_sql_audit_appends_safe_and_unsafe_records(tmp_path: Path):
    audit = SqlAudit(tmp_path / "run")
    audit.record(action="validate", sql="SELECT 1", safe=True, reason="ok")
    audit.record(action="validate", sql="DELETE FROM users", safe=False, reason="blocked")
    text = (tmp_path / "run" / "artifacts" / "sql_audit.jsonl").read_text(encoding="utf-8")
    assert '"safe": true' in text
    assert '"safe": false' in text
    assert "blocked" in text
