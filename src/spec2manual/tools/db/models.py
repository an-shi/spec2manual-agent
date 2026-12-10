"""Pydantic contracts for the built-in database tools."""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator


class ToolModel(BaseModel):
    model_config = ConfigDict(extra="forbid")


class DbTargetInput(ToolModel):
    """Per-call target override. Server-side allowlists are still enforced."""

    dsn: str | None = Field(default=None, description="覆盖配置中的 DSN（仍受沙箱白名单约束）")
    environment: str | None = Field(default=None, description="test / testing / qa")
    allow_writes: bool | None = Field(default=None, description="显式允许写入的二次开关")
    session_id: str | None = Field(default=None, description="清理时指定造数会话")


class DbTestInput(DbTargetInput):
    pass


class DbSchemaInput(DbTargetInput):
    include_ddl: bool = True
    include_row_counts: bool = False


class ColumnRule(ToolModel):
    model_config = ConfigDict(extra="ignore")

    generator: str = "auto"
    value: Any = None
    values: list[Any] = Field(default_factory=list)
    min: Any = None
    max: Any = None
    table: str | None = None
    alias: str | None = None
    column: str = "id"
    prefix: str = ""
    suffix: str = ""
    nullable: bool = False

    @field_validator("generator")
    @classmethod
    def _normalize(cls, value: str) -> str:
        return value.strip().lower() or "auto"


class TableRule(ToolModel):
    model_config = ConfigDict(extra="ignore")

    alias: str = ""
    count: int = Field(default=1, ge=1, le=500)
    columns: dict[str, ColumnRule] = Field(default_factory=dict)
    where: dict[str, Any] = Field(default_factory=dict)
    reuse_existing: bool = False


class SeedPlan(ToolModel):
    model_config = ConfigDict(extra="ignore")

    version: int = 1
    seed: int = 20261204
    prefix: str = "QA"
    tables: dict[str, TableRule] = Field(default_factory=dict)


class DbSeedInput(DbTargetInput):
    plan_path: str | None = Field(default=None, description="YAML/JSON 造数规则路径")
    plan: SeedPlan | None = Field(default=None, description="内联造数规则")
    session_id: str | None = Field(default=None, description="可选的会话 ID")
    snapshot: bool = True
    dry_run: bool = False


class ValidationExpect(ToolModel):
    min_rows: int | None = None
    max_rows: int | None = None
    first_row: dict[str, Any] = Field(default_factory=dict)


class CheckSpec(ToolModel):
    name: str
    sql: str = ""
    params: dict[str, Any] = Field(default_factory=dict)
    # Non-relational checks use a collection/keyspace name and a JSON filter.
    collection: str | None = None
    filter: dict[str, Any] = Field(default_factory=dict)
    expect: ValidationExpect = Field(default_factory=ValidationExpect)


class DbValidateInput(DbTargetInput):
    checks: list[CheckSpec] = Field(min_length=1)


class DbCleanupInput(DbTargetInput):
    session_id: str


class DbSessionsInput(DbTargetInput):
    limit: int = Field(default=20, ge=1, le=200)


class DbBackupInput(DbTargetInput):
    label: str = Field(default="pre-task", max_length=60)


class DbRestoreBackupInput(DbTargetInput):
    backup_path: str
    manifest_path: str | None = None


class SeedSessionInfo(ToolModel):
    session_id: str
    dsn_masked: str
    environment: str
    mode: Literal["snapshot", "journal", "none"]
    started_at: str
    finished_at: str | None = None
    cleaned_at: str | None = None
    snapshot_path: str | None = None
    tables: dict[str, int] = Field(default_factory=dict)
    aliases: dict[str, dict[str, Any]] = Field(default_factory=dict)
    inserts: list[dict[str, Any]] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)
    checks: list[dict[str, Any]] = Field(default_factory=list)
