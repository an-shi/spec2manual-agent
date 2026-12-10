"""Modern local web desktop UI rendered by pywebview/WebView2.

The Python workflow remains the source of truth; HTML/CSS/JS only provides the
desktop shell. This gives Electron-like visual quality without shipping a second
Chromium runtime on Windows.
"""

from __future__ import annotations

import logging
import os
import shutil
import subprocess
import sys
import threading
import time
from collections import deque
from datetime import datetime
from pathlib import Path
from typing import Any

from spec2manual.bundle import create_delivery_zip
from spec2manual.config import AppConfig, LlmConfig, ProviderConfig, load_config, save_config
from spec2manual.gui.chat import (
    fallback_decision,
    intake_with_llm,
    resolve_workspace_file,
    workspace_snapshot,
)
from spec2manual.gui.projects import ProjectStore
from spec2manual.gui.sessions import ChatMessage, SessionRecord, SessionStore
from spec2manual.llm.openai_compat import OpenAICompatProvider
from spec2manual.llm.router import LlmService, provider_reachable
from spec2manual.paths import app_home, resource_path, user_config_path
from spec2manual.utils import ensure_dir, utc_now_iso
from spec2manual.workflow.control import RunControl
from spec2manual.workflow.engine import RunEngine
from spec2manual.workflow.models import StageOptions

LOG = logging.getLogger("spec2manual.gui.web")


def _append_env(path: Path, key: str, value: str) -> None:
    ensure_dir(path.parent)
    lines = []
    if path.exists():
        lines = [
            line for line in path.read_text(encoding="utf-8").splitlines()
            if not line.strip().startswith(f"{key}=")
        ]
    lines.append(f"{key}={value}")
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")


def _provider_from_payload(payload: dict[str, Any]) -> ProviderConfig | None:
    kind = str(payload.get("provider", "cloud")).strip() or "cloud"
    if kind == "offline":
        return None
    models = [
        item.strip()
        for item in str(payload.get("models", "")).replace("\n", ",").split(",")
        if item.strip()
    ]
    default_model = str(payload.get("model", "")).strip() or (models[0] if models else "")
    if not models and default_model:
        models = [default_model]
    headers: dict[str, str] = {}
    for part in str(payload.get("headers", "")).split(","):
        if ":" in part:
            key, value = part.split(":", 1)
            if key.strip():
                headers[key.strip()] = value.strip()
    extra_keys = [
        item.strip()
        for item in str(payload.get("api_keys_extra", "")).split(",")
        if item.strip()
    ]
    return ProviderConfig(
        type=kind,
        label=str(payload.get("label", "")).strip(),
        protocol=str(payload.get("protocol", "chat")).strip() or "chat",
        base_url=str(payload.get("base_url", "")).strip(),
        model=default_model,
        models=models,
        api_key=str(payload.get("api_key", "")).strip(),
        api_keys=extra_keys,
        supports_vision=bool(payload.get("vision")),
        supports_json_mode=bool(payload.get("json_mode", True)),
        extra_headers=headers,
    )


class DesktopApi:
    def __init__(self, config_path: str | None = None) -> None:
        self._config_path = config_path
        self._config = self._load_config()
        self._store = SessionStore()
        self._projects = ProjectStore()
        self._sync_projects()
        self._window: Any = None
        self._run_thread: threading.Thread | None = None
        self._run_lock = threading.Lock()
        self._run_logs: deque[str] = deque(maxlen=800)
        self._snapshot: dict[str, Any] = {"running": False, "status": "idle", "paused": False}
        self._control: RunControl | None = None
        self._log_handler: logging.Handler | None = None
        self._current_session: SessionRecord | None = None

    def _load_config(self) -> AppConfig:
        try:
            return load_config(self._config_path, project_dir=app_home())
        except Exception:
            return AppConfig().set_base_dir(app_home())

    def _ai_ready(self) -> bool:
        if self._config.llm.offline_mode:
            return False
        try:
            _, provider = self._config.llm.provider_for("planning")
            return provider_reachable(provider)
        except Exception:
            return False

    def _ai_detail(self) -> dict[str, Any]:
        if self._config.llm.offline_mode:
            return {"ready": False, "message": "离线模式"}
        try:
            name, provider = self._config.llm.provider_for("planning")
            issue = provider.availability_error()
            if issue:
                return {"ready": False, "message": issue, "provider": name}
            ready = provider_reachable(provider)
            return {
                "ready": ready,
                "message": "模型可用" if ready else "本地模型服务不可连接",
                "provider": name,
                "model": provider.model,
                "protocol": provider.protocol,
                "base_url": provider.base_url,
            }
        except Exception as exc:
            return {"ready": False, "message": str(exc)}

    def _provider_summary(self) -> dict[str, Any]:
        try:
            _, provider = self._config.llm.provider_for("planning")
        except Exception:
            provider = ProviderConfig(type="cloud")
        return {
            "provider": provider.type if not self._config.llm.offline_mode else "offline",
            "protocol": provider.protocol,
            "label": provider.label or "默认连接",
            "base_url": provider.base_url,
            "model": provider.model,
            "models": provider.models or ([provider.model] if provider.model else []),
            "vision": provider.supports_vision,
            "json_mode": provider.supports_json_mode,
            "headers": ", ".join(f"{k}: {v}" for k, v in provider.extra_headers.items()),
            "runs_dir": str(self._config.resolve_path(self._config.workflow.runs_dir)),
            "headless": self._config.automation.headless,
            "browser_channel": self._config.automation.browser_channel,
            "dsn": self._config.database.dsn,
            "environment": self._config.database.environment,
            "allow_writes": self._config.database.allow_writes,
        }

    # ------------------------------------------------------------------ bootstrap
    def _sync_projects(self) -> None:
        self._projects.ensure_for_sessions(self._store.list())

    def _session_payload(self) -> list[dict[str, Any]]:
        sessions = []
        for session in self._store.list():
            data = session.model_dump()
            data["mode_label"] = session.mode_label
            sessions.append(data)
        return sessions

    def _project_payload(self) -> list[dict[str, Any]]:
        sessions = self._store.list()
        counts: dict[str, int] = {}
        latest: dict[str, str] = {}
        for session in sessions:
            counts[session.project] = counts.get(session.project, 0) + 1
            if session.updated_at > latest.get(session.project, ""):
                latest[session.project] = session.updated_at
        payload = []
        for project in self._projects.list():
            data = project.model_dump()
            data["session_count"] = counts.get(project.name, 0)
            data["last_updated"] = latest.get(project.name, project.updated_at)
            payload.append(data)
        return payload

    def get_initial_state(self) -> dict[str, Any]:
        self._sync_projects()
        return {
            "sessions": self._session_payload(),
            "projects": self._project_payload(),
            "config": self._provider_summary(),
            "ai": self._ai_detail(),
            "run": self._run_snapshot(),
            "home": str(app_home()),
        }

    # ------------------------------------------------------------------ chat
    def create_session(self, project_name: str) -> dict[str, Any]:
        project = self._projects.get(project_name)
        if project is None:
            return {"ok": False, "error": f"项目不存在：{project_name}"}
        session = SessionRecord(
            project=project.name,
            name=f"新会话 · {datetime.now().strftime('%m-%d %H:%M')}",
            source_dir=project.path,
        )
        session = self._store.upsert(session)
        self._projects.touch(project.name)
        return {
            "ok": True,
            "session": {**session.model_dump(), "mode_label": session.mode_label},
            "projects": self._project_payload(),
            "run": self._run_snapshot(),
        }

    def get_session_chat(self, session_id: str) -> dict[str, Any]:
        session = self._store.get(session_id)
        if session is None:
            return {"ok": False, "error": "会话不存在"}
        return {
            "ok": True,
            "session": {**session.model_dump(), "mode_label": session.mode_label},
            "run": self._run_snapshot(),
        }

    def _append_message(self, session: SessionRecord, content: str, kind: str = "message") -> None:
        session.messages.append(ChatMessage(role="assistant", content=content, kind=kind))
        self._store.upsert(session)

    @staticmethod
    def _suggest_session_name(text: str) -> str:
        first = next((line.strip() for line in text.splitlines() if line.strip()), "")
        first = " ".join(first.split())
        return (first[:28] + "…") if len(first) > 28 else (first or "新会话")

    def _chat_workspace(self, session: SessionRecord) -> Path | None:
        project = self._projects.get(session.project)
        raw = (project.path if project else "") or session.source_dir
        if not raw:
            return None
        workspace = Path(raw).expanduser()
        return workspace.resolve() if workspace.is_dir() else None

    def _chat_decision(self, session: SessionRecord, workspace: Path, text: str):
        snapshot = workspace_snapshot(workspace)
        service = LlmService(self._config)
        try:
            decision = intake_with_llm(
                service,
                workspace=workspace,
                snapshot=snapshot,
                history=session.messages[:-1],
                user_message=text,
                session_context={
                    "prd": session.prd,
                    "source_dir": session.source_dir,
                    "url": session.url,
                    "start_command": session.target_start_command,
                    "program": session.program,
                    "database_dsn": session.database_dsn,
                    "database_environment": session.database_environment,
                    "allow_writes": session.database_allow_writes,
                },
            )
        finally:
            service.close()
        if decision is not None:
            return decision, snapshot
        fallback = fallback_decision(workspace, text, snapshot)
        if fallback.action == "start":
            fallback.action = "ask"
            fallback.message = (
                "模型暂时没有返回可用的规划结果，我不会在模型未确认时直接开始任务。"
                "请检查「设置」中的模型连接后重试。"
            )
        return fallback, snapshot

    def _apply_chat_fields(self, session: SessionRecord, decision: Any, workspace: Path) -> None:
        if decision.url.strip():
            session.url = decision.url.strip()
            session.target_health_path = decision.health_path.strip() or "/"
        if decision.start_command.strip():
            session.target_start_command = decision.start_command.strip()
        if decision.program.strip():
            session.program = decision.program.strip()
        if decision.health_path.strip():
            session.target_health_path = decision.health_path.strip()
        if decision.target_cwd.strip():
            target = Path(decision.target_cwd).expanduser()
            if not target.is_absolute():
                target = workspace / target
            if target.is_dir():
                session.target_cwd = str(target.resolve())
        if decision.database_dsn.strip():
            session.database_dsn = decision.database_dsn.strip()
        if decision.database_environment.strip().lower() in {"test", "testing", "qa", "ci"}:
            session.database_environment = decision.database_environment.strip().lower()
        if decision.allow_writes is not None:
            session.database_allow_writes = bool(decision.allow_writes)
        if decision.operation_path.strip():
            resolved = resolve_workspace_file(workspace, decision.operation_path)
            if resolved:
                session.operation_path = str(resolved)
        if decision.seed_plan.strip():
            resolved = resolve_workspace_file(workspace, decision.seed_plan)
            if resolved:
                session.seed_plan = str(resolved)

    def send_message(self, session_id: str, content: str) -> dict[str, Any]:
        session = self._store.get(session_id)
        if session is None:
            return {"ok": False, "error": "会话不存在"}
        text = str(content or "").strip()
        if not text:
            return {"ok": False, "error": "消息不能为空"}
        if session.status == "running":
            auto_name = not session.name or session.name.startswith("新会话")
            if auto_name:
                session.name = self._suggest_session_name(text)
            session.messages.append(ChatMessage(role="user", content=text))
            self._store.upsert(session)
            self._append_message(
                session,
                "已记录这条补充要求。当前任务运行中不会自动改变已经规划好的步骤；"
                "你可以暂停后继续观察，或等本次完成后让我按新要求重新开始。",
            )
            return {
                "ok": True,
                "session": self.get_session_chat(session.id)["session"],
                "run": self._run_snapshot(),
            }
        auto_name = not session.name or session.name.startswith("新会话")
        if auto_name:
            session.name = self._suggest_session_name(text)
        session.messages.append(ChatMessage(role="user", content=text))
        self._store.upsert(session)

        if not self._ai_ready():
            self._append_message(
                session,
                "当前没有可用的规划模型。请先在「设置」中完成模型配置并测试连接，然后继续对话。",
                "error",
            )
            return {"ok": True, "session": self.get_session_chat(session.id)["session"], "run": self._run_snapshot()}

        workspace = self._chat_workspace(session)
        if workspace is None:
            self._append_message(
                session,
                "当前项目还没有绑定可用的文件夹。请先回到项目列表，点项目右侧的编辑按钮重新选择项目文件夹。",
                "error",
            )
            return {"ok": True, "session": self.get_session_chat(session.id)["session"], "run": self._run_snapshot()}

        started = time.monotonic()
        try:
            decision, snapshot = self._chat_decision(session, workspace, text)
        except Exception as exc:
            self._append_message(session, f"模型调用失败：{exc}", "error")
            return {"ok": True, "session": self.get_session_chat(session.id)["session"], "run": self._run_snapshot()}
        elapsed = time.monotonic() - started
        self._append_message(session, f"思考 {elapsed:.1f} 秒", "thinking")

        self._apply_chat_fields(session, decision, workspace)

        if decision.action == "start":
            if not decision.prd.strip():
                fallback = fallback_decision(workspace, text, snapshot)
                if fallback.action == "start" and fallback.prd.strip():
                    decision.prd = fallback.prd
            prd_path = None
            if decision.prd.strip():
                prd_path = resolve_workspace_file(workspace, decision.prd, snapshot)
            if decision.prd.strip() and prd_path is None:
                candidates = snapshot.get("prd_candidates") or []
                listing = "\n".join(f"- {item}" for item in candidates[:6])
                decision.action = "ask"
                decision.message = (
                    f"我没有找到需求文档 {decision.prd!r}。请确认路径后重试。"
                    + (f"\n\n工作区候选文档：\n{listing}" if listing else "")
                )
            else:
                session.source_dir = str(workspace)
                if decision.source_only:
                    session.prd = ""
                elif prd_path is not None:
                    session.prd = str(prd_path)
                if prd_path is not None and auto_name:
                    session.name = prd_path.stem
                self._append_message(session, decision.message or "开始解析工作区并生成手册。")
                self._store.upsert(session)
                result = self.run_session(session.id)
                fresh = self._store.get(session.id)
                if not result.get("ok"):
                    self._append_message(session, f"启动任务失败：{result.get('error', '未知错误')}", "error")
                    fresh = self._store.get(session.id)
                return {
                    "ok": True,
                    "started": bool(result.get("ok")),
                    "session": {**fresh.model_dump(), "mode_label": fresh.mode_label} if fresh else None,
                    "run": self._run_snapshot(),
                }

        self._append_message(session, decision.message or "请继续补充需求信息。")
        fresh = self._store.get(session.id)
        return {
            "ok": True,
            "session": {**fresh.model_dump(), "mode_label": fresh.mode_label} if fresh else None,
            "run": self._run_snapshot(),
        }

    def add_project(self, path: str) -> dict[str, Any]:
        try:
            project = self._projects.create_from_path(path)
        except Exception as exc:
            return {"ok": False, "error": str(exc)}
        return {
            "ok": True,
            "project": project.model_dump(),
            "projects": self._project_payload(),
            "sessions": self._session_payload(),
        }

    def rename_project(self, old_name: str, new_name: str) -> dict[str, Any]:
        try:
            project = self._projects.rename(old_name, new_name)
            self._store.rename_project(old_name, project.name)
        except Exception as exc:
            return {"ok": False, "error": str(exc)}
        return {
            "ok": True,
            "project": project.model_dump(),
            "projects": self._project_payload(),
            "sessions": self._session_payload(),
        }

    def delete_project(self, name: str) -> dict[str, Any]:
        if any(session.project == name for session in self._store.list()):
            return {"ok": False, "error": "项目下仍有会话，不能删除。"}
        self._projects.remove(name)
        return {"ok": True, "projects": self._project_payload()}

    def get_run_snapshot(self) -> dict[str, Any]:
        return self._run_snapshot()

    def _run_snapshot(self) -> dict[str, Any]:
        with self._run_lock:
            snapshot = dict(self._snapshot)
            snapshot["logs"] = list(self._run_logs)[-300:]
        return snapshot

    # ------------------------------------------------------------------ settings
    def save_settings(self, payload: dict[str, Any]) -> dict[str, Any]:
        provider = _provider_from_payload(payload)
        config = AppConfig()
        config.set_base_dir(app_home())
        if provider is None:
            config.llm.offline_mode = True
        else:
            config.llm = LlmConfig(
                default_provider="primary",
                offline_mode=False,
                providers={"primary": provider},
                stages={stage: "primary" for stage in ("planning", "extraction", "writing", "vision")},
            )
            primary = str(payload.get("api_key", "")).strip()
            extra = str(payload.get("api_keys_extra", "")).strip()
            if primary:
                _append_env(app_home() / ".env", "SPEC2MANUAL_API_KEY", primary)
                os.environ["SPEC2MANUAL_API_KEY"] = primary
            if extra:
                _append_env(app_home() / ".env", "SPEC2MANUAL_API_KEYS", extra)
                os.environ["SPEC2MANUAL_API_KEYS"] = extra
        config.workflow.runs_dir = str(payload.get("runs_dir", "runs")).strip() or "runs"
        config.automation.headless = bool(payload.get("headless", True))
        config.automation.browser_channel = str(payload.get("browser_channel", "")).strip()
        config.database.dsn = str(payload.get("dsn", "")).strip()
        config.database.environment = str(payload.get("environment", "test")).strip() or "test"
        config.database.allow_writes = bool(payload.get("allow_writes"))
        config.database.require_confirmation = False
        config.database.confirmed_test_database = True
        save_config(config, user_config_path())
        self._config = load_config(project_dir=app_home())
        ai = self._ai_detail()
        return {"ok": True, "ai": ai, "config": self._provider_summary()}

    def test_connection(self, payload: dict[str, Any]) -> dict[str, Any]:
        provider = _provider_from_payload(payload)
        if provider is None:
            return {"ok": False, "error": "离线模式不调用模型。"}
        try:
            result = LlmService(AppConfig()).test_provider(provider)
            return {"ok": True, **result}
        except Exception as exc:
            return {"ok": False, "error": str(exc)}

    def fetch_models(self, payload: dict[str, Any]) -> dict[str, Any]:
        provider = _provider_from_payload(payload)
        if provider is None:
            return {"ok": False, "error": "离线模式没有上游模型。"}
        try:
            client = OpenAICompatProvider("settings", provider)
            try:
                models = client.list_models()
            finally:
                client.close()
            return {"ok": True, "models": models}
        except Exception as exc:
            return {"ok": False, "error": str(exc)}

    # ------------------------------------------------------------------ sessions
    def save_session(self, payload: dict[str, Any]) -> dict[str, Any]:
        session_id = payload.get("id")
        session = self._store.get(session_id) if session_id else None
        if session is None:
            session = SessionRecord()
        if not str(payload.get("project", "")).strip() and session.project:
            payload = {**payload, "project": session.project}
        for field in (
            "name", "project", "prd", "source_dir", "url", "program", "operation_path",
            "seed_plan", "target_start_command", "target_cwd", "target_health_path",
            "database_dsn", "database_environment",
        ):
            setattr(session, field, str(payload.get(field, "")).strip())
        session.program_args = [item for item in str(payload.get("program_args", "")).split() if item]
        session.database_allow_writes = bool(payload.get("database_allow_writes"))
        session.project = session.project.strip() or "默认项目"
        self._projects.ensure(session.project, path=session.source_dir)
        self._projects.touch(session.project)
        session = self._store.upsert(session)
        return {
            "ok": True,
            "session": {**session.model_dump(), "mode_label": session.mode_label},
            "projects": self._project_payload(),
        }

    def delete_session(self, session_id: str) -> dict[str, Any]:
        self._store.delete(session_id)
        return {"ok": True, "projects": self._project_payload()}

    def choose_file(self, kind: str) -> str:
        try:
            import webview

            if kind == "dir":
                paths = self._window.create_file_dialog(webview.FOLDER_DIALOG)
            elif kind == "program":
                paths = self._window.create_file_dialog(
                    webview.OPEN_DIALOG, allow_multiple=False, file_types=("Executable (*.exe)", "All files (*.*)")
                )
            else:
                paths = self._window.create_file_dialog(
                    webview.OPEN_DIALOG, allow_multiple=False,
                    file_types=("Documents (*.md;*.txt;*.docx;*.pdf;*.yaml;*.yml)", "All files (*.*)"),
                )
            if not paths:
                return ""
            return str(paths[0]) if isinstance(paths, (list, tuple)) else str(paths)
        except Exception as exc:
            LOG.warning("file dialog failed: %s", exc)
            return ""

    def open_path(self, path: str) -> dict[str, Any]:
        if not path:
            return {"ok": False, "error": "路径为空"}
        target = Path(path)
        if not target.exists():
            return {"ok": False, "error": f"路径不存在：{target}"}
        try:
            if sys.platform == "win32":
                os.startfile(str(target))  # type: ignore[attr-defined]
            elif sys.platform == "darwin":
                subprocess.Popen(["open", str(target)])
            else:
                subprocess.Popen(["xdg-open", str(target)])
            return {"ok": True}
        except Exception as exc:
            return {"ok": False, "error": str(exc)}

    # ------------------------------------------------------------------ run
    def _config_for(self, session: SessionRecord) -> AppConfig:
        config = self._config.model_copy(deep=True)
        config.set_base_dir(app_home())
        config.project.name = session.project
        config.project.prd = session.prd
        config.project.source_dir = session.source_dir
        config.project.operation_path = session.operation_path
        config.project.seed_plan = session.seed_plan
        config.target.base_url = session.url
        config.target.start_command = session.target_start_command
        config.target.cwd = session.target_cwd or session.source_dir or "."
        config.target.health_path = session.target_health_path or ("/" if session.url else "/health")
        config.target.program = session.program
        config.target.program_args = session.program_args
        config.database.dsn = session.database_dsn or config.database.dsn
        config.database.environment = session.database_environment
        config.database.allow_writes = session.database_allow_writes
        config.database.require_confirmation = False
        config.database.confirmed_test_database = True
        config.workflow.runs_dir = str(self._config.resolve_path(self._config.workflow.runs_dir))
        return config

    def run_session(self, session_id: str) -> dict[str, Any]:
        session = self._store.get(session_id)
        if not session:
            return {"ok": False, "error": "会话不存在"}
        if not self._ai_ready():
            return {"ok": False, "ai_not_ready": True, "error": "AI 模型尚未配置或不可用。"}
        if not session.prd and not session.source_dir:
            return {"ok": False, "error": "至少需要 PRD 或源码目录之一。"}
        if session.prd and not Path(session.prd).exists():
            return {"ok": False, "error": f"PRD 不存在：{session.prd}"}
        if session.source_dir and not Path(session.source_dir).exists():
            return {"ok": False, "error": f"源码目录不存在：{session.source_dir}"}
        with self._run_lock:
            if self._snapshot.get("running"):
                return {"ok": False, "error": "已有任务正在运行。"}
            self._run_logs.clear()
            self._control = RunControl()
            self._snapshot = {
                "running": True,
                "status": "running",
                "paused": False,
                "stage": "准备启动",
                "session_id": session.id,
                "started_at": utc_now_iso(),
            }
        self._current_session = session
        session.status = "running"
        session.error = ""
        self._store.upsert(session)
        self._projects.touch(session.project)
        self._run_thread = threading.Thread(target=self._run_worker, args=(self._config_for(session), session), daemon=True)
        self._run_thread.start()
        return {"ok": True, "session_id": session.id}

    def _append_log(self, line: str) -> None:
        with self._run_lock:
            self._run_logs.append(line)

    def _run_worker(self, config: AppConfig, session: SessionRecord) -> None:
        handler = logging.Handler()
        handler.setFormatter(logging.Formatter("%(asctime)s  %(message)s", "%H:%M:%S"))
        handler.emit = lambda record: self._append_log(handler.format(record))  # type: ignore[method-assign]
        logging.getLogger("spec2manual").addHandler(handler)
        engine: RunEngine | None = None
        try:
            prd_path = Path(config.project.prd) if config.project.prd else None
            source_dir = Path(config.project.source_dir) if config.project.source_dir else None
            runs_dir = config.resolve_path(config.workflow.runs_dir)
            engine = RunEngine.create(
                config,
                prd_path=prd_path,
                source_dir=source_dir,
                options=StageOptions(cleanup=True, config_path=str(user_config_path())),
                runs_dir=runs_dir,
                progress=lambda stage, message, fields: (
                    self._append_log(f"[{stage}] {message}"),
                    self._set_snapshot(stage=message),
                ),
                control=self._control,
            )
            state = engine.execute()
            zip_path = create_delivery_zip(engine.run_dir)
            session.run_id = state.run_id
            session.run_dir = str(engine.run_dir)
            session.output_zip = str(zip_path)
            session.status = state.status
            session.error = "；".join(state.errors[:3])
            self._store.upsert(session)
            if state.status == "completed":
                self._append_message(
                    session,
                    f"手册编写完成，交付包已生成：\n{zip_path}",
                    "result",
                )
            else:
                detail = session.error or "请查看运行日志。"
                self._append_message(session, f"任务结束，状态：{state.status}。\n{detail}", "error")
            with self._run_lock:
                self._snapshot = {
                    "running": False,
                    "paused": False,
                    "status": state.status,
                    "stage": "完成",
                    "session_id": session.id,
                    "run_dir": str(engine.run_dir),
                    "zip_path": str(zip_path),
                    "error": session.error,
                    "finished_at": utc_now_iso(),
                }
            self._append_log(f"任务完成：{state.status}；交付包：{zip_path}")
        except Exception as exc:
            session.status = "failed"
            session.error = str(exc)
            if engine is not None:
                session.run_dir = str(engine.run_dir)
            self._store.upsert(session)
            self._append_message(session, f"任务失败：{exc}", "error")
            with self._run_lock:
                self._snapshot = {
                    "running": False,
                    "paused": False,
                    "status": "failed",
                    "stage": "失败",
                    "session_id": session.id,
                    "error": str(exc),
                    "run_dir": str(engine.run_dir) if engine else "",
                }
            self._append_log(f"任务失败：{exc}")
        finally:
            logging.getLogger("spec2manual").removeHandler(handler)

    def _set_snapshot(self, **updates: Any) -> None:
        with self._run_lock:
            self._snapshot.update(updates)

    def pause_run(self) -> dict[str, Any]:
        with self._run_lock:
            if not self._snapshot.get("running"):
                return {"ok": False, "error": "当前没有正在运行的任务。"}
            if self._control is not None:
                self._control.pause()
            self._snapshot["paused"] = True
            self._snapshot["stage"] = "已暂停（等待当前步骤）"
            snapshot = dict(self._snapshot)
        self._append_log("任务已暂停；当前步骤结束后不会再继续下一步。")
        return {"ok": True, "run": snapshot}

    def resume_run(self) -> dict[str, Any]:
        with self._run_lock:
            if not self._snapshot.get("running"):
                return {"ok": False, "error": "当前没有正在运行的任务。"}
            if self._control is not None:
                self._control.resume()
            self._snapshot["paused"] = False
            self._snapshot["stage"] = "继续执行"
            snapshot = dict(self._snapshot)
        self._append_log("任务继续执行。")
        return {"ok": True, "run": snapshot}

    def save_delivery(self, zip_path: str = "") -> dict[str, Any]:
        if not zip_path:
            with self._run_lock:
                zip_path = self._snapshot.get("zip_path", "")
        if not zip_path or not Path(zip_path).exists():
            return {"ok": False, "error": "没有可保存的交付包。"}
        try:
            import webview

            path = self._window.create_file_dialog(
                webview.SAVE_DIALOG,
                directory=str(Path(zip_path).parent),
                save_filename=Path(zip_path).name,
            )
            if not path:
                return {"ok": False, "cancelled": True, "path": zip_path}
            target = str(path[0]) if isinstance(path, (list, tuple)) else str(path)
            shutil.copy2(zip_path, target)
            return {"ok": True, "path": target}
        except Exception as exc:
            return {"ok": False, "error": str(exc)}


def launch(config_path: str | None = None, *, hide_console: bool = False) -> None:
    if hide_console:
        try:
            import ctypes

            hwnd = ctypes.windll.kernel32.GetConsoleWindow()
            if hwnd:
                ctypes.windll.user32.ShowWindow(hwnd, 0)
        except Exception:
            pass
    import webview

    index = resource_path("gui", "web", "index.html")
    if not index.exists():
        # Installed wheel/source fallback (src/spec2manual/gui/web).
        index = Path(__file__).resolve().parent / "web" / "index.html"
    api = DesktopApi(config_path)
    window = webview.create_window(
        "Spec2Manual Agent",
        url=str(index),
        js_api=api,
        width=1280,
        height=820,
        min_size=(1080, 700),
        background_color="#f3f6fb",
    )
    api._window = window

    def _on_closing() -> bool:
        if api._run_snapshot().get("running"):
            try:
                return bool(
                    window.create_confirmation_dialog(
                        "任务运行中",
                        "任务仍在后台运行。关闭窗口会终止当前任务，确定关闭？",
                    )
                )
            except Exception:
                return False
        return True

    try:
        window.events.closing += _on_closing
    except Exception:
        LOG.debug("当前 WebView 后端不支持 closing 事件")
    start_options: dict[str, Any] = {"debug": False}
    if sys.platform == "win32":
        start_options["gui"] = "edgechromium"
    webview.start(**start_options)
