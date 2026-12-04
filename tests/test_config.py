from __future__ import annotations

from pathlib import Path

import pytest

from spec2manual.config import AppConfig, build_demo_config, load_config
from spec2manual.errors import ConfigError


def _write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def test_config_defaults_are_valid():
    config = AppConfig()
    assert config.llm.default_provider == "cloud"
    assert config.database.environment == "test"
    assert config.workflow.runs_dir
    assert config.llm.providers["cloud"].availability_error()


def test_config_layering_and_relative_paths(tmp_path: Path, monkeypatch):
    monkeypatch.setenv("SPEC2MANUAL_HOME", str(tmp_path / "home"))
    monkeypatch.setenv("OPENAI_API_KEY", "sk-test")
    _write(tmp_path / "spec2manual.yaml", """
project:
  name: 演示项目
  prd: docs/PRD.md
  source_dir: app
database:
  dsn: sqlite:///data/test.db
  allow_writes: true
  allowed_sqlite_roots: ["."]
llm:
  providers:
    cloud:
      api_key_env: OPENAI_API_KEY
      model: my-model
""")
    config = load_config(project_dir=tmp_path)
    assert config.project_name == "演示项目"
    assert config.prd_path == (tmp_path / "docs/PRD.md").resolve()
    assert config.project.source_dir == "app"
    assert config.source_dir == (tmp_path / "app").resolve()
    assert config.database.resolved_dsn(tmp_path).endswith("data/test.db")
    assert config.llm.providers["cloud"].model == "my-model"
    assert config.llm.providers["cloud"].availability_error() is None


def test_env_expansion(tmp_path: Path, monkeypatch):
    monkeypatch.setenv("MY_MODEL", "qwen")
    _write(tmp_path / "spec2manual.yaml", """
llm:
  providers:
    cloud:
      base_url: "${MY_URL:-http://localhost:1/v1}"
      model: "${MY_MODEL}"
""")
    config = load_config(project_dir=tmp_path)
    assert config.llm.providers["cloud"].base_url == "http://localhost:1/v1"
    assert config.llm.providers["cloud"].model == "qwen"


def test_explicit_config_must_exist(tmp_path: Path, monkeypatch):
    monkeypatch.setenv("SPEC2MANUAL_HOME", str(tmp_path / "home"))
    with pytest.raises(ConfigError):
        load_config(tmp_path / "missing.yaml", project_dir=tmp_path)


def test_invalid_stage_provider_fails(tmp_path: Path, monkeypatch):
    monkeypatch.setenv("SPEC2MANUAL_HOME", str(tmp_path / "home"))
    _write(tmp_path / "spec2manual.yaml", """
llm:
  offline_mode: false
  stages:
    planning: not-exists
""")
    config = load_config(project_dir=tmp_path)
    with pytest.raises(ConfigError, match="not-exists"):
        config.llm.provider_for("planning")


def test_demo_config_is_self_contained(tmp_path: Path):
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    prd = workspace / "PRD.md"
    prd.write_text("# x", encoding="utf-8")
    config = build_demo_config(workspace=workspace, prd=prd, runs_dir=tmp_path / "runs")
    assert config.llm.offline_mode is True
    assert config.screenshot.native.dpi_aware is True
    assert config.database.allow_writes is True
    assert config.database.dsn.startswith("sqlite:///")
    assert workspace.as_posix() in config.database.dsn
    assert config.target.base_url.endswith("{port}")
