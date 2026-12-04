from spec2manual.tools.screenshot.native import capture_screen
from spec2manual.tools.screenshot.renderer import AnnotationRenderer, RenderResult, annotate_image
from spec2manual.tools.screenshot.schema import (
    Annotation,
    focus_annotations,
    header_annotations,
    normalize_annotations,
)
from spec2manual.tools.screenshot.service import ScreenshotService

__all__ = [
    "capture_screen",
    "AnnotationRenderer",
    "RenderResult",
    "annotate_image",
    "Annotation",
    "focus_annotations",
    "header_annotations",
    "normalize_annotations",
    "ScreenshotService",
]
