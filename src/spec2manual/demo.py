"""One-command, offline-by-default demo runner (no API key / external DB)."""

from __future__ import annotations

import shutil
import time
from pathlib import Path
from typing import Any

from rich.console import Console
from rich.panel import Panel
from rich.table import Table
from rich.text import Text

from spec2manual.config import build_demo_config
from spec2manual.paths import demo_source_path
from spec2manual.utils import ensure_dir
from spec2manual.workflow.engine import RunEngine
from spec2manual.workflow.models import StageOptions

console = Console()

IGNORE = shutil.ignore_patterns(
    "data", "__pycache__", "*.pyc", ".pytest_cache", ".spec2manual", "*.log"
)


def _choose_run_dir(runs_root: Path) -> Path:
    stamp = time.strftime("%Y%m%d-%H%M%S")
    candidate = runs_root / f"demo-{stamp}"
    suffix = 2
    while candidate.exists():
        candidate = runs_root / f"demo-{stamp}-{suffix}"
        suffix += 1
    return candidate


def run_demo(
    *,
    runs_dir: str | Path | None = None,
    keep_data: bool = False,
    keep_running: bool = False,
    headless: bool = True,
    progress: Any = None,
) -> dict[str, Any]:
    source = demo_source_path()
    default_runs = Path.cwd() / "runs"
    runs_root = Path(runs_dir).expanduser().resolve() if runs_dir else default_runs.resolve()
    ensure_dir(runs_root)
    run_dir = _choose_run_dir(runs_root)
    workspace = ensure_dir(run_dir / "workspace") / "demo-taskboard"
    console.print(
        Panel.fit(
            Text.assemble(
                ("一键演示 · 云舟任务台\n", "bold cyan"),
                ("复制内置项目 → 启动服务 → 整库备份 → SQLite 造数 → Playwright 操作 → 截图标注 → 双手册导出\n", "dim"),
                ("离线模式：无需 API Key、无需外部数据库；浏览器优先复用系统 Edge/Chrome。\n", "white"),
                ("Demo 使用工作区内隔离 SQLite 测试库，数据库确认自动完成，但任务开始前仍会强制整库备份。", "yellow"),
            ),
            border_style="cyan",
        )
    )
    try:
        shutil.copytree(source, workspace, ignore=IGNORE)
    except Exception as exc:
        raise RuntimeError(f"复制 Demo 工作区失败：{exc}") from exc
    prd = workspace / "docs" / "PRD.md"
    config = build_demo_config(workspace=workspace, prd=prd, runs_dir=runs_root, offline=True)
    config.automation.headless = headless
    options = StageOptions(
        cleanup=not keep_data,
        keep_running=keep_running,
    )
    engine = RunEngine.create(
        config,
        prd_path=prd,
        source_dir=workspace,
        options=options,
        runs_dir=runs_root,
        run_id=run_dir.name,
        prepared_run_dir=run_dir,
        progress=progress,
    )
    state = engine.execute()
    summary = state.summary()
    _print_summary(state, config, run_dir, keep_data=keep_data, keep_running=keep_running)
    return {
        "state": summary,
        "run_dir": str(run_dir),
        "output_dir": state.output_dir,
        "cleanup": state.cleanup,
    }


def _print_summary(state, config, run_dir: Path, *, keep_data: bool, keep_running: bool) -> None:
    table = Table(title="运行阶段", show_header=True, header_style="bold cyan")
    table.add_column("阶段", style="bold")
    table.add_column("状态")
    table.add_column("产物/错误", overflow="fold")
    icons = {"completed": "✅ 完成", "failed": "❌ 失败", "skipped": "⏭ 跳过", "pending": "⏳ 未执行", "running": "▶ 运行中"}
    for stage in state.stages.values():
        artifact = next(iter(stage.artifacts.values()), "") if stage.artifacts else ""
        table.add_row(stage.title, icons.get(stage.status, stage.status), stage.error or artifact)
    console.print(table)

    console.print()
    console.print(
        Panel(
            "\n".join(
                [
                    f"[bold]运行目录[/bold]  {run_dir}",
                    f"[bold]用户手册[/bold]  {state.artifacts.get('user_manual_md', '—')}",
                    f"                    {state.artifacts.get('user_manual_docx', '—')}",
                    f"[bold]培训手册[/bold]  {state.artifacts.get('training_manual_md', '—')}",
                    f"                    {state.artifacts.get('training_manual_docx', '—')}",
                    f"[bold]截图证据[/bold]  {run_dir / 'evidence'}",
                    f"[bold]整库备份[/bold]  {state.database.get('backup_path', '未创建')}",
                    f"[bold]测试数据[/bold]  {'已保留（--keep-data）' if keep_data else '已恢复任务前整库备份（--keep-data 可保留）'}",
                    f"[bold]目标服务[/bold]  {'仍在运行（--keep-running）' if keep_running else '已停止'}",
                    "",
                    "[dim]再次运行：[/dim] spec2manual demo",
                    "[dim]恢复备份：[/dim] spec2manual restore <运行目录名>",
                    "[dim]续跑/重做：[/dim] spec2manual resume <运行目录名> --from-stage compose --force",
                ]
            ),
            title="交付完成" if state.status == "completed" else f"运行结束：{state.status}",
            border_style="green" if state.status == "completed" else "yellow",
        )
    )
    if state.cleanup:
        console.print("[dim]清理报告：[/dim]", state.cleanup)
