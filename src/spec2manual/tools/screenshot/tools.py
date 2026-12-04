"""Standard tool wrappers for screenshot capture and annotation."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from pydantic import Field

from spec2manual.errors import SandboxViolation, ToolError
from spec2manual.tools.registry import BaseToolInput, ToolContext, ToolRegistry, ToolResult
from spec2manual.tools.screenshot.schema import Annotation
from spec2manual.tools.screenshot.service import ScreenshotService


class CaptureScreenInput(BaseToolInput):
    output_path: str = Field(default="", description="输出 PNG；留空则写入 runs/evidence")
    display: str | int = "primary"
    region: dict[str, float] | None = None
    annotations: list[dict[str, Any]] = Field(default_factory=list)


class AnnotateImageInput(BaseToolInput):
    source_path: str
    output_path: str = ""
    annotations: list[dict[str, Any]] = Field(min_length=1, max_length=200)


def _allowed_roots(ctx: ToolContext) -> list[Path]:
    roots = [ctx.base_dir.resolve()]
    if ctx.run_dir:
        roots.append(ctx.run_dir.resolve())
    roots.append(ctx.session_dir.resolve())
    return roots


def resolve_output_path(ctx: ToolContext, raw: str, *, default_name: str) -> Path:
    if raw:
        path = Path(raw).expanduser()
        if not path.is_absolute():
            base = ctx.run_dir or ctx.base_dir
            path = (base / path).resolve()
        else:
            path = path.resolve()
    else:
        base = (ctx.run_dir / "evidence") if ctx.run_dir else (ctx.base_dir / "screenshots")
        path = (base / default_name).resolve()
    if not any(root == path or root in path.parents for root in _allowed_roots(ctx)):
        raise SandboxViolation(
            f"截图输出路径越界：{path}",
            hint="仅允许写入工作目录、运行目录或会话目录。",
        )
    path.parent.mkdir(parents=True, exist_ok=True)
    return path


def _source_path(ctx: ToolContext, raw: str) -> Path:
    path = Path(raw).expanduser()
    if not path.is_absolute():
        path = (ctx.base_dir / path).resolve()
    else:
        path = path.resolve()
    if not path.exists():
        raise ToolError(f"图片不存在：{path}")
    if not any(root == path or root in path.parents for root in _allowed_roots(ctx)):
        raise SandboxViolation(f"读取路径越界：{path}")
    return path


def register_screenshot_tools(registry: ToolRegistry) -> None:
    @registry.register(
        name="screen_capture_annotated",
        title="截屏并标注",
        description="截取桌面/区域并应用内置 Pillow 标注（矩形、箭头、序号、文字、马赛克等）。",
        input_model=CaptureScreenInput,
        tags=("screenshot",),
    )
    def screen_capture_annotated(ctx: ToolContext, input: CaptureScreenInput) -> ToolResult:
        service = ScreenshotService(ctx.config.screenshot, run_dir=ctx.run_dir)
        output = resolve_output_path(ctx, input.output_path, default_name="screen.png")
        data = service.capture_desktop(
            output,
            region=input.region,
            annotations=input.annotations,
            display=input.display,
        )
        return ToolResult(ok=True, data=data, message=f"截图已保存：{data.get('path')}")

    @registry.register(
        name="image_annotate",
        title="图片标注",
        description="对已有截图应用框选、箭头、连线、文字、序号、马赛克等标注，输出 PNG。",
        input_model=AnnotateImageInput,
        tags=("screenshot",),
    )
    def image_annotate(ctx: ToolContext, input: AnnotateImageInput) -> ToolResult:
        service = ScreenshotService(ctx.config.screenshot, run_dir=ctx.run_dir)
        source = _source_path(ctx, input.source_path)
        output = resolve_output_path(
            ctx, input.output_path, default_name=f"{source.stem}-annotated.png"
        )
        annotations = [Annotation.model_validate(item) for item in input.annotations]
        data = service.annotate(source, output, annotations)
        return ToolResult(ok=True, data=data, message=f"标注图已保存：{data.get('path')}")
