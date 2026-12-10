"""Execution context passed to stages, with checkpoint helpers."""

from __future__ import annotations

import logging
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from spec2manual.config import AppConfig
from spec2manual.llm.router import LlmService
from spec2manual.logging_utils import EventLog
from spec2manual.tools.db.engine import DatabaseService
from spec2manual.utils import ensure_dir, read_json
from spec2manual.workflow.control import RunControl
from spec2manual.workflow.models import StageOptions
from spec2manual.workflow.state import RunState, RunStore

ProgressCallback = Callable[[str, str, dict[str, Any]], None]


@dataclass
class RunContext:
    config: AppConfig
    state: RunState
    store: RunStore
    options: StageOptions
    llm: LlmService
    run_dir: Path
    logger: logging.Logger
    events: EventLog
    progress: ProgressCallback | None = None
    control: RunControl | None = None
    data: dict[str, Any] = field(default_factory=dict)

    @property
    def artifacts_dir(self) -> Path:
        return self.store.artifacts_dir()

    @property
    def evidence_dir(self) -> Path:
        return self.store.evidence_dir()

    @property
    def output_dir(self) -> Path:
        return self.store.output_dir()

    @property
    def interactive(self) -> bool:
        return self.options.interactive_takeover

    def save(self) -> None:
        self.store.save(self.state)

    def update_context(self, **values: Any) -> None:
        self.state.context.update(values)
        self.save()

    def record_artifacts(self, artifacts: dict[str, str]) -> None:
        self.state.artifacts.update({key: str(value) for key, value in artifacts.items() if value})
        self.save()

    def artifact(self, key: str) -> Path:
        raw = self.state.artifacts.get(key)
        if not raw:
            raise KeyError(f"缺少产物：{key}")
        return Path(raw)

    def load_json(self, key: str) -> Any:
        path = Path(self.state.artifacts[key])
        return read_json(path)

    def db_service(self) -> DatabaseService:
        return DatabaseService(
            self.config,
            session_dir=ensure_dir(self.run_dir / "db_sessions"),
            run_dir=self.run_dir,
        )

    def checkpoint(self) -> None:
        if self.control is not None:
            self.control.wait_if_paused()

    def emit_progress(self, stage: str, message: str, **fields: Any) -> None:
        self.events.emit("progress", stage=stage, message=message, **fields)
        if self.progress:
            self.progress(stage, message, fields)

    def base_url(self) -> str:
        return str(self.state.environment.get("base_url") or "")

    def test_data(self) -> dict[str, Any]:
        data = self.state.context.get("test_data") or {}
        return data if isinstance(data, dict) else {}

    def test_title(self) -> str:
        return str(self.state.context.get("test_title") or "")
