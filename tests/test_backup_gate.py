from __future__ import annotations

from pathlib import Path

from spec2manual.config import AppConfig, DatabaseConfig
from spec2manual.paths import demo_source_path
from spec2manual.workflow.engine import RunEngine
from spec2manual.workflow.models import StageOptions


def test_backup_failure_aborts_before_compose(tmp_path: Path):
    root = demo_source_path()
    config = AppConfig()
    config.set_base_dir(root)
    config.project.prd = str(root / "docs" / "PRD.md")
    config.project.source_dir = str(root)
    config.project.operation_path = str(root / "operation_path.yaml")
    config.project.seed_plan = str(root / "seed_rules.yaml")
    config.database = DatabaseConfig(
        enabled=True,
        dsn="sqlite:///" + (tmp_path / "missing_test.db").as_posix(),
        environment="test",
        allow_writes=True,
        require_confirmation=False,
        confirmed_test_database=True,
        allowed_sqlite_roots=[str(tmp_path)],
    )
    config.llm.offline_mode = True
    engine = RunEngine.create(
        config,
        prd_path=root / "docs" / "PRD.md",
        source_dir=root,
        options=StageOptions(cleanup=False),
        runs_dir=tmp_path / "runs",
    )
    state = engine.execute()
    assert state.stages["align"].status == "completed"
    assert state.stages["environment"].status == "failed"
    assert state.stages["execute"].status == "skipped"
    assert state.stages["compose"].status == "skipped"
    assert "备份" in state.stages["environment"].error
    assert not (engine.run_dir / "output" / "用户操作手册.md").exists()
