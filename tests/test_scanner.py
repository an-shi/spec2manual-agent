from __future__ import annotations

from pathlib import Path

import pytest

from spec2manual.paths import demo_source_path
from spec2manual.scanner.indexer import SourceIndexer, parse_sql_tables
from spec2manual.scanner.prd import derive_prd_from_source, parse_prd
from spec2manual.workflow.planner import (
    align,
    heuristic_operation_path,
    load_operation_path,
)


def _demo_root() -> Path:
    root = demo_source_path()
    if not root.exists():
        pytest.skip("demo project unavailable")
    return root


def test_prd_parser_normalizes_numbered_headings():
    prd = parse_prd(_demo_root() / "docs" / "PRD.md")
    assert prd.title.startswith("云舟任务台")
    assert len(prd.features) == 5
    assert [feature.title for feature in prd.features] == [
        "登录系统",
        "项目任务看板",
        "新建任务",
        "检索与筛选任务",
        "完成任务与状态回写",
    ]
    assert prd.actors == ["项目成员", "项目负责人", "验收专员", "内训讲师"]
    assert any(field.name == "任务标题" and field.required for field in prd.field_rules)
    assert prd.background


def test_prd_parser_plain_text_numbered_headings():
    from spec2manual.scanner.prd import parse_prd

    text = """产品需求文档

2 业务背景
客户成功团队需要任务闭环。

3 用户角色
- 项目成员：执行任务
- 验收专员：核对证据

4 功能需求
4.1 登录系统
- 用户应能登录。
- 登录成功后进入看板。

5 字段规范
| 字段 | 必填 | 规则 |
| --- | --- | --- |
| 任务标题 | 是 | 1-120 字符 |
"""
    path = Path(__file__).with_suffix(".tmp-plain-prd.txt")
    path.write_text(text, encoding="utf-8")
    try:
        prd = parse_prd(path)
        assert any(feature.title == "登录系统" for feature in prd.features)
        assert any(field.name == "任务标题" for field in prd.field_rules)
        assert "项目成员" in prd.actors
    finally:
        path.unlink(missing_ok=True)


def test_prd_parser_docx_headings(tmp_path: Path):
    from docx import Document

    from spec2manual.scanner.prd import parse_prd

    document = Document()
    document.add_heading("测试系统 PRD", level=1)
    document.add_heading("业务背景", level=2)
    document.add_paragraph("一段业务背景")
    document.add_heading("登录系统", level=3)
    document.add_paragraph("用户应能登录")
    path = tmp_path / "prd.docx"
    document.save(path)
    prd = parse_prd(path)
    assert prd.title == "测试系统 PRD"
    assert any(feature.title == "登录系统" for feature in prd.features)


def test_source_indexer_finds_routes_tables_entities():
    root = _demo_root()
    index = SourceIndexer(root, project_name="demo").build()
    paths = {route.path for route in index.routes}
    assert "/" in paths
    assert "/dashboard" in paths
    assert "/api/tasks" in paths
    assert {table.name for table in index.tables} == {"users", "projects", "tasks"}
    assert index.stats["file_count"] > 0
    assert not index.warnings or all(isinstance(w, str) for w in index.warnings)


def test_parse_sql_ddl_columns():
    tables = parse_sql_tables(
        "CREATE TABLE `orders` (\n id INTEGER PRIMARY KEY,\n user_id INTEGER NOT NULL,\n"
        " amount DECIMAL(10,2),\n FOREIGN KEY(user_id) REFERENCES users(id)\n);",
        "schema.sql",
    )
    assert len(tables) == 1
    assert tables[0].name == "orders"
    assert tables[0].columns == ["id", "user_id", "amount"]


def test_alignment_covers_demo_features():
    root = _demo_root()
    prd = parse_prd(root / "docs" / "PRD.md")
    index = SourceIndexer(root).build()
    operation = load_operation_path(root / "operation_path.yaml")
    alignment = align(
        prd=prd,
        index=index,
        operation=operation,
        seed_plan=None,
        operation_generated=False,
    )
    assert len(alignment.matrix) == 5
    assert alignment.coverage_ratio() == 1.0
    assert all(item.steps for item in alignment.matrix)
    assert all(item.routes for item in alignment.matrix)


def test_derive_prd_from_source_when_no_prd():
    root = _demo_root()
    index = SourceIndexer(root, project_name="demo").build()
    prd = derive_prd_from_source(index)
    assert prd.features
    assert any("页面" in feature.title or "接口" in feature.title for feature in prd.features)
    assert any("源码" in prd.background for _ in [0])
    assert prd.actors == ["系统用户"]


def test_heuristic_operation_path_is_usable():
    root = _demo_root()
    prd = parse_prd(root / "docs" / "PRD.md")
    index = SourceIndexer(root).build()
    operation = heuristic_operation_path(prd, index)
    assert operation.generated_by == "heuristic"
    assert operation.steps
    assert all(step.action == "goto" for step in operation.steps)
