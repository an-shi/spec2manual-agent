"""Stage contracts."""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from typing import Any

from spec2manual.workflow.context import RunContext


@dataclass
class StageResult:
    artifacts: dict[str, str] = field(default_factory=dict)
    warnings: list[str] = field(default_factory=list)
    context: dict[str, Any] = field(default_factory=dict)


class WorkflowStage(ABC):
    name: str = ""
    title: str = ""

    @abstractmethod
    def run(self, ctx: RunContext) -> StageResult:
        ...


def stage_registry() -> dict[str, WorkflowStage]:
    from spec2manual.workflow.stages.align import AlignStage
    from spec2manual.workflow.stages.compose import ComposeStage
    from spec2manual.workflow.stages.environment import EnvironmentStage
    from spec2manual.workflow.stages.execute import ExecuteStage

    stages = [AlignStage(), EnvironmentStage(), ExecuteStage(), ComposeStage()]
    return {stage.name: stage for stage in stages}
