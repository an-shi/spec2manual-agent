"""Provider-neutral LLM interfaces."""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from typing import Any, Literal

Role = Literal["system", "user", "assistant"]


@dataclass
class LlmMessage:
    role: Role
    content: str | list[dict[str, Any]]

    @classmethod
    def text(cls, role: Role, content: str) -> LlmMessage:
        return cls(role=role, content=content)

    def plain_text(self) -> str:
        if isinstance(self.content, str):
            return self.content
        chunks: list[str] = []
        for item in self.content:
            if item.get("type") == "text":
                chunks.append(str(item.get("text", "")))
        return "\n".join(chunks)


@dataclass
class Usage:
    prompt_tokens: int = 0
    completion_tokens: int = 0
    total_tokens: int = 0

    def add(self, other: Usage) -> None:
        self.prompt_tokens += other.prompt_tokens
        self.completion_tokens += other.completion_tokens
        self.total_tokens += other.total_tokens


@dataclass
class LlmResponse:
    text: str
    model: str = ""
    provider: str = ""
    usage: Usage = field(default_factory=Usage)
    raw: dict[str, Any] = field(default_factory=dict)
    degraded: bool = False
    warnings: list[str] = field(default_factory=list)
    reasoning: str = ""


class LlmProvider(ABC):
    name: str = "provider"

    @property
    @abstractmethod
    def supports_vision(self) -> bool: ...

    @abstractmethod
    def complete(
        self,
        messages: list[LlmMessage],
        *,
        temperature: float = 0.2,
        max_tokens: int = 4096,
        json_mode: bool = False,
        timeout_s: float | None = None,
    ) -> LlmResponse:
        """Return a completion or raise a typed LlmError."""

    def close(self) -> None:
        return None
