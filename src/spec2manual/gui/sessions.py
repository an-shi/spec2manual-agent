"""Persistent desktop sessions: one project can have many named sessions."""

from __future__ import annotations

import json
import uuid
from pathlib import Path

from pydantic import BaseModel, Field

from spec2manual.paths import app_home
from spec2manual.utils import atomic_write_json, ensure_dir, utc_now_iso


class ChatMessage(BaseModel):
    role: str = "assistant"
    content: str = ""
    kind: str = "message"
    created_at: str = Field(default_factory=utc_now_iso)


class SessionRecord(BaseModel):
    id: str = Field(default_factory=lambda: uuid.uuid4().hex[:12])
    name: str = "未命名会话"
    project: str = "未命名项目"
    prd: str = ""
    source_dir: str = ""
    url: str = ""
    program: str = ""
    program_args: list[str] = Field(default_factory=list)
    operation_path: str = ""
    seed_plan: str = ""
    target_start_command: str = ""
    target_cwd: str = ""
    target_health_path: str = ""
    database_dsn: str = ""
    database_environment: str = "test"
    database_allow_writes: bool = False
    run_id: str = ""
    run_dir: str = ""
    output_zip: str = ""
    status: str = "idle"
    error: str = ""
    messages: list[ChatMessage] = Field(default_factory=list)
    created_at: str = Field(default_factory=utc_now_iso)
    updated_at: str = Field(default_factory=utc_now_iso)

    @property
    def mode_label(self) -> str:
        if self.program:
            return "PRD + 桌面程序"
        if self.url:
            return "PRD + 网址"
        if self.prd and self.source_dir:
            return "PRD + 源码"
        if self.source_dir:
            return "仅源码（静态/自启动）"
        if self.prd:
            return "PRD + 已配置目标"
        return "未配置"

    def to_row(self) -> list[str]:
        return [
            self.project,
            self.name,
            self.mode_label,
            self.status,
            self.updated_at[:19].replace("T", " "),
        ]


class SessionStore:
    def __init__(self, path: Path | None = None) -> None:
        self.path = path or (app_home() / "desktop_sessions.json")
        ensure_dir(self.path.parent)

    def _load(self) -> list[SessionRecord]:
        if not self.path.exists():
            return []
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
            return [SessionRecord.model_validate(item) for item in data.get("sessions", [])]
        except Exception:
            return []

    def _save(self, sessions: list[SessionRecord]) -> None:
        atomic_write_json(
            self.path,
            {"version": 1, "sessions": [item.model_dump() for item in sessions]},
        )

    def list(self) -> list[SessionRecord]:
        return sorted(self._load(), key=lambda item: item.updated_at, reverse=True)

    def get(self, session_id: str) -> SessionRecord | None:
        return next((item for item in self._load() if item.id == session_id), None)

    def upsert(self, session: SessionRecord) -> SessionRecord:
        sessions = self._load()
        session.updated_at = utc_now_iso()
        for index, item in enumerate(sessions):
            if item.id == session.id:
                sessions[index] = session
                break
        else:
            sessions.append(session)
        self._save(sessions)
        return session

    def delete(self, session_id: str) -> None:
        self._save([item for item in self._load() if item.id != session_id])

    def rename_project(self, old_name: str, new_name: str) -> None:
        sessions = self._load()
        changed = False
        for session in sessions:
            if session.project == old_name:
                session.project = new_name
                session.updated_at = utc_now_iso()
                changed = True
        if changed:
            self._save(sessions)
