from __future__ import annotations

import json
from pathlib import Path

from spec2manual.workflow.state import RunState, RunStore


def test_state_roundtrip_and_stage_transitions(tmp_path: Path):
    state = RunState.create(
        "demo-1",
        project="demo",
        prd="p.md",
        source_dir="src",
        output_dir=str(tmp_path / "out"),
    )
    store = RunStore(tmp_path / "run")
    store.save(state)
    state.mark_stage("align", status="running")
    assert state.stages["align"].attempts == 1
    state.mark_stage("align", status="completed", artifacts={"prd": "a.json"})
    state.context["feature_count"] = 5
    store.save(state)

    loaded = store.load()
    assert loaded.stages["align"].status == "completed"
    assert loaded.stages["align"].artifacts["prd"] == "a.json"
    assert loaded.context["feature_count"] == 5
    raw = json.loads((tmp_path / "run" / "state.json").read_text(encoding="utf-8"))
    assert raw["run_id"] == "demo-1"


def test_state_summary_has_stage_status(tmp_path: Path):
    state = RunState.create("x", project="p", prd="p", source_dir="s", output_dir="o")
    summary = state.summary()
    assert summary["stages"]["align"]["status"] == "pending"
    assert set(summary["stages"]) == {"align", "environment", "execute", "compose"}
