"""Stage-aware LLM routing with graceful offline/vision degradation."""

from __future__ import annotations

import logging
from pathlib import Path
from typing import Any, TypeVar

from pydantic import BaseModel

from spec2manual.config import AppConfig
from spec2manual.errors import LlmError, StructuredOutputError, VisionUnsupported
from spec2manual.llm.base import LlmMessage, LlmProvider, LlmResponse, Usage
from spec2manual.llm.openai_compat import OpenAICompatProvider
from spec2manual.llm.structured import StructuredResult, compact_schema, parse_structured
from spec2manual.utils import clip_text

T = TypeVar("T", bound=BaseModel)
logger = logging.getLogger("spec2manual.llm")


def provider_reachable(provider_config: Any, *, timeout_s: float = 1.5) -> bool:
    """Cheap readiness probe. Cloud keys are checked locally; local servers are pinged."""
    if provider_config.availability_error() is not None:
        return False
    if not getattr(provider_config, "is_local", False):
        return True
    try:
        import httpx

        url = provider_config.base_url.rstrip("/") + "/models"
        headers = {}
        key = provider_config.resolve_api_key()
        if key:
            headers["Authorization"] = f"Bearer {key}"
        with httpx.Client(timeout=timeout_s) as client:
            response = client.get(url, headers=headers)
        return response.status_code < 400
    except Exception:
        return False


class LlmRouter:
    def __init__(self, config: AppConfig) -> None:
        self.config = config
        self._providers: dict[str, LlmProvider] = {}
        self._warned_offline = False

    def get_provider(self, name: str) -> LlmProvider:
        if name in self._providers:
            return self._providers[name]
        provider_config = self.config.llm.providers.get(name)
        if provider_config is None:
            raise LlmError(f"未定义的 LLM provider：{name}")
        if provider_config.kind == "heuristic":
            raise LlmError("heuristic provider 由工作流内置逻辑接管，不能直接调用。")
        provider = OpenAICompatProvider(name, provider_config)
        self._providers[name] = provider
        return provider

    def resolve(
        self, stage: str, *, requires_vision: bool = False
    ) -> tuple[str, LlmProvider] | None:
        if self.config.llm.offline_mode:
            return None
        try:
            name, provider_config = self.config.llm.provider_for(stage)
        except Exception as exc:
            logger.warning("LLM 阶段 %s 路由失败：%s，将使用离线降级。", stage, exc)
            return self._fallback(stage, requires_vision)
        issue = provider_config.availability_error()
        if issue:
            logger.warning(
                "LLM 阶段 %s 的 provider=%s 不可用（%s），尝试 fallback。", stage, name, issue
            )
            return self._fallback(stage, requires_vision)

        if requires_vision and not provider_config.supports_vision:
            vision_stage_name = self.config.llm.stages.get("vision")
            if vision_stage_name and vision_stage_name != name:
                vision_config = self.config.llm.providers.get(vision_stage_name)
                if vision_config and vision_config.supports_vision and not vision_config.availability_error():
                    logger.info(
                        "阶段 %s 的模型不支持视觉，自动改用 vision 阶段 provider=%s。",
                        stage,
                        vision_stage_name,
                    )
                    name, provider_config = vision_stage_name, vision_config
                else:
                    raise VisionUnsupported(provider_config.model)
            else:
                raise VisionUnsupported(provider_config.model)
        return name, self.get_provider(name)

    def _fallback(self, stage: str, requires_vision: bool) -> tuple[str, LlmProvider] | None:
        fallback = self.config.llm.fallback_provider
        if fallback and fallback != "offline" and fallback in self.config.llm.providers:
            config = self.config.llm.providers[fallback]
            if config.availability_error() is None:
                if requires_vision and not config.supports_vision:
                    logger.warning("fallback provider=%s 不支持视觉，视觉任务降级。", fallback)
                    raise VisionUnsupported(config.model)
                logger.warning("LLM 阶段 %s 降级到 fallback provider=%s。", stage, fallback)
                return fallback, self.get_provider(fallback)
        if not self._warned_offline:
            logger.warning("LLM 未配置或不可用，本次运行使用内置离线启发式能力。")
            self._warned_offline = True
        return None

    def vision_available(self) -> bool:
        if self.config.llm.offline_mode:
            return False
        for name in {self.config.llm.stages.get("vision"), self.config.llm.default_provider}:
            if not name:
                continue
            cfg = self.config.llm.providers.get(name)
            if cfg and cfg.supports_vision and cfg.availability_error() is None:
                return True
        return False

    def close(self) -> None:
        for provider in self._providers.values():
            try:
                provider.close()
            except Exception:
                pass
        self._providers.clear()


class LlmService:
    """Everything the workflow needs; returns ``None`` instead of crashing on LLM failure."""

    def __init__(self, config: AppConfig) -> None:
        self.config = config
        self.router = LlmRouter(config)
        self.usage = Usage()
        self.calls = 0
        self.degraded_calls = 0

    @property
    def offline(self) -> bool:
        if self.config.llm.offline_mode:
            return True
        return not self.router.vision_available() and not self._any_available()

    def _any_available(self) -> bool:
        for name, provider in self.config.llm.providers.items():
            if name == "offline":
                continue
            if provider.availability_error() is None:
                return True
        return False

    @property
    def available(self) -> bool:
        return not self.offline

    def complete_text(
        self,
        stage: str,
        *,
        system: str,
        user: str,
        images: list[Path] | None = None,
        json_mode: bool = False,
        strict: bool = False,
        timeout_s: float | None = None,
        max_tokens: int | None = None,
    ) -> LlmResponse | None:
        try:
            resolved = self.router.resolve(stage, requires_vision=bool(images))
        except VisionUnsupported as exc:
            logger.warning("%s", exc)
            self.degraded_calls += 1
            if strict:
                raise
            return None
        if resolved is None:
            self.degraded_calls += 1
            if strict:
                raise LlmError("LLM 不可用。")
            return None
        name, provider = resolved
        messages = [LlmMessage.text("system", system)]
        if images:
            content: list[dict[str, Any]] = [{"type": "text", "text": user}]
            for image in images:
                if image.exists():
                    content.append(OpenAICompatProvider.image_part(image))
            messages.append(LlmMessage(role="user", content=content))
        else:
            messages.append(LlmMessage.text("user", user))
        try:
            response = provider.complete(
                messages,
                temperature=self.config.llm.providers[name].temperature,
                max_tokens=max_tokens or self.config.llm.providers[name].max_tokens,
                json_mode=json_mode,
                timeout_s=timeout_s,
            )
        except LlmError as exc:
            logger.warning("LLM 调用失败（stage=%s, provider=%s）：%s，继续离线流程。", stage, name, exc)
            self.degraded_calls += 1
            if strict:
                raise
            return None
        self.calls += 1
        self.usage.add(response.usage)
        logger.info(
            "LLM stage=%s provider=%s model=%s tokens=%s",
            stage,
            name,
            response.model,
            response.usage.total_tokens,
        )
        if response.reasoning:
            logger.info("LLM 思考摘要（stage=%s）：%s", stage, clip_text(response.reasoning, 1800))
        return response

    def complete_json(
        self,
        stage: str,
        model_cls: type[T],
        *,
        system: str,
        user: str,
        images: list[Path] | None = None,
        strict: bool = False,
        timeout_s: float | None = None,
        max_tokens: int | None = None,
    ) -> StructuredResult[T] | None:
        schema = compact_schema(model_cls)
        system_with_schema = (
            system.rstrip()
            + "\n\n你必须只输出一个合法 JSON 对象（不要 Markdown 代码围栏、不要解释）。"
            + f"\nJSON Schema:\n{schema}"
        )
        attempts = max(1, self.config.llm.retry.structured_attempts)
        raw = ""
        last_error: Exception | None = None
        conversation = user
        for attempt in range(1, attempts + 1):
            response = self.complete_text(
                stage,
                system=system_with_schema,
                user=conversation,
                images=images,
                json_mode=True,
                strict=strict,
                timeout_s=timeout_s,
                max_tokens=max_tokens,
            )
            if response is None:
                return None
            raw = response.text
            try:
                result = parse_structured(raw, model_cls)
                result.reasoning = getattr(response, "reasoning", "")
                result.attempts = attempt
                if result.repaired:
                    logger.info("结构化输出经修复后通过校验（stage=%s, attempt=%s）。", stage, attempt)
                if attempt > 1:
                    result.warnings.append(f"第 {attempt} 次尝试后解析成功。")
                return result
            except StructuredOutputError as exc:
                last_error = exc
                logger.warning(
                    "结构化输出校验失败（stage=%s, attempt=%s/%s）：%s",
                    stage,
                    attempt,
                    attempts,
                    clip_text(str(exc), 500),
                )
                conversation = (
                    f"{user}\n\n你上一次的输出无效，错误如下：\n{clip_text(str(exc), 2500)}\n"
                    "请仅输出修正后的 JSON 对象。"
                )
        if strict:
            raise StructuredOutputError(str(last_error))
        self.degraded_calls += 1
        logger.warning("结构化输出多次失败，工作流将使用离线/规则结果。")
        return None

    def analyze_image(
        self,
        *,
        system: str,
        user: str,
        image: Path,
        strict: bool = False,
    ) -> LlmResponse | None:
        if not self.router.vision_available():
            logger.warning(
                "当前未配置可用视觉模型，截图语义理解已安全降级为 DOM 文本分析。"
            )
            return None
        return self.complete_text(
            "vision", system=system, user=user, images=[image], strict=strict
        )

    def test_provider(self, provider_config: Any, *, timeout_s: float = 25.0) -> dict[str, Any]:
        """Tiny-cost connectivity test; does not run the full workflow."""
        from spec2manual.llm.openai_compat import OpenAICompatProvider

        provider = OpenAICompatProvider("settings-test", provider_config)
        try:
            return provider.test_connection(timeout_s=timeout_s)
        finally:
            provider.close()

    def health(self) -> dict[str, Any]:
        return {
            "available": self.available,
            "offline_mode": self.config.llm.offline_mode,
            "vision_available": self.router.vision_available(),
            "calls": self.calls,
            "degraded_calls": self.degraded_calls,
            "usage": self.usage.__dict__,
        }

    def close(self) -> None:
        self.router.close()
