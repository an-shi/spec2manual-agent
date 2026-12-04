"""Configuration layering, validation and provider selection.

Precedence (low -> high):
    built-in defaults -> user config -> project spec2manual.yaml -> --config -> env -> CLI overrides
All relative paths are resolved against the directory owning the effective config.
"""

from __future__ import annotations

import os
import re
from pathlib import Path
from typing import Any, Literal

import yaml
from dotenv import load_dotenv
from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    PrivateAttr,
    ValidationError,
    field_validator,
    model_validator,
)

from spec2manual.errors import ConfigError
from spec2manual.paths import app_home, user_config_path
from spec2manual.utils import deep_merge, redact

STAGES = ("planning", "extraction", "writing", "vision")


class ProviderConfig(BaseModel):
    model_config = ConfigDict(extra="ignore")

    type: str = "openai_compatible"
    label: str = ""
    protocol: Literal["chat", "responses", "anthropic", "gemini"] = "chat"
    base_url: str = ""
    api_key: str = Field(default="", repr=False)
    api_keys: list[str] = Field(default_factory=list, repr=False)
    api_key_env: str = "SPEC2MANUAL_API_KEY"
    model: str = ""
    models: list[str] = Field(default_factory=list)
    supports_vision: bool = False
    temperature: float = 0.2
    max_tokens: int = 4096
    timeout_s: float = 120.0
    max_attempts: int = 2
    extra_headers: dict[str, str] = Field(default_factory=dict)
    # Local runtimes occasionally reject response_format=json_object.
    supports_json_mode: bool = True

    @model_validator(mode="after")
    def _fill_local_defaults(self) -> ProviderConfig:
        kind = self.type.lower()
        if self.protocol == "anthropic":
            self.base_url = self.base_url or "https://api.anthropic.com"
            self.model = self.model or "claude-3-5-sonnet-20241022"
        elif self.protocol == "gemini":
            self.base_url = self.base_url or "https://generativelanguage.googleapis.com"
            self.model = self.model or "gemini-1.5-flash"
        elif kind == "ollama":
            self.base_url = self.base_url or "http://127.0.0.1:11434/v1"
            self.model = self.model or "qwen2.5:7b"
        elif kind == "lmstudio":
            self.base_url = self.base_url or "http://127.0.0.1:1234/v1"
            self.model = self.model or "local-model"
        elif kind == "vllm":
            self.base_url = self.base_url or "http://127.0.0.1:8000/v1"
            self.model = self.model or "local-model"
        elif kind == "cloud":
            self.base_url = self.base_url or "https://api.openai.com/v1"
            self.model = self.model or "gpt-4o-mini"
        self.base_url = self.base_url.rstrip("/")
        if not self.models and self.model:
            self.models = [self.model]
        return self

    @property
    def kind(self) -> str:
        kind = self.type.lower()
        if kind in {"openai", "openai-compatible", "custom"}:
            return "openai_compatible"
        return kind

    @property
    def is_local(self) -> bool:
        return self.kind in {"ollama", "lmstudio", "vllm"} or any(
            host in self.base_url for host in ("127.0.0.1", "localhost", "0.0.0.0")
        )

    def resolve_api_keys(self) -> list[str]:
        keys: list[str] = []
        if self.api_key:
            keys.append(self.api_key)
        keys.extend(key for key in self.api_keys if key)
        if self.api_key_env:
            key = os.environ.get(self.api_key_env, "")
            if key:
                keys.append(key)
        multi = os.environ.get("SPEC2MANUAL_API_KEYS", "")
        keys.extend(key.strip() for key in multi.split(",") if key.strip())
        return list(dict.fromkeys(keys))

    def resolve_api_key(self) -> str:
        keys = self.resolve_api_keys()
        return keys[0] if keys else ""

    def availability_error(self) -> str | None:
        if self.kind == "heuristic":
            return None
        if not self.base_url:
            return "未配置 base_url"
        if not self.model:
            return "未配置模型名称"
        if not self.is_local and not self.resolve_api_keys():
            return f"缺少 API Key（环境变量 {self.api_key_env} 或 SPEC2MANUAL_API_KEYS）"
        return None

    def public_dict(self) -> dict[str, Any]:
        data = self.model_dump()
        data = redact(data)
        data["api_key"] = "***" if self.api_key else ""
        data["api_keys"] = ["***" for _ in self.api_keys]
        data["available"] = self.availability_error() is None
        return data


class LlmRetryConfig(BaseModel):
    model_config = ConfigDict(extra="ignore")
    max_attempts: int = 2
    base_delay_s: float = 1.2
    structured_attempts: int = 2
    timeout_s: float | None = None


class ContextCharsConfig(BaseModel):
    model_config = ConfigDict(extra="ignore")
    prd: int = 14000
    source: int = 10000
    steps: int = 5000
    manual: int = 9000


class LlmConfig(BaseModel):
    model_config = ConfigDict(extra="ignore")

    default_provider: str = "cloud"
    fallback_provider: str = "offline"
    offline_mode: bool = False
    providers: dict[str, ProviderConfig] = Field(
        default_factory=lambda: {
            "cloud": ProviderConfig(
                type="cloud",
                model="gpt-4o-mini",
                supports_vision=True,
                api_key_env="SPEC2MANUAL_API_KEY",
            ),
            "local": ProviderConfig(type="ollama", model="qwen2.5:7b"),
            "vision": ProviderConfig(
                type="cloud",
                model="gpt-4o-mini",
                supports_vision=True,
                api_key_env="SPEC2MANUAL_API_KEY",
            ),
        }
    )
    stages: dict[str, str] = Field(
        default_factory=lambda: {
            "planning": "cloud",
            "extraction": "cloud",
            "writing": "cloud",
            "vision": "vision",
        }
    )
    retry: LlmRetryConfig = Field(default_factory=LlmRetryConfig)
    context_chars: ContextCharsConfig = Field(default_factory=ContextCharsConfig)

    @field_validator("stages")
    @classmethod
    def _valid_stage_names(cls, value: dict[str, str]) -> dict[str, str]:
        unknown = set(value) - set(STAGES)
        if unknown:
            raise ValueError(f"未知 llm.stages 阶段：{sorted(unknown)}；支持 {list(STAGES)}")
        for stage, provider in value.items():
            if not provider:
                raise ValueError(f"llm.stages.{stage} 不能为空")
        return value

    def provider_for(self, stage: str) -> tuple[str, ProviderConfig]:
        name = self.stages.get(stage) or self.default_provider
        provider = self.providers.get(name)
        if provider is None:
            raise ConfigError(
                f"LLM 阶段 {stage!r} 引用了不存在的 provider {name!r}",
                hint=f"请在 llm.providers 中定义 {name!r}。",
            )
        return name, provider


class ScreenshotNativeConfig(BaseModel):
    model_config = ConfigDict(extra="ignore")
    font_path: str = ""
    background: str = "#FFFFFF"
    dpi_aware: bool = True


class AnnotationStyleConfig(BaseModel):
    model_config = ConfigDict(extra="ignore")
    step_color: str = "#FF3B30"
    rect_color: str = "#FF3B30"
    text_color: str = "#FFFFFF"
    text_bg: str = "#0B1220D9"
    font_size: int = 22
    step_size: int = 34
    stroke_width: int = 4
    margin: int = 10


class ScreenshotConfig(BaseModel):
    model_config = ConfigDict(extra="ignore")
    native: ScreenshotNativeConfig = Field(default_factory=ScreenshotNativeConfig)
    style: AnnotationStyleConfig = Field(default_factory=AnnotationStyleConfig)
    max_annotations: int = 200
    save_to_run: bool = True


class DatabaseConfig(BaseModel):
    model_config = ConfigDict(extra="ignore")

    enabled: bool = True
    dsn: str = ""
    environment: str = "test"
    allow_writes: bool = False
    require_confirmation: bool = True
    confirmed_test_database: bool = False
    allowed_hosts: list[str] = Field(default_factory=lambda: ["127.0.0.1", "localhost"])
    allowed_databases: list[str] = Field(
        default_factory=lambda: ["test_*", "*_test", "*_demo", "demo_*", "qa_*", "*_qa"]
    )
    allowed_sqlite_roots: list[str] = Field(default_factory=lambda: ["."])
    allowed_redis_db_indices: list[str] = Field(default_factory=lambda: ["0", "1", "2", "3", "4", "5", "6", "7", "8", "9"])
    seed_plan: str = ""
    snapshot_mode: Literal["auto", "snapshot", "journal", "none"] = "auto"
    snapshot_dir: str = ""
    max_rows: int = 1000
    query_timeout_s: int = 10
    cleanup_on_finish: bool = True
    retain_session_on_failure: bool = True
    session_store: str = ""
    echo_sql: bool = False
    connect_timeout_s: int = 10

    def resolved_dsn(self, base_dir: Path) -> str:
        if not self.dsn:
            return ""
        prefix = "sqlite:///"
        if self.dsn.startswith(prefix):
            raw = self.dsn[len(prefix) :]
            if raw == ":memory:":
                return self.dsn
            path = Path(raw)
            if not path.is_absolute():
                path = (base_dir / path).resolve()
            return prefix + path.as_posix()
        return self.dsn


class TargetConfig(BaseModel):
    model_config = ConfigDict(extra="ignore")

    name: str = "target-app"
    type: Literal["web", "desktop", "existing"] = "web"
    source_dir: str = ""
    cwd: str = "."
    start_command: str = ""
    program: str = ""
    program_args: list[str] = Field(default_factory=list)
    health_path: str = "/health"
    base_url: str = ""
    startup_timeout_s: float = 45.0
    shutdown_timeout_s: float = 8.0
    env: dict[str, str] = Field(default_factory=dict)
    log_file: str = "app.log"
    attach_to_existing: bool = False


class ProjectConfig(BaseModel):
    model_config = ConfigDict(extra="ignore")
    name: str = ""
    prd: str = ""
    source_dir: str = ""
    operation_path: str = ""
    seed_plan: str = ""
    description: str = ""


class AutomationConfig(BaseModel):
    model_config = ConfigDict(extra="ignore")

    headless: bool = True
    browser_channel: str = ""
    auto_install_browser: bool = True
    viewport_width: int = 1440
    viewport_height: int = 900
    device_scale_factor: float = 1.0
    locale: str = "zh-CN"
    navigation_timeout_ms: int = 20000
    action_timeout_ms: int = 10000
    step_retries: int = 1
    continue_on_error: bool = True
    screenshot_after_each_step: bool = True
    full_page_screenshot: bool = False
    vision_verify: bool = False
    manual_takeover: bool = False
    slow_mo_ms: int = 0
    user_agent: str = ""


class WorkflowConfig(BaseModel):
    model_config = ConfigDict(extra="ignore")

    runs_dir: str = "runs"
    max_stage_attempts: int = 1
    fail_fast: bool = True
    cleanup_on_finish: bool = True
    keep_workspace: bool = True
    skip_stages: list[str] = Field(default_factory=list)
    force_stages: list[str] = Field(default_factory=list)
    seed: int = 20261204


class OutputConfig(BaseModel):
    model_config = ConfigDict(extra="ignore")
    dir_name: str = "output"
    user_manual_name: str = "用户操作手册"
    training_manual_name: str = "培训手册"
    formats: list[Literal["md", "docx"]] = Field(default_factory=lambda: ["md", "docx"])
    docx_author: str = "Spec2Manual Agent"
    docx_company: str = "Spec2Manual"
    primary_color: str = "1F4E79"
    include_screenshots: bool = True


class AppConfig(BaseModel):
    model_config = ConfigDict(extra="ignore")

    version: int = 1
    project: ProjectConfig = Field(default_factory=ProjectConfig)
    target: TargetConfig = Field(default_factory=TargetConfig)
    database: DatabaseConfig = Field(default_factory=DatabaseConfig)
    llm: LlmConfig = Field(default_factory=LlmConfig)
    screenshot: ScreenshotConfig = Field(default_factory=ScreenshotConfig)
    automation: AutomationConfig = Field(default_factory=AutomationConfig)
    workflow: WorkflowConfig = Field(default_factory=WorkflowConfig)
    output: OutputConfig = Field(default_factory=OutputConfig)

    _base_dir: Path = PrivateAttr(default_factory=Path.cwd)

    def set_base_dir(self, path: Path) -> AppConfig:
        self._base_dir = path.resolve()
        return self

    @property
    def base_dir(self) -> Path:
        return self._base_dir

    def resolve_path(self, value: str | Path, *, base: Path | None = None) -> Path:
        if not value:
            return Path("")
        path = Path(value).expanduser()
        if path.is_absolute():
            return path.resolve()
        return ((base or self._base_dir) / path).resolve()

    @property
    def project_name(self) -> str:
        return self.project.name or self.target.name or self.base_dir.name

    @property
    def source_dir(self) -> Path | None:
        raw = self.project.source_dir or self.target.source_dir
        return self.resolve_path(raw) if raw else None

    @property
    def prd_path(self) -> Path | None:
        return self.resolve_path(self.project.prd) if self.project.prd else None

    @property
    def operation_path(self) -> Path | None:
        raw = self.project.operation_path
        return self.resolve_path(raw) if raw else None

    @property
    def seed_plan_path(self) -> Path | None:
        raw = self.project.seed_plan or self.database.seed_plan
        return self.resolve_path(raw) if raw else None

    def public_dict(self) -> dict[str, Any]:
        data = self.model_dump()
        data = redact(data)
        if data.get("database", {}).get("dsn"):
            try:
                from spec2manual.tools.db.sandbox import mask_dsn

                data["database"]["dsn"] = mask_dsn(data["database"]["dsn"])
            except Exception:
                pass
        for name, provider in self.llm.providers.items():
            data["llm"]["providers"][name] = provider.public_dict()
        return data


# --------------------------------------------------------------------------- env / yaml
_ENV_PATTERN = re.compile(r"\$\{([A-Za-z_][A-Za-z0-9_]*)(?::-([^}]*))?\}")


def expand_env(value: Any) -> Any:
    if isinstance(value, dict):
        return {k: expand_env(v) for k, v in value.items()}
    if isinstance(value, list):
        return [expand_env(v) for v in value]
    if isinstance(value, str):
        def _sub(match: re.Match[str]) -> str:
            return os.environ.get(match.group(1), match.group(2) or "")
        return _ENV_PATTERN.sub(_sub, value)
    return value


def _read_yaml(path: Path) -> dict[str, Any]:
    try:
        data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    except FileNotFoundError:
        return {}
    except yaml.YAMLError as exc:
        raise ConfigError(f"配置文件 {path} 不是合法 YAML：{exc}") from exc
    if not isinstance(data, dict):
        raise ConfigError(f"配置文件 {path} 顶层必须是对象（mapping）。")
    return data


def _apply_env_overrides(raw: dict[str, Any]) -> dict[str, Any]:
    """Allow friendly env-only setup without hand-editing YAML."""
    llm = raw.setdefault("llm", {})
    providers = llm.setdefault("providers", {})
    cloud = providers.setdefault("cloud", {})
    local = providers.setdefault("local", {})

    if base := os.environ.get("SPEC2MANUAL_BASE_URL"):
        cloud["base_url"] = base
    if model := os.environ.get("SPEC2MANUAL_MODEL"):
        cloud["model"] = model
    if api_key := os.environ.get("SPEC2MANUAL_API_KEY"):
        cloud["api_key"] = api_key
    if local_base := os.environ.get("SPEC2MANUAL_LOCAL_BASE_URL"):
        local["base_url"] = local_base
    if local_model := os.environ.get("SPEC2MANUAL_LOCAL_MODEL"):
        local["model"] = local_model
    if os.environ.get("SPEC2MANUAL_OFFLINE", "").lower() in {"1", "true", "yes"}:
        llm["offline_mode"] = True
    if provider := os.environ.get("SPEC2MANUAL_PROVIDER"):
        llm["default_provider"] = provider
        for stage in STAGES:
            llm.setdefault("stages", {})[stage] = provider
    return raw


def load_config(
    config_path: str | Path | None = None,
    *,
    project_dir: str | Path | None = None,
    overrides: dict[str, Any] | None = None,
    load_dotenv_file: bool = True,
    base_dir_override: str | Path | None = None,
) -> AppConfig:
    project_dir = Path(project_dir or Path.cwd()).resolve()
    if load_dotenv_file:
        dotenv_candidates = [project_dir / ".env", app_home() / ".env"]
        if config_path:
            raw_explicit = Path(config_path).expanduser()
            if not raw_explicit.is_absolute():
                raw_explicit = (project_dir / raw_explicit).resolve()
            dotenv_candidates.append(raw_explicit.parent / ".env")
        for candidate in dict.fromkeys(dotenv_candidates):
            if candidate.exists():
                load_dotenv(candidate, override=False)

    # Start from the full default model so a partial provider override (for
    # example only llm.providers.cloud.model) keeps default base_url/stages.
    merged: dict[str, Any] = AppConfig().model_dump()
    effective_base = project_dir

    user_path = user_config_path()
    if user_path.exists():
        merged = deep_merge(merged, expand_env(_read_yaml(user_path)))

    for candidate in (project_dir / "spec2manual.yaml", project_dir / "spec2manual.yml"):
        if candidate.exists():
            merged = deep_merge(merged, expand_env(_read_yaml(candidate)))
            effective_base = candidate.parent.resolve()
            break

    if config_path:
        explicit = Path(config_path).expanduser()
        if not explicit.is_absolute():
            explicit = (project_dir / explicit).resolve()
        if not explicit.exists():
            raise ConfigError(f"配置文件不存在：{explicit}")
        merged = deep_merge(merged, expand_env(_read_yaml(explicit)))
        effective_base = explicit.parent.resolve()

    merged = _apply_env_overrides(merged)
    if overrides:
        merged = deep_merge(merged, expand_env(overrides))

    if base_dir_override:
        effective_base = Path(base_dir_override).expanduser().resolve()

    try:
        config = AppConfig.model_validate(merged)
    except ValidationError as exc:
        raise ConfigError(f"配置校验失败：\n{exc}") from exc

    config.set_base_dir(effective_base)
    _normalize_paths(config)
    return config


def _normalize_paths(config: AppConfig) -> None:
    # Keep relative strings intact but ensure base dir exists for nicer errors.
    if not config.base_dir.exists():
        raise ConfigError(f"配置基准目录不存在：{config.base_dir}")
    if config.database.allowed_sqlite_roots:
        config.database.allowed_sqlite_roots = [
            str(config.resolve_path(root)) for root in config.database.allowed_sqlite_roots
        ]


def save_config(config: AppConfig, path: Path, *, include_secrets: bool = False) -> None:
    data = config.model_dump()
    if not include_secrets:
        for provider in data.get("llm", {}).get("providers", {}).values():
            provider.pop("api_key", None)
            provider["api_key"] = ""
            provider.pop("api_keys", None)
            provider["api_keys"] = []
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        yaml.safe_dump(data, allow_unicode=True, sort_keys=False, default_flow_style=False),
        encoding="utf-8",
    )


def provider_status(config: AppConfig) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for name, provider in config.llm.providers.items():
        rows.append(
            {
                "name": name,
                "kind": provider.kind,
                "base_url": provider.base_url,
                "model": provider.model,
                "vision": provider.supports_vision,
                "available": provider.availability_error() is None,
                "issue": provider.availability_error() or "",
            }
        )
    return rows


def build_demo_config(
    *,
    workspace: Path,
    prd: Path,
    runs_dir: Path,
    offline: bool = True,
) -> AppConfig:
    """A fully self-contained demo config that needs no API key or external DB."""
    config = AppConfig(
        project=ProjectConfig(
            name="云舟任务台（内置 Demo）",
            prd=str(prd),
            source_dir=str(workspace),
            operation_path=str(workspace / "operation_path.yaml"),
            seed_plan=str(workspace / "seed_rules.yaml"),
            description="微型项目管理系统，用于演示登录、建任务、筛选与完成任务闭环。",
        ),
        target=TargetConfig(
            name="云舟任务台",
            type="web",
            source_dir=str(workspace),
            cwd=str(workspace),
            start_command="{python} app.py --port {port} --db data/app.db",
            health_path="/health",
            base_url="http://127.0.0.1:{port}",
            startup_timeout_s=40,
            env={"PYTHONUTF8": "1", "PYTHONIOENCODING": "utf-8"},
        ),
        database=DatabaseConfig(
            enabled=True,
            dsn="sqlite:///" + (workspace / "data" / "app.db").as_posix(),
            environment="test",
            allow_writes=True,
            require_confirmation=False,
            confirmed_test_database=True,
            allowed_sqlite_roots=[str(workspace)],
            seed_plan=str(workspace / "seed_rules.yaml"),
            snapshot_mode="snapshot",
            cleanup_on_finish=True,
        ),
        llm=LlmConfig(offline_mode=offline),
        screenshot=ScreenshotConfig(),
        automation=AutomationConfig(headless=True, step_retries=1, continue_on_error=True),
        workflow=WorkflowConfig(
            runs_dir=str(runs_dir),
            cleanup_on_finish=True,
            seed=20261204,
        ),
        output=OutputConfig(include_screenshots=True),
    )
    config.set_base_dir(workspace)
    config.database.allowed_sqlite_roots = [str(workspace)]
    return config
