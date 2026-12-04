"""Create a single delivery zip for a completed run."""

from __future__ import annotations

import zipfile
from pathlib import Path

from spec2manual.utils import ensure_dir, safe_filename, utc_now_iso


def default_delivery_zip(run_dir: Path) -> Path:
    output_dir = run_dir / "output"
    name = safe_filename(run_dir.name, max_length=50)
    return ensure_dir(output_dir) / f"{name}-交付物.zip"


def create_delivery_zip(
    run_dir: Path,
    destination: Path | None = None,
    *,
    include_evidence: bool = True,
) -> Path:
    """Zip manuals, assets, manifest and optionally screenshot evidence."""
    run_dir = run_dir.resolve()
    output_dir = ensure_dir(run_dir / "output")
    destination = (destination or default_delivery_zip(run_dir)).resolve()
    ensure_dir(destination.parent)
    if destination.exists():
        destination.unlink()
    with zipfile.ZipFile(destination, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=6) as archive:
        if output_dir.exists():
            for path in sorted(output_dir.rglob("*")):
                if path == destination or not path.is_file():
                    continue
                archive.write(path, path.relative_to(output_dir).as_posix())
        if include_evidence:
            evidence_dir = run_dir / "evidence"
            if evidence_dir.exists():
                for path in sorted(evidence_dir.rglob("*.png")):
                    archive.write(path, f"evidence/{path.relative_to(evidence_dir).as_posix()}")
        summary = {
            "run_id": run_dir.name,
            "packaged_at": utc_now_iso(),
            "files": len(archive.namelist()),
            "note": "仅打包交付物与证据截图；未包含运行状态中的测试凭据。",
        }
        import json

        archive.writestr("package-info.json", json.dumps(summary, ensure_ascii=False, indent=2))
    return destination
