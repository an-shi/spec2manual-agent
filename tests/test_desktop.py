from __future__ import annotations

import zipfile
from pathlib import Path

from PIL import Image

from spec2manual.bundle import create_delivery_zip
from spec2manual.gui.sessions import SessionRecord, SessionStore


def test_delivery_zip_contains_manuals_assets_and_evidence(tmp_path: Path):
    run = tmp_path / "run"
    output = run / "output"
    evidence = run / "evidence"
    output.mkdir(parents=True)
    evidence.mkdir()
    (output / "用户操作手册.md").write_text("# 手册", encoding="utf-8")
    (output / "用户操作手册.docx").write_bytes(b"docx")
    Image.new("RGB", (20, 10), "white").save(evidence / "step-01.png")
    (run / "state.json").write_text("{}", encoding="utf-8")
    path = create_delivery_zip(run)
    assert path.exists()
    with zipfile.ZipFile(path) as archive:
        names = set(archive.namelist())
    assert "用户操作手册.md" in names
    assert "用户操作手册.docx" in names
    assert "evidence/step-01.png" in names
    assert "package-info.json" in names
    assert "run-state.json" not in names


def test_session_store_project_sessions_and_mode_labels(tmp_path: Path):
    store = SessionStore(tmp_path / "sessions.json")
    session = SessionRecord(
        project="项目 A",
        name="会话 1",
        prd="p.md",
        source_dir="src",
        status="idle",
    )
    saved = store.upsert(session)
    assert store.get(saved.id).name == "会话 1"
    assert saved.mode_label == "PRD + 源码"

    second = SessionRecord(project="项目 A", name="会话 2", source_dir="src")
    store.upsert(second)
    assert {item.name for item in store.list()} == {"会话 1", "会话 2"}
    assert second.mode_label == "仅源码（静态/自启动）"

    store.delete(saved.id)
    assert store.get(saved.id) is None
