from __future__ import annotations

from pathlib import Path

from spec2manual.gui.chat import (
    fallback_decision,
    intake_with_llm,
    resolve_workspace_file,
    workspace_snapshot,
)


def _workspace(tmp_path: Path) -> Path:
    workspace = tmp_path / "DemoApp"
    (workspace / "docs").mkdir(parents=True)
    (workspace / "docs" / "PRD.md").write_text("# Demo\n", encoding="utf-8")
    (workspace / "app.py").write_text("print('demo')\n", encoding="utf-8")
    return workspace


def test_workspace_snapshot_finds_prd(tmp_path: Path) -> None:
    workspace = _workspace(tmp_path)
    snapshot = workspace_snapshot(workspace)

    assert snapshot["path"] == str(workspace)
    assert "docs/PRD.md" in snapshot["prd_candidates"]
    assert "app.py" in snapshot["top_level"]


def test_fallback_starts_with_explicit_prd(tmp_path: Path) -> None:
    workspace = _workspace(tmp_path)
    snapshot = workspace_snapshot(workspace)
    decision = fallback_decision(
        workspace,
        "需求文档是 docs/PRD.md，当前工作区是源码，现在开始编写手册",
        snapshot,
    )

    assert decision.action == "start"
    assert Path(decision.prd) == workspace / "docs" / "PRD.md"
    assert resolve_workspace_file(workspace, decision.prd, snapshot) == workspace / "docs" / "PRD.md"


def test_fallback_allows_source_only(tmp_path: Path) -> None:
    workspace = tmp_path / "SourceOnly"
    workspace.mkdir()
    (workspace / "main.py").write_text("print('x')\n", encoding="utf-8")
    snapshot = workspace_snapshot(workspace)

    decision = fallback_decision(workspace, "当前只有源码，开始生成手册", snapshot)
    assert decision.action == "start"
    assert decision.prd == ""


def test_intake_falls_back_to_plain_text_when_structured_mode_fails(tmp_path: Path) -> None:
    workspace = _workspace(tmp_path)
    snapshot = workspace_snapshot(workspace)

    class Response:
        text = '{"action":"start","message":"开始。","prd":"docs/PRD.md"}'

    class FakeService:
        def complete_json(self, *args, **kwargs):
            return None

        def complete_text(self, *args, **kwargs):
            assert kwargs["json_mode"] is False
            return Response()

    decision = intake_with_llm(
        FakeService(),
        workspace=workspace,
        snapshot=snapshot,
        history=[],
        user_message="需求文档是 docs/PRD.md，开始生成",
    )
    assert decision is not None
    assert decision.action == "start"
    assert decision.prd == "docs/PRD.md"


def test_fallback_asks_when_information_is_missing(tmp_path: Path) -> None:
    workspace = tmp_path / "Empty"
    workspace.mkdir()
    snapshot = workspace_snapshot(workspace)

    decision = fallback_decision(workspace, "帮我生成手册", snapshot)
    assert decision.action == "ask"
    assert "需求文档" in decision.message
