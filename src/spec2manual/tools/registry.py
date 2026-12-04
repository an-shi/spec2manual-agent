"""Native tool contract shared by CLI, workflow and MCP server.

A tool is a Pydantic input model + sync handler. This is intentionally smaller
than an agent framework: schemas are auditable and side effects are explicit.
"""

from __future__ import annotations

import logging
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Generic, TypeVar

from pydantic import BaseModel, ConfigDict, ValidationError

from spec2manual.config import AppConfig
from spec2manual.errors import Spec2ManualError
from spec2manual.utils import redact

InputT = TypeVar("InputT", bound=BaseModel)


@dataclass
class ToolContext:
    config: AppConfig
    base_dir: Path
    session_dir: Path
    logger: logging.Logger = field(default_factory=lambda: logging.getLogger("spec2manual.tools"))
    run_dir: Path | None = None

    def ensure_session_dir(self) -> Path:
        self.session_dir.mkdir(parents=True, exist_ok=True)
        return self.session_dir


@dataclass
class ToolResult:
    ok: bool
    data: Any = None
    message: str = ""
    error: str = ""
    artifacts: list[str] = field(default_factory=list)
    elapsed_ms: int = 0

    def to_dict(self) -> dict[str, Any]:
        return {
            "ok": self.ok,
            "data": redact(self.data),
            "message": self.message,
            "error": self.error,
            "artifacts": self.artifacts,
            "elapsed_ms": self.elapsed_ms,
        }


@dataclass
class ToolSpec(Generic[InputT]):
    name: str
    title: str
    description: str
    input_model: type[InputT]
    handler: Callable[[ToolContext, InputT], ToolResult]
    tags: tuple[str, ...] = ()
    dangerous: bool = False

    def schema(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "title": self.title,
            "description": self.description,
            "inputSchema": self.input_model.model_json_schema(),
            "annotations": {
                "readOnlyHint": not self.dangerous,
                "destructiveHint": self.dangerous,
                "openWorldHint": False,
            },
        }


class ToolRegistry:
    def __init__(self) -> None:
        self._tools: dict[str, ToolSpec[Any]] = {}

    def add(self, spec: ToolSpec[Any]) -> None:
        if spec.name in self._tools:
            raise ValueError(f"重复注册工具：{spec.name}")
        self._tools[spec.name] = spec

    def register(
        self,
        *,
        name: str,
        title: str,
        description: str,
        input_model: type[BaseModel],
        tags: tuple[str, ...] = (),
        dangerous: bool = False,
    ) -> Callable[[Callable[[ToolContext, Any], ToolResult]], Callable[[ToolContext, Any], ToolResult]]:
        def decorator(fn: Callable[[ToolContext, Any], ToolResult]) -> Callable[[ToolContext, Any], ToolResult]:
            self.add(
                ToolSpec(
                    name=name,
                    title=title,
                    description=description,
                    input_model=input_model,
                    handler=fn,
                    tags=tags,
                    dangerous=dangerous,
                )
            )
            return fn

        return decorator

    def get(self, name: str) -> ToolSpec[Any]:
        if name not in self._tools:
            available = ", ".join(sorted(self._tools))
            raise KeyError(f"未知工具 {name!r}，可用：{available}")
        return self._tools[name]

    def list(self, tag: str | None = None) -> list[ToolSpec[Any]]:
        tools = sorted(self._tools.values(), key=lambda t: t.name)
        if tag:
            tools = [tool for tool in tools if tag in tool.tags]
        return tools

    def schemas(self, tag: str | None = None) -> list[dict[str, Any]]:
        return [tool.schema() for tool in self.list(tag)]

    def call(self, name: str, payload: dict[str, Any] | BaseModel, ctx: ToolContext) -> ToolResult:
        started = time.monotonic()
        try:
            spec = self.get(name)
            if isinstance(payload, BaseModel):
                args = payload
            else:
                try:
                    args = spec.input_model.model_validate(payload)
                except ValidationError as exc:
                    return ToolResult(
                        ok=False,
                        error=f"参数校验失败：{exc}",
                        elapsed_ms=int((time.monotonic() - started) * 1000),
                    )
            ctx.logger.info("调用内置工具 %s", name)
            result = spec.handler(ctx, args)
            if result.artifacts:
                result.artifacts = [str(Path(p).resolve()) for p in result.artifacts]
            result.elapsed_ms = int((time.monotonic() - started) * 1000)
            return result
        except Spec2ManualError as exc:
            ctx.logger.warning("工具 %s 失败：%s", name, exc)
            return ToolResult(
                ok=False,
                error=str(exc),
                elapsed_ms=int((time.monotonic() - started) * 1000),
            )
        except KeyError as exc:
            return ToolResult(ok=False, error=str(exc), elapsed_ms=int((time.monotonic() - started) * 1000))
        except Exception as exc:  # defensive boundary: tools never crash the host
            ctx.logger.exception("工具 %s 未预期异常", name)
            return ToolResult(
                ok=False,
                error=f"{type(exc).__name__}: {exc}",
                elapsed_ms=int((time.monotonic() - started) * 1000),
            )


class BaseToolInput(BaseModel):
    model_config = ConfigDict(extra="forbid")


def build_default_registry() -> ToolRegistry:
    registry = ToolRegistry()
    from spec2manual.tools.db.tools import register_db_tools
    from spec2manual.tools.screenshot.tools import register_screenshot_tools

    register_db_tools(registry)
    register_screenshot_tools(registry)
    return registry
