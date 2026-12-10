"""Chat-first intake for the desktop workspace.

The user talks to a project instead of filling a long form. The intake agent
inspects the project folder, decides whether it has enough information to start
the manual workflow, and otherwise asks one focused question.
"""

from __future__ import annotations

import logging
import os
import re
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel

from spec2manual.llm.router import LlmService
from spec2manual.llm.structured import compact_schema, parse_structured

LOG = logging.getLogger("spec2manual.gui.chat")

SKIP_DIRS = {
    ".git", ".svn", ".hg", ".idea", ".vscode", ".venv", "venv", "node_modules",
    "__pycache__", "dist", "build", "target", "coverage", ".next", ".nuxt",
    ".pytest_cache", ".ruff_cache", ".mypy_cache", "vendor",
}
DOC_SUFFIXES = {".md", ".txt", ".docx", ".pdf"}
START_WORDS = ("开始", "编写", "生成", "制作", "写手册", "做手册", "start", "build", "generate")
SOURCE_ONLY_WORDS = ("仅源码", "只有源码", "没有需求文档", "没有prd", "无prd", "不需要prd", "源码生成")


class IntakeDecision(BaseModel):
    action: Literal["ask", "start", "answer"] = "ask"
    message: str = ""
    prd: str = ""
    source_only: bool = False
    url: str = ""
    program: str = ""
    start_command: str = ""
    health_path: str = ""
    target_cwd: str = ""
    database_dsn: str = ""
    database_environment: str = ""
    allow_writes: bool | None = None
    operation_path: str = ""
    seed_plan: str = ""


def workspace_snapshot(workspace: Path) -> dict[str, Any]:
    workspace = workspace.expanduser().resolve()
    top_level: list[str] = []
    candidates: list[str] = []
    files_seen = 0
    if workspace.is_dir():
        try:
            for entry in sorted(workspace.iterdir(), key=lambda item: item.name.lower()):
                if entry.name in SKIP_DIRS:
                    continue
                top_level.append(entry.name + ("/" if entry.is_dir() else ""))
                if len(top_level) >= 40:
                    break
        except Exception:
            pass
        for root, dirs, files in _walk(workspace):
            dirs[:] = [name for name in dirs if name not in SKIP_DIRS and not name.startswith(".")]
            for name in files:
                files_seen += 1
                suffix = Path(name).suffix.lower()
                if suffix not in DOC_SUFFIXES:
                    continue
                path = Path(root) / name
                try:
                    relative = path.relative_to(workspace).as_posix()
                except ValueError:
                    continue
                candidates.append(relative)
                if len(candidates) >= 40:
                    break
            if len(candidates) >= 40:
                break
    candidates.sort(key=_candidate_priority)
    return {
        "path": str(workspace),
        "name": workspace.name,
        "top_level": top_level,
        "prd_candidates": candidates[:20],
        "files_seen": files_seen,
    }


def _walk(root: Path):
    for current, dirs, files in os.walk(root):
        depth = len(Path(current).relative_to(root).parts)
        if depth >= 2:
            dirs[:] = []
        yield current, dirs, files


def _candidate_priority(name: str) -> tuple[int, str]:
    lowered = name.lower()
    score = 0
    if "prd" in lowered:
        score -= 30
    if "需求" in lowered or "requirement" in lowered:
        score -= 25
    if "spec" in lowered:
        score -= 15
    if "/docs/" in f"/{lowered}" or lowered.startswith("docs/"):
        score -= 10
    if "readme" in lowered:
        score += 10
    return score, lowered


def workspace_text(snapshot: dict[str, Any]) -> str:
    top = "、".join(snapshot.get("top_level") or []) or "（空目录）"
    candidates = snapshot.get("prd_candidates") or []
    candidate_text = "\n".join(f"- {item}" for item in candidates) or "（未发现明显的需求文档）"
    return (
        f"工作区：{snapshot.get('path')}\n"
        f"顶层内容：{top}\n"
        f"已扫描文件数：{snapshot.get('files_seen', 0)}\n"
        f"候选需求文档：\n{candidate_text}"
    )


def resolve_workspace_file(workspace: Path, raw: str, snapshot: dict[str, Any] | None = None) -> Path | None:
    workspace = workspace.expanduser().resolve()
    raw = (raw or "").strip().strip('"\'`')
    if not raw:
        return None
    candidate = Path(raw).expanduser()
    if not candidate.is_absolute():
        candidate = workspace / candidate
    try:
        candidate = candidate.resolve()
        if candidate.is_file():
            return candidate
    except Exception:
        pass
    if snapshot:
        name = Path(raw).name.lower()
        for item in snapshot.get("prd_candidates") or []:
            if Path(item).name.lower() == name:
                found = workspace / item
                if found.is_file():
                    return found
    return None


def fallback_decision(workspace: Path, message: str, snapshot: dict[str, Any]) -> IntakeDecision:
    text = message.strip()
    lowered = text.lower()
    candidates = snapshot.get("prd_candidates") or []
    explicit = _extract_document_paths(text)
    for raw in explicit:
        found = resolve_workspace_file(workspace, raw, snapshot)
        if found:
            return IntakeDecision(
                action="start",
                message=f"已找到需求文档 {found.name}，开始解析工作区并生成手册。",
                prd=str(found),
            )
    source_only = any(word in lowered for word in SOURCE_ONLY_WORDS)
    start_intent = any(word in lowered for word in START_WORDS)
    if source_only and start_intent:
        return IntakeDecision(
            action="start",
            message="收到，我会基于当前源码结构开始生成手册。",
            prd="",
            source_only=True,
        )
    if start_intent and len(candidates) == 1:
        return IntakeDecision(
            action="start",
            message=f"已找到需求文档 {Path(candidates[0]).name}，开始解析工作区并生成手册。",
            prd=candidates[0],
        )
    if start_intent and len(candidates) > 1:
        listing = "\n".join(f"- {item}" for item in candidates[:6])
        return IntakeDecision(
            action="ask",
            message=f"我找到了多个可能的需求文档，请确认使用哪一个：\n{listing}",
        )
    if candidates:
        listing = "\n".join(f"- {item}" for item in candidates[:5])
        return IntakeDecision(
            action="ask",
            message=f"我可以基于当前工作区开始。请确认需求文档路径，或回复“仅源码生成”。\n\n候选文档：\n{listing}",
        )
    return IntakeDecision(
        action="ask",
        message="工作区里没有找到明显的需求文档。请提供需求文档路径（例如 docs/PRD.md），或者回复“仅源码生成”，我会基于源码结构开始。",
    )


def _extract_document_paths(text: str) -> list[str]:
    pattern = re.compile(
        r"([A-Za-z]:[\\/][^\s，。；;\"'`]+|(?:[\w\-.]+[\\/])*[\w\-. \u4e00-\u9fff]+\.(?:md|txt|docx|pdf))",
        re.IGNORECASE,
    )
    return [match.group(1).strip() for match in pattern.finditer(text)]


def intake_with_llm(
    service: LlmService,
    *,
    workspace: Path,
    snapshot: dict[str, Any],
    history: list[Any],
    user_message: str,
    session_context: dict[str, Any] | None = None,
) -> IntakeDecision | None:
    context_text = ""
    if session_context:
        lines = [
            f"- {key}: {value}"
            for key, value in session_context.items()
            if value not in (None, "", [], {})
        ]
        if lines:
            context_text = "\n当前会话已有配置：\n" + "\n".join(lines) + "\n"
    system = f"""你是 Spec2Manual 的会话入口 Agent，负责在“项目工作区”里和用户确认手册编写任务。

{workspace_text(snapshot)}
{context_text}

规则：
1. 当前工作区就是项目文件夹，默认作为源码目录。
2. 如果用户给出需求文档路径，优先使用该文件；相对路径相对于工作区。
3. 如果用户明确表示没有 PRD、仅源码生成，可以 prd 留空、source_only=true 并开始。
4. 信息不足时 action=ask，一次只问一个最关键的问题，不要编造路径。
5. 信息足够时 action=start，并在 prd 中填写相对工作区或绝对的需求文档路径。
6. 如果用户提供网址、启动命令、桌面程序、数据库 DSN、操作路径或造数规则，填入对应字段；没有提供时不要追问所有可选项，源码模式可以先开始。
7. 数据库只允许测试/测试类环境；只有用户明确要求写入测试数据时才 allow_writes=true。
8. 当前会话已有配置时不要重复询问；只问还缺的、最关键的一项。
9. 如果用户只是补充信息，还不足以开始时 action=answer，简短说明下一步。
10. message 使用中文，简洁、具体，不要输出 Markdown 代码块。
11. 不要声称已经执行了任务；真正启动由宿主程序完成。
"""
    lines = ["对话记录："]
    for item in history[-20:]:
        role = getattr(item, "role", "user")
        content = getattr(item, "content", "")
        if content:
            lines.append(f"{role}: {content}")
    lines.append(f"user: {user_message}")
    lines.append("请给出下一步决策。")
    conversation = "\n".join(lines)
    decision: IntakeDecision | None = None
    try:
        result = service.complete_json(
            "planning",
            IntakeDecision,
            system=system,
            user=conversation,
            timeout_s=60,
            strict=False,
        )
        if result is not None:
            decision = result.value
    except Exception as exc:
        LOG.warning("structured intake failed: %s", exc)
        decision = None

    if decision is None:
        # Some OpenAI-compatible providers reject response_format/structured
        # output even though normal chat works. Retry as plain text and parse
        # the JSON ourselves; this keeps chat usable across providers.
        schema = compact_schema(IntakeDecision)
        plain_system = (
            system.rstrip()
            + "\n\n只输出一个合法 JSON 对象，不要 Markdown 代码块，不要解释。"
            + f"\nJSON Schema:\n{schema}"
        )
        try:
            response = service.complete_text(
                "planning",
                system=plain_system,
                user=conversation + "\n\n请直接输出 JSON。",
                json_mode=False,
                timeout_s=60,
                max_tokens=900,
                strict=False,
            )
            if response is not None:
                decision = parse_structured(response.text, IntakeDecision).value
            else:
                LOG.warning("plain intake returned no text")
        except Exception as exc:
            LOG.warning("plain intake failed: %s", exc)
            decision = None

    if decision is None:
        return None
    if decision.action not in {"ask", "start", "answer"}:
        decision.action = "ask"
    if not decision.message:
        decision.message = (
            "开始解析工作区并生成手册。"
            if decision.action == "start"
            else "请继续补充需求信息。"
        )
    return decision


__all__ = [
    "IntakeDecision",
    "fallback_decision",
    "intake_with_llm",
    "resolve_workspace_file",
    "workspace_snapshot",
    "workspace_text",
]
