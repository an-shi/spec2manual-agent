from __future__ import annotations

from pathlib import Path

from PIL import Image, ImageDraw

from spec2manual.compose.exporter import export_manual, render_markdown
from spec2manual.config import AppConfig
from spec2manual.workflow.models import ManualBlock, ManualDocument, ManualSection


def _doc(image_path: Path) -> ManualDocument:
    return ManualDocument(
        kind="user",
        title="测试手册",
        subtitle="演示项目",
        generated_at="2026-12-04 12:00",
        metadata=[("项目", "演示"), ("版本", "1.0")],
        toc=[("1", "概述"), ("2", "附录")],
        sections=[
            ManualSection(
                number="1",
                title="概述",
                blocks=[
                    ManualBlock(kind="heading", text="1.1 背景", level=2),
                    ManualBlock(kind="paragraph", text="这是包含 **加粗** 与 `代码` 的段落。"),
                    ManualBlock(kind="bullets", items=["要点一", "要点二"]),
                    ManualBlock(kind="steps", items=["第一步", "第二步"]),
                    ManualBlock(kind="table", headers=["字段", "说明"], rows=[["标题", "必填"]], caption="字段表"),
                    ManualBlock(kind="image", image=str(image_path), caption="图 1：示例截图", data={"md_path": "assets/demo.png"}),
                    ManualBlock(kind="callout", tone="warning", text="请注意测试数据。"),
                    ManualBlock(kind="mermaid", data={"code": "flowchart LR\n A-->B", "fallback": "A → B"}),
                ],
            ),
            ManualSection(
                number="2",
                title="附录",
                blocks=[ManualBlock(kind="paragraph", text="结束。")],
            ),
        ],
        footer="测试页脚",
    )


def test_export_markdown_and_docx(tmp_path: Path):
    image = Image.new("RGB", (420, 220), "#f4f6fb")
    draw = ImageDraw.Draw(image)
    draw.rectangle((30, 30, 390, 190), fill="white", outline="#2357d8", width=3)
    source = tmp_path / "source.png"
    image.save(source)
    doc = _doc(source)
    md = render_markdown(doc)
    assert "# 测试手册" in md
    assert "| 字段 | 说明 |" in md
    assert "```mermaid" in md
    assert "assets/demo.png" in md
    assert "图 1：示例截图" in md

    outputs = export_manual(doc, tmp_path / "out", config=AppConfig(), basename="测试手册")
    assert Path(outputs["md"]).exists()
    assert Path(outputs["docx"]).exists()
    assert Path(outputs["docx"]).stat().st_size > 10_000

    from docx import Document

    reopened = Document(outputs["docx"])
    text = "\n".join(p.text for p in reopened.paragraphs)
    assert "测试手册" in text
    assert "1 概述" in text
    assert "图 1：示例截图" in text
    assert len(reopened.inline_shapes) == 1
    assert reopened.core_properties.title == "测试手册"
    assert any(table.rows[0].cells[0].text == "字段" for table in reopened.tables if table.rows)


def test_markdown_image_uses_caption_once():
    doc = ManualDocument(
        kind="user",
        title="x",
        generated_at="t",
        sections=[
            ManualSection(
                number="1",
                title="a",
                blocks=[ManualBlock(kind="image", image="a.png", caption="图 1：标题", data={"md_path": "assets/a.png"})],
            )
        ],
    )
    md = render_markdown(doc)
    assert md.count("图 1：标题") == 1
    assert "assets/a.png" in md
