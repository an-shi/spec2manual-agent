"""Native screenshot capture and Pillow annotation.

No external screenshot application or MCP server is required. The renderer is
the single implementation for browser and desktop evidence images.
"""

from __future__ import annotations

import contextlib
import logging
from pathlib import Path
from typing import Any

from spec2manual.config import ScreenshotConfig
from spec2manual.tools.screenshot.native import capture_screen
from spec2manual.tools.screenshot.renderer import AnnotationRenderer, RenderResult
from spec2manual.tools.screenshot.schema import Annotation, normalize_annotations

logger = logging.getLogger("spec2manual.screenshot")


class ScreenshotService:
    def __init__(self, config: ScreenshotConfig, *, run_dir: Path | None = None) -> None:
        self.config = config
        self.run_dir = run_dir
        self.renderer = AnnotationRenderer(font_path=config.native.font_path or None)

    def status(self) -> dict[str, Any]:
        return {
            "backend": "native",
            "engine": "Pillow",
            "font": str(self.renderer.fonts.font_path) if self.renderer.fonts.font_path else "default",
            "dpi_aware": self.config.native.dpi_aware,
            "annotations": "rect/ellipse/arrow/line/pen/text/highlight/mosaic/step",
        }

    def annotate(
        self,
        source: Path,
        output: Path,
        annotations: list[Annotation] | list[dict[str, Any]],
    ) -> dict[str, Any]:
        parsed = normalize_annotations(
            [
                item.model_dump(by_alias=True, exclude_none=True)
                if isinstance(item, Annotation)
                else item
                for item in annotations
            ],
            max_count=self.config.max_annotations,
        )
        result: RenderResult = self.renderer.render(
            source, output, parsed, max_count=self.config.max_annotations
        )
        payload = result.to_dict()
        payload["capturedBy"] = "native"
        return payload

    def capture_desktop(
        self,
        output: Path,
        *,
        region: dict[str, float] | None = None,
        annotations: list[Annotation] | list[dict[str, Any]] | None = None,
        display: str | int = "primary",
    ) -> dict[str, Any]:
        parsed = normalize_annotations(
            [
                item.model_dump(by_alias=True, exclude_none=True)
                if isinstance(item, Annotation)
                else item
                for item in (annotations or [])
            ],
            max_count=self.config.max_annotations,
        )
        raw_path = output if not parsed else output.with_name(output.stem + ".raw.png")
        raw = capture_screen(
            raw_path,
            region=region,
            dpi_aware=self.config.native.dpi_aware,
        )
        if not parsed:
            return {**raw, "capturedBy": "native"}
        annotated = self.annotate(Path(raw["path"]), output, parsed)
        with contextlib.suppress(OSError):
            Path(raw["path"]).unlink()
        return {**raw, **annotated, "capturedBy": "native"}
