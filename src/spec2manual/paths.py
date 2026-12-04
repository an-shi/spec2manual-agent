"""Application paths and resource lookup (PyInstaller friendly)."""

from __future__ import annotations

import os
import sys
import sysconfig
from dataclasses import dataclass
from pathlib import Path


def package_root() -> Path:
    if getattr(sys, "frozen", False):
        return Path(sys._MEIPASS)  # type: ignore[attr-defined]
    return Path(__file__).resolve().parent


def resource_path(*parts: str) -> Path:
    return package_root().joinpath(*parts)


def repo_root() -> Path:
    """Best-effort repository root, also works for an installed wheel."""
    candidate = Path(__file__).resolve().parents[2]
    if (candidate / "examples").exists() or (candidate / "pyproject.toml").exists():
        return candidate
    return Path.cwd()


def app_home() -> Path:
    override = os.environ.get("SPEC2MANUAL_HOME")
    if override:
        return Path(override).expanduser().resolve()
    if sys.platform == "win32":
        base = Path(os.environ.get("APPDATA", Path.home() / "AppData" / "Roaming"))
        return base / "Spec2Manual"
    if sys.platform == "darwin":
        return Path.home() / "Library" / "Application Support" / "Spec2Manual"
    return Path(os.environ.get("XDG_CONFIG_HOME", Path.home() / ".config")) / "spec2manual"


def cache_dir() -> Path:
    path = app_home() / "cache"
    path.mkdir(parents=True, exist_ok=True)
    return path


def user_config_path() -> Path:
    return app_home() / "config.yaml"


def demo_source_path() -> Path:
    """Locate the bundled demo project in dev and packaged modes."""
    candidates = [
        resource_path("examples", "demo-taskboard"),
        repo_root() / "examples" / "demo-taskboard",
        Path(sysconfig.get_path("data")) / "share" / "spec2manual" / "examples" / "demo-taskboard",
        Path(sys.prefix) / "share" / "spec2manual" / "examples" / "demo-taskboard",
    ]
    for candidate in candidates:
        if (candidate / "app.py").exists():
            return candidate
    raise FileNotFoundError(
        "找不到内置 Demo 项目 examples/demo-taskboard，安装包可能不完整。"
    )


def templates_path() -> Path:
    candidates = [resource_path("templates"), repo_root() / "src" / "spec2manual" / "templates"]
    for candidate in candidates:
        if candidate.exists():
            return candidate
    raise FileNotFoundError("找不到内置文档模板目录。")


@dataclass(frozen=True)
class ResolvedPaths:
    home: Path
    config: Path
    cwd: Path
    runs_dir: Path


def resolve_runs_dir(raw: str | Path | None, *, base: Path) -> Path:
    if raw in (None, ""):
        return (base / "runs").resolve()
    path = Path(raw).expanduser()
    if not path.is_absolute():
        path = base / path
    return path.resolve()
