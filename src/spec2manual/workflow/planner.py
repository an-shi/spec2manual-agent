"""Operation-path planning and PRD/source alignment (LLM + deterministic fallback)."""

from __future__ import annotations

import logging
import re
from pathlib import Path
from typing import Any

import yaml

from spec2manual.config import AppConfig
from spec2manual.errors import WorkflowError
from spec2manual.llm.router import LlmService
from spec2manual.scanner.models import (
    AlignmentFeature,
    AlignmentResult,
    PrdDocument,
    SourceIndex,
)
from spec2manual.tools.db.models import SeedPlan
from spec2manual.utils import atomic_write_text, ensure_dir, utc_now_iso
from spec2manual.workflow.models import OperationPath, OperationStep

logger = logging.getLogger("spec2manual.workflow.plan")

ALIAS_GROUPS = [
    ("login", ["登录", "登陆", "认证", "鉴权"]),
    ("user", ["用户", "成员", "账号", "人员"]),
    ("task", ["任务", "待办", "工单", "事项"]),
    ("project", ["项目", "看板", "工程"]),
    ("order", ["订单", "交易"]),
    ("product", ["商品", "产品", "物料"]),
    ("report", ["报表", "统计", "分析"]),
    ("search", ["搜索", "查询", "检索", "筛选"]),
    ("create", ["新建", "创建", "新增"]),
    ("complete", ["完成", "办结", "关闭"]),
    ("pay", ["支付", "付款", "结算"]),
    ("customer", ["客户", "顾客"]),
    ("permission", ["权限", "角色"]),
    ("dashboard", ["看板", "首页", "仪表盘"]),
]


def load_operation_path(path: Path) -> OperationPath:
    if not path.exists():
        raise WorkflowError(f"操作路径文件不存在：{path}")
    try:
        data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
        operation = OperationPath.model_validate(data)
    except Exception as exc:
        raise WorkflowError(f"操作路径解析失败：{path}\n{exc}") from exc
    if not operation.start_url:
        operation.start_url = "{{ base_url }}/"
    return operation


def heuristic_operation_path(prd: PrdDocument, index: SourceIndex) -> OperationPath:
    """Smoke path from discovered pages; safe, generic, and clearly marked for review."""
    page_routes = [route for route in index.routes if route.kind == "page"]
    if not page_routes:
        page_routes = [route for route in index.routes if route.method in {"GET", "get"}][:8]
    steps: list[OperationStep] = []
    for number, route in enumerate(page_routes[:8], start=1):
        path = route.path.replace(":id", "1").replace("{id}", "1").replace("<int:id>", "1")
        if not path.startswith("/"):
            path = "/" + path
        feature = _best_feature(route.path + " " + route.handler, prd)
        steps.append(
            OperationStep(
                id=f"page-{number}",
                title=f"访问页面 {route.path}",
                action="goto",
                url=f"{{{{ base_url }}}}{path}",
                feature=feature or "",
                description="自动生成的路由巡检步骤，请补充真实交互、输入数据与断言。",
                capture=True,
                include_in_manual=True,
            )
        )
    if not steps:
        steps.append(
            OperationStep(
                id="open-home",
                title="打开系统首页",
                action="goto",
                url="{{ base_url }}/",
                feature=prd.features[0].title if prd.features else "",
                description="未识别到路由，仅打开首页并截图；请手工补充操作路径。",
            )
        )
    return OperationPath(
        name=f"{prd.title} 自动巡检路径（需人工复核）",
        description="由源码路由启发式生成，仅覆盖页面可达性；交互流程请在 operation_path.yaml 中补充。",
        start_url="{{ base_url }}/",
        generated_by="heuristic",
        steps=steps,
    )


def llm_operation_path(
    llm: LlmService,
    *,
    prd: PrdDocument,
    index: SourceIndex,
    source_indexer: Any,
    config: AppConfig,
) -> OperationPath | None:
    if not llm.available:
        return None
    keywords: list[str] = []
    for feature in prd.features[:12]:
        keywords.extend(feature.keywords)
    snippets = source_indexer.search_snippets(keywords, max_chars=config.llm.context_chars.source)
    context = "\n".join(
        [
            f"# 项目：{prd.title}",
            "## 需求功能点",
            prd.feature_summary(limit=20),
            "## 业务背景",
            prd.background[:3000],
            "## 源码路由",
            index.route_summary(limit=120) or "未识别",
            "## 源码表结构",
            index.table_summary(limit=40) or "未识别",
            "## 可用代码片段（选择器线索）",
            snippets or "无",
        ]
    )
    system = (
        "你是 Web 操作流程规划专家。请把 PRD 功能点转换为可由 Playwright 执行的端到端操作路径。"
        "要求：1) 步骤必须真实可执行，不要编造页面上不存在的按钮；2) selector 优先使用代码中的 "
        "data-testid、id、name、稳定 CSS 或 text= 文本；3) 每个步骤尽量标注 feature（与 PRD 标题一致）；"
        "4) 敏感字段设置 sensitive=true；5) 为关键状态添加只读 SQL 校验（SELECT/WITH，禁止写 SQL）；"
        "6) start_url 使用 \"{{ base_url }}/\"，url 使用 \"{{ base_url }}/path\"；"
        "7) 无法确定的交互可以在 description 中说明，但仍要给出合理 selector。只输出 JSON。"
    )
    result = llm.complete_json(
        "planning",
        OperationPath,
        system=system,
        user=context,
        strict=False,
        max_tokens=8192,
    )
    if result is None:
        return None
    operation = result.value
    operation.generated_by = f"llm:{result.attempts}"
    if len(operation.steps) == 0:
        return None
    if not operation.start_url:
        operation.start_url = "{{ base_url }}/"
    feature_titles = [feature.title for feature in prd.features]
    for step in operation.steps:
        if step.feature not in feature_titles:
            step.feature = _best_feature(step.title + " " + step.description, prd) or ""
        step.capture = True
        step.include_in_manual = True
    return operation


def llm_seed_plan(
    llm: LlmService,
    *,
    prd: PrdDocument,
    index: SourceIndex,
    config: AppConfig,
) -> SeedPlan | None:
    """Use the dedicated extraction stage to draft a seed plan, then validate names.

    The LLM never controls arbitrary SQL here: the output is a structured plan
    that is checked against discovered table/column names before use.
    """
    if not llm.available or not index.tables:
        return None
    catalog = []
    for table in index.tables:
        catalog.append(f"- {table.name}: {', '.join(table.columns[:30])}")
    context = "\n".join(
        [
            f"# 项目：{prd.title}",
            "# 功能点",
            prd.feature_summary(limit=15),
            "# 源码中的表与字段（只能使用这些名称）",
            "\n".join(catalog),
            "# 角色",
            ", ".join(prd.actors) or "未识别",
        ]
    )
    system = (
        "你是测试数据规划专家。请只输出一个 SeedPlan JSON：为每个表给出 count、alias 和必要的列规则。"
        "表名和列名必须严格来自给定清单；外键必须用 generator=reference 并引用前面表的 alias；"
        "密码等敏感列用 constant；唯一列用 pattern 带 {seq}。无法确定的字段留给 auto，不要编造表。"
    )
    result = llm.complete_json(
        "extraction",
        SeedPlan,
        system=system,
        user=context,
        strict=False,
        max_tokens=8192,
    )
    if result is None:
        return None
    plan = result.value
    table_columns = {table.name: set(table.columns) for table in index.tables}
    valid_tables: dict[str, Any] = {}
    alias_names: set[str] = set()
    for table_name, rule in plan.tables.items():
        if table_name not in table_columns:
            continue
        columns = {}
        for column_name, column_rule in rule.columns.items():
            if column_name in table_columns[table_name]:
                columns[column_name] = column_rule
        valid_tables[table_name] = rule.model_copy(update={"columns": columns})
        if rule.alias:
            alias_names.add(rule.alias)
    if not valid_tables:
        return None
    for rule in valid_tables.values():
        for column_rule in rule.columns.values():
            if str(column_rule.generator).lower() in {"reference", "ref", "foreign_key"}:
                if column_rule.alias not in alias_names:
                    return None
    plan.tables = valid_tables
    return plan


def align(
    *,
    prd: PrdDocument,
    index: SourceIndex,
    operation: OperationPath,
    seed_plan: dict[str, Any] | None,
    operation_generated: bool,
) -> AlignmentResult:
    matrix: list[AlignmentFeature] = []
    gaps: list[str] = []
    for feature in prd.features:
        routes = _match_routes(feature, index)
        steps = [
            step
            for step in operation.steps
            if step.feature == feature.title
            or (not step.feature and _text_match(feature.title, step.title + " " + step.description))
        ]
        tables = _match_tables(feature, index, seed_plan)
        if steps and routes:
            coverage = "covered"
        elif steps:
            coverage = "partial"
        else:
            coverage = "missing"
            gaps.append(f"功能「{feature.title}」缺少可执行操作步骤，用户手册将提示补充。")
        if routes and not steps:
            gaps.append(f"功能「{feature.title}」识别到路由但未纳入操作路径。")
        matrix.append(
            AlignmentFeature(
                feature_id=feature.id,
                feature=feature.title,
                routes=[f"{route.method} {route.path}" for route in routes[:6]],
                steps=[f"{step.id}: {step.title}" for step in steps[:10]],
                tables=tables[:6],
                coverage=coverage,
                notes="" if coverage == "covered" else "需人工补充选择器或数据准备",
            )
        )
    dependencies: list[dict[str, Any]] = []
    if seed_plan:
        for table, rule in (seed_plan.get("tables") or {}).items():
            refs = []
            for column, column_rule in (rule.get("columns") or {}).items():
                if str(column_rule.get("generator", "")).lower() in {"reference", "ref", "foreign_key"}:
                    refs.append(f"{column} → {column_rule.get('alias')}")
            dependencies.append(
                {
                    "table": table,
                    "alias": rule.get("alias") or table,
                    "count": rule.get("count", 1),
                    "references": refs,
                    "purpose": "测试数据 / 页面操作输入",
                }
            )
    elif index.tables:
        dependencies = [
            {"table": table.name, "alias": table.name, "count": 1, "references": [], "purpose": "待补充造数规则"}
            for table in index.tables[:20]
        ]
    return AlignmentResult(
        project=prd.title,
        generated_at=utc_now_iso(),
        prd=prd.public_summary(),
        source=index.public_summary(),
        matrix=matrix,
        gaps=gaps,
        test_data_dependencies=dependencies,
        operation_path_generated=operation_generated,
    )


def alignment_markdown(alignment: AlignmentResult) -> str:
    lines = [
        f"# 需求与源码对齐报告：{alignment.project}",
        "",
        f"生成时间：{alignment.generated_at}",
        f"操作路径来源：{'自动生成（需复核）' if alignment.operation_path_generated else '人工配置'}",
        "",
        "## 功能覆盖矩阵",
        "",
        "| 功能点 | 源码路由 | 操作步骤 | 覆盖度 | 备注 |",
        "| --- | --- | --- | --- | --- |",
    ]
    for item in alignment.matrix:
        lines.append(
            f"| {item.feature} | {'<br>'.join(item.routes) or '—'} | "
            f"{'<br>'.join(item.steps) or '—'} | {item.coverage} | {item.notes or '—'} |"
        )
    if alignment.gaps:
        lines.extend(["", "## 风险与缺口", ""])
        lines.extend(f"- {gap}" for gap in alignment.gaps)
    if alignment.test_data_dependencies:
        lines.extend(["", "## 测试数据依赖", ""])
        lines.append("| 表 | 别名 | 行数 | 外键引用 | 用途 |")
        lines.append("| --- | --- | --- | --- | --- |")
        for item in alignment.test_data_dependencies:
            lines.append(
                f"| {item['table']} | {item['alias']} | {item['count']} | "
                f"{'<br>'.join(item.get('references') or []) or '—'} | {item.get('purpose', '')} |"
            )
    return "\n".join(lines)


def save_operation_path(operation: OperationPath, path: Path) -> Path:
    ensure_dir(path.parent)
    text = yaml.safe_dump(
        operation.model_dump(exclude_none=True, by_alias=True),
        allow_unicode=True,
        sort_keys=False,
    )
    atomic_write_text(path, text)
    return path


def save_alignment(alignment: AlignmentResult, output_dir: Path) -> dict[str, str]:
    import json

    ensure_dir(output_dir)
    json_path = output_dir / "alignment.json"
    md_path = output_dir / "alignment.md"
    atomic_write_text(json_path, json.dumps(alignment.model_dump(), ensure_ascii=False, indent=2))
    atomic_write_text(md_path, alignment_markdown(alignment))
    return {"alignment_json": str(json_path), "alignment_md": str(md_path)}


# --------------------------------------------------------------------------- helpers
def _match_routes(feature, index: SourceIndex):
    matched: list[tuple[int, Any]] = []
    for source in (feature.title, f"{feature.title} {feature.description}"):
        text = source.lower()
        tokens = set(_english_tokens(text))
        for english, chinese in ALIAS_GROUPS:
            if any(word in text for word in chinese):
                tokens.add(english)
        matched = []
        for route in index.routes:
            haystack = f"{route.path} {route.handler} {route.file}".lower()
            score = sum(1 for token in tokens if token and token in haystack)
            if score:
                matched.append((score, route))
        if matched:
            break
    matched.sort(key=lambda item: (-item[0], len(item[1].path)))
    seen: set[tuple[str, str]] = set()
    routes = []
    for _, route in matched:
        key = (route.method, route.path)
        if key in seen:
            continue
        seen.add(key)
        routes.append(route)
    return routes[:8]


def _match_tables(feature, index: SourceIndex, seed_plan: dict[str, Any] | None) -> list[str]:
    candidates = [table.name for table in index.tables]
    if seed_plan:
        candidates.extend((seed_plan.get("tables") or {}).keys())
    matched: list[tuple[int, str]] = []
    for source in (feature.title, f"{feature.title} {feature.description}"):
        text = source.lower()
        tokens = set(_english_tokens(text))
        for english, chinese in ALIAS_GROUPS:
            if any(word in text for word in chinese):
                tokens.add(english)
        matched = []
        for table in dict.fromkeys(candidates):
            score = sum(1 for token in tokens if token and token in table.lower())
            if score:
                matched.append((score, table))
        if matched:
            break
    matched.sort(key=lambda item: -item[0])
    return [table for _, table in matched]


def _english_tokens(text: str) -> list[str]:
    return [token.lower() for token in re.findall(r"[A-Za-z][A-Za-z0-9_\-]{2,}", text)]


def _text_match(feature_title: str, text: str) -> bool:
    if feature_title in text:
        return True
    for english, chinese in ALIAS_GROUPS:
        if any(word in feature_title for word in chinese) and english in text.lower():
            return True
    return False


def _best_feature(text: str, prd: PrdDocument) -> str:
    for feature in prd.features:
        if feature.title in text:
            return feature.title
    best = ("", 0)
    lower = text.lower()
    for feature in prd.features:
        score = 0
        for keyword in feature.keywords:
            if keyword and keyword.lower() in lower:
                score += 2
        for english, chinese in ALIAS_GROUPS:
            if any(word in feature.title for word in chinese) and english in lower:
                score += 1
        if score > best[1]:
            best = (feature.title, score)
    return best[0]
