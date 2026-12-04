from __future__ import annotations

import json
from pathlib import Path

from spec2manual.gui.webui import DesktopApi


def _api(tmp_path: Path, monkeypatch) -> DesktopApi:
    monkeypatch.setenv("SPEC2MANUAL_HOME", str(tmp_path))
    monkeypatch.delenv("SPEC2MANUAL_API_KEY", raising=False)
    monkeypatch.delenv("SPEC2MANUAL_API_KEYS", raising=False)
    monkeypatch.delenv("SPEC2MANUAL_OFFLINE", raising=False)
    return DesktopApi()


def test_initial_state_is_json_safe_and_has_no_public_state(tmp_path: Path, monkeypatch) -> None:
    api = _api(tmp_path, monkeypatch)
    state = api.get_initial_state()

    assert set(state) == {"sessions", "config", "ai", "run", "home"}
    assert state["home"] == str(tmp_path)
    assert state["run"]["status"] == "idle"
    assert json.dumps(state, ensure_ascii=False)

    public = {name for name in dir(api) if not name.startswith("_")}
    assert "get_initial_state" in public
    assert "window" not in public
    assert "config" not in public
    assert "store" not in public


def test_session_roundtrip(tmp_path: Path, monkeypatch) -> None:
    api = _api(tmp_path, monkeypatch)
    saved = api.save_session(
        {
            "project": "示例项目",
            "name": "验收会话",
            "prd": "PRD.md",
            "source_dir": "",
            "url": "http://127.0.0.1:8000",
            "program": "",
            "program_args": "",
            "operation_path": "",
            "seed_plan": "",
            "target_start_command": "",
            "target_cwd": "",
            "target_health_path": "",
            "database_dsn": "",
            "database_environment": "test",
            "database_allow_writes": False,
        }
    )

    assert saved["ok"] is True
    session = saved["session"]
    assert session["id"]
    assert session["mode_label"] == "PRD + 网址"
    assert api.get_initial_state()["sessions"][0]["name"] == "验收会话"

    api.delete_session(session["id"])
    assert api.get_initial_state()["sessions"] == []


def test_settings_roundtrip(tmp_path: Path, monkeypatch) -> None:
    api = _api(tmp_path, monkeypatch)
    result = api.save_settings(
        {
            "label": "Mock",
            "provider": "cloud",
            "protocol": "responses",
            "base_url": "https://example.invalid/v1",
            "api_key": "sk-test",
            "api_keys_extra": "sk-2,sk-3",
            "model": "mock-model",
            "models": "mock-model, mock-2",
            "vision": True,
            "json_mode": False,
            "headers": "X-Test: yes",
            "runs_dir": "runs",
            "browser_channel": "msedge",
            "headless": True,
            "dsn": "",
            "environment": "qa",
            "allow_writes": False,
        }
    )

    assert result["ok"] is True
    assert result["config"]["protocol"] == "responses"
    assert result["config"]["models"] == ["mock-model", "mock-2"]
    assert result["ai"]["ready"] is True
    assert result["ai"]["model"] == "mock-model"

    offline = api.save_settings({"provider": "offline"})
    assert offline["config"]["provider"] == "offline"
    assert offline["ai"]["ready"] is False
