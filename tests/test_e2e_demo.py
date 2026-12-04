from __future__ import annotations

import os
from pathlib import Path

import pytest

from spec2manual.demo import run_demo


@pytest.mark.e2e
@pytest.mark.skipif(os.environ.get("SPEC2MANUAL_E2E") != "1", reason="set SPEC2MANUAL_E2E=1 to run browser demo")
def test_demo_end_to_end(tmp_path: Path):
    result = run_demo(runs_dir=tmp_path / "runs", headless=True)
    assert result["state"]["status"] == "completed"
    output = Path(result["output_dir"])
    for name in ("用户操作手册.md", "用户操作手册.docx", "培训手册.md", "培训手册.docx"):
        assert (output / name).exists()
    assert list(output.glob("assets/*.png"))
