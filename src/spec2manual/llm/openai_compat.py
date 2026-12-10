"""LLM transport adapters for OpenAI Chat/Responses, Anthropic and Gemini.

The workflow only depends on ``LlmProvider.complete``. Compatibility quirks of
the major API shapes are isolated here; local OpenAI-compatible servers use the
Chat Completions protocol.
"""

from __future__ import annotations

import logging
import time
import uuid
from typing import Any

import httpx

from spec2manual.config import ProviderConfig
from spec2manual.errors import LlmError, LlmTimeout
from spec2manual.llm.base import LlmMessage, LlmProvider, LlmResponse, Usage
from spec2manual.utils import clip_text, redact

logger = logging.getLogger("spec2manual.llm.provider")


class OpenAICompatProvider(LlmProvider):
    def __init__(self, name: str, config: ProviderConfig) -> None:
        self.name = name
        self.config = config
        self._client: httpx.Client | None = None
        self._session_id = uuid.uuid4().hex

    @property
    def supports_vision(self) -> bool:
        return self.config.supports_vision

    @property
    def protocol(self) -> str:
        return self.config.protocol or "chat"

    # ------------------------------------------------------------------ endpoints
    def _endpoint(self) -> str:
        base = self.config.base_url.rstrip("/")
        protocol = self.protocol
        if protocol == "anthropic":
            if base.endswith("/messages"):
                return base
            if base.endswith("/v1"):
                return base + "/messages"
            return base + "/v1/messages"
        if protocol == "gemini":
            if ":generateContent" in base:
                return base
            root = base if base.endswith("/v1beta") else base + "/v1beta"
            return f"{root}/models/{self.config.model}:generateContent"
        if protocol == "responses":
            return base if base.endswith("/responses") else base + "/responses"
        if base.endswith("/chat/completions"):
            return base
        return base + "/chat/completions"

    def _base_root(self) -> str:
        base = self.config.base_url.rstrip("/")
        for suffix in ("/chat/completions", "/responses", "/messages", "/v1beta"):
            if base.endswith(suffix):
                return base[: -len(suffix)]
        return base

    def _headers(self, key: str) -> dict[str, str]:
        headers = {"Content-Type": "application/json"}
        if self.protocol == "anthropic":
            headers["anthropic-version"] = "2023-06-01"
            if key:
                headers["x-api-key"] = key
        elif self.protocol == "gemini":
            if key:
                headers["x-goog-api-key"] = key
        elif key:
            headers["Authorization"] = f"Bearer {key}"
        base = self.config.base_url.lower()
        if "opencode.ai" in base and "/inference/go" in base:
            # OpenCode Go routes requests by conversation; without this header
            # it returns HTTP 400 MissingSessionID.
            headers.setdefault("x-opencode-session", self._session_id)
            headers.setdefault("User-Agent", "Spec2Manual/0.1")
        headers.update(self.config.extra_headers)
        return headers

    def _get_client(self, timeout_s: float) -> httpx.Client:
        if self._client is None:
            self._client = httpx.Client(
                timeout=httpx.Timeout(timeout_s, connect=min(timeout_s, 15.0)),
                follow_redirects=True,
            )
        return self._client

    # ------------------------------------------------------------------ public
    def complete(
        self,
        messages: list[LlmMessage],
        *,
        temperature: float = 0.2,
        max_tokens: int = 4096,
        json_mode: bool = False,
        timeout_s: float | None = None,
    ) -> LlmResponse:
        timeout = float(timeout_s or self.config.timeout_s)
        payload = self._build_payload(messages, temperature=temperature, max_tokens=max_tokens, json_mode=json_mode)
        keys = self.config.resolve_api_keys()
        keys = keys or [""]
        attempts = max(1, self.config.max_attempts)
        last_error: Exception | None = None
        for key_index, key in enumerate(keys):
            attempts_left = attempts
            while attempts_left > 0:
                attempts_left -= 1
                try:
                    response = self._get_client(timeout).post(
                        self._endpoint(), headers=self._headers(key), json=payload
                    )
                    if response.status_code == 400 and json_mode and "response_format" in payload:
                        logger.warning("provider=%s 不支持 response_format，关闭 JSON 模式重试", self.name)
                        payload.pop("response_format", None)
                        attempts_left = max(attempts_left, 1)
                        continue
                    if response.status_code in (401, 403):
                        last_error = LlmError(
                            f"LLM 鉴权失败（HTTP {response.status_code}，provider={self.name}）。",
                            hint="检查 API Key、协议、Base URL 与账号权限。",
                        )
                        if key_index + 1 < len(keys):
                            logger.warning("API Key 鉴权失败，尝试下一个 Key（provider=%s）", self.name)
                            break
                        raise last_error
                    if response.status_code == 404:
                        raise LlmError(
                            f"LLM 接口不存在（HTTP 404）：{self._endpoint()}",
                            hint="检查协议与 base_url，例如 OpenAI 需要 /v1，Anthropic 需要根地址。",
                        )
                    if response.status_code == 429 or response.status_code >= 500:
                        last_error = LlmError(
                            f"LLM 服务暂时不可用（HTTP {response.status_code}，provider={self.name}）"
                        )
                        if attempts_left > 0 or key_index + 1 < len(keys):
                            self._sleep(attempts - attempts_left)
                            continue
                        raise last_error
                    if response.status_code >= 400:
                        body = clip_text(response.text, 1000)
                        raise LlmError(
                            f"LLM 请求失败（HTTP {response.status_code}，provider={self.name}）：{body}"
                        )
                    return self._parse_response(response.json())
                except httpx.TimeoutException as exc:
                    last_error = LlmTimeout(
                        f"LLM 请求超时（{timeout:.0f}s，provider={self.name}，model={self.config.model}）"
                    )
                    if attempts_left > 0 or key_index + 1 < len(keys):
                        logger.warning("LLM 超时，尝试重试（provider=%s）", self.name)
                        self._sleep(attempts - attempts_left)
                        continue
                    raise last_error from exc
                except httpx.HTTPError as exc:
                    last_error = LlmError(
                        f"无法连接 LLM 服务（provider={self.name}，{self.config.base_url}）：{exc}"
                    )
                    if self.config.is_local:
                        last_error = LlmError(
                            f"无法连接本地模型服务（{self.config.base_url}，provider={self.name}）。",
                            hint="确认 Ollama / LM Studio / vLLM 已启动，并检查 base_url。",
                        )
                    if attempts_left > 0 or key_index + 1 < len(keys):
                        self._sleep(attempts - attempts_left)
                        continue
                    raise last_error from exc
        raise last_error or LlmError(f"LLM 调用失败（provider={self.name}）")

    def _sleep(self, attempt: int) -> None:
        time.sleep(min(8.0, 0.8 * (2 ** max(0, attempt - 1))))

    # ------------------------------------------------------------------ payload
    def _build_payload(
        self,
        messages: list[LlmMessage],
        *,
        temperature: float,
        max_tokens: int,
        json_mode: bool,
    ) -> dict[str, Any]:
        protocol = self.protocol
        if protocol == "chat":
            payload: dict[str, Any] = {
                "model": self.config.model,
                "messages": [self._serialize_message(m) for m in messages],
                "temperature": temperature,
                "max_tokens": max_tokens,
            }
            if json_mode and self.config.supports_json_mode:
                payload["response_format"] = {"type": "json_object"}
            return payload
        if protocol == "responses":
            system, items = self._plain_messages(messages)
            payload = {
                "model": self.config.model,
                "input": items,
                "max_output_tokens": max_tokens,
                "temperature": temperature,
            }
            if system:
                payload["instructions"] = system
            if json_mode and self.config.supports_json_mode:
                payload["text"] = {"format": {"type": "json_object"}}
            return payload
        if protocol == "anthropic":
            system, items = self._anthropic_messages(messages)
            payload = {
                "model": self.config.model,
                "max_tokens": max_tokens,
                "temperature": temperature,
                "messages": items,
            }
            if system:
                payload["system"] = system
            return payload
        if protocol == "gemini":
            system, contents = self._gemini_messages(messages)
            payload = {
                "contents": contents,
                "generationConfig": {"temperature": temperature, "maxOutputTokens": max_tokens},
            }
            if system:
                payload["systemInstruction"] = {"parts": [{"text": system}]}
            return payload
        raise LlmError(f"未知 LLM 协议：{protocol}")

    def _serialize_message(self, message: LlmMessage) -> dict[str, Any]:
        return {"role": message.role, "content": message.content}

    def _plain_messages(self, messages: list[LlmMessage]) -> tuple[str, list[dict[str, Any]]]:
        system = "\n\n".join(m.plain_text() for m in messages if m.role == "system")
        items = []
        for message in messages:
            if message.role == "system":
                continue
            if isinstance(message.content, str):
                items.append({"role": message.role, "content": [{"type": "input_text", "text": message.content}]})
            else:
                parts = []
                for part in message.content:
                    if part.get("type") == "text":
                        parts.append({"type": "input_text", "text": str(part.get("text", ""))})
                    elif part.get("type") == "image_url":
                        url = (part.get("image_url") or {}).get("url", "")
                        if url.startswith("data:"):
                            parts.append({"type": "input_image", "image_url": url})
                items.append({"role": message.role, "content": parts})
        return system, items

    def _anthropic_messages(self, messages: list[LlmMessage]) -> tuple[str, list[dict[str, Any]]]:
        system = "\n\n".join(m.plain_text() for m in messages if m.role == "system")
        items = []
        for message in messages:
            if message.role == "system":
                continue
            if isinstance(message.content, str):
                content = [{"type": "text", "text": message.content}]
            else:
                content = []
                for part in message.content:
                    if part.get("type") == "text":
                        content.append({"type": "text", "text": str(part.get("text", ""))})
                    elif part.get("type") == "image_url":
                        url = (part.get("image_url") or {}).get("url", "")
                        if url.startswith("data:"):
                            header, data = url.split(",", 1)
                            media = header.split(";")[0].split(":")[1] if ":" in header else "image/png"
                            content.append(
                                {"type": "image", "source": {"type": "base64", "media_type": media, "data": data}}
                            )
            items.append({"role": "assistant" if message.role == "assistant" else "user", "content": content})
        return system, items

    def _gemini_messages(self, messages: list[LlmMessage]) -> tuple[str, list[dict[str, Any]]]:
        system = "\n\n".join(m.plain_text() for m in messages if m.role == "system")
        contents = []
        for message in messages:
            if message.role == "system":
                continue
            parts = []
            if isinstance(message.content, str):
                parts.append({"text": message.content})
            else:
                for part in message.content:
                    if part.get("type") == "text":
                        parts.append({"text": str(part.get("text", ""))})
                    elif part.get("type") == "image_url":
                        url = (part.get("image_url") or {}).get("url", "")
                        if url.startswith("data:"):
                            header, data = url.split(",", 1)
                            media = header.split(";")[0].split(":")[1] if ":" in header else "image/png"
                            parts.append({"inlineData": {"mimeType": media, "data": data}})
            contents.append({"role": "model" if message.role == "assistant" else "user", "parts": parts})
        return system, contents

    # ------------------------------------------------------------------ parse
    def _parse_response(self, data: dict[str, Any]) -> LlmResponse:
        protocol = self.protocol
        text = ""
        reasoning = ""
        usage = Usage()
        model = self.config.model
        try:
            if protocol == "chat":
                choice = data["choices"][0]
                content = choice["message"]["content"]
                if isinstance(content, list):
                    text = "\n".join(str(part.get("text", "")) for part in content if isinstance(part, dict))
                else:
                    text = str(content or "")
                message = choice.get("message") or {}
                for key in ("reasoning_content", "reasoning"):
                    value = message.get(key)
                    if isinstance(value, str):
                        reasoning = value
                    elif isinstance(value, list):
                        reasoning = "\n".join(
                            str(part.get("text", ""))
                            for part in value
                            if isinstance(part, dict)
                        )
                    if reasoning:
                        break
                raw_usage = data.get("usage") or {}
                usage = Usage(
                    int(raw_usage.get("prompt_tokens") or 0),
                    int(raw_usage.get("completion_tokens") or 0),
                    int(raw_usage.get("total_tokens") or 0),
                )
                model = str(data.get("model") or model)
            elif protocol == "responses":
                text = str(data.get("output_text") or "")
                text_chunks = []
                reasoning_chunks = []
                for item in data.get("output", []) or []:
                    item_type = str(item.get("type") or "")
                    if item_type == "reasoning":
                        for summary in item.get("summary", []) or []:
                            if isinstance(summary, dict) and summary.get("text"):
                                reasoning_chunks.append(str(summary.get("text")))
                        for part in item.get("content", []) or []:
                            if isinstance(part, dict) and part.get("type") in {
                                "reasoning_text", "summary_text", "text"
                            }:
                                reasoning_chunks.append(str(part.get("text", "")))
                        if isinstance(item.get("reasoning"), str):
                            reasoning_chunks.append(item["reasoning"])
                    else:
                        for part in item.get("content", []) or []:
                            if isinstance(part, dict) and part.get("type") in {"output_text", "text"}:
                                text_chunks.append(str(part.get("text", "")))
                if not text:
                    text = "\n".join(text_chunks)
                reasoning = "\n".join(part for part in reasoning_chunks if part.strip())
                if not reasoning and isinstance(data.get("reasoning"), str):
                    reasoning = data["reasoning"]
                raw_usage = data.get("usage") or {}
                usage = Usage(
                    int(raw_usage.get("input_tokens") or 0),
                    int(raw_usage.get("output_tokens") or 0),
                    int(raw_usage.get("total_tokens") or 0),
                )
                model = str(data.get("model") or model)
            elif protocol == "anthropic":
                chunks = []
                thinking_chunks = []
                for block in data.get("content", []) or []:
                    if block.get("type") == "text":
                        chunks.append(str(block.get("text", "")))
                    elif block.get("type") == "thinking":
                        thinking_chunks.append(str(block.get("thinking", "")))
                text = "\n".join(chunks)
                reasoning = "\n".join(thinking_chunks)
                raw_usage = data.get("usage") or {}
                usage = Usage(
                    int(raw_usage.get("input_tokens") or 0),
                    int(raw_usage.get("output_tokens") or 0),
                    int(raw_usage.get("input_tokens") or 0) + int(raw_usage.get("output_tokens") or 0),
                )
                model = str(data.get("model") or model)
            elif protocol == "gemini":
                candidate = (data.get("candidates") or [{}])[0]
                chunks = []
                thinking_chunks = []
                for part in (candidate.get("content", {}).get("parts", []) or []):
                    if part.get("thought"):
                        thinking_chunks.append(str(part.get("text", "")))
                    else:
                        chunks.append(str(part.get("text", "")))
                text = "\n".join(chunks)
                reasoning = "\n".join(thinking_chunks)
                raw_usage = data.get("usageMetadata") or {}
                usage = Usage(
                    int(raw_usage.get("promptTokenCount") or 0),
                    int(raw_usage.get("candidatesTokenCount") or 0),
                    int(raw_usage.get("totalTokenCount") or 0),
                )
                model = str(data.get("modelVersion") or model)
        except (KeyError, IndexError, TypeError) as exc:
            raise LlmError(f"LLM 返回结构异常：{clip_text(str(redact(data)), 800)}") from exc
        if not text:
            logger.warning("LLM 返回空文本（provider=%s, protocol=%s）", self.name, protocol)
        return LlmResponse(
            text=text,
            model=model,
            provider=self.name,
            usage=usage,
            raw=data,
            reasoning=reasoning,
        )

    # ------------------------------------------------------------------ models
    def list_models(self) -> list[str]:
        root = self._base_root()
        protocol = self.protocol
        if protocol == "anthropic":
            url = (root if root.endswith("/v1") else root + "/v1") + "/models"
        elif protocol == "gemini":
            url = (root if root.endswith("/v1beta") else root + "/v1beta") + "/models"
        else:
            url = root + "/models"
        keys = self.config.resolve_api_keys() or [""]
        for key in keys:
            try:
                response = self._get_client(10.0).get(url, headers=self._headers(key))
                response.raise_for_status()
                data = response.json()
                ids = []
                for item in data.get("data", []) or data.get("models", []) or []:
                    identifier = item.get("id") or item.get("name") or item.get("model")
                    if identifier:
                        ids.append(str(identifier).replace("models/", ""))
                return list(dict.fromkeys(ids))
            except Exception as exc:
                logger.debug("获取上游模型失败：%s", exc)
        return []

    # ------------------------------------------------------------------ test
    def test_connection(self, *, timeout_s: float = 25.0) -> dict[str, Any]:
        started = time.monotonic()
        response = self.complete(
            [
                LlmMessage.text("system", "You are a connectivity test. Reply with exactly OK."),
                LlmMessage.text("user", "Reply OK."),
            ],
            temperature=0,
            max_tokens=8,
            timeout_s=timeout_s,
        )
        return {
            "ok": True,
            "latency_ms": int((time.monotonic() - started) * 1000),
            "model": response.model,
            "protocol": self.protocol,
            "text": clip_text(response.text.strip(), 100),
            "usage": response.usage.__dict__,
        }

    def close(self) -> None:
        if self._client is not None:
            self._client.close()
            self._client = None
