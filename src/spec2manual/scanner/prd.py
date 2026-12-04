"""PRD parser for Markdown/TXT/DOCX with coarse but useful feature extraction."""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

from spec2manual.errors import ToolError
from spec2manual.scanner.models import PrdDocument, PrdFeature, PrdField, SourceIndex
from spec2manual.utils import clip_text, one_line

FEATURE_TITLE_HINTS = ("功能", "需求", "流程", "模块", "场景", "业务", "操作")
GENERIC_TITLES = {
    "背景", "项目背景", "业务背景", "产品背景", "概述", "产品概述", "目标",
    "用户角色", "角色", "范围", "产品需求", "功能需求", "功能清单", "需求清单", "需求概述",
    "术语", "术语表", "非功能需求", "验收标准", "附录", "文档说明", "修订记录",
    "目录", "字段规范", "数据字典", "业务规则",
}
STOPWORDS = {
    "功能", "需求", "系统", "用户", "支持", "可以", "进行", "以及", "相关", "通过",
    "一个", "能够", "实现", "页面", "模块", "流程", "业务", "项目", "管理", "信息",
}


def read_document_text(path: Path) -> str:
    if not path.exists():
        raise ToolError(f"PRD 文件不存在：{path}")
    suffix = path.suffix.lower()
    if suffix == ".pdf":
        try:
            from pypdf import PdfReader

            reader = PdfReader(str(path))
            pages = [page.extract_text() or "" for page in reader.pages]
            text = "\n\n".join(pages)
            if not text.strip():
                raise ToolError(
                    "PDF 中未提取到文本，可能是扫描件/图片型 PDF。",
                    hint="请先使用 OCR 转为可搜索 PDF，或提供 DOCX/Markdown 版本。",
                )
            return text
        except ToolError:
            raise
        except Exception as exc:
            raise ToolError(f"读取 PDF PRD 失败：{exc}") from exc
    if suffix == ".docx":
        try:
            from docx import Document

            document = Document(str(path))
            paragraphs: list[str] = []
            for paragraph in document.paragraphs:
                text = paragraph.text
                style = (paragraph.style.name or "").lower() if paragraph.style else ""
                if text.strip() and (style.startswith("heading") or style.startswith("标题")):
                    match = re.search(r"(\d+)", style)
                    level = min(4, int(match.group(1))) if match else 2
                    text = "#" * level + " " + text
                paragraphs.append(text)
            for table in document.tables:
                for row in table.rows:
                    paragraphs.append(" | ".join(cell.text for cell in row.cells))
            return "\n".join(paragraphs)
        except Exception as exc:
            raise ToolError(f"读取 DOCX PRD 失败：{exc}") from exc
    if suffix in {".md", ".markdown", ".txt"}:
        for encoding in ("utf-8", "utf-8-sig", "gb18030"):
            try:
                return path.read_text(encoding=encoding)
            except UnicodeDecodeError:
                continue
        return path.read_text(encoding="utf-8", errors="ignore")
    raise ToolError(f"暂不支持 PRD 格式 {suffix}；支持 .md / .txt / .docx / .pdf。")


PLAIN_HEADING_HINTS = (
    "功能", "需求", "背景", "角色", "用户", "字段", "验收", "标准", "流程", "模块",
    "接口", "权限", "术语", "登录", "任务", "项目", "系统", "管理", "操作", "数据",
)
PLAIN_HEADING_RE = re.compile(r"^\s*(?P<num>\d+(?:\.\d+){0,2})[.、)]?\s+(?P<title>[^\n]{1,40})\s*$")


def _plain_heading(line: str) -> tuple[int, str] | None:
    stripped = line.strip()
    if not stripped or stripped.startswith(("-", "*", "•", "|", "`")):
        return None
    if stripped.endswith(("。", "；", ";", "，", ",", "：", ":")):
        return None
    match = PLAIN_HEADING_RE.match(stripped)
    if match:
        title = match.group("title").strip()
        if len(title) > 34 or title.endswith(("。", "；", ";", "：", ":")):
            return None
        if "." not in match.group("num") and not any(hint in title for hint in PLAIN_HEADING_HINTS):
            return None
        level = 2 + match.group("num").count(".")
        return level, re.sub(r"^\d+(?:\.\d+)*[.、)]?\s*", "", title).strip() or title
    if stripped in GENERIC_TITLES:
        return 2, stripped
    # PDF exports often lose Word heading styles. A short standalone line with
    # a domain term is a reasonable heading heuristic; full paragraphs are not.
    if (
        len(stripped) <= 24
        and not any(ch in stripped for ch in "。；;，,：:")
        and not re.search(r"(应|必须|可以|能够|支持|实现|完成|使用|包含|需要)", stripped)
        and not stripped.startswith(("一段", "当前", "本次", "本系统", "该"))
        and any(hint in stripped for hint in PLAIN_HEADING_HINTS)
    ):
        return 2, stripped
    return None


def _split_sections(text: str) -> list[dict[str, Any]]:
    sections: list[dict[str, Any]] = []
    current = {"level": 0, "title": "文档", "lines": []}
    sections.append(current)
    for line in text.splitlines():
        match = re.match(r"^(#{1,4})\s+(.+?)\s*$", line)
        if match:
            raw_title = match.group(2).strip()
            clean_title = re.sub(r"^\d+(?:\.\d+)*[.、)]?\s*", "", raw_title).strip() or raw_title
            current = {"level": len(match.group(1)), "title": clean_title, "lines": []}
            sections.append(current)
            continue
        plain = _plain_heading(line)
        if plain is not None:
            level, title = plain
            current = {"level": level, "title": title, "lines": []}
            sections.append(current)
            continue
        current["lines"].append(line)
    return sections


def _extract_keywords(text: str, limit: int = 12) -> list[str]:
    words = re.findall(r"[A-Za-z][A-Za-z0-9_\-]{2,}|[\u4e00-\u9fff]{2,6}", text)
    seen: list[str] = []
    for word in words:
        clean = word.strip()
        if clean.lower() in STOPWORDS or clean in STOPWORDS:
            continue
        if clean not in seen:
            seen.append(clean)
        if len(seen) >= limit:
            break
    return seen


def parse_prd(path: Path) -> PrdDocument:
    text = read_document_text(path)
    sections = _split_sections(text)
    title = path.stem
    for section in sections:
        if section["level"] == 1:
            title = section["title"]
            break

    actors: list[str] = []
    features: list[PrdFeature] = []
    field_rules: list[PrdField] = []
    acceptance: list[str] = []
    non_functional: list[str] = []
    background_parts: list[str] = []
    section_digest: list[dict[str, str]] = []
    tables: list[dict[str, Any]] = []
    feature_counter = 0

    for section in sections:
        section_title = section["title"]
        body = "\n".join(section["lines"]).strip()
        if body:
            section_digest.append({"title": section_title, "body": clip_text(body, 3000)})
        lower = section_title.lower()
        bullets = [
            one_line(line.strip().lstrip("-*• ").strip(), 500)
            for line in section["lines"]
            if re.match(r"^\s*[-*•]\s+", line) and line.strip()
        ]
        numbered = [
            one_line(line.strip(), 500)
            for line in section["lines"]
            if re.match(r"^\s*\d+[.、)]\s+", line) and line.strip()
        ]
        if any(hint in section_title for hint in ("角色", "用户", "受众", "actor")) or lower in {"roles"}:
            for item in bullets + numbered:
                name = re.split(r"[：:（(]", item)[0].strip()
                if name and len(name) <= 20 and name not in actors:
                    actors.append(name)
        if any(hint in section_title for hint in ("非功能", "性能", "安全", "兼容")) or "non-functional" in lower:
            non_functional.extend(bullets + numbered)
        if "验收" in section_title or "acceptance" in lower:
            acceptance.extend(bullets + numbered)
        if any(hint in section_title for hint in ("字段", "数据字典", "表单")) or "field" in lower:
            for line in section["lines"]:
                raw = line.strip()
                if not raw:
                    continue
                raw = re.sub(r"^\|\s*|\s*\|$", "", raw)
                cells = [cell.strip() for cell in raw.split("|")]
                if len(cells) >= 2 and not set("".join(cells)) <= set("-: "):
                    if cells[0] in {"字段", "名称", "字段名"}:
                        continue
                    required = any(token in " ".join(cells[1:]) for token in ("必填", "是", "Y", "yes"))
                    field_rules.append(
                        PrdField(name=cells[0], rule=" | ".join(cells[1:]), required=required)
                    )
        if section["level"] >= 2 and section_title not in GENERIC_TITLES and len(section_title) <= 40:
            is_feature = any(hint in section_title for hint in FEATURE_TITLE_HINTS)
            content_lines = [line.strip() for line in section["lines"] if line.strip()]
            has_acceptance = any(
                "验收" in line or "应" in line or "必须" in line
                for line in bullets + numbered + content_lines
            )
            if is_feature or has_acceptance or (bullets and section["level"] == 3):
                feature_counter += 1
                identifier = _find_feature_id(body) or f"FR-{feature_counter:02d}"
                description = one_line(" ".join(bullets[:3]) or body, 600)
                acceptance_items = bullets + numbered
                if not acceptance_items:
                    acceptance_items = content_lines[:8]
                features.append(
                    PrdFeature(
                        id=identifier,
                        title=section_title,
                        description=description,
                        acceptance=[item for item in acceptance_items if any(
                            token in item for token in ("应", "必须", "验收", "成功", "显示", "支持")
                        )][:12],
                        actors=actors[:6],
                        keywords=_extract_keywords(section_title + "\n" + body),
                        source_section=section_title,
                    )
                )
        if any(hint in section_title for hint in ("背景", "概述", "项目简介")):
            background_parts.append(body)
        if section["level"] >= 2:
            table = _markdown_table(section["lines"])
            if table:
                tables.append({"section": section_title, **table})
        if "业务说明" in section_title and "|" in body:
            table = _markdown_table(section["lines"])
            if table:
                tables.append({"section": section_title, **table})

    if not features:
        # Fallback: use all H2 headings, or top-level bullets.
        h2 = [s for s in sections if s["level"] == 2 and s["title"] not in GENERIC_TITLES]
        for section in h2[:12]:
            feature_counter += 1
            features.append(
                PrdFeature(
                    id=f"FR-{feature_counter:02d}",
                    title=section["title"],
                    description=one_line("\n".join(section["lines"]), 500),
                    keywords=_extract_keywords(section["title"] + "\n" + "\n".join(section["lines"])),
                )
            )

    if not background_parts:
        fallback_text = "\n".join("\n".join(s["lines"]) for s in sections[1:4])
        background_parts = [clip_text(fallback_text, 2000)]

    return PrdDocument(
        title=title,
        path=str(path),
        background=clip_text("\n\n".join(background_parts), 4000),
        actors=actors,
        features=features[:30],
        field_rules=field_rules[:100],
        acceptance=acceptance[:50],
        non_functional=non_functional[:30],
        raw_excerpt=clip_text(text, 18000),
        sections=[
            {"title": item["title"], "body": item["body"]} for item in section_digest[:80]
        ],
        tables=tables[:20],
    )


def _find_feature_id(text: str) -> str | None:
    match = re.search(r"\b((?:FR|FEAT|REQ|US)[-_]?\d{1,4})\b", text, re.IGNORECASE)
    return match.group(1).upper() if match else None


def _markdown_table(lines: list[str]) -> dict[str, Any] | None:
    rows = [line.strip() for line in lines if line.strip().startswith("|")]
    if len(rows) < 2:
        return None
    parsed = []
    for row in rows:
        cells = [cell.strip() for cell in row.strip("|").split("|")]
        if set("".join(cells)) <= set("-: "):
            continue
        parsed.append(cells)
    if len(parsed) < 2:
        return None
    return {"headers": parsed[0], "rows": parsed[1:12]}


def prd_markdown_summary(prd: PrdDocument) -> str:
    lines = [
        f"# 需求规格解析：{prd.title}",
        "",
        "## 业务背景",
        "",
        prd.background[:3000] or "未识别。",
        "",
        "## 角色",
        "",
        *(f"- {actor}" for actor in prd.actors),
        "",
        "## 功能点",
        "",
    ]
    for feature in prd.features:
        lines.append(f"### {feature.id} {feature.title}")
        lines.append("")
        lines.append(feature.description or "（无描述）")
        if feature.acceptance:
            lines.append("")
            lines.append("验收要点：")
            lines.extend(f"- {item}" for item in feature.acceptance)
        lines.append("")
    if prd.field_rules:
        lines.extend(["## 字段规范", "", "| 字段 | 规则 | 必填 |", "| --- | --- | --- |"])
        for field in prd.field_rules:
            lines.append(f"| {field.name} | {field.rule} | {'是' if field.required else ''} |")
        lines.append("")
    return "\n".join(lines)


def derive_prd_from_source(index: SourceIndex, *, path: str = "") -> PrdDocument:
    """Build a conservative, explicitly-marked PRD from source structure only."""
    title = f"{index.project_name or '源码项目'}（源码推断）"
    features: list[PrdFeature] = []
    page_routes = [route for route in index.routes if route.kind == "page"]
    routes = page_routes or index.routes
    for number, route in enumerate(routes[:20], start=1):
        label = "页面" if route.kind == "page" else "接口"
        feature_title = f"{label}：{route.path}"
        features.append(
            PrdFeature(
                id=f"SRC-{number:02d}",
                title=feature_title,
                description=f"由源码索引自动识别：{route.file}:{route.line} {route.handler}".strip(),
                acceptance=["可通过系统入口访问或触发", "具备对应的数据展示或业务处理行为"],
                actors=["系统用户"],
                keywords=[part for part in route.path.replace("/", " ").split() if part]
                + [route.method.lower(), route.file],
                source_section="源码路由索引",
            )
        )
    if not features:
        for number, table in enumerate(index.tables[:20], start=1):
            features.append(
                PrdFeature(
                    id=f"SRC-{number:02d}",
                    title=f"数据表：{table.name}",
                    description=f"源码 DDL 中的业务数据表，字段：{', '.join(table.columns[:20])}",
                    acceptance=["表结构可在测试库中读取", "支持对应的数据维护流程"],
                    actors=["系统用户"],
                    keywords=[table.name, *table.columns[:10]],
                    source_section="源码 DDL 索引",
                )
            )
    if not features:
        features.append(
            PrdFeature(
                id="SRC-01",
                title="源码结构总览",
                description="未识别到路由或 DDL，仅能生成本地静态结构说明。",
                acceptance=["源码索引可读取"],
                actors=["系统用户"],
                keywords=[index.project_name],
                source_section="源码结构",
            )
        )
    field_names: list[str] = []
    for entity in index.entities:
        field_names.extend(entity.fields[:30])
    for table in index.tables:
        field_names.extend(table.columns[:30])
    field_rules = [
        PrdField(name=name, rule="源码推断字段（需人工补充业务规则）", required=False)
        for name in dict.fromkeys(field_names)
    ][:40]
    background = (
        "未提供 PRD。以下内容由 Spec2Manual 源码索引自动推断，仅覆盖可识别的路由、"
        "页面、实体与 DDL；业务背景、角色权限和字段规则需要人工补充。"
    )
    return PrdDocument(
        title=title,
        path=path,
        background=background,
        actors=["系统用户"],
        features=features,
        field_rules=field_rules,
        acceptance=[
            "源码结构索引可读取；未提供的业务规则不应被自动编造",
            "如需截图与操作手册，请提供可运行系统入口或操作路径",
        ],
        raw_excerpt=(
            f"routes={len(index.routes)}, entities={len(index.entities)}, "
            f"tables={len(index.tables)}, files={index.stats.get('file_count', 0)}"
        ),
        sections=[{"title": "源码推断说明", "body": background}],
    )
