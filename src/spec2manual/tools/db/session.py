"""Seed-session persistence and safe rollback."""

from __future__ import annotations

import sqlite3
from pathlib import Path

from spec2manual.tools.db.models import SeedSessionInfo
from spec2manual.tools.db.sandbox import DbTarget
from spec2manual.utils import atomic_write_json, ensure_dir, read_json, safe_filename, utc_now_iso


class SessionStore:
    def __init__(self, root: Path) -> None:
        self.root = root
        ensure_dir(root)

    def path(self, session_id: str) -> Path:
        return self.root / f"{safe_filename(session_id, max_length=100)}.json"

    def save(self, info: SeedSessionInfo) -> Path:
        path = self.path(info.session_id)
        atomic_write_json(path, info.model_dump())
        return path

    def load(self, session_id: str) -> SeedSessionInfo:
        path = self.path(session_id)
        if not path.exists():
            raise FileNotFoundError(f"造数会话不存在：{session_id}（{path}）")
        return SeedSessionInfo.model_validate(read_json(path))

    def list(self, limit: int = 20) -> list[SeedSessionInfo]:
        items: list[SeedSessionInfo] = []
        files = sorted(self.root.glob("*.json"), key=lambda p: p.stat().st_mtime, reverse=True)
        for path in files[:limit]:
            data = read_json(path)
            if not data:
                continue
            try:
                items.append(SeedSessionInfo.model_validate(data))
            except Exception:
                continue
        return items

    def new_id(self, prefix: str = "seed") -> str:
        import secrets

        stamp = utc_now_iso().replace(":", "").replace("-", "").replace("+", "_")
        return f"{prefix}_{stamp[:15]}_{secrets.token_hex(2)}"


def create_sqlite_snapshot(target: DbTarget, snapshot_dir: Path, session_id: str) -> Path | None:
    if not target.is_sqlite or not target.sqlite_path:
        return None
    if not target.sqlite_path.exists():
        return None
    ensure_dir(snapshot_dir)
    snapshot = snapshot_dir / f"{safe_filename(session_id, max_length=100)}.snapshot.db"
    source = sqlite3.connect(str(target.sqlite_path), timeout=10)
    dest = sqlite3.connect(str(snapshot))
    try:
        source.backup(dest)
    finally:
        dest.close()
        source.close()
    return snapshot


def restore_sqlite_snapshot(target: DbTarget, snapshot: Path) -> None:
    if not target.sqlite_path or not snapshot.exists():
        raise FileNotFoundError(f"快照文件不存在：{snapshot}")
    source = sqlite3.connect(str(snapshot))
    dest = sqlite3.connect(str(target.sqlite_path), timeout=15)
    try:
        source.backup(dest)
    finally:
        dest.close()
        source.close()


def finish_session(info: SeedSessionInfo, store: SessionStore) -> None:
    info.finished_at = utc_now_iso()
    store.save(info)


def mark_cleaned(info: SeedSessionInfo, store: SessionStore) -> None:
    info.cleaned_at = utc_now_iso()
    store.save(info)
