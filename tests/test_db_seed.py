from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest

from spec2manual.config import AppConfig, DatabaseConfig
from spec2manual.tools.db.engine import DatabaseService
from spec2manual.tools.db.models import (
    CheckSpec,
    ColumnRule,
    DbCleanupInput,
    DbSeedInput,
    DbValidateInput,
    SeedPlan,
    TableRule,
)
from spec2manual.tools.db.sandbox import resolve_target

SCHEMA = """
PRAGMA foreign_keys = ON;
CREATE TABLE users (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  username TEXT UNIQUE NOT NULL,
  password TEXT NOT NULL,
  display_name TEXT NOT NULL,
  role TEXT NOT NULL DEFAULT 'member',
  created_at TEXT NOT NULL DEFAULT (datetime('now'))
);
CREATE TABLE projects (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  name TEXT NOT NULL,
  owner_id INTEGER NOT NULL REFERENCES users(id)
);
CREATE TABLE tasks (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  project_id INTEGER NOT NULL REFERENCES projects(id),
  title TEXT NOT NULL,
  assignee_id INTEGER REFERENCES users(id),
  priority TEXT NOT NULL DEFAULT 'medium',
  status TEXT NOT NULL DEFAULT 'todo',
  completed_at TEXT
);
"""


@pytest.fixture()
def db_env(tmp_path: Path):
    db_path = tmp_path / "test_app.db"
    with sqlite3.connect(db_path) as conn:
        conn.executescript(SCHEMA)
    config = AppConfig()
    config.set_base_dir(tmp_path)
    config.database = DatabaseConfig(
        dsn="sqlite:///" + db_path.as_posix(),
        environment="test",
        allow_writes=True,
        allowed_sqlite_roots=[str(tmp_path)],
        snapshot_mode="snapshot",
    )
    service = DatabaseService(config, session_dir=tmp_path / "sessions", run_dir=tmp_path / "run")
    return config, service, db_path


def test_seed_plan_tolerates_extra_llm_fields() -> None:
    plan = SeedPlan.model_validate(
        {
            "version": 1,
            "tables": {
                "users": {
                    "alias": "qa_user",
                    "count": 1,
                    "unexpected": "ignored",
                    "columns": {
                        "username": {
                            "generator": "constant",
                            "value": "qa",
                            "count": 5,
                        }
                    },
                }
            },
        }
    )
    assert plan.tables["users"].alias == "qa_user"
    assert plan.tables["users"].columns["username"].value == "qa"


def _plan() -> SeedPlan:
    return SeedPlan(
        seed=1,
        tables={
            "users": TableRule(
                alias="qa_user",
                count=1,
                columns={
                    "username": ColumnRule(generator="constant", value="qa_auto"),
                    "password": ColumnRule(generator="constant", value="demo123"),
                    "display_name": ColumnRule(generator="constant", value="验收专员"),
                    "role": ColumnRule(generator="constant", value="member"),
                },
            ),
            "projects": TableRule(
                alias="qa_project",
                count=1,
                columns={
                    "name": ColumnRule(generator="constant", value="演示项目"),
                    "owner_id": ColumnRule(generator="reference", alias="qa_user", column="id"),
                },
            ),
            "tasks": TableRule(
                alias="qa_task",
                count=2,
                columns={
                    "project_id": ColumnRule(generator="reference", alias="qa_project", column="id"),
                    "title": ColumnRule(generator="pattern", value="历史任务-{seq}"),
                    "assignee_id": ColumnRule(generator="reference", alias="qa_user", column="id"),
                    "status": ColumnRule(generator="constant", value="todo"),
                },
            ),
        },
    )


def test_seed_alias_keeps_real_credentials_and_cleanup_restores_snapshot(db_env):
    config, service, db_path = db_env
    info = service.seed(DbSeedInput(plan=_plan(), session_id="seed-test-1"))
    assert info.mode == "snapshot"
    assert info.tables == {"users": 1, "projects": 1, "tasks": 2}
    # Audit preview must be redacted, but templates need the real test password.
    assert info.aliases["qa_user"]["password"] == "demo123"
    inserts = next(item for item in info.inserts if item["table"] == "users")
    assert inserts["preview"]["password"] == "***"

    with sqlite3.connect(db_path) as conn:
        assert conn.execute("SELECT COUNT(*) FROM tasks").fetchone()[0] == 2
        assert conn.execute("SELECT COUNT(*) FROM users").fetchone()[0] == 1

    validation = service.validate(
        DbValidateInput(
            checks=[
                CheckSpec(
                    name="任务已生成",
                    sql="SELECT COUNT(*) AS cnt FROM tasks WHERE status='todo'",
                    expect={"min_rows": 1, "first_row": {"cnt": 2}},
                )
            ]
        )
    )
    assert validation["passed"] is True

    with sqlite3.connect(db_path) as conn:
        conn.execute("INSERT INTO tasks(project_id,title,status,completed_at) "
                     "VALUES (1,'清理测试','done',datetime('now'))")
        conn.commit()

    report = service.cleanup(DbCleanupInput(session_id="seed-test-1"))
    assert report["deleted"]["__snapshot_restored__"] == 1
    with sqlite3.connect(db_path) as conn:
        assert conn.execute("SELECT COUNT(*) FROM users").fetchone()[0] == 0
        assert conn.execute("SELECT COUNT(*) FROM projects").fetchone()[0] == 0
        assert conn.execute("SELECT COUNT(*) FROM tasks").fetchone()[0] == 0


def test_seed_requires_write_permission(db_env):
    config, service, _ = db_env
    config.database.allow_writes = False
    with pytest.raises(Exception, match="allow_writes"):
        service.seed(DbSeedInput(plan=_plan(), session_id="seed-test-2"))


def test_validation_rejects_write_sql(db_env):
    _, service, _ = db_env
    data = service.validate(
        DbValidateInput(
            checks=[CheckSpec(name="bad", sql="DELETE FROM tasks WHERE id=1", expect={"min_rows": 0})]
        )
    )
    assert data["passed"] is False
    assert "仅允许" in data["checks"][0]["reason"] or "DELETE" in data["checks"][0]["reason"]


def test_cleanup_unknown_session_has_actionable_error(db_env):
    _, service, _ = db_env
    with pytest.raises(Exception, match="不存在"):
        service.cleanup(DbCleanupInput(session_id="not-found"))


def test_target_summary_masks_network_password(tmp_path: Path):
    config = AppConfig()
    config.set_base_dir(tmp_path)
    config.database = DatabaseConfig(
        dsn="postgresql+psycopg://user:secret@db.internal/test_app",
        environment="test",
        allowed_hosts=["db.internal"],
        allowed_databases=["test_*"],
    )
    target = resolve_target(config)
    assert "secret" not in target.summary()["dsn"]
    assert "***" in target.summary()["dsn"]
