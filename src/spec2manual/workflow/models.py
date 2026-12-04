"""Data contracts shared by the workflow engine and stage implementations."""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

from spec2manual.tools.db.models import CheckSpec


class LooseModel(BaseModel):
    model_config = ConfigDict(extra="allow")


class OperationStep(LooseModel):
    id: str
    title: str
    action: Literal[
        "goto", "fill", "click", "select", "press", "hover", "wait_for",
        "assert_text", "assert_visible", "screenshot", "scroll", "check",
        "uncheck", "upload", "wait", "evaluate",
        "desktop_click", "desktop_double_click", "desktop_type",
        "desktop_hotkey", "desktop_press", "desktop_scroll",
    ] = "click"
    selector: str = ""
    url: str = ""
    value: Any = None
    description: str = ""
    feature: str = ""
    capture: bool = True
    include_in_manual: bool = True
    sensitive: bool = False
    optional: bool = False
    timeout_ms: int | None = None
    retries: int | None = None
    focus_selector: str = ""
    annotations: list[dict[str, Any]] = Field(default_factory=list)
    expect: str = ""
    wait_ms: int = 0
    manual_takeover: bool = False
    screenshot_selector: str = ""
    full_page: bool | None = None
    x: float | None = None
    y: float | None = None
    keys: list[str] = Field(default_factory=list)
    window_title: str = ""

    @field_validator("action", mode="before")
    @classmethod
    def _lower_action(cls, value: Any) -> Any:
        return str(value).strip().lower() if value is not None else value

    @field_validator("annotations", mode="before")
    @classmethod
    def _none_to_list(cls, value: Any) -> Any:
        return value or []


class OperationPath(BaseModel):
    version: int = 1
    name: str = ""
    description: str = ""
    start_url: str = ""
    generated_by: str = "manual"
    steps: list[OperationStep] = Field(min_length=1)
    validations: list[CheckSpec] = Field(default_factory=list)
    context: dict[str, Any] = Field(default_factory=dict)

    def step_features(self) -> list[str]:
        return sorted({step.feature for step in self.steps if step.feature})


class StepEvidence(BaseModel):
    index: int
    id: str
    title: str
    feature: str = ""
    action: str = ""
    status: Literal["passed", "failed", "skipped", "blocked"] = "passed"
    started_at: str = ""
    elapsed_ms: int = 0
    retries: int = 0
    screenshot: str = ""
    annotated_screenshot: str = ""
    screenshot_backend: str = ""
    annotations_count: int = 0
    page_url: str = ""
    page_title: str = ""
    page_text: str = ""
    input_summary: str = ""
    result_summary: str = ""
    error: str = ""
    notes: list[str] = Field(default_factory=list)
    sensitive: bool = False
    include_in_manual: bool = True
    dom_snapshot: dict[str, Any] = Field(default_factory=dict)


class ExecutionEvidence(BaseModel):
    operation: str = ""
    mode: str = "web"
    started_at: str = ""
    finished_at: str = ""
    base_url: str = ""
    steps: list[StepEvidence] = Field(default_factory=list)
    validations: list[dict[str, Any]] = Field(default_factory=list)
    validation_passed: bool | None = None
    pages_visited: list[str] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)
    browser: dict[str, Any] = Field(default_factory=dict)

    def passed_steps(self) -> list[StepEvidence]:
        return [step for step in self.steps if step.status == "passed"]

    def manual_steps(self) -> list[StepEvidence]:
        return [
            step
            for step in self.steps
            if step.include_in_manual and step.annotated_screenshot
        ]

    def pass_ratio(self) -> float:
        if not self.steps:
            return 0.0
        return sum(1 for step in self.steps if step.status == "passed") / len(self.steps)


class StageOptions(BaseModel):
    only_stages: list[str] = Field(default_factory=list)
    skip_stages: list[str] = Field(default_factory=list)
    force_stages: list[str] = Field(default_factory=list)
    interactive_takeover: bool = False
    cleanup: bool | None = None
    keep_running: bool = False
    config_path: str = ""


class ManualNarrative(BaseModel):
    """LLM-generated prose for one feature; images/tables are injected later."""

    feature: str
    overview: str = ""
    operation_tips: list[str] = Field(default_factory=list)
    field_notes: list[str] = Field(default_factory=list)
    faq: list[dict[str, str]] = Field(default_factory=list)
    training_points: list[str] = Field(default_factory=list)
    exercise_idea: str = ""


class ManualNarratives(BaseModel):
    features: list[ManualNarrative] = Field(default_factory=list)
    training_intro: str = ""
    business_value: str = ""


class ManualBlock(BaseModel):
    kind: Literal[
        "heading", "paragraph", "bullets", "steps", "image", "table",
        "callout", "pagebreak", "quote", "mermaid",
    ]
    text: str = ""
    level: int = 2
    items: list[str] = Field(default_factory=list)
    image: str = ""
    caption: str = ""
    headers: list[str] = Field(default_factory=list)
    rows: list[list[str]] = Field(default_factory=list)
    tone: str = "info"
    data: dict[str, Any] = Field(default_factory=dict)


class ManualSection(BaseModel):
    number: str = ""
    title: str
    blocks: list[ManualBlock] = Field(default_factory=list)


class ManualDocument(BaseModel):
    kind: Literal["user", "training"]
    title: str
    subtitle: str = ""
    version: str = "1.0"
    generated_at: str = ""
    metadata: list[tuple[str, str]] = Field(default_factory=list)
    toc: list[tuple[str, str]] = Field(default_factory=list)
    sections: list[ManualSection] = Field(default_factory=list)
    assets: dict[str, str] = Field(default_factory=dict)
    footer: str = "由 Spec2Manual Agent 自动生成，请结合真实业务环境复核。"
