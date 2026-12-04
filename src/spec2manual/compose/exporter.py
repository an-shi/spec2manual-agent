"""Markdown and DOCX exporters for the same ManualDocument model."""

from __future__ import annotations

import logging
from pathlib import Path
from typing import Any

from spec2manual.config import AppConfig
from spec2manual.utils import atomic_write_text, ensure_dir
from spec2manual.workflow.models import ManualBlock, ManualDocument

logger = logging.getLogger("spec2manual.compose.export")


# =========================================================================== markdown
def render_markdown(doc: ManualDocument) -> str:
    lines: list[str] = [
        "---",
        f'title: "{_escape_yaml(doc.title)}"',
        f'subtitle: "{_escape_yaml(doc.subtitle)}"',
        f"version: {doc.version}",
        f"generated_at: {doc.generated_at}",
        f"document_type: {doc.kind}",
        "---",
        "",
        f"# {doc.title}",
        "",
        f"> {doc.subtitle}",
        "",
    ]
    if doc.metadata:
        lines.extend(["| 项目 | 内容 |", "| --- | --- |"])
        for key, value in doc.metadata:
            lines.append(f"| {key} | {value} |")
        lines.append("")
    if doc.toc:
        lines.extend(["## 目录", ""])
        for number, title in doc.toc:
            lines.append(f"- {number} {title}")
        lines.append("")
    lines.extend(["---", ""])
    figure = 0
    for section in doc.sections:
        lines.extend([f"## {section.number} {section.title}".strip(), ""])
        for block in section.blocks:
            rendered, figure = _md_block(block, figure)
            lines.append(rendered)
            lines.append("")
    lines.extend(["---", "", f"*{doc.footer}*", ""])
    return "\n".join(lines)


def _md_block(block: ManualBlock, figure: int) -> tuple[str, int]:
    if block.kind == "heading":
        level = max(3, min(6, block.level + 1))
        return "#" * level + " " + block.text, figure
    if block.kind == "paragraph":
        return block.text, figure
    if block.kind == "bullets":
        return "\n".join(f"- {item}" for item in block.items), figure
    if block.kind == "steps":
        return "\n".join(f"{index}. {item}" for index, item in enumerate(block.items, start=1)), figure
    if block.kind == "image":
        figure += 1
        md_path = block.data.get("md_path") or block.image
        caption = block.caption or f"图 {figure}"
        return f'![]({md_path})\n\n<p align="center"><em>{caption}</em></p>', figure
    if block.kind == "table":
        header = "| " + " | ".join(_md_cell(cell) for cell in block.headers) + " |"
        divider = "| " + " | ".join("---" for _ in block.headers) + " |"
        rows = ["| " + " | ".join(_md_cell(cell) for cell in row) + " |" for row in block.rows]
        text = "\n".join([header, divider, *rows])
        if block.caption:
            text = f"**{block.caption}**\n\n{text}"
        return text, figure
    if block.kind == "callout":
        label = {"info": "说明", "tip": "提示", "warning": "注意", "danger": "警告"}.get(block.tone, "说明")
        body = block.text.replace("\n", "\n> ")
        return f"> **{label}**：{body}", figure
    if block.kind == "quote":
        return "\n".join(f"> {line}" for line in block.text.splitlines()), figure
    if block.kind == "mermaid":
        code = block.data.get("code") or block.text
        return f"```mermaid\n{code}\n```", figure
    if block.kind == "pagebreak":
        return "---", figure
    return block.text, figure


def _md_cell(value: Any) -> str:
    return str(value).replace("|", "\\|").replace("\n", "<br>")


def _escape_yaml(value: str) -> str:
    return str(value).replace('"', '\\"')


# =========================================================================== docx
def render_docx(doc_model: ManualDocument, output: Path, config: AppConfig) -> Path:
    try:
        from docx import Document
        from docx.enum.table import WD_TABLE_ALIGNMENT
        from docx.enum.text import WD_ALIGN_PARAGRAPH, WD_TAB_ALIGNMENT, WD_TAB_LEADER
        from docx.oxml import OxmlElement
        from docx.oxml.ns import qn
        from docx.shared import Cm, Pt, RGBColor
    except ImportError as exc:
        raise RuntimeError("导出 DOCX 需要 python-docx，请重新安装项目依赖。") from exc

    primary = config.output.primary_color or "1F4E79"
    document = Document()
    document.core_properties.title = doc_model.title
    document.core_properties.subject = doc_model.subtitle
    document.core_properties.author = config.output.docx_author
    document.core_properties.company = config.output.docx_company
    document.core_properties.comments = doc_model.footer

    section = document.sections[0]
    section.page_width = Cm(21.0)
    section.page_height = Cm(29.7)
    section.left_margin = Cm(2.2)
    section.right_margin = Cm(2.2)
    section.top_margin = Cm(2.0)
    section.bottom_margin = Cm(1.8)

    _configure_styles(document, primary, qn, Pt, RGBColor, Cm)
    _add_header_footer(section, doc_model, primary, qn, OxmlElement, Pt, RGBColor, WD_ALIGN_PARAGRAPH, Cm)
    _add_cover(document, doc_model, primary, Cm, Pt, RGBColor, WD_ALIGN_PARAGRAPH, qn, OxmlElement)
    document.add_page_break()
    _add_toc(document, doc_model, Pt, RGBColor, Cm, WD_TAB_ALIGNMENT, WD_TAB_LEADER)
    document.add_page_break()

    figure = 0
    for sec in doc_model.sections:
        heading = document.add_heading(f"{sec.number} {sec.title}".strip(), level=1)
        _set_paragraph_spacing(heading, before=18, after=8)
        for block in sec.blocks:
            figure = _add_docx_block(
                document, block, figure, primary, Cm, Pt, RGBColor,
                WD_ALIGN_PARAGRAPH, qn, OxmlElement, WD_TABLE_ALIGNMENT,
            )

    # final note
    p = document.add_paragraph()
    p.alignment = WD_ALIGN_PARAGRAPH.CENTER
    run = p.add_run(doc_model.footer)
    run.font.size = Pt(9)
    run.font.color.rgb = RGBColor(0x80, 0x80, 0x80)

    output.parent.mkdir(parents=True, exist_ok=True)
    document.save(str(output))
    return output


def _configure_styles(document, primary: str, qn, Pt, RGBColor, Cm) -> None:
    styles = document.styles
    normal = styles["Normal"]
    normal.font.name = "微软雅黑"
    normal.font.size = Pt(10.5)
    _set_style_cjk(normal, "微软雅黑", qn)
    normal.paragraph_format.line_spacing = 1.45
    normal.paragraph_format.space_after = Pt(5)

    for name, size, color in (
        ("Heading 1", 18, primary),
        ("Heading 2", 14, primary),
        ("Heading 3", 12, "333333"),
        ("Heading 4", 11, "444444"),
    ):
        style = styles[name]
        style.font.name = "微软雅黑"
        style.font.size = Pt(size)
        style.font.bold = True
        style.font.color.rgb = RGBColor.from_string(color)
        _set_style_cjk(style, "微软雅黑", qn)
        style.paragraph_format.space_before = Pt(12)
        style.paragraph_format.space_after = Pt(6)
        style.paragraph_format.keep_with_next = True

    for name in ("List Bullet", "List Number"):
        try:
            style = styles[name]
            style.font.name = "微软雅黑"
            style.font.size = Pt(10.5)
            _set_style_cjk(style, "微软雅黑", qn)
        except KeyError:
            pass


def _set_style_cjk(style, font_name: str, qn) -> None:
    rPr = style.element.get_or_add_rPr()
    rFonts = rPr.find(qn("w:rFonts"))
    if rFonts is None:
        from docx.oxml import OxmlElement

        rFonts = OxmlElement("w:rFonts")
        rPr.append(rFonts)
    rFonts.set(qn("w:eastAsia"), font_name)


def _set_run_cjk(run, font_name: str, qn) -> None:
    rPr = run._element.get_or_add_rPr()
    rFonts = rPr.find(qn("w:rFonts"))
    if rFonts is None:
        from docx.oxml import OxmlElement

        rFonts = OxmlElement("w:rFonts")
        rPr.append(rFonts)
    rFonts.set(qn("w:eastAsia"), font_name)


def _add_cover(document, doc_model, primary, Cm, Pt, RGBColor, WD_ALIGN_PARAGRAPH, qn, OxmlElement) -> None:
    for _ in range(2):
        document.add_paragraph()
    kicker = document.add_paragraph()
    kicker.alignment = WD_ALIGN_PARAGRAPH.LEFT
    run = kicker.add_run("SPEC2MANUAL · 自动化交付文档")
    run.font.size = Pt(9)
    run.font.color.rgb = RGBColor(0x80, 0x80, 0x80)
    run.font.bold = True

    title = document.add_paragraph()
    title.paragraph_format.space_before = Pt(10)
    run = title.add_run(doc_model.title)
    run.font.name = "微软雅黑"
    run.font.size = Pt(30)
    run.font.bold = True
    run.font.color.rgb = RGBColor.from_string(primary)
    _set_run_cjk(run, "微软雅黑", qn)

    subtitle = document.add_paragraph()
    run = subtitle.add_run(doc_model.subtitle)
    run.font.size = Pt(13)
    run.font.color.rgb = RGBColor(0x59, 0x59, 0x59)

    rule = document.add_paragraph()
    pPr = rule._p.get_or_add_pPr()
    pBdr = OxmlElement("w:pBdr")
    bottom = OxmlElement("w:bottom")
    bottom.set(qn("w:val"), "single")
    bottom.set(qn("w:sz"), "18")
    bottom.set(qn("w:space"), "1")
    bottom.set(qn("w:color"), primary)
    pBdr.append(bottom)
    pPr.append(pBdr)
    rule.paragraph_format.space_after = Pt(18)

    if doc_model.metadata:
        table = document.add_table(rows=0, cols=2)
        table.autofit = True
        for key, value in doc_model.metadata:
            cells = table.add_row().cells
            cells[0].width = Cm(3.8)
            cells[1].width = Cm(11.5)
            p0 = cells[0].paragraphs[0]
            run = p0.add_run(key)
            run.bold = True
            run.font.size = Pt(10)
            run.font.color.rgb = RGBColor(0x6B, 0x72, 0x80)
            cells[1].paragraphs[0].add_run(str(value)).font.size = Pt(10)

    for _ in range(2):
        document.add_paragraph()
    note = document.add_paragraph()
    note.alignment = WD_ALIGN_PARAGRAPH.CENTER
    run = note.add_run("本文档包含自动化操作截图与可复现实操步骤\n请以测试环境数据为准")
    run.font.size = Pt(9)
    run.font.color.rgb = RGBColor(0x8A, 0x8A, 0x8A)
    run.font.name = "微软雅黑"


def _add_toc(document, doc_model, Pt, RGBColor, Cm, WD_TAB_ALIGNMENT, WD_TAB_LEADER) -> None:
    p = document.add_paragraph()
    run = p.add_run("目录")
    run.font.name = "微软雅黑"
    run.font.size = Pt(18)
    run.font.bold = True
    run.font.color.rgb = RGBColor.from_string("1F4E79")
    for number, title in doc_model.toc:
        entry = document.add_paragraph()
        entry.paragraph_format.space_after = Pt(4)
        entry.paragraph_format.tab_stops.add_tab_stop(Cm(16.2), WD_TAB_ALIGNMENT.RIGHT, WD_TAB_LEADER.DOTS)
        run = entry.add_run(f"{number}  {title}")
        run.font.size = Pt(10.5)
        run.font.color.rgb = RGBColor(0x33, 0x33, 0x33)

    document.add_paragraph()
    guide = document.add_paragraph()
    guide.paragraph_format.space_before = Pt(18)
    run = guide.add_run("如何使用本手册")
    run.bold = True
    run.font.size = Pt(12)
    run.font.color.rgb = RGBColor.from_string("1F4E79")
    for text in (
        "业务操作人员：重点阅读第 2、3 章，按截图与编号完成日常操作。",
        "验收 / 管理员：重点阅读第 3、6 章，关注数据库校验与功能覆盖矩阵。",
        "内训讲师：搭配同批次《培训手册》使用案例、演练与考核章节。",
    ):
        p = document.add_paragraph(style="List Bullet")
        p.add_run(text).font.size = Pt(10)
    convention = document.add_paragraph()
    convention.paragraph_format.space_before = Pt(18)
    run = convention.add_run("截图阅读约定")
    run.bold = True
    run.font.size = Pt(12)
    run.font.color.rgb = RGBColor.from_string("1F4E79")
    for text in (
        "红色框选区域为当前步骤的关键控件，左上角徽章数字与操作步骤一一对应。",
        "截图为自动化验收过程实拍；测试数据会在任务结束后按策略回滚。",
        "Word 版目录未写死页码，可在导航窗格快速跳转，或另存 PDF 后统一编页。",
    ):
        p = document.add_paragraph(style="List Bullet")
        p.add_run(text).font.size = Pt(10)


def _add_header_footer(section, doc_model, primary, qn, OxmlElement, Pt, RGBColor, WD_ALIGN_PARAGRAPH, Cm) -> None:
    header = section.header
    p = header.paragraphs[0]
    p.alignment = WD_ALIGN_PARAGRAPH.LEFT
    p.paragraph_format.tab_stops.add_tab_stop(Cm(16.2), 2)
    run = p.add_run(f"{doc_model.title}    |    内部资料")
    run.font.size = Pt(8)
    run.font.color.rgb = RGBColor(0x94, 0x9C, 0xA8)
    pPr = p._p.get_or_add_pPr()
    pBdr = OxmlElement("w:pBdr")
    bottom = OxmlElement("w:bottom")
    bottom.set(qn("w:val"), "single")
    bottom.set(qn("w:sz"), "4")
    bottom.set(qn("w:space"), "1")
    bottom.set(qn("w:color"), "D0D5DD")
    pBdr.append(bottom)
    pPr.append(pBdr)

    footer = section.footer
    fp = footer.paragraphs[0]
    fp.alignment = WD_ALIGN_PARAGRAPH.CENTER
    run = fp.add_run("第 ")
    run.font.size = Pt(8)
    _add_field(fp, "PAGE", OxmlElement, qn)
    run = fp.add_run(" 页 / 共 ")
    run.font.size = Pt(8)
    _add_field(fp, "NUMPAGES", OxmlElement, qn)
    run = fp.add_run(" 页")
    run.font.size = Pt(8)


def _add_field(paragraph, field_name: str, OxmlElement, qn) -> None:
    run = paragraph.add_run()
    begin = OxmlElement("w:fldChar")
    begin.set(qn("w:fldCharType"), "begin")
    instr = OxmlElement("w:instrText")
    instr.set(qn("xml:space"), "preserve")
    instr.text = field_name
    separate = OxmlElement("w:fldChar")
    separate.set(qn("w:fldCharType"), "separate")
    text = OxmlElement("w:t")
    text.text = "1"
    end = OxmlElement("w:fldChar")
    end.set(qn("w:fldCharType"), "end")
    run._r.append(begin)
    run._r.append(instr)
    run._r.append(separate)
    run._r.append(text)
    run._r.append(end)


def _add_docx_block(
    document, block: ManualBlock, figure: int, primary: str, Cm, Pt, RGBColor,
    WD_ALIGN_PARAGRAPH, qn, OxmlElement, WD_TABLE_ALIGNMENT,
) -> int:
    if block.kind == "heading":
        level = max(2, min(4, block.level))
        heading = document.add_heading(block.text, level=level)
        _set_paragraph_spacing(heading, before=10, after=4)
        return figure
    if block.kind == "paragraph":
        _add_rich_paragraph(document, block.text, Pt, RGBColor, qn)
        return figure
    if block.kind == "bullets":
        for item in block.items:
            p = document.add_paragraph(style="List Bullet")
            _add_rich_runs(p, item, Pt, RGBColor, qn)
        return figure
    if block.kind == "steps":
        for index, item in enumerate(block.items, start=1):
            p = document.add_paragraph()
            p.paragraph_format.left_indent = Cm(0.6)
            p.paragraph_format.first_line_indent = Cm(-0.6)
            run = p.add_run(f"{index:02d}  ")
            run.bold = True
            run.font.color.rgb = RGBColor.from_string(primary)
            run.font.size = Pt(10.5)
            _add_rich_runs(p, item, Pt, RGBColor, qn)
        return figure
    if block.kind == "image":
        figure += 1
        path = Path(block.image)
        if not path.exists():
            p = document.add_paragraph()
            run = p.add_run(f"[图片缺失：{block.caption or path.name}]")
            run.font.color.rgb = RGBColor(0xC0, 0x39, 0x2B)
            return figure
        try:
            from PIL import Image

            with Image.open(path) as image:
                width_px, height_px = image.size
            max_width = 16.2
            max_height = 19.0
            width_cm = max_width
            height_cm = width_cm * height_px / max(1, width_px)
            if height_cm > max_height:
                height_cm = max_height
                width_cm = height_cm * width_px / max(1, height_px)
            p = document.add_paragraph()
            p.alignment = WD_ALIGN_PARAGRAPH.CENTER
            p.paragraph_format.space_before = Pt(6)
            p.add_run().add_picture(str(path), width=Cm(width_cm), height=Cm(height_cm))
            cap = document.add_paragraph()
            cap.alignment = WD_ALIGN_PARAGRAPH.CENTER
            run = cap.add_run(block.caption or f"图 {figure}")
            run.font.size = Pt(8.5)
            run.italic = True
            run.font.color.rgb = RGBColor(0x80, 0x80, 0x80)
        except Exception as exc:
            logger.warning("插入图片失败 %s：%s", path, exc)
        return figure
    if block.kind == "table":
        _add_table(document, block, primary, Cm, Pt, RGBColor, qn, OxmlElement, WD_TABLE_ALIGNMENT)
        return figure
    if block.kind in {"callout", "quote"}:
        _add_callout(document, block, primary, Cm, Pt, RGBColor, qn, OxmlElement, WD_ALIGN_PARAGRAPH)
        return figure
    if block.kind == "mermaid":
        fallback = block.data.get("fallback") or "业务流程说明请参见 Markdown 版本的 Mermaid 流程图。"
        _add_callout(
            document,
            ManualBlock(kind="callout", text=fallback, tone="info"),
            primary, Cm, Pt, RGBColor, qn, OxmlElement, WD_ALIGN_PARAGRAPH,
        )
        return figure
    if block.kind == "pagebreak":
        document.add_page_break()
        return figure
    return figure


def _add_rich_paragraph(document, text: str, Pt, RGBColor, qn, *, size: float = 10.5, italic: bool = False):
    p = document.add_paragraph()
    _add_rich_runs(p, text, Pt, RGBColor, qn, size=size, italic=italic)
    return p


_INLINE_RE = __import__("re").compile(r"(\*\*[^*]+\*\*|`[^`]+`)")


def _add_rich_runs(paragraph, text: str, Pt, RGBColor, qn, *, size: float = 10.5, italic: bool = False) -> None:
    for part in _INLINE_RE.split(str(text)):
        if not part:
            continue
        run = paragraph.add_run()
        if part.startswith("**") and part.endswith("**") and len(part) > 4:
            run.text = part[2:-2]
            run.bold = True
        elif part.startswith("`") and part.endswith("`") and len(part) > 2:
            run.text = part[1:-1]
            run.font.name = "Consolas"
            run.font.color.rgb = RGBColor.from_string("B42318")
        else:
            run.text = part
        run.font.size = Pt(size)
        run.italic = italic
        _set_run_cjk(run, "微软雅黑", qn)


def _add_table(document, block: ManualBlock, primary, Cm, Pt, RGBColor, qn, OxmlElement, WD_TABLE_ALIGNMENT) -> None:
    if not block.headers:
        return
    if block.caption:
        cap = document.add_paragraph()
        cap.paragraph_format.space_before = Pt(4)
        cap.paragraph_format.space_after = Pt(3)
        run = cap.add_run(block.caption)
        run.font.size = Pt(8.5)
        run.italic = True
        run.font.color.rgb = RGBColor(0x80, 0x80, 0x80)
    table = document.add_table(rows=1, cols=len(block.headers))
    table.style = "Table Grid"
    table.alignment = WD_TABLE_ALIGNMENT.CENTER
    header_cells = table.rows[0].cells
    for index, header in enumerate(block.headers):
        cell = header_cells[index]
        _shade_cell(cell, primary, OxmlElement, qn)
        cell.text = ""
        p = cell.paragraphs[0]
        run = p.add_run(str(header))
        run.bold = True
        run.font.color.rgb = RGBColor(0xFF, 0xFF, 0xFF)
        run.font.size = Pt(9)
        _set_run_cjk(run, "微软雅黑", qn)
    if header_cells:
        _repeat_header(table.rows[0], OxmlElement, qn)
    for row in block.rows:
        cells = table.add_row().cells
        for index, value in enumerate(row[: len(block.headers)]):
            cell = cells[index]
            cell.text = ""
            p = cell.paragraphs[0]
            _add_rich_runs(p, str(value), Pt, RGBColor, qn, size=9)


def _shade_cell(cell, color: str, OxmlElement, qn) -> None:
    tcPr = cell._tc.get_or_add_tcPr()
    shd = OxmlElement("w:shd")
    shd.set(qn("w:val"), "clear")
    shd.set(qn("w:color"), "auto")
    shd.set(qn("w:fill"), color)
    tcPr.append(shd)


def _repeat_header(row, OxmlElement, qn) -> None:
    trPr = row._tr.get_or_add_trPr()
    tblHeader = OxmlElement("w:tblHeader")
    tblHeader.set(qn("w:val"), "true")
    trPr.append(tblHeader)


def _add_callout(document, block: ManualBlock, primary, Cm, Pt, RGBColor, qn, OxmlElement, WD_ALIGN_PARAGRAPH) -> None:
    tone = block.tone if block.kind == "callout" else "info"
    fill = {
        "info": "EAF2FB",
        "tip": "EAF7EE",
        "warning": "FFF7E6",
        "danger": "FDECEA",
    }.get(tone, "EAF2FB")
    table = document.add_table(rows=1, cols=1)
    table.alignment = WD_ALIGN_PARAGRAPH.LEFT
    cell = table.rows[0].cells[0]
    _shade_cell(cell, fill, OxmlElement, qn)
    cell.text = ""
    p = cell.paragraphs[0]
    label = {"info": "说明", "tip": "提示", "warning": "注意", "danger": "警告"}.get(tone, "说明")
    run = p.add_run(f"{label}：")
    run.bold = True
    run.font.size = Pt(9.5)
    run.font.color.rgb = RGBColor.from_string(primary)
    _set_run_cjk(run, "微软雅黑", qn)
    _add_rich_runs(p, block.text, Pt, RGBColor, qn, size=9.5)
    document.add_paragraph().paragraph_format.space_after = Pt(2)


def _set_paragraph_spacing(paragraph, *, before: int, after: int) -> None:
    from docx.shared import Pt

    paragraph.paragraph_format.space_before = Pt(before)
    paragraph.paragraph_format.space_after = Pt(after)


# =========================================================================== public API
def export_manual(
    doc_model: ManualDocument,
    output_dir: Path,
    *,
    config: AppConfig,
    basename: str,
    formats: list[str] | None = None,
) -> dict[str, str]:
    ensure_dir(output_dir)
    formats = formats or config.output.formats
    outputs: dict[str, str] = {}
    if "md" in formats:
        md_path = output_dir / f"{basename}.md"
        atomic_write_text(md_path, render_markdown(doc_model))
        outputs["md"] = str(md_path)
    if "docx" in formats:
        docx_path = output_dir / f"{basename}.docx"
        render_docx(doc_model, docx_path, config)
        outputs["docx"] = str(docx_path)
    return outputs
