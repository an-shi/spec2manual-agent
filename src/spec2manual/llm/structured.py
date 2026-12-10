"""Robust JSON extraction/repair and Pydantic validation for local-model output."""

from __future__ import annotations

import ast
import json
import re
from dataclasses import dataclass, field
from typing import Any, Generic, TypeVar

from pydantic import BaseModel, ValidationError

from spec2manual.errors import StructuredOutputError
from spec2manual.utils import clip_text, extract_balanced_json, strip_code_fence

T = TypeVar("T", bound=BaseModel)

_FENCE_RE = re.compile(r"^```(?:json|JSON)?\s*|\s*```$", re.MULTILINE)


@dataclass
class StructuredResult(Generic[T]):
    value: T
    raw_text: str
    attempts: int = 1
    repaired: bool = False
    warnings: list[str] = field(default_factory=list)
    reasoning: str = ""


def _remove_trailing_commas(text: str) -> str:
    return re.sub(r",(\s*[}\]])", r"\1", text)


def _strip_comments(text: str) -> str:
    # Conservative: only line comments outside strings. Used after strict parsing fails.
    out: list[str] = []
    in_string = False
    escape = False
    i = 0
    while i < len(text):
        ch = text[i]
        if escape:
            out.append(ch)
            escape = False
            i += 1
            continue
        if ch == "\\":
            out.append(ch)
            escape = True
            i += 1
            continue
        if ch == '"':
            in_string = not in_string
            out.append(ch)
            i += 1
            continue
        if not in_string and ch == "/" and i + 1 < len(text) and text[i + 1] == "/":
            while i < len(text) and text[i] != "\n":
                i += 1
            continue
        out.append(ch)
        i += 1
    return "".join(out)


def _python_literal_fallback(text: str) -> Any | None:
    try:
        value = ast.literal_eval(text)
    except (ValueError, SyntaxError):
        return None
    return value if isinstance(value, (dict, list)) else None


def load_model_json(
    raw: str,
    model_cls: type[T],
) -> tuple[T, bool, list[str]]:
    """Parse arbitrary model output into ``model_cls``.

    Returns (value, repaired, warnings). Raises StructuredOutputError with a
    concise, model-actionable message when repair fails.
    """
    warnings: list[str] = []
    stripped = _FENCE_RE.sub("", strip_code_fence(raw)).strip()
    if not stripped:
        raise StructuredOutputError("模型返回为空，预期 JSON。")

    candidates: list[tuple[str, bool]] = [(stripped, False)]
    balanced = extract_balanced_json(stripped)
    if balanced and balanced != stripped:
        candidates.append((balanced, True))
    no_commas = _remove_trailing_commas(balanced or stripped)
    if no_commas != (balanced or stripped):
        candidates.append((no_commas, True))
    no_comments = _remove_trailing_commas(_strip_comments(no_commas))
    if no_comments not in {c[0] for c in candidates}:
        candidates.append((no_comments, True))

    parse_error: Exception | None = None
    for text, repaired in candidates:
        try:
            data = json.loads(text)
        except json.JSONDecodeError as exc:
            parse_error = exc
            continue
        try:
            if isinstance(data, dict) and set(data) == {model_cls.__name__}:
                data = data[model_cls.__name__]
            value = model_cls.model_validate(data)
            if repaired:
                warnings.append("JSON 经过代码围栏/尾逗号/前后文本修复后解析成功。")
            return value, repaired, warnings
        except ValidationError as exc:
            parse_error = exc
            break

    # Last-resort: Python literal (single quotes / True) -> JSON.
    literal = _python_literal_fallback(balanced or stripped)
    if literal is not None:
        try:
            value = model_cls.model_validate(literal)
            warnings.append("模型输出疑似 Python 字面量，已安全转换为 JSON 并通过校验。")
            return value, True, warnings
        except ValidationError as exc:
            parse_error = exc

    detail = str(parse_error) if parse_error else "未知解析错误"
    raise StructuredOutputError(
        "模型未能返回符合 Schema 的 JSON。\n"
        f"解析错误：{clip_text(detail, 1200)}\n"
        f"原始输出片段：{clip_text(raw, 800)}"
    )


def parse_structured(raw: str, model_cls: type[T]) -> StructuredResult[T]:
    value, repaired, warnings = load_model_json(raw, model_cls)
    return StructuredResult(value=value, raw_text=raw, repaired=repaired, warnings=warnings)


def compact_schema(model_cls: type[BaseModel]) -> str:
    """A compact, model-friendly schema without title/description noise."""
    schema = model_cls.model_json_schema()

    def clean(node: Any) -> Any:
        if isinstance(node, dict):
            return {
                k: clean(v)
                for k, v in node.items()
                if k not in {"title", "description", "$defs"} and not (k == "default" and v in ({}, [], None))
            }
        if isinstance(node, list):
            return [clean(v) for v in node]
        return node

    # Keep $defs because pydantic refs need them, but trim their titles.
    defs = schema.get("$defs")
    cleaned = clean(schema)
    if defs:
        cleaned["$defs"] = {name: clean(value) for name, value in defs.items()}
    return json.dumps(cleaned, ensure_ascii=False, separators=(",", ":"))
