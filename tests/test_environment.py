from __future__ import annotations

import sys
from pathlib import Path

from spec2manual.config import AppConfig, TargetConfig
from spec2manual.env_manager import EnvironmentManager


def test_environment_renders_quoted_python_and_db_placeholders(tmp_path: Path):
    config = AppConfig()
    config.set_base_dir(tmp_path)
    manager = EnvironmentManager(config, tmp_path / "run")
    ctx = manager._render_context(12345)
    rendered = manager._render_target(
        "{python} app.py --port {port} --db {db} --cwd {cwd}", ctx
    )
    assert str(sys.executable) in rendered
    assert "12345" in rendered
    assert "data/app.db" not in rendered  # no DSN configured
    assert "{python}" not in rendered


def test_environment_starts_and_stops_desktop_program(tmp_path: Path):
    config = AppConfig()
    config.set_base_dir(tmp_path)
    config.target = TargetConfig(
        type="desktop",
        program=sys.executable,
        program_args=["-c", "import time; time.sleep(10)"],
        cwd=str(tmp_path),
        base_url="",
        start_command="",
        startup_timeout_s=5,
    )
    manager = EnvironmentManager(config, tmp_path / "run")
    handle = manager.start()
    try:
        assert handle.pid
        assert handle.base_url == ""
        assert handle.running is True
    finally:
        report = manager.stop(handle)
    assert report.get("pid") == handle.pid
