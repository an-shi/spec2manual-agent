from __future__ import annotations

import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

from pydantic import BaseModel

from spec2manual.config import AppConfig, ProviderConfig
from spec2manual.llm.base import LlmMessage
from spec2manual.llm.openai_compat import OpenAICompatProvider
from spec2manual.llm.router import LlmService


class _MockLlm(BaseHTTPRequestHandler):
    requests: list[dict[str, Any]] = []

    def log_message(self, fmt, *args):
        return

    def do_GET(self):
        if self.path.endswith("/models"):
            self._json({"data": [{"id": "mock-model"}, {"id": "second-model"}]})
        else:
            self._json({"error": "not found"}, 404)

    def do_POST(self):
        length = int(self.headers.get("Content-Length", "0"))
        payload = json.loads(self.rfile.read(length) or b"{}")
        self.__class__.requests.append({"path": self.path, "payload": payload, "headers": dict(self.headers)})
        if self.path.endswith("/chat/completions"):
            self._json(
                {
                    "model": payload.get("model"),
                    "choices": [{"message": {"content": "OK"}}],
                    "usage": {"prompt_tokens": 2, "completion_tokens": 1, "total_tokens": 3},
                }
            )
        elif self.path.endswith("/responses"):
            self._json(
                {
                    "model": payload.get("model"),
                    "output_text": "OK",
                    "usage": {"input_tokens": 2, "output_tokens": 1, "total_tokens": 3},
                }
            )
        elif self.path.endswith("/messages"):
            if self.headers.get("x-api-key") != "good-key":
                self._json({"error": {"message": "bad key"}}, 401)
                return
            self._json(
                {
                    "model": payload.get("model"),
                    "content": [{"type": "text", "text": "OK"}],
                    "usage": {"input_tokens": 2, "output_tokens": 1},
                }
            )
        elif ":generateContent" in self.path:
            self._json(
                {
                    "candidates": [{"content": {"parts": [{"text": "OK"}]}}],
                    "usageMetadata": {"promptTokenCount": 2, "candidatesTokenCount": 1, "totalTokenCount": 3},
                    "modelVersion": payload.get("model", "gemini"),
                }
            )
        else:
            self._json({"error": "not found"}, 404)

    def _json(self, payload: dict[str, Any], status: int = 200):
        body = json.dumps(payload).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


def test_provider_reasoning_is_extracted() -> None:
    chat = OpenAICompatProvider("test", ProviderConfig(type="cloud", protocol="chat", model="m"))
    response = chat._parse_response(
        {
            "choices": [{"message": {"content": "OK", "reasoning_content": "先分析再回答"}}],
            "usage": {},
        }
    )
    assert response.reasoning == "先分析再回答"

    responses = OpenAICompatProvider("test", ProviderConfig(type="cloud", protocol="responses", model="m"))
    response = responses._parse_response(
        {
            "output_text": "OK",
            "output": [
                {"type": "reasoning", "summary": [{"type": "summary_text", "text": "先检查工作区"}]},
                {"type": "message", "content": [{"type": "output_text", "text": "OK"}]},
            ],
            "usage": {},
        }
    )
    assert response.reasoning == "先检查工作区"
    assert response.text == "OK"

    anthropic = OpenAICompatProvider("test", ProviderConfig(type="cloud", protocol="anthropic", model="m"))
    response = anthropic._parse_response(
        {
            "content": [
                {"type": "thinking", "thinking": "先拆解需求"},
                {"type": "text", "text": "OK"},
            ],
            "usage": {},
        }
    )
    assert response.reasoning == "先拆解需求"

    gemini = OpenAICompatProvider("test", ProviderConfig(type="cloud", protocol="gemini", model="m"))
    response = gemini._parse_response(
        {
            "candidates": [
                {
                    "content": {
                        "parts": [
                            {"text": "先分析页面", "thought": True},
                            {"text": "OK"},
                        ]
                    }
                }
            ],
            "usageMetadata": {},
        }
    )
    assert response.reasoning == "先分析页面"
    assert response.text == "OK"


def test_opencode_go_adds_session_and_agent_headers() -> None:
    config = ProviderConfig(
        type="cloud",
        protocol="responses",
        base_url="https://opencode.ai/inference/go/openai/v1",
        model="deepseek-v4.1-flash",
        api_key="test-key",
    )
    provider = OpenAICompatProvider("test", config)
    try:
        headers = provider._headers("test-key")
        assert headers["x-opencode-session"]
        assert headers["User-Agent"] == "Spec2Manual/0.1"
    finally:
        provider.close()


def test_complete_json_forwards_max_tokens() -> None:
    class Answer(BaseModel):
        value: int

    class Response:
        text = '{"value": 1}'

    service = LlmService(AppConfig())
    captured: dict[str, Any] = {}

    def fake_complete_text(*args: Any, **kwargs: Any) -> Response:
        captured.update(kwargs)
        return Response()

    service.complete_text = fake_complete_text  # type: ignore[method-assign]
    result = service.complete_json(
        "planning",
        Answer,
        system="test",
        user="test",
        max_tokens=8192,
    )
    assert result is not None
    assert result.value.value == 1
    assert captured["max_tokens"] == 8192


def _serve():
    server = ThreadingHTTPServer(("127.0.0.1", 0), _MockLlm)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    return server


def _run(protocol: str, base: str, *, api_key: str = "good-key") -> dict[str, Any]:
    config = ProviderConfig(
        type="cloud",
        protocol=protocol,
        base_url=base,
        model="mock-model",
        api_key=api_key,
        max_attempts=1,
    )
    provider = OpenAICompatProvider("test", config)
    try:
        response = provider.complete(
            [LlmMessage.text("system", "test"), LlmMessage.text("user", "hello")],
            max_tokens=8,
            timeout_s=10,
        )
        return {
            "text": response.text,
            "usage": response.usage.total_tokens,
            "model": response.model,
        }
    finally:
        provider.close()


def test_chat_responses_anthropic_gemini_protocols():
    server = _serve()
    port = server.server_address[1]
    try:
        base = f"http://127.0.0.1:{port}"
        chat = _run("chat", base + "/v1")
        responses = _run("responses", base + "/v1")
        anthropic = _run("anthropic", base, api_key="good-key")
        gemini = _run("gemini", base + "/v1beta")
        assert chat["text"] == responses["text"] == anthropic["text"] == gemini["text"] == "OK"
        assert all(item["usage"] == 3 for item in (chat, responses, anthropic, gemini))
    finally:
        server.shutdown()
        server.server_close()


def test_anthropic_rejects_bad_key_and_lists_models():
    server = _serve()
    port = server.server_address[1]
    try:
        base = f"http://127.0.0.1:{port}"
        config = ProviderConfig(
            type="cloud", protocol="anthropic", base_url=base, model="mock-model",
            api_key="bad-key", max_attempts=1,
        )
        provider = OpenAICompatProvider("test", config)
        try:
            try:
                provider.complete([LlmMessage.text("user", "hi")], max_tokens=8)
                raise AssertionError("bad key should fail")
            except Exception as exc:
                assert "鉴权" in str(exc)
            config.api_key = "good-key"
            models = provider.list_models()
            assert "mock-model" in models
        finally:
            provider.close()
    finally:
        server.shutdown()
        server.server_close()


def test_tiny_connectivity_test_uses_small_max_tokens():
    server = _serve()
    port = server.server_address[1]
    try:
        config = ProviderConfig(
            type="cloud", protocol="chat", base_url=f"http://127.0.0.1:{port}/v1",
            model="mock-model", api_key="good-key", max_attempts=1,
        )
        provider = OpenAICompatProvider("test", config)
        try:
            result = provider.test_connection(timeout_s=10)
        finally:
            provider.close()
        assert result["ok"] is True
        assert result["text"] == "OK"
        last = _MockLlm.requests[-1]["payload"]
        assert last["max_tokens"] <= 8
    finally:
        server.shutdown()
        server.server_close()
