"""Persistent projects for the desktop workspace.

A project is a folder on disk. Sessions belong to a project; the project folder
is also offered as the default source directory when a new session is created.
"""

from __future__ import annotations

import json
import uuid
from pathlib import Path

from pydantic import BaseModel, Field

from spec2manual.paths import app_home
from spec2manual.utils import atomic_write_json, ensure_dir, utc_now_iso


class ProjectRecord(BaseModel):
    id: str = Field(default_factory=lambda: uuid.uuid4().hex[:12])
    name: str = "未命名项目"
    path: str = ""
    created_at: str = Field(default_factory=utc_now_iso)
    updated_at: str = Field(default_factory=utc_now_iso)

    def touch(self) -> None:
        self.updated_at = utc_now_iso()


class ProjectStore:
    def __init__(self, path: Path | None = None) -> None:
        self.path = path or (app_home() / "desktop_projects.json")
        ensure_dir(self.path.parent)

    def _load(self) -> list[ProjectRecord]:
        if not self.path.exists():
            return []
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
            return [ProjectRecord.model_validate(item) for item in data.get("projects", [])]
        except Exception:
            return []

    def _save(self, projects: list[ProjectRecord]) -> None:
        atomic_write_json(
            self.path,
            {"version": 1, "projects": [item.model_dump() for item in projects]},
        )

    def list(self) -> list[ProjectRecord]:
        return sorted(self._load(), key=lambda item: item.updated_at, reverse=True)

    def get(self, name: str) -> ProjectRecord | None:
        return next((item for item in self._load() if item.name == name), None)

    def get_by_path(self, path: str) -> ProjectRecord | None:
        target = str(Path(path).expanduser().resolve())
        return next((item for item in self._load() if item.path and item.path == target), None)

    def _unique_name(self, base: str, projects: list[ProjectRecord]) -> str:
        base = (base or "项目").strip() or "项目"
        existing = {item.name for item in projects}
        if base not in existing:
            return base
        index = 2
        while f"{base} ({index})" in existing:
            index += 1
        return f"{base} ({index})"

    def ensure(self, name: str, path: str = "") -> ProjectRecord:
        """Get a project by name, creating it when needed."""
        projects = self._load()
        project = next((item for item in projects if item.name == name), None)
        if project is not None:
            if path and not project.path:
                candidate = Path(path).expanduser()
                if candidate.is_dir():
                    project.path = str(candidate.resolve())
                    project.touch()
                    self._save(projects)
            return project
        resolved = ""
        if path:
            candidate = Path(path).expanduser()
            if candidate.is_dir():
                resolved = str(candidate.resolve())
        project = ProjectRecord(name=name, path=resolved)
        projects.append(project)
        self._save(projects)
        return project

    def create_from_path(self, path: str) -> ProjectRecord:
        target = Path(path).expanduser().resolve()
        if not target.is_dir():
            raise ValueError(f"项目文件夹不存在：{target}")
        existing = self.get_by_path(str(target))
        if existing is not None:
            self.touch(existing.name)
            return existing
        projects = self._load()
        name = self._unique_name(target.name or target.drive or "项目", projects)
        project = ProjectRecord(name=name, path=str(target))
        projects.append(project)
        self._save(projects)
        return project

    def rename(self, old_name: str, new_name: str) -> ProjectRecord:
        new_name = new_name.strip()
        if not new_name:
            raise ValueError("项目名称不能为空")
        projects = self._load()
        project = next((item for item in projects if item.name == old_name), None)
        if project is None:
            raise ValueError(f"项目不存在：{old_name}")
        if new_name != old_name and any(item.name == new_name for item in projects):
            raise ValueError(f"项目名称已存在：{new_name}")
        project.name = new_name
        project.touch()
        self._save(projects)
        return project

    def touch(self, name: str) -> None:
        projects = self._load()
        project = next((item for item in projects if item.name == name), None)
        if project is None:
            return
        project.touch()
        self._save(projects)

    def remove(self, name: str) -> None:
        self._save([item for item in self._load() if item.name != name])

    def ensure_for_sessions(self, sessions: list[object]) -> None:
        """Migrate sessions created before projects existed."""
        projects = self._load()
        by_name = {item.name: item for item in projects}
        changed = False
        for session in sessions:
            name = str(getattr(session, "project", "") or "").strip()
            if not name:
                continue
            source = str(getattr(session, "source_dir", "") or "").strip()
            path = ""
            if source:
                try:
                    candidate = Path(source).expanduser().resolve()
                    if candidate.is_dir():
                        path = str(candidate)
                except Exception:
                    path = ""
            existing = by_name.get(name)
            if existing is not None:
                if path and not existing.path:
                    existing.path = path
                    changed = True
                continue
            project = ProjectRecord(name=name, path=path)
            projects.append(project)
            by_name[name] = project
            changed = True
        if changed:
            self._save(projects)


__all__ = ["ProjectRecord", "ProjectStore"]
