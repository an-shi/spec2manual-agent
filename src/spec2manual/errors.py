"""Typed errors used across module boundaries."""

from __future__ import annotations


class Spec2ManualError(Exception):
    """Base class for expected, user-presentable failures."""

    exit_code = 1

    def __init__(self, message: str, *, hint: str | None = None) -> None:
        super().__init__(message)
        self.message = message
        self.hint = hint

    def __str__(self) -> str:
        if self.hint:
            return f"{self.message}\n提示：{self.hint}"
        return self.message


class ConfigError(Spec2ManualError):
    exit_code = 2


class LlmError(Spec2ManualError):
    pass


class LlmTimeout(LlmError):
    pass


class StructuredOutputError(LlmError):
    pass


class VisionUnsupported(LlmError):
    def __init__(self, model: str) -> None:
        super().__init__(
            f"模型 {model!r} 不支持多模态视觉输入。",
            hint="请为 vision 阶段配置支持图片的模型；系统也可自动降级为 DOM 文本分析。",
        )


class SandboxViolation(Spec2ManualError):
    exit_code = 3


class BackupError(SandboxViolation):
    """The mandatory pre-task database backup failed or could not be verified."""


class SqlGuardError(SandboxViolation):
    pass


class ToolError(Spec2ManualError):
    pass


class WorkflowError(Spec2ManualError):
    pass


class StepFailed(WorkflowError):
    def __init__(self, step: str, message: str, *, skipped: bool = False) -> None:
        super().__init__(f"步骤 {step!r} 失败：{message}")
        self.step = step
        self.skipped = skipped


class BrowserSetupError(Spec2ManualError):
    def __init__(self, message: str) -> None:
        super().__init__(
            message,
            hint="运行 `spec2manual setup --browsers`，或安装 Microsoft Edge/Chrome 后重试。",
        )




class OfflineMode(LlmError):
    pass
