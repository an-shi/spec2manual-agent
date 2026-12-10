from __future__ import annotations

import json
from pathlib import Path

from spec2manual.gui.chat import IntakeDecision, workspace_snapshot
from spec2manual.gui.sessions import SessionRecord, SessionStore
from spec2manual.gui.webui import DesktopApi
from spec2manual.workflow.control import RunControl


def _api(tmp_path: Path, monkeypatch) -> DesktopApi:
    monkeypatch.setenv("SPEC2MANUAL_HOME", str(tmp_path))
    monkeypatch.delenv("SPEC2MANUAL_API_KEY", raising=False)
    monkeypatch.delenv("SPEC2MANUAL_API_KEYS", raising=False)
    monkeypatch.delenv("SPEC2MANUAL_OFFLINE", raising=False)
    return DesktopApi()


def test_initial_state_is_json_safe_and_has_no_public_state(tmp_path: Path, monkeypatch) -> None:
    api = _api(tmp_path, monkeypatch)
    state = api.get_initial_state()

    assert set(state) == {"sessions", "projects", "config", "ai", "run", "home"}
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
    projects = api.get_initial_state()["projects"]
    assert [project["name"] for project in projects] == ["示例项目"]

    api.delete_session(session["id"])
    assert api.get_initial_state()["sessions"] == []


def test_project_folder_and_rename(tmp_path: Path, monkeypatch) -> None:
    api = _api(tmp_path, monkeypatch)
    project_dir = tmp_path / "workspace" / "DemoApp"
    project_dir.mkdir(parents=True)

    added = api.add_project(str(project_dir))
    assert added["ok"] is True
    assert added["project"]["name"] == "DemoApp"
    assert added["project"]["path"] == str(project_dir)
    assert added["projects"][0]["name"] == "DemoApp"

    saved = api.save_session(
        {
            "project": "DemoApp",
            "name": "首次验收",
            "prd": "",
            "source_dir": str(project_dir),
            "url": "",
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
    assert saved["projects"][0]["session_count"] == 1

    renamed = api.rename_project("DemoApp", "DemoApp 2")
    assert renamed["ok"] is True
    assert renamed["project"]["name"] == "DemoApp 2"
    assert renamed["sessions"][0]["project"] == "DemoApp 2"

    blocked = api.delete_project("DemoApp 2")
    assert blocked["ok"] is False
    assert "会话" in blocked["error"]


def test_legacy_sessions_are_grouped_into_projects(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("SPEC2MANUAL_HOME", str(tmp_path))
    project_dir = tmp_path / "legacy-app"
    project_dir.mkdir()
    SessionStore().upsert(SessionRecord(project="LegacyApp", name="旧会话", source_dir=str(project_dir)))

    api = DesktopApi()
    state = api.get_initial_state()
    assert [project["name"] for project in state["projects"]] == ["LegacyApp"]
    assert state["projects"][0]["path"] == str(project_dir)
    assert state["projects"][0]["session_count"] == 1


def test_chat_session_and_start_flow(tmp_path: Path, monkeypatch) -> None:
    api = _api(tmp_path, monkeypatch)
    workspace = tmp_path / "workspace" / "DemoApp"
    (workspace / "docs").mkdir(parents=True)
    (workspace / "docs" / "PRD.md").write_text("# Demo\n", encoding="utf-8")
    (workspace / "app.py").write_text("print('demo')\n", encoding="utf-8")
    api.add_project(str(workspace))

    created = api.create_session("DemoApp")
    assert created["ok"] is True
    session = created["session"]
    assert session["source_dir"] == str(workspace)
    assert session["messages"] == []

    monkeypatch.setattr(api, "_ai_ready", lambda: True)
    snapshot = workspace_snapshot(workspace)
    monkeypatch.setattr(
        api,
        "_chat_decision",
        lambda _session, _workspace, _text: (
            IntakeDecision(
                action="start",
                message="开始生成手册。",
                prd="docs/PRD.md",
                url="http://127.0.0.1:8000",
                database_dsn="sqlite:///data/test.db",
                database_environment="qa",
                allow_writes=True,
            ),
            snapshot,
        ),
    )
    started: list[str] = []
    monkeypatch.setattr(api, "run_session", lambda session_id: started.append(session_id) or {"ok": True})

    response = api.send_message(session["id"], "需求文档是 docs/PRD.md，当前工作区是源码，开始编写手册")
    assert response["ok"] is True
    assert response["started"] is True
    assert started == [session["id"]]
    chat = api.get_session_chat(session["id"])["session"]
    assert chat["name"] == "PRD"
    assert chat["prd"] == str(workspace / "docs" / "PRD.md")
    assert chat["url"] == "http://127.0.0.1:8000"
    assert chat["database_dsn"] == "sqlite:///data/test.db"
    assert chat["database_environment"] == "qa"
    assert chat["database_allow_writes"] is True
    assert [message["kind"] for message in chat["messages"]] == ["message", "thinking", "message"]
    assert [message["role"] for message in chat["messages"]] == ["user", "assistant", "assistant"]


def test_chat_without_ai_asks_for_configuration(tmp_path: Path, monkeypatch) -> None:
    api = _api(tmp_path, monkeypatch)
    workspace = tmp_path / "workspace" / "DemoApp"
    workspace.mkdir(parents=True)
    api.add_project(str(workspace))
    session = api.create_session("DemoApp")["session"]

    response = api.send_message(session["id"], "开始编写手册")
    assert response["ok"] is True
    messages = response["session"]["messages"]
    assert messages[-1]["role"] == "assistant"
    assert "配置" in messages[-1]["content"]


def test_pause_and_resume_run(tmp_path: Path, monkeypatch) -> None:
    api = _api(tmp_path, monkeypatch)
    api._control = RunControl()
    api._snapshot = {"running": True, "status": "running", "paused": False, "stage": "执行步骤"}

    paused = api.pause_run()
    assert paused["ok"] is True
    assert api._snapshot["paused"] is True
    assert api._control.paused is True

    resumed = api.resume_run()
    assert resumed["ok"] is True
    assert api._snapshot["paused"] is False
    assert api._control.paused is False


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
