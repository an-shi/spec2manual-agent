"""Pillow-based native annotation renderer."""

from __future__ import annotations

import logging
import math
import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from PIL import Image, ImageDraw, ImageFont, PngImagePlugin

from spec2manual.errors import ToolError
from spec2manual.tools.screenshot.schema import Annotation

logger = logging.getLogger("spec2manual.screenshot.renderer")

NAMED_COLORS = {
    "red": (255, 59, 48, 255),
    "yellow": (255, 214, 10, 255),
    "green": (50, 215, 75, 255),
    "blue": (10, 132, 255, 255),
    "white": (255, 255, 255, 255),
    "black": (0, 0, 0, 255),
    "gray": (142, 142, 147, 255),
    "grey": (142, 142, 147, 255),
    "orange": (255, 159, 10, 255),
    "purple": (191, 90, 242, 255),
    "pink": (255, 55, 95, 255),
    "cyan": (100, 210, 255, 255),
    "magenta": (255, 55, 255, 255),
    "transparent": (0, 0, 0, 0),
    "none": (0, 0, 0, 0),
}

FONT_CANDIDATES = [
    r"C:\Windows\Fonts\msyh.ttc",
    r"C:\Windows\Fonts\msyhbd.ttc",
    r"C:\Windows\Fonts\simhei.ttf",
    r"C:\Windows\Fonts\simsun.ttc",
    "/System/Library/Fonts/PingFang.ttc",
    "/System/Library/Fonts/STHeiti Medium.ttc",
    "/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc",
    "/usr/share/fonts/noto-cjk/NotoSansCJK-Regular.ttc",
]


@dataclass
class RenderResult:
    path: Path
    width: int
    height: int
    applied: int
    skipped: int = 0
    warnings: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "path": str(self.path),
            "width": self.width,
            "height": self.height,
            "annotationsApplied": self.applied,
            "annotationsSkipped": self.skipped,
            "warnings": self.warnings,
        }


def parse_color(value: str | None, default: tuple[int, int, int, int] = (255, 59, 48, 255)) -> tuple[int, int, int, int]:
    if not value:
        return default
    value = value.strip()
    if value.lower() in NAMED_COLORS:
        return NAMED_COLORS[value.lower()]
    if value.startswith("#"):
        raw = value[1:]
        try:
            if len(raw) == 3:
                r, g, b = (int(ch * 2, 16) for ch in raw)
                return r, g, b, 255
            if len(raw) == 4:
                r, g, b, a = (int(ch * 2, 16) for ch in raw)
                return r, g, b, a
            if len(raw) == 6:
                return int(raw[0:2], 16), int(raw[2:4], 16), int(raw[4:6], 16), 255
            if len(raw) == 8:
                return (
                    int(raw[0:2], 16),
                    int(raw[2:4], 16),
                    int(raw[4:6], 16),
                    int(raw[6:8], 16),
                )
        except ValueError:
            pass
    if value.lower().startswith("rgb"):
        import re

        nums = [float(n) for n in re.findall(r"\d+(?:\.\d+)?", value)]
        if len(nums) >= 3:
            alpha = int(nums[3] * 255) if len(nums) > 3 and nums[3] <= 1 else (int(nums[3]) if len(nums) > 3 else 255)
            return int(nums[0]), int(nums[1]), int(nums[2]), max(0, min(255, alpha))
    logger.debug("无法解析颜色 %s，使用默认颜色", value)
    return default


class FontResolver:
    def __init__(self, font_path: str | None = None) -> None:
        self.font_path = self._resolve(font_path)
        self._cache: dict[int, ImageFont.FreeTypeFont | ImageFont.ImageFont] = {}

    @staticmethod
    def _resolve(preferred: str | None) -> Path | None:
        candidates = []
        if preferred:
            candidates.append(preferred)
        env = os.environ.get("SPEC2MANUAL_FONT")
        if env:
            candidates.append(env)
        candidates.extend(FONT_CANDIDATES)
        candidates.extend(
            [
                "/usr/share/fonts/truetype/wqy/wqy-microhei.ttc",
                "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
            ]
        )
        for candidate in candidates:
            path = Path(candidate).expanduser()
            if path.exists():
                return path
        return None

    def get(self, size: int) -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
        size = max(8, int(size))
        if size in self._cache:
            return self._cache[size]
        if self.font_path:
            try:
                font = ImageFont.truetype(str(self.font_path), size=size)
            except OSError:
                font = ImageFont.load_default()
        else:
            font = ImageFont.load_default()
        self._cache[size] = font
        return font


class AnnotationRenderer:
    def __init__(self, *, font_path: str | None = None) -> None:
        self.fonts = FontResolver(font_path)

    def render(
        self,
        source: Path,
        output: Path,
        annotations: list[Annotation] | list[dict[str, Any]],
        *,
        max_count: int = 200,
    ) -> RenderResult:
        if not source.exists():
            raise ToolError(f"待标注图片不存在：{source}")
        parsed = [
            item if isinstance(item, Annotation) else Annotation.model_validate(item)
            for item in annotations
        ][:max_count]
        try:
            base = Image.open(source).convert("RGBA")
        except Exception as exc:
            raise ToolError(f"无法打开图片 {source}：{exc}") from exc
        width, height = base.size
        overlay = Image.new("RGBA", base.size, (0, 0, 0, 0))
        draw = ImageDraw.Draw(overlay)
        applied = 0
        skipped = 0
        warnings: list[str] = []
        for annotation in parsed:
            try:
                if annotation.type == "mosaic":
                    # Mosaic must sample the actual (already annotated) pixels,
                    # not the transparent overlay.
                    base = Image.alpha_composite(base, overlay)
                    overlay = Image.new("RGBA", base.size, (0, 0, 0, 0))
                    draw = ImageDraw.Draw(overlay)
                    self._mosaic(base, annotation)
                else:
                    self._draw(draw, overlay, annotation, width, height)
                applied += 1
            except Exception as exc:
                skipped += 1
                warnings.append(f"{annotation.type} 标注跳过：{exc}")
                logger.warning("应用标注失败：%s", exc)
        result = Image.alpha_composite(base, overlay).convert("RGB")
        output.parent.mkdir(parents=True, exist_ok=True)
        info = PngImagePlugin.PngInfo()
        info.add_text("Spec2Manual-Annotation-Schema", "native-pillow/1")
        info.add_text("Spec2Manual-Annotation-Count", str(applied))
        result.save(output, format="PNG", pnginfo=info)
        return RenderResult(
            path=output,
            width=width,
            height=height,
            applied=applied,
            skipped=skipped,
            warnings=warnings,
        )

    # ------------------------------------------------------------------ shapes
    def _draw(self, draw: ImageDraw.ImageDraw, overlay: Image.Image, ann: Annotation, width: int, height: int) -> None:
        kind = ann.type
        stroke = max(1, int(round(ann.strokeWidth or 4)))
        if kind == "rect":
            self._rect(draw, ann, stroke, rounded=False)
        elif kind == "ellipse":
            self._rect(draw, ann, stroke, rounded=True)
        elif kind in {"arrow", "line"}:
            self._line(draw, ann, stroke, arrow=(kind == "arrow"))
        elif kind == "pen":
            points = [(float(p[0]), float(p[1])) for p in (ann.points or []) if len(p) >= 2]
            if len(points) >= 2:
                draw.line(points, fill=parse_color(ann.color), width=stroke, joint="curve")
        elif kind == "text":
            self._text(draw, ann)
        elif kind == "highlight":
            self._highlight(draw, ann)
        elif kind == "mosaic":
            self._mosaic(overlay, ann)
        elif kind == "step":
            self._step(draw, ann)
        else:
            raise ValueError(f"未知标注类型 {kind}")

    def _rect(self, draw: ImageDraw.ImageDraw, ann: Annotation, stroke: int, *, rounded: bool) -> None:
        x, y = float(ann.x or 0), float(ann.y or 0)
        box = (x, y, x + float(ann.w or 0), y + float(ann.h or 0))
        color = parse_color(ann.color)
        fill = parse_color(ann.fill) if ann.fill else None
        if rounded:
            draw.ellipse(box, outline=color, width=stroke, fill=fill)
        else:
            draw.rounded_rectangle(box, radius=6, outline=color, width=stroke, fill=fill)

    def _line(self, draw: ImageDraw.ImageDraw, ann: Annotation, stroke: int, *, arrow: bool) -> None:
        x1, y1 = ann.point_from()
        x2, y2 = ann.point_to()
        color = parse_color(ann.color)
        if not arrow:
            draw.line([(x1, y1), (x2, y2)], fill=color, width=stroke)
            return
        angle = math.atan2(y2 - y1, x2 - x1)
        head_size = float(ann.headSize or max(12, stroke * 5))
        # Shorten shaft so the arrow head ends exactly at the target.
        shaft_end = (
            x2 - math.cos(angle) * head_size * 0.75,
            y2 - math.sin(angle) * head_size * 0.75,
        )
        draw.line([(x1, y1), shaft_end], fill=color, width=stroke)
        left = (
            x2 - math.cos(angle - math.pi / 6) * head_size,
            y2 - math.sin(angle - math.pi / 6) * head_size,
        )
        right = (
            x2 - math.cos(angle + math.pi / 6) * head_size,
            y2 - math.sin(angle + math.pi / 6) * head_size,
        )
        draw.polygon([(x2, y2), left, right], fill=color)

    def _text(self, draw: ImageDraw.ImageDraw, ann: Annotation) -> None:
        text = (ann.text or "")[:2000]
        font = self.fonts.get(int(ann.fontSize or 28))
        padding = float(ann.padding or 10)
        x, y = float(ann.x or 0), float(ann.y or 0)
        spacing = 4
        bbox = draw.multiline_textbbox((x + padding, y + padding), text, font=font, spacing=spacing)
        bg = parse_color(ann.bgColor, default=(11, 18, 32, 204))
        if bg[3] > 0:
            draw.rounded_rectangle(
                (bbox[0] - padding, bbox[1] - padding, bbox[2] + padding, bbox[3] + padding),
                radius=8,
                fill=bg,
            )
        draw.multiline_text(
            (x + padding, y + padding),
            text,
            font=font,
            fill=parse_color(ann.color, default=(255, 255, 255, 255)),
            spacing=spacing,
        )

    def _highlight(self, draw: ImageDraw.ImageDraw, ann: Annotation) -> None:
        x, y = float(ann.x or 0), float(ann.y or 0)
        draw.rectangle(
            (x, y, x + float(ann.w or 0), y + float(ann.h or 0)),
            fill=parse_color(ann.color, default=(255, 214, 10, 89)),
        )

    def _mosaic(self, canvas: Image.Image, ann: Annotation) -> None:
        x, y = int(ann.x or 0), int(ann.y or 0)
        w, h = int(ann.w or 0), int(ann.h or 0)
        left, top = max(0, x), max(0, y)
        right, bottom = min(canvas.width, x + w), min(canvas.height, y + h)
        if right <= left or bottom <= top:
            return
        block = max(2, min(64, int(ann.blockSize or 16)))
        region = canvas.crop((left, top, right, bottom))
        tiny = region.resize(
            (max(1, region.width // block), max(1, region.height // block)),
            Image.Resampling.BOX,
        )
        pixelated = tiny.resize(region.size, Image.Resampling.NEAREST)
        canvas.paste(pixelated, (left, top))

    def _step(self, draw: ImageDraw.ImageDraw, ann: Annotation) -> None:
        cx, cy = float(ann.x or 0), float(ann.y or 0)
        size = float(ann.size or 32)
        radius = size / 2
        draw.ellipse(
            (cx - radius, cy - radius, cx + radius, cy + radius),
            fill=parse_color(ann.color, default=(255, 69, 58, 255)),
            outline=(255, 255, 255, 230),
            width=max(1, int(size * 0.06)),
        )
        font = self.fonts.get(int(size * 0.55))
        label = str(ann.index)
        bbox = draw.textbbox((0, 0), label, font=font)
        tw, th = bbox[2] - bbox[0], bbox[3] - bbox[1]
        draw.text(
            (cx - tw / 2 - bbox[0], cy - th / 2 - bbox[1]),
            label,
            font=font,
            fill=(255, 255, 255, 255),
        )


def annotate_image(
    source: Path,
    output: Path,
    annotations: list[dict[str, Any]],
    *,
    font_path: str | None = None,
    max_count: int = 200,
) -> RenderResult:
    return AnnotationRenderer(font_path=font_path).render(source, output, annotations, max_count=max_count)
