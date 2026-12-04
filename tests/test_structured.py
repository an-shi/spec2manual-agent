from __future__ import annotations

import pytest
from pydantic import BaseModel

from spec2manual.errors import StructuredOutputError
from spec2manual.llm.structured import parse_structured
from spec2manual.utils import clip_text, render_template


class Person(BaseModel):
    name: str
    age: int


def test_render_template_preserves_type_for_whole_placeholder():
    ctx = {"test_data": {"qa_user": {"id": 7, "username": "qa_auto"}}, "title": "验收"}
    assert render_template("{{ test_data.qa_user.id }}", ctx) == 7
    assert render_template("{{ title }}-{{ test_data.qa_user.id }}", ctx) == "验收-7"
    assert render_template("{{ base_url }}/dashboard", {"base_url": "http://x"}) == "http://x/dashboard"
    assert render_template("http://127.0.0.1:{port}", ctx) == "http://127.0.0.1:{port}"


def test_render_template_unknown_variable_has_clear_error():
    with pytest.raises(KeyError, match="test_data.missing"):
        render_template("{{ test_data.missing }}", {"test_data": {}})


def test_clip_text_keeps_head_and_tail():
    text = "A" * 100 + "B" * 100
    clipped = clip_text(text, 50)
    assert len(clipped) <= 120
    assert clipped.startswith("A")
    assert "已裁剪" in clipped


def test_structured_json_fence_and_trailing_comma():
    raw = '```json\n{"name": "张三", "age": 30,}\n```'
    result = parse_structured(raw, Person)
    assert result.value.name == "张三"
    assert result.value.age == 30
    assert result.value.name == "张三"
    assert result.repaired is True  # trailing comma was repaired


def test_structured_extracts_from_prose():
    raw = '好的，结果如下：\n{"name": "李四", "age": 18}\n以上。'
    result = parse_structured(raw, Person)
    assert result.value.age == 18


def test_structured_python_literal_fallback():
    raw = "{'name': '王五', 'age': 20}"
    result = parse_structured(raw, Person)
    assert result.value.name == "王五"
    assert result.repaired is True


def test_structured_invalid_raises():
    with pytest.raises(StructuredOutputError):
        parse_structured("我无法完成", Person)
    with pytest.raises(StructuredOutputError):
        parse_structured('{"name": "x", "age": "not-int"}', Person)
