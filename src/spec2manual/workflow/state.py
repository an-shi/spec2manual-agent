"""Checkpointed run state; every stage transition is atomically persisted."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from spec2manual.errors import WorkflowError
from spec2manual.utils import atomic_write_json, ensure_dir, read_json, utc_now_iso

STAGE_ORDER = ("align", "environment", "execute", "compose")
STAGE_TITLES = {
    "align": "需求与源码对齐",
    "environment": "环境启动与仿真造数",
    "execute": "自动化操作与截图标注",
    "compose": "双手册合成与导出",
}

StageStatus = Literal["pending", "running", "completed", "failed", "skipped"]


class StageState(BaseModel):
    model_config = ConfigDict(extra="ignore")
    name: str
    title: str
    status: StageStatus = "pending"
    attempts: int = 0
    started_at: str = ""
    finished_at: str = ""
    error: str = ""
    warnings: list[str] = Field(default_factory=list)
    artifacts: dict[str, str] = Field(default_factory=dict)


class RunState(BaseModel):
    model_config = ConfigDict(extra="ignore")

    version: int = 1
    run_id: str
    project: str = ""
    status: str = "created"
    created_at: str = utc_now_iso()
    updated_at: str = utc_now_iso()
    finished_at: str = ""
    current_stage: str = ""
    prd: str = ""
    source_dir: str = ""
    output_dir: str = ""
    inputs: dict[str, Any] = Field(default_factory=dict)
    stages: dict[str, StageState] = Field(default_factory=dict)
    artifacts: dict[str, str] = Field(default_factory=dict)
    context: dict[str, Any] = Field(default_factory=dict)
    environment: dict[str, Any] = Field(default_factory=dict)
    database: dict[str, Any] = Field(default_factory=dict)
    llm: dict[str, Any] = Field(default_factory=dict)
    options: dict[str, Any] = Field(default_factory=dict)
    cleanup: dict[str, Any] = Field(default_factory=dict)
    errors: list[str] = Field(default_factory=list)

    @classmethod
    def create(cls, run_id: str, *, project: str, prd: str, source_dir: str, output_dir: str) -> RunState:
        state = cls(
            run_id=run_id,
            project=project,
            prd=prd,
            source_dir=source_dir,
            output_dir=output_dir,
            status="running",
            created_at=utc_now_iso(),
        )
        for name in STAGE_ORDER:
            state.stages[name] = StageState(name=name, title=STAGE_TITLES[name])
        return state

    def mark_stage(
        self,
        name: str,
        *,
        status: StageStatus,
        error: str = "",
        artifacts: dict[str, str] | None = None,
        warnings: list[str] | None = None,
    ) -> None:
        stage = self.stages.setdefault(name, StageState(name=name, title=STAGE_TITLES.get(name, name)))
        stage.status = status
        if status == "running":
            stage.attempts += 1
            stage.started_at = utc_now_iso()
            stage.error = ""
        elif status in {"completed", "failed", "skipped"}:
            stage.finished_at = utc_now_iso()
        if error:
            stage.error = error
        if artifacts:
            stage.artifacts.update(artifacts)
        if warnings:
            stage.warnings = list(dict.fromkeys([*stage.warnings, *warnings]))
        self.current_stage = name if status == "running" else self.current_stage
        self.updated_at = utc_now_iso()

    def stage_completed(self, name: str) -> bool:
        return self.stages.get(name, StageState(name=name, title="")).status == "completed"

    def summary(self) -> dict[str, Any]:
        return {
            "run_id": self.run_id,
            "project": self.project,
            "status": self.status,
            "created_at": self.created_at,
            "updated_at": self.updated_at,
            "output_dir": self.output_dir,
            "stages": {
                name: {
                    "title": stage.title,
                    "status": stage.status,
                    "attempts": stage.attempts,
                    "error": stage.error,
                    "artifacts": stage.artifacts,
                }
                for name, stage in self.stages.items()
            },
        }


class RunStore:
    def __init__(self, run_dir: Path) -> None:
        self.run_dir = run_dir.resolve()
        self.state_path = self.run_dir / "state.json"
        ensure_dir(self.run_dir)

    def save(self, state: RunState) -> None:
        state.updated_at = utc_now_iso()
        atomic_write_json(self.state_path, state.model_dump())

    def load(self) -> RunState:
        data = read_json(self.state_path)
        if not data:
            raise WorkflowError(f"找不到运行状态文件：{self.state_path}")
        try:
            return RunState.model_validate(data)
        except Exception as exc:
            raise WorkflowError(f"运行状态损坏：{exc}") from exc

    def artifacts_dir(self) -> Path:
        return ensure_dir(self.run_dir / "artifacts")

    def evidence_dir(self) -> Path:
        return ensure_dir(self.run_dir / "evidence")

    def logs_dir(self) -> Path:
        return ensure_dir(self.run_dir / "logs")

    def output_dir(self) -> Path:
        return ensure_dir(self.run_dir / "output")


def find_run_dir(runs_root: Path, run_id: str) -> Path:
    candidate = (runs_root / run_id).resolve()
    if not candidate.exists():
        matches = [p for p in runs_root.glob(f"*{run_id}*") if p.is_dir() and (p / "state.json").exists()]
        if len(matches) == 1:
            return matches[0]
        raise WorkflowError(f"找不到运行：{run_id}（根目录 {runs_root}）")
    return candidate


def load_state(run_dir: Path) -> RunState:
    return RunStore(run_dir).load()


def state_brief(state: RunState) -> str:
    return json.dumps(state.summary(), ensure_ascii=False, indent=2)
