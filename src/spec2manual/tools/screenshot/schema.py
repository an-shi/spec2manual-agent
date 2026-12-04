"""Native annotation schema and automatic annotation helpers.

Coordinates are image pixels; supported types: rect, ellipse, arrow, line,
pen, text, highlight, mosaic, step.
"""

from __future__ import annotations

from typing import Any

from pydantic import BaseModel, ConfigDict, Field, model_validator

ANNOTATION_TYPES = {
    "rect",
    "ellipse",
    "arrow",
    "line",
    "pen",
    "text",
    "highlight",
    "mosaic",
    "step",
}
TYPE_ALIASES = {
    "rectangle": "rect",
    "box": "rect",
    "circle": "ellipse",
    "oval": "ellipse",
    "pixelate": "mosaic",
}


class Annotation(BaseModel):
    model_config = ConfigDict(extra="allow", populate_by_name=True)

    type: str
    color: str | None = None
    strokeWidth: float | None = Field(default=None, alias="strokeWidth")
    fill: str | None = None
    x: float | None = None
    y: float | None = None
    w: float | None = None
    h: float | None = None
    from_: list[float] | dict[str, float] | None = Field(default=None, alias="from")
    to: list[float] | dict[str, float] | None = None
    points: list[list[float]] | None = None
    text: str | None = None
    fontSize: float = 28
    bgColor: str | None = "#0B1220CC"
    padding: float = 10
    blockSize: int = 16
    index: int = 1
    size: float = 32
    headSize: float | None = None

    @model_validator(mode="before")
    @classmethod
    def _normalize_type(cls, data: Any) -> Any:
        if isinstance(data, dict):
            data = dict(data)
            kind = str(data.get("type", "")).strip().lower()
            data["type"] = TYPE_ALIASES.get(kind, kind)
            if kind not in ANNOTATION_TYPES and kind not in TYPE_ALIASES:
                raise ValueError(f"不支持的标注类型：{kind!r}")
            if data["type"] in {"arrow", "line"}:
                for key in ("from", "to"):
                    value = data.get(key)
                    if isinstance(value, (tuple, list)) and len(value) == 2:
                        data[key] = [float(value[0]), float(value[1])]
            if data["type"] == "pen" and data.get("points"):
                data["points"] = [[float(p[0]), float(p[1])] for p in data["points"]]
            if data["type"] == "step":
                data.setdefault("color", "#FF453A")
                data.setdefault("size", 32)
            if data["type"] == "text":
                data.setdefault("fontSize", 28)
                data.setdefault("color", "#FFFFFF")
                data.setdefault("bgColor", "#0B1220CC")
            if data["type"] == "highlight":
                data.setdefault("color", "#FFD60A59")
            if data["type"] in {"rect", "ellipse"}:
                data.setdefault("color", "#FF453A")
                data.setdefault("strokeWidth", 4)
        return data

    @model_validator(mode="after")
    def _validate_required(self) -> Annotation:
        kind = self.type
        if kind in {"rect", "ellipse", "highlight", "mosaic"}:
            if None in (self.x, self.y, self.w, self.h):
                raise ValueError(f"{kind} 需要 x/y/w/h")
        elif kind in {"arrow", "line"}:
            if self.from_ is None or self.to is None:
                raise ValueError(f"{kind} 需要 from/to")
        elif kind == "pen":
            if not self.points:
                raise ValueError("pen 需要 points")
        elif kind == "text":
            if self.x is None or self.y is None or self.text is None:
                raise ValueError("text 需要 x/y/text")
        elif kind == "step":
            if self.x is None or self.y is None:
                raise ValueError("step 需要 x/y")
        return self

    def point_from(self) -> tuple[float, float]:
        return _point(self.from_)

    def point_to(self) -> tuple[float, float]:
        return _point(self.to)


def _point(value: Any) -> tuple[float, float]:
    if isinstance(value, dict):
        return float(value.get("x", 0)), float(value.get("y", 0))
    if isinstance(value, (list, tuple)) and len(value) >= 2:
        return float(value[0]), float(value[1])
    return 0.0, 0.0


def normalize_annotations(raw: list[dict[str, Any]] | None, *, max_count: int = 200) -> list[Annotation]:
    if not raw:
        return []
    if len(raw) > max_count:
        raw = raw[:max_count]
    return [Annotation.model_validate(item) for item in raw]


DEFAULT_STYLE = {
    "step_color": "#FF3B30",
    "rect_color": "#FF3B30",
    "text_color": "#FFFFFF",
    "text_bg": "#0B1220D9",
    "font_size": 22,
    "step_size": 34,
    "stroke_width": 4,
    "margin": 10,
}


def focus_annotations(
    bbox: dict[str, float],
    *,
    index: int,
    title: str,
    style: dict[str, Any] | None = None,
    max_width: int | None = None,
    max_height: int | None = None,
) -> list[dict[str, Any]]:
    """Build rect + numbered badge + label around a Playwright bounding box."""
    style = {**DEFAULT_STYLE, **(style or {})}
    x = float(bbox.get("x", 0))
    y = float(bbox.get("y", 0))
    w = float(bbox.get("width", 0))
    h = float(bbox.get("height", 0))
    margin = float(style["margin"])
    x1 = max(0.0, x - margin)
    y1 = max(0.0, y - margin)
    x2 = x + w + margin
    y2 = y + h + margin
    if max_width:
        x2 = min(float(max_width) - 1, x2)
    if max_height:
        y2 = min(float(max_height) - 1, y2)
    badge_x = max(float(style["step_size"]) / 2 + 2, x1)
    badge_y = max(float(style["step_size"]) / 2 + 2, y1 - float(style["step_size"]) / 2)
    label = f"{index}. {title}" if title else f"步骤 {index}"
    if len(label) > 40:
        label = label[:39] + "…"
    font_size = float(style["font_size"])
    estimated_width = sum(font_size * (1.0 if ord(ch) > 127 else 0.56) for ch in label) + 20
    text_x = x2 + 8
    if max_width:
        text_x = min(text_x, float(max_width) - estimated_width - 6)
    text_x = max(2.0, text_x)
    text_y = max(2.0, y1 - font_size - 18)
    if text_y < 4 and (not max_height or y2 + font_size + 20 < max_height):
        text_y = y2 + 10
    return [
        {
            "type": "rect",
            "x": x1,
            "y": y1,
            "w": max(2.0, x2 - x1),
            "h": max(2.0, y2 - y1),
            "color": style["rect_color"],
            "strokeWidth": style["stroke_width"],
        },
        {
            "type": "step",
            "x": badge_x,
            "y": badge_y,
            "index": index,
            "color": style["step_color"],
            "size": style["step_size"],
        },
        {
            "type": "text",
            "x": max(2.0, text_x),
            "y": max(2.0, text_y),
            "text": label,
            "fontSize": style["font_size"],
            "color": style["text_color"],
            "bgColor": style["text_bg"],
            "padding": 8,
        },
    ]


def header_annotations(*, title: str, index: int, style: dict[str, Any] | None = None) -> list[dict[str, Any]]:
    style = {**DEFAULT_STYLE, **(style or {})}
    return [
        {
            "type": "step",
            "x": 30,
            "y": 28,
            "index": index,
            "color": style["step_color"],
            "size": 36,
        },
        {
            "type": "text",
            "x": 56,
            "y": 10,
            "text": title,
            "fontSize": 24,
            "color": style["text_color"],
            "bgColor": style["text_bg"],
            "padding": 8,
        },
    ]
