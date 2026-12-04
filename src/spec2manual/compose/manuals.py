"""Compose two distinct manuals from PRD, alignment and real operation evidence."""

from __future__ import annotations

import logging
import shutil
from pathlib import Path
from typing import Any

from spec2manual.config import AppConfig
from spec2manual.llm.router import LlmService
from spec2manual.scanner.models import AlignmentResult, PrdDocument, SourceIndex
from spec2manual.utils import clip_text, ensure_dir, local_now_iso, one_line, safe_filename
from spec2manual.workflow.models import (
    ExecutionEvidence,
    ManualBlock,
    ManualDocument,
    ManualNarrative,
    ManualNarratives,
    ManualSection,
    OperationPath,
    StepEvidence,
)

logger = logging.getLogger("spec2manual.compose")


# =========================================================================== narratives
def build_narratives(
    llm: LlmService | None,
    *,
    prd: PrdDocument,
    source_index: SourceIndex,
    alignment: AlignmentResult,
    operation: OperationPath,
    evidence: ExecutionEvidence,
    config: AppConfig,
) -> ManualNarratives:
    offline = _offline_narratives(prd=prd, operation=operation, evidence=evidence)
    if not llm or not llm.available:
        return offline

    context = clip_text(
        "\n".join(
            [
                "# 项目",
                prd.title,
                "",
                "# 背景",
                prd.background,
                "",
                "# 角色",
                ", ".join(prd.actors) or "未识别",
                "",
                "# 需求功能点",
                prd.feature_summary(limit=20),
                "",
                "# 字段规范",
                "\n".join(f"- {field.name}: {field.rule}" for field in prd.field_rules[:40]),
                "",
                "# 真实操作轨迹",
                "\n".join(
                    f"- [{step.status}] {step.feature or '核心流程'} / {step.title}："
                    f"{one_line(step.result_summary or step.page_title, 160)}"
                    for step in evidence.steps[:30]
                ),
                "",
                "# 功能覆盖矩阵",
                "\n".join(
                    f"- {item.feature}: 覆盖率={item.coverage}; 路由={item.routes}; 步骤={item.steps}"
                    for item in alignment.matrix
                ),
                "",
                "# 源码路由（摘要）",
                source_index.route_summary(limit=60),
            ]
        ),
        config.llm.context_chars.manual,
    )
    system = (
        "你是一名资深产品文档工程师与培训讲师。请基于给定的 PRD、源码索引和真实操作轨迹，"
        "为每一个功能点撰写准确、可复核的中文说明。严禁编造未出现的菜单、字段或业务规则；"
        "看不清的地方用『以实际页面为准』表述。用户手册侧重操作、字段与常见问题；"
        "培训手册侧重业务背景、角色协同与练习设计。只输出 JSON。"
    )
    result = llm.complete_json(
        "writing",
        ManualNarratives,
        system=system,
        user=context,
        strict=False,
    )
    if result is None:
        return offline
    generated = result.value
    by_feature = {item.feature: item for item in generated.features}
    merged: list[ManualNarrative] = []
    for expected in offline.features:
        found = by_feature.get(expected.feature)
        if found:
            merged.append(
                ManualNarrative(
                    feature=expected.feature,
                    overview=found.overview or expected.overview,
                    operation_tips=found.operation_tips or expected.operation_tips,
                    field_notes=found.field_notes or expected.field_notes,
                    faq=found.faq or expected.faq,
                    training_points=found.training_points or expected.training_points,
                    exercise_idea=found.exercise_idea or expected.exercise_idea,
                )
            )
        else:
            merged.append(expected)
    return ManualNarratives(
        features=merged,
        training_intro=generated.training_intro or offline.training_intro,
        business_value=generated.business_value or offline.business_value,
    )


def _offline_narratives(
    *, prd: PrdDocument, operation: OperationPath, evidence: ExecutionEvidence
) -> ManualNarratives:
    by_title: dict[str, list[StepEvidence]] = {}
    for step in evidence.steps:
        by_title.setdefault(step.feature or "核心业务流程", []).append(step)
    narratives: list[ManualNarrative] = []
    for feature in prd.features:
        steps = by_title.get(feature.title, [])
        step_titles = "、".join(step.title for step in steps[:4])
        overview = feature.description or f"完成「{feature.title}」相关业务操作。"
        if steps:
            overview = (
                f"{overview} 本次验收已在测试环境中真实执行 {len(steps)} 个操作步骤，"
                "下方截图与输入数据均来自本次操作。"
            )
        tips = [f"按顺序完成：{step_titles}"] if step_titles else []
        tips.append("执行前确认当前角色与项目范围，操作后以页面提示和数据库校验结果为准。")
        faq = [
            {
                "q": f"为什么找不到「{feature.title}」入口？",
                "a": "请确认登录账号角色、当前所在项目以及菜单是否展开；测试账号请参考快速开始章节。",
            },
            {
                "q": "提交后列表没有出现新数据怎么办？",
                "a": "检查筛选条件是否限制了状态或关键字，并刷新页面；若仍无数据，请查看页面错误提示。",
            },
        ]
        narratives.append(
            ManualNarrative(
                feature=feature.title,
                overview=overview,
                operation_tips=tips,
                field_notes=[
                    f"{field.name}：{field.rule}"
                    for field in _feature_fields(feature, prd)
                ],
                faq=faq,
                training_points=[
                    f"能独立完成「{feature.title}」并解释每一步的业务目的。",
                    "能识别常见填写错误与权限问题，并给出排查路径。",
                ],
                exercise_idea=f"让学员使用测试账号完成一次「{feature.title}」，并口述验证结果。",
            )
        )
    if not narratives:
        narratives.append(
            ManualNarrative(
                feature="核心业务流程",
                overview="围绕主要业务路径执行端到端操作。",
                operation_tips=["从系统入口登录，按页面提示完成主要操作。"],
                faq=[],
                training_points=["熟悉系统入口与主要业务流程。"],
            )
        )
    return ManualNarratives(
        features=narratives,
        training_intro=(
            f"本培训以「{prd.title}」为蓝本，结合真实操作轨迹，帮助业务人员建立"
            "从业务目标到系统动作的完整认知。"
        ),
        business_value=clip_text(prd.background, 2500) or "通过系统化流程提升业务效率与数据质量。",
    )


# =========================================================================== helpers
def _features_map(prd: PrdDocument, evidence: ExecutionEvidence) -> dict[str, list[StepEvidence]]:
    result: dict[str, list[StepEvidence]] = {feature.title: [] for feature in prd.features}
    orphans: list[StepEvidence] = []
    for step in evidence.steps:
        matched = None
        if step.feature in result:
            matched = step.feature
        else:
            for feature in prd.features:
                if step.feature and (step.feature in feature.title or feature.title in step.feature):
                    matched = feature.title
                    break
        if matched:
            result[matched].append(step)
        else:
            orphans.append(step)
    if orphans:
        result.setdefault("核心业务流程", []).extend(orphans)
    return result


def _copy_assets(evidence: ExecutionEvidence, output_dir: Path) -> dict[int, dict[str, str]]:
    assets = ensure_dir(output_dir / "assets")
    mapping: dict[int, dict[str, str]] = {}
    used: set[str] = set()
    for step in evidence.steps:
        if not step.annotated_screenshot:
            continue
        source = Path(step.annotated_screenshot)
        if not source.exists():
            continue
        name = f"step-{step.index:02d}-{safe_filename(step.id, max_length=30)}.png"
        if name in used:
            name = f"step-{step.index:02d}-{safe_filename(step.id + '-' + str(len(used)), max_length=30)}.png"
        used.add(name)
        target = assets / name
        try:
            shutil.copy2(source, target)
        except OSError as exc:
            logger.warning("复制截图失败 %s：%s", source, exc)
            continue
        mapping[step.index] = {"abs": str(target.resolve()), "md": f"assets/{name}"}
    return mapping


def _image_block(step: StepEvidence, assets: dict[int, dict[str, str]], figure_index: int) -> ManualBlock | None:
    asset = assets.get(step.index)
    if not asset:
        return None
    return ManualBlock(
        kind="image",
        image=asset["abs"],
        caption=f"图 {figure_index}：{step.title}",
        data={"md_path": asset["md"], "step_id": step.id},
    )


def _feature_fields(feature, prd: PrdDocument):
    text = f"{feature.title} {feature.description} {' '.join(feature.keywords)}"
    matched = []
    for field in prd.field_rules:
        if not field.name:
            continue
        if field.name in feature.title or (len(field.name) >= 3 and field.name in text):
            matched.append(field)
    return matched[:8]


def _safe_test_data(test_data: dict[str, Any]) -> list[list[str]]:
    rows: list[list[str]] = []
    seen: set[str] = set()
    role_labels = {"member": "项目成员", "admin": "管理员", "owner": "负责人", "qa": "验收人员"}
    for alias, row in test_data.items():
        if not isinstance(row, dict):
            continue
        username = row.get("username") or row.get("login") or row.get("account") or ""
        role = row.get("role") or ""
        display = row.get("display_name") or row.get("real_name") or row.get("full_name") or ""
        # Only surface account-like aliases, and de-duplicate the same table row
        # exposed under several aliases (qa_user / qa_user_1 / users).
        if not (username or role) or not display:
            continue
        key = username or display
        if key in seen:
            continue
        seen.add(key)
        rows.append([str(alias), str(display), str(username), role_labels.get(str(role), str(role))])
    return rows[:8]


def _step_input(step: StepEvidence) -> str:
    if step.sensitive:
        return "（敏感信息已隐藏）"
    return step.input_summary or "—"


def _meta(config: AppConfig, prd: PrdDocument, evidence: ExecutionEvidence, run_id: str = "") -> list[tuple[str, str]]:
    return [
        ("项目名称", config.project_name),
        ("需求文档", Path(prd.path).name),
        ("文档版本", "1.0"),
        ("生成时间", local_now_iso()),
        ("运行编号", run_id or "见运行目录"),
        ("适用环境", "测试 / QA 环境（禁止直接用于生产操作）"),
    ]


def _toc(sections: list[ManualSection]) -> list[tuple[str, str]]:
    return [(section.number, section.title) for section in sections]


# =========================================================================== user manual
def compose_user_manual(
    *,
    config: AppConfig,
    prd: PrdDocument,
    source_index: SourceIndex,
    alignment: AlignmentResult,
    operation: OperationPath,
    evidence: ExecutionEvidence,
    narratives: ManualNarratives,
    output_dir: Path,
    test_data: dict[str, Any],
    run_id: str = "",
) -> ManualDocument:
    assets = _copy_assets(evidence, output_dir)
    narrative_map = {item.feature: item for item in narratives.features}
    feature_steps = _features_map(prd, evidence)
    sections: list[ManualSection] = []
    figure = 0

    # 1 overview
    overview_blocks = [
        ManualBlock(kind="heading", text="1.1 产品定位", level=2),
        ManualBlock(kind="paragraph", text=prd.background or "本手册介绍目标系统的主要功能与操作方式。"),
        ManualBlock(kind="heading", text="1.2 适用角色", level=2),
        ManualBlock(
            kind="bullets",
            items=prd.actors or ["业务操作人员", "业务管理员", "验收与培训人员"],
        ),
        ManualBlock(
            kind="callout",
            tone="info",
            text="本手册中的截图来自自动化验收过程，数据均为测试数据；实际菜单与字段以当前部署版本为准。",
        ),
    ]
    sections.append(ManualSection(number="1", title="产品概述", blocks=overview_blocks))

    # 2 quick start
    test_rows = _safe_test_data(test_data)
    quick_blocks = [
        ManualBlock(
            kind="bullets",
            items=[
                f"系统入口：{evidence.base_url or '以实际部署地址为准'}",
                "推荐浏览器：Microsoft Edge / Google Chrome 最新版",
                "网络与账号：使用测试环境账号，避免在生产环境执行验收操作",
            ],
        ),
    ]
    if test_rows:
        quick_blocks.append(
            ManualBlock(
                kind="table",
                caption="本次验收使用的测试账号（密码已隐藏）",
                headers=["别名", "显示名称", "登录名", "角色"],
                rows=test_rows,
            )
        )
    quick_blocks.extend(
        [
            ManualBlock(kind="heading", text="2.1 登录系统", level=2),
            ManualBlock(
                kind="steps",
                items=[
                    "打开浏览器，访问系统入口地址。",
                    "输入测试账号与密码，点击「登录」。",
                    "登录成功后确认页面右上角显示当前用户，并进入项目任务看板。",
                ],
            ),
            ManualBlock(
                kind="callout",
                tone="warning",
                text="连续多次登录失败时请先联系测试环境管理员重置密码，不要尝试生产账号。",
            ),
        ]
    )
    sections.append(ManualSection(number="2", title="快速开始", blocks=quick_blocks))

    # 3 feature operations
    feature_blocks: list[ManualBlock] = []
    for feature_index, feature in enumerate(prd.features, start=1):
        steps = [step for step in feature_steps.get(feature.title, []) if step.status == "passed"]
        narrative = narrative_map.get(feature.title)
        feature_blocks.append(
            ManualBlock(kind="heading", text=f"3.{feature_index} {feature.title}", level=2)
        )
        feature_blocks.append(
            ManualBlock(
                kind="paragraph",
                text=(narrative.overview if narrative else "") or feature.description or "按页面提示完成操作。",
            )
        )
        if feature.acceptance:
            feature_blocks.append(
                ManualBlock(kind="callout", tone="tip", text="验收要点：" + "；".join(feature.acceptance[:3]))
            )
        if steps:
            feature_blocks.append(ManualBlock(kind="heading", text="操作步骤", level=3))
            feature_blocks.append(
                ManualBlock(
                    kind="steps",
                    items=[
                        f"**{step.title}**：{step.result_summary or step.description or '按页面提示操作'}"
                        + (f"（输入：{_step_input(step)}）" if step.input_summary else "")
                        for step in steps
                    ],
                )
            )
            for step in steps:
                if config.output.include_screenshots and step.include_in_manual:
                    figure += 1
                    block = _image_block(step, assets, figure)
                    if block:
                        feature_blocks.append(block)
                    else:
                        figure -= 1
        else:
            feature_blocks.append(
                ManualBlock(
                    kind="callout",
                    tone="warning",
                    text="本功能暂未在自动化流程中采集到成功截图，请结合需求文档与测试环境补充确认。",
                )
            )
        if narrative and narrative.operation_tips:
            feature_blocks.append(ManualBlock(kind="heading", text="操作提示", level=3))
            feature_blocks.append(ManualBlock(kind="bullets", items=narrative.operation_tips[:6]))
        if narrative and narrative.field_notes:
            feature_blocks.append(ManualBlock(kind="heading", text="字段与校验", level=3))
            feature_blocks.append(ManualBlock(kind="bullets", items=narrative.field_notes[:8]))
    if not prd.features:
        feature_blocks.append(
            ManualBlock(
                kind="callout",
                tone="warning",
                text="PRD 中未识别到明确功能点，本手册仅包含基础操作轨迹，请补充需求文档后重新生成。",
            )
        )
    sections.append(ManualSection(number="3", title="功能操作指南", blocks=feature_blocks))

    # 4 field rules
    field_blocks: list[ManualBlock] = []
    if prd.field_rules:
        field_blocks.append(
            ManualBlock(
                kind="table",
                headers=["字段", "规则", "必填"],
                rows=[[field.name, field.rule or "—", "是" if field.required else ""] for field in prd.field_rules[:40]],
                caption="PRD 字段规范汇总",
            )
        )
    else:
        field_blocks.append(
            ManualBlock(kind="paragraph", text="PRD 中未提供结构化字段规范，请在测试环境按页面提示填写。")
        )
    field_blocks.append(
        ManualBlock(
            kind="callout",
            tone="warning",
            text="涉及金额、日期、手机号等字段时，请严格遵循测试环境规则；不要使用真实客户隐私数据。",
        )
    )
    sections.append(ManualSection(number="4", title="字段填写规范", blocks=field_blocks))

    # 5 FAQ
    faq_rows: list[list[str]] = []
    seen_questions: set[str] = set()
    for narrative in narratives.features:
        for item in narrative.faq:
            question = item.get("q", "").strip()
            answer = item.get("a", "").strip()
            if question and question not in seen_questions:
                seen_questions.add(question)
                faq_rows.append([question, answer])
    faq_rows.extend(
        [
            ["页面样式或数据未更新怎么办？", "按 Ctrl+F5 强制刷新；仍异常时检查浏览器版本与网络，并保留截图联系管理员。"],
            ["提示无权限访问某个菜单？", "确认账号角色与项目范围；权限调整由测试环境管理员完成。"],
            ["验收数据会保留吗？", "默认在任务结束后回滚测试数据；如需保留，请使用 --keep-data 运行。"],
        ]
    )
    sections.append(
        ManualSection(
            number="5",
            title="常见问题与故障排查",
            blocks=[
                ManualBlock(kind="table", headers=["问题", "处理建议"], rows=faq_rows[:20]),
                ManualBlock(
                    kind="callout",
                    tone="tip",
                    text="提交问题工单时，请附上运行编号、发生时间、操作步骤与页面截图，便于快速定位。",
                ),
            ],
        )
    )

    # 6 traceability
    matrix_rows = [
        [
            item.feature,
            "<br>".join(item.routes) or "—",
            "、".join(item.steps) or "—",
            item.coverage,
            item.notes or "—",
        ]
        for item in alignment.matrix
    ]
    validation_rows = [
        [item.get("name", ""), "通过" if item.get("passed") else "未通过", item.get("reason", "")]
        for item in evidence.validations
    ]
    appendix_blocks = [
        ManualBlock(
            kind="paragraph",
            text=(
                f"本次自动化验收共执行 {len(evidence.steps)} 个步骤，通过率 "
                f"{evidence.pass_ratio() * 100:.1f}%；采集标注截图 {len(assets)} 张。"
            ),
        ),
        ManualBlock(
            kind="table",
            headers=["功能点", "源码路由", "操作步骤", "覆盖度", "备注"],
            rows=matrix_rows or [["—", "—", "—", "partial", "未生成覆盖矩阵"]],
            caption="功能-源码-操作轨迹追踪矩阵",
        ),
    ]
    if validation_rows:
        appendix_blocks.append(
            ManualBlock(
                kind="table",
                headers=["校验项", "结果", "说明"],
                rows=validation_rows,
                caption="数据库业务状态校验",
            )
        )
    if evidence.warnings:
        appendix_blocks.append(
            ManualBlock(
                kind="callout",
                tone="warning",
                text="执行告警：" + "；".join(evidence.warnings[:6]),
            )
        )
    sections.append(ManualSection(number="6", title="附录：覆盖与验证", blocks=appendix_blocks))

    return ManualDocument(
        kind="user",
        title=config.output.user_manual_name,
        subtitle=config.project_name,
        generated_at=local_now_iso(),
        metadata=_meta(config, prd, evidence, run_id),
        toc=_toc(sections),
        sections=sections,
        assets={str(k): v["abs"] for k, v in assets.items()},
        footer="由 Spec2Manual Agent 根据 PRD 与真实操作轨迹自动生成；请在发布前由业务负责人复核。",
    )


# =========================================================================== training manual
def compose_training_manual(
    *,
    config: AppConfig,
    prd: PrdDocument,
    source_index: SourceIndex,
    alignment: AlignmentResult,
    operation: OperationPath,
    evidence: ExecutionEvidence,
    narratives: ManualNarratives,
    output_dir: Path,
    test_data: dict[str, Any],
    run_id: str = "",
) -> ManualDocument:
    assets = _copy_assets(evidence, output_dir)
    narrative_map = {item.feature: item for item in narratives.features}
    feature_steps = _features_map(prd, evidence)
    sections: list[ManualSection] = []
    figure = 0

    # 1 objectives
    sections.append(
        ManualSection(
            number="1",
            title="培训目标与对象",
            blocks=[
                ManualBlock(kind="paragraph", text=narratives.training_intro),
                ManualBlock(
                    kind="bullets",
                    items=[
                        "业务操作人员：掌握从登录到完成核心业务的完整路径。",
                        "业务管理员：理解数据流转、字段规范与异常处理边界。",
                        "内训讲师：可复用本手册中的案例、演练与考核题组织培训。",
                        "建议时长：90 分钟讲解 + 45 分钟实操 + 15 分钟复盘。",
                    ],
                ),
                ManualBlock(
                    kind="callout",
                    tone="tip",
                    text="培训环境必须使用独立测试库；所有演练数据将在任务结束时按策略清理。",
                ),
            ],
        )
    )

    # 2 business background
    sections.append(
        ManualSection(
            number="2",
            title="业务背景与价值",
            blocks=[
                ManualBlock(kind="paragraph", text=narratives.business_value),
                ManualBlock(
                    kind="heading",
                    text="2.1 关键业务角色",
                    level=2,
                ),
                ManualBlock(
                    kind="table",
                    headers=["角色", "在流程中的关注点", "典型动作"],
                    rows=[
                        [actor, _role_focus(actor)[0], _role_focus(actor)[1]]
                        for actor in (prd.actors or ["业务操作人员", "业务管理员"])
                    ],
                ),
                ManualBlock(
                    kind="heading",
                    text="2.2 培训后应达到的能力",
                    level=2,
                ),
                ManualBlock(
                    kind="bullets",
                    items=[
                        "能够独立完成端到端主流程，并解释每一步的业务目的。",
                        "能够识别字段校验、权限与数据状态异常，按排查路径处理。",
                        "能够以测试数据完成验收，并留存可追溯的截图与校验结果。",
                    ],
                ),
            ],
        )
    )

    # 3 business flow
    flow_titles = [feature.title for feature in prd.features][:8] or ["登录系统", "进入业务看板", "完成核心操作"]
    flow_lines = ["flowchart LR", "  S([开始]) --> F1[\"" + _mermaid_escape(flow_titles[0]) + "\"]"]
    for index in range(1, len(flow_titles)):
        flow_lines.append(
            f"  F{index} --> F{index + 1}[\"{_mermaid_escape(flow_titles[index])}\"]"
        )
    flow_lines.append(f"  F{len(flow_titles)} --> E([流程结束])")
    fallback = " → ".join(["开始", *flow_titles, "流程结束"])
    sections.append(
        ManualSection(
            number="3",
            title="业务流程与角色协同",
            blocks=[
                ManualBlock(kind="paragraph", text="以下流程根据 PRD 功能点与本次真实操作轨迹整理。"),
                ManualBlock(
                    kind="mermaid",
                    text="",
                    data={"code": "\n".join(flow_lines), "fallback": f"业务主流程：{fallback}"},
                ),
                ManualBlock(
                    kind="table",
                    headers=["阶段", "业务动作", "协同角色", "系统结果"],
                    rows=[
                        [
                            f"阶段 {index + 1}",
                            title,
                            "、".join(prd.actors[:2]) or "业务人员",
                            _stage_result(title),
                        ]
                        for index, title in enumerate(flow_titles)
                    ],
                ),
            ],
        )
    )

    # 4 case
    case_blocks: list[ManualBlock] = [
        ManualBlock(
            kind="paragraph",
            text=(
                "案例背景：新项目进入验收阶段，业务人员需要使用测试账号完成一次"
                "「建任务 → 检索 → 完成」的业务闭环，并确认数据库状态与页面状态一致。"
            ),
        ),
        ManualBlock(
            kind="callout",
            tone="info",
            text="案例数据均为仿真测试数据，禁止替换为真实客户信息。",
        ),
        ManualBlock(kind="heading", text="4.1 案例准备", level=2),
        ManualBlock(
            kind="steps",
            items=[
                f"访问系统入口：{evidence.base_url or '以实际环境为准'}",
                "使用测试账号登录，确认当前角色与项目范围。",
                "准备任务标题、描述、优先级等业务字段，确保符合字段规范。",
            ],
        ),
    ]
    test_rows = _safe_test_data(test_data)
    if test_rows:
        case_blocks.append(
            ManualBlock(
                kind="table",
                headers=["别名", "显示名称", "登录名", "角色"],
                rows=test_rows,
                caption="案例测试账号",
            )
        )
    for feature_index, feature in enumerate(prd.features, start=1):
        steps = [step for step in feature_steps.get(feature.title, []) if step.status == "passed" and step.include_in_manual]
        narrative = narrative_map.get(feature.title)
        case_blocks.append(
            ManualBlock(kind="heading", text=f"4.{feature_index + 1} {feature.title}", level=2)
        )
        case_blocks.append(
            ManualBlock(kind="paragraph", text=(narrative.overview if narrative else feature.description))
        )
        if steps:
            case_blocks.append(
                ManualBlock(
                    kind="steps",
                    items=[f"**{step.title}**：{step.result_summary or '按页面提示操作'}" for step in steps],
                )
            )
            for step in steps[:2] if config.output.include_screenshots else []:
                figure += 1
                block = _image_block(step, assets, figure)
                if block:
                    case_blocks.append(block)
                else:
                    figure -= 1
    sections.append(ManualSection(number="4", title="端到端实操案例", blocks=case_blocks))

    # 5 exercises
    exercise_blocks: list[ManualBlock] = [
        ManualBlock(
            kind="paragraph",
            text="建议分组演练：2-3 人一组，一人操作、一人记录、一人复核；完成后交换角色。",
        ),
    ]
    exercise_features = prd.features[:3] or []
    for index, feature in enumerate(exercise_features, start=1):
        narrative = narrative_map.get(feature.title)
        exercise_blocks.extend(
            [
                ManualBlock(kind="heading", text=f"5.{index} 练习 {index}：{feature.title}", level=2),
                ManualBlock(
                    kind="paragraph",
                    text=(narrative.exercise_idea if narrative else f"完成一次「{feature.title}」并说明验证点。"),
                ),
                ManualBlock(
                    kind="bullets",
                    items=[
                        "操作要求：使用测试账号独立完成，不得跳过字段校验。",
                        "记录要求：保存关键页面截图，记录输入数据与页面提示。",
                        "验收标准：页面状态正确、数据库校验通过、步骤可被他人复现。",
                    ],
                ),
            ]
        )
    if not exercise_features:
        exercise_blocks.append(
            ManualBlock(kind="paragraph", text="请根据实际功能补充演练任务。")
        )
    exercise_blocks.append(
        ManualBlock(
            kind="callout",
            tone="warning",
            text="演练结束必须清理测试数据；若需保留证据，请先导出运行目录中的截图与报告。",
        )
    )
    sections.append(ManualSection(number="5", title="实操演练", blocks=exercise_blocks))

    # 6 assessment & pitfalls
    faq_rows: list[list[str]] = []
    seen: set[str] = set()
    for narrative in narratives.features:
        for item in narrative.faq:
            question = item.get("q", "").strip()
            if question and question not in seen:
                seen.add(question)
                faq_rows.append([question, item.get("a", "").strip()])
    section6_blocks = [
        ManualBlock(
            kind="table",
            headers=["常见错误/问题", "纠正与排查"],
            rows=faq_rows[:12] or [["操作失败", "检查字段、权限、筛选条件与网络状态。"]],
        ),
        ManualBlock(kind="heading", text="6.1 结业小测", level=2),
        ManualBlock(
            kind="steps",
            items=[
                "请描述从登录到完成一项任务的完整业务路径，并指出两个关键校验点。",
                "如果列表看不到刚创建的数据，你会按什么顺序排查？",
                "为什么测试数据必须在任务结束后回滚？请说明至少两个原因。",
            ],
        ),
        ManualBlock(
            kind="callout",
            tone="tip",
            text="参考答案：1）登录→进入项目→创建任务→检索→标记完成；关键校验包括必填字段与状态回写。"
            "2）检查筛选条件/关键字→刷新→查看接口或页面错误→核对数据库。"
            "3）避免污染测试基线、保护数据隐私、保证验收可重复。",
        ),
        ManualBlock(
            kind="paragraph",
            text="评分建议：流程完整性 40 分、字段规范 20 分、异常排查 20 分、数据清理与复核 20 分。80 分及格。",
        ),
    ]
    sections.append(ManualSection(number="6", title="常见错误与考核", blocks=section6_blocks))

    # 7 appendix
    matrix_rows = [
        [item.feature, "<br>".join(item.routes) or "—", item.coverage, item.notes or "—"]
        for item in alignment.matrix
    ]
    sections.append(
        ManualSection(
            number="7",
            title="附录：术语、覆盖与验证",
            blocks=[
                ManualBlock(
                    kind="table",
                    headers=["术语", "说明"],
                    rows=[
                        ["测试数据", "由内置造数模块按规则生成、仅用于测试环境的仿真数据。"],
                        ["操作路径", "从登录到业务完成的真实可执行步骤集合，可复跑与续跑。"],
                        ["覆盖度", "PRD 功能点与源码路由、操作步骤、校验结果的对应程度。"],
                        ["回滚", "通过 SQLite 快照或主键日志清理测试数据，恢复测试基线。"],
                    ],
                ),
                ManualBlock(
                    kind="table",
                    headers=["功能点", "源码路由", "覆盖度", "备注"],
                    rows=matrix_rows or [["—", "—", "partial", "未生成矩阵"]],
                    caption="培训内容与功能覆盖对照",
                ),
            ],
        )
    )

    return ManualDocument(
        kind="training",
        title=config.output.training_manual_name,
        subtitle=f"{config.project_name} · 业务实操培训",
        generated_at=local_now_iso(),
        metadata=_meta(config, prd, evidence, run_id) + [("培训对象", "业务操作人员 / 管理员 / 内训讲师")],
        toc=_toc(sections),
        sections=sections,
        assets={str(k): v["abs"] for k, v in assets.items()},
        footer="培训手册由 Spec2Manual Agent 生成；案例数据来自测试环境，请勿用于生产。",
    )


def compose_manuals(
    *,
    config: AppConfig,
    prd: PrdDocument,
    source_index: SourceIndex,
    alignment: AlignmentResult,
    operation: OperationPath,
    evidence: ExecutionEvidence,
    narratives: ManualNarratives,
    output_dir: Path,
    test_data: dict[str, Any],
    run_id: str = "",
) -> tuple[ManualDocument, ManualDocument]:
    user_doc = compose_user_manual(
        config=config,
        prd=prd,
        source_index=source_index,
        alignment=alignment,
        operation=operation,
        evidence=evidence,
        narratives=narratives,
        output_dir=output_dir,
        test_data=test_data,
        run_id=run_id,
    )
    training_doc = compose_training_manual(
        config=config,
        prd=prd,
        source_index=source_index,
        alignment=alignment,
        operation=operation,
        evidence=evidence,
        narratives=narratives,
        output_dir=output_dir,
        test_data=test_data,
        run_id=run_id,
    )
    return user_doc, training_doc


def _mermaid_escape(value: str) -> str:
    return str(value).replace('"', "'").replace("\n", " ")


def _role_focus(actor: str) -> tuple[str, str]:
    text = str(actor)
    if any(word in text for word in ("负责人", "经理", "主管", "owner")):
        return "分配任务、确认优先级、复核完成质量", "分派任务、验收结果"
    if any(word in text for word in ("验收", "测试", "QA", "qa")):
        return "核对页面证据、数据库状态与回滚结果", "执行验收清单、留存证据"
    if any(word in text for word in ("讲师", "培训", "教练")):
        return "组织讲解、实操演练与复盘", "授课、答疑、考核"
    if any(word in text for word in ("管理员", "admin", "运营")):
        return "维护账号、权限与基础数据", "配置权限、处理异常"
    if any(word in text for word in ("成员", "用户", "操作", "业务")):
        return "领取并执行任务、及时更新状态", "创建任务、检索、标记完成"
    return "关注业务目标与操作结果", "按流程完成操作"


def _stage_result(title: str) -> str:
    text = str(title)
    if "登录" in text:
        return "建立登录会话，进入项目任务看板"
    if "看板" in text:
        return "统计卡片与任务列表按项目加载"
    if any(word in text for word in ("新建", "创建", "新增")):
        return "tasks 表新增记录，页面列表即时刷新"
    if any(word in text for word in ("检索", "搜索", "筛选", "查询")):
        return "结果集按关键字/状态收敛并可复核"
    if any(word in text for word in ("完成", "回写", "关闭")):
        return "status=done，completed_at 写入数据库"
    return "形成可查询、可复核的业务记录"
