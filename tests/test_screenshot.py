from __future__ import annotations

from pathlib import Path

from PIL import Image, ImageDraw

from spec2manual.tools.screenshot.renderer import AnnotationRenderer, parse_color
from spec2manual.tools.screenshot.schema import (
    Annotation,
    focus_annotations,
    header_annotations,
    normalize_annotations,
)


def _base(path: Path) -> Path:
    image = Image.new("RGB", (800, 500), "#f4f6fb")
    draw = ImageDraw.Draw(image)
    draw.rectangle((50, 60, 350, 180), fill="white", outline="#e6eaf2")
    draw.rectangle((420, 80, 760, 430), fill="white", outline="#e6eaf2")
    image.save(path)
    return path


def test_annotation_aliases_and_defaults():
    annotations = normalize_annotations(
        [
            {"type": "rectangle", "x": 10, "y": 20, "w": 30, "h": 40},
            {"type": "circle", "x": 1, "y": 2, "w": 3, "h": 4},
            {"type": "pixelate", "x": 1, "y": 2, "w": 30, "h": 40},
            {"type": "text", "x": 1, "y": 2, "text": "① 点击"},
            {"type": "step", "x": 100, "y": 100, "index": 2},
        ]
    )
    assert [item.type for item in annotations] == ["rect", "ellipse", "mosaic", "text", "step"]
    assert annotations[3].fontSize == 28
    assert annotations[4].size == 32


def test_renderer_applies_all_shapes(tmp_path: Path):
    source = _base(tmp_path / "base.png")
    output = tmp_path / "annotated.png"
    annotations = [
        {"type": "rect", "x": 40, "y": 50, "w": 320, "h": 140, "color": "#FF3B30", "fill": "#FF3B3022"},
        {"type": "ellipse", "x": 410, "y": 70, "w": 360, "h": 370, "color": "#32D74B"},
        {"type": "arrow", "from": [360, 240], "to": [470, 140], "color": "#0A84FF", "strokeWidth": 5},
        {"type": "line", "from": [100, 400], "to": [300, 460], "color": "#BF5AF2"},
        {"type": "pen", "points": [[80, 300], [160, 330], [240, 290]], "color": "#FFD60A"},
        {"type": "text", "x": 60, "y": 210, "text": "① 中文标注\n② 第二行", "fontSize": 22},
        {"type": "highlight", "x": 430, "y": 100, "w": 200, "h": 40},
        {"type": "mosaic", "x": 440, "y": 160, "w": 200, "h": 60, "blockSize": 12},
        {"type": "step", "x": 60, "y": 50, "index": 1},
    ]
    result = AnnotationRenderer().render(source, output, annotations)
    assert result.applied == 9
    assert result.skipped == 0
    image = Image.open(output)
    assert image.size == (800, 500)
    assert output.stat().st_size > 1000


def test_focus_annotations_clamped_and_numbered():
    annotations = focus_annotations(
        {"x": 700, "y": 30, "width": 80, "height": 30},
        index=10,
        title="确认任务创建成功提示",
        max_width=800,
        max_height=500,
    )
    assert annotations[0]["type"] == "rect"
    assert annotations[1]["index"] == 10
    text = annotations[2]
    assert text["x"] >= 2
    assert text["x"] + len(text["text"]) * 20 < 800


def test_header_annotations():
    items = header_annotations(title="打开页面", index=1)
    assert items[0]["type"] == "step"
    assert items[1]["text"] == "打开页面"


def test_parse_color_supports_hex_rgba_named():
    assert parse_color("#FF3B30") == (255, 59, 48, 255)
    assert parse_color("#FF3B3080")[3] == 128
    assert parse_color("rgba(10,20,30,0.5)")[0] == 10
    assert parse_color("red")[0] == 255
    assert parse_color("none")[3] == 0


def test_annotation_validation_rejects_missing_geometry():
    import pytest
    from pydantic import ValidationError

    with pytest.raises(ValidationError):
        Annotation.model_validate({"type": "arrow", "from": [1, 2]})
    with pytest.raises(ValidationError):
        Annotation.model_validate({"type": "unknown"})
