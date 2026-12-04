"""Spec2Manual CLI: init, run, resume, demo, doctor, tools and MCP stdio."""

from __future__ import annotations

import getpass
import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Any

import typer
from rich.console import Console
from rich.panel import Panel
from rich.table import Table

from spec2manual import __version__
from spec2manual.config import (
    STAGES,
    AppConfig,
    LlmConfig,
    ProviderConfig,
    load_config,
    provider_status,
    save_config,
)
from spec2manual.demo import run_demo
from spec2manual.env_manager import EnvironmentHandle, EnvironmentManager
from spec2manual.errors import ConfigError, Spec2ManualError
from spec2manual.llm.router import provider_reachable
from spec2manual.logging_utils import setup_logging
from spec2manual.paths import app_home, user_config_path
from spec2manual.tools.db.engine import DatabaseService
from spec2manual.tools.db.models import DbCleanupInput, DbTestInput
from spec2manual.tools.registry import ToolContext, build_default_registry
from spec2manual.utils import ensure_dir, utc_now_iso
from spec2manual.workflow.engine import RunEngine
from spec2manual.workflow.models import StageOptions
from spec2manual.workflow.state import STAGE_ORDER, STAGE_TITLES, RunState, RunStore, find_run_dir

app = typer.Typer(
    add_completion=False,
    no_args_is_help=False,
    invoke_without_command=True,
    rich_markup_mode="rich",
    help="从 PRD + 源码目录生成带截图的双手册（Markdown + DOCX）。",
)
tools_app = typer.Typer(help="调用内置标准工具（数据库 / 截图标注）。")
app.add_typer(tools_app, name="tools")
console = Console()


def _version_callback(value: bool) -> None:
    if value:
        console.print(f"spec2manual-agent {__version__}")
        raise typer.Exit()


@app.callback()
def main(
    ctx: typer.Context,
    version: bool = typer.Option(
        False, "--version", "-V", callback=_version_callback, is_eager=True, help="显示版本"
    ),
) -> None:
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8")  # type: ignore[attr-defined]
        except Exception:
            pass
    setup_logging(level=os.environ.get("SPEC2MANUAL_LOG_LEVEL", "INFO"))
    if ctx.invoked_subcommand is None:
        from spec2manual.gui import launch

        launch(hide_console=True)
        raise typer.Exit(0)


# --------------------------------------------------------------------------- helpers
def _fail(exc: Exception) -> None:
    if isinstance(exc, Spec2ManualError):
        console.print(Panel(str(exc), title="无法继续", border_style="red"))
        raise typer.Exit(exc.exit_code)
    console.print(Panel(f"{type(exc).__name__}: {exc}", title="未预期错误", border_style="red"))
    raise typer.Exit(1)


def _load(
    config_path: str | None = None,
    *,
    project_dir: Path | None = None,
    base_dir_override: str | None = None,
) -> AppConfig:
    return load_config(
        config_path,
        project_dir=project_dir or Path.cwd(),
        base_dir_override=base_dir_override,
    )


def _has_project_config() -> bool:
    return (Path.cwd() / "spec2manual.yaml").exists() or (Path.cwd() / "spec2manual.yml").exists()


def _print_first_run_panel() -> None:
    console.print(
        Panel(
            "\n".join(
                [
                    "[bold]首次运行还没有配置语言模型。[/bold]",
                    "云端 API（OpenAI 兼容）：",
                    "  [cyan]spec2manual init --provider cloud --base-url https://api.deepseek.com/v1 --model deepseek-chat --api-key sk-xxx[/cyan]",
                    "本机 Ollama：",
                    "  [cyan]spec2manual init --provider ollama --model qwen2.5:7b[/cyan]",
                    "LM Studio / vLLM：",
                    "  [cyan]spec2manual init --provider lmstudio --base-url http://127.0.0.1:1234/v1 --model local-model[/cyan]",
                    "",
                    "也可以直接运行 [bold]spec2manual demo[/bold] 体验完整离线闭环。",
                    "若全部 Provider 不可用，普通 run 会拒绝启动；只有显式 --offline 才允许离线生成。",
                ]
            ),
            title="首次配置引导",
            border_style="cyan",
        )
    )


def _apply_run_overrides(config: AppConfig, **overrides: Any) -> None:
    if overrides.get("prd"):
        config.project.prd = str(Path(overrides["prd"]).expanduser().resolve())
    if overrides.get("source"):
        config.project.source_dir = str(Path(overrides["source"]).expanduser().resolve())
        if not overrides.get("cwd"):
            config.target.source_dir = config.project.source_dir
    if overrides.get("url"):
        config.target.base_url = str(overrides["url"]).rstrip("/")
        config.target.type = "existing"
        config.target.start_command = ""
        config.target.program = ""
        if overrides.get("health_path"):
            config.target.health_path = overrides["health_path"]
        elif not overrides.get("keep_health_path"):
            config.target.health_path = "/"
    if overrides.get("program"):
        config.target.program = str(Path(overrides["program"]).expanduser().resolve())
        config.target.program_args = list(overrides.get("program_args") or [])
        config.target.type = "desktop"
        config.target.base_url = ""
        config.target.start_command = ""
    if overrides.get("operation_path"):
        config.project.operation_path = str(Path(overrides["operation_path"]).expanduser().resolve())
    if overrides.get("seed_plan"):
        config.project.seed_plan = str(Path(overrides["seed_plan"]).expanduser().resolve())
    if overrides.get("headed") is not None:
        config.automation.headless = not overrides["headed"]
    if overrides.get("browser_channel"):
        config.automation.browser_channel = overrides["browser_channel"]
    if overrides.get("offline"):
        config.llm.offline_mode = True
    if overrides.get("no_browser_install"):
        config.automation.auto_install_browser = False


def _stage_options(
    *,
    from_stage: str | None = None,
    only_stage: str | None = None,
    force: bool = False,
    skip: list[str] | None = None,
    interactive: bool = False,
    keep_data: bool = False,
    keep_running: bool = False,
    config_path: str = "",
) -> StageOptions:
    for value in (from_stage, only_stage):
        if value and value not in STAGE_ORDER:
            raise ConfigError(f"未知阶段 {value!r}；支持：{', '.join(STAGE_ORDER)}")
    force_stages: list[str] = []
    only_stages: list[str] = [only_stage] if only_stage else []
    if from_stage:
        force_stages = list(STAGE_ORDER[STAGE_ORDER.index(from_stage) :])
    elif force:
        force_stages = list(STAGE_ORDER)
    return StageOptions(
        only_stages=only_stages,
        force_stages=list(dict.fromkeys(force_stages)),
        skip_stages=skip or [],
        interactive_takeover=interactive,
        cleanup=not keep_data,
        keep_running=keep_running,
        config_path=config_path,
    )


def _print_state(state: RunState, run_dir: Path) -> None:
    icons = {
        "completed": "✅ 完成",
        "failed": "❌ 失败",
        "skipped": "⏭ 跳过",
        "pending": "⏳ 未执行",
        "running": "▶ 运行中",
    }
    table = Table(title=f"运行 {state.run_id}", header_style="bold cyan")
    table.add_column("阶段")
    table.add_column("状态")
    table.add_column("说明", overflow="fold")
    for name in STAGE_ORDER:
        stage = state.stages.get(name)
        if not stage:
            continue
        table.add_row(stage.title, icons.get(stage.status, stage.status), stage.error or "")
    console.print(table)
    if (state.database or {}).get("backup_path"):
        console.print(f"[bold]任务前整库备份：[/bold]{state.database['backup_path']}")
        console.print(f"[dim]备份恢复：[/dim]spec2manual restore {state.run_id}")
    if state.errors:
        console.print("[red]错误：[/red]")
        for error in state.errors:
            console.print(f"- {error}")
    backup_path = (state.database or {}).get("backup_path", "")
    outputs = state.context.get("outputs", {}).get("user_manual", {})
    if outputs:
        console.print(
            Panel(
                "\n".join(
                    [
                        f"运行目录：{run_dir}",
                        f"整库备份：{backup_path or '未创建（无数据库操作）'}",
                        f"用户手册：{outputs.get('md', '')}",
                        f"          {outputs.get('docx', '')}",
                        f"培训手册：{state.context.get('outputs', {}).get('training_manual', {}).get('md', '')}",
                        f"          {state.context.get('outputs', {}).get('training_manual', {}).get('docx', '')}",
                    ]
                ),
                title="交付物",
                border_style="green" if state.status == "completed" else "yellow",
            )
        )


def _confirm_database(config: AppConfig, *, explicit: bool = False) -> None:
    if not config.database.enabled or not config.database.dsn:
        return
    if config.database.confirmed_test_database:
        console.print("[green]数据库已确认：[/green]测试/开发库，任务开始前将强制整库备份。")
        return
    try:
        from spec2manual.tools.db.sandbox import mask_dsn

        dsn_display = mask_dsn(config.database.dsn)
    except Exception:
        dsn_display = "<unparseable DSN>"
    console.print(
        Panel(
            "\n".join(
                [
                    "[bold]即将执行数据库操作，请确认目标库身份[/bold]",
                    f"DSN：{dsn_display}",
                    f"环境：{config.database.environment}",
                    "备份：任务开始后、任何内省/造数之前，强制创建整库备份；备份失败任务立即中止。",
                    "写入：造数前还会校验 environment 白名单与 allow_writes 开关。",
                    "",
                    "生产库禁止接入；如不确定，请立即取消并检查配置。",
                ]
            ),
            title="数据库操作确认",
            border_style="yellow",
        )
    )
    if explicit:
        config.database.confirmed_test_database = True
        console.print("[green]已通过 --confirm-test-db 确认测试库。[/green]")
        return
    if not sys.stdin.isatty():
        raise ConfigError(
            "非交互环境必须显式传入 --confirm-test-db，确认目标为开发/测试数据库。",
            hint="生产环境禁止使用本工具；确认安全后再加参数。",
        )
    confirmed = typer.confirm("确认这是可以进行操作的开发/测试数据库？", default=False)
    if not confirmed:
        raise ConfigError("用户取消：未确认数据库为测试库，任务不会开始。")
    config.database.confirmed_test_database = True


def _runs_root(raw: str | None, config: AppConfig | None = None) -> Path:
    if raw:
        return Path(raw).expanduser().resolve()
    if config:
        return config.resolve_path(config.workflow.runs_dir)
    return (Path.cwd() / "runs").resolve()


def _resolve_run_dir(run: str, runs_root: Path) -> Path:
    candidate = Path(run).expanduser()
    if candidate.exists() and candidate.is_dir():
        return candidate.resolve()
    return find_run_dir(runs_root, run)


def _config_for_resume(run_dir: Path, state: RunState, config_path: str | None) -> AppConfig:
    if config_path:
        config = _load(config_path, project_dir=Path.cwd())
    else:
        base = Path(state.inputs.get("base_dir") or Path.cwd()).resolve()
        snapshot = run_dir / "artifacts" / "config.resolved.yaml"
        if (base / "spec2manual.yaml").exists() or (base / "spec2manual.yml").exists():
            config = _load(project_dir=base)
        elif snapshot.exists():
            config = _load(str(snapshot), project_dir=base, base_dir_override=str(base))
        else:
            config = _load(project_dir=base)
    if state.prd:
        config.project.prd = state.prd
    if state.source_dir:
        config.project.source_dir = state.source_dir
    if state.output_dir:
        config.workflow.runs_dir = str(run_dir.parent)
    return config


# --------------------------------------------------------------------------- commands
@app.command("desktop")
def desktop_command(
    config_path: str | None = typer.Option(None, "--config", help="可选的用户配置路径"),
) -> None:
    """打开桌面工作台（会话、设置、任务运行、交付包保存）。"""
    from spec2manual.gui import launch

    launch(config_path)
    raise typer.Exit(0)


@app.command("demo")
def demo_command(
    runs_dir: str | None = typer.Option(None, "--runs-dir", help="产物根目录，默认 ./runs"),
    keep_data: bool = typer.Option(False, "--keep-data", help="保留造数数据，不回滚 SQLite 快照"),
    keep_running: bool = typer.Option(False, "--keep-running", help="保留目标服务进程"),
    headed: bool = typer.Option(False, "--headed", help="显示浏览器窗口"),
) -> None:
    """一键跑通内置 Demo：无需 API Key、无需外部数据库。"""
    try:
        result = run_demo(
            runs_dir=runs_dir,
            keep_data=keep_data,
            keep_running=keep_running,
            headless=not headed,
        )
        if result["state"]["status"] != "completed":
            raise typer.Exit(1)
    except typer.Exit:
        raise
    except KeyboardInterrupt:
        console.print("\n[yellow]已中断。运行目录与检查点已保留，可 resume。[/yellow]")
        raise typer.Exit(130) from None
    except Exception as exc:
        _fail(exc)


@app.command("run")
def run_command(
    prd: str | None = typer.Option(None, "--prd", help="PRD 路径（.md/.txt/.docx/.pdf）"),
    source: str | None = typer.Option(None, "--source", help="目标项目源码目录；与 --prd 可只提供其一"),
    url: str | None = typer.Option(None, "--url", help="已运行系统的网址（PRD+URL 模式）"),
    program: str | None = typer.Option(None, "--program", help="桌面软件可执行程序路径（PRD+程序模式）"),
    program_arg: list[str] | None = typer.Option(None, "--program-arg", help="桌面程序启动参数，可重复"),
    health_path: str | None = typer.Option(None, "--health-path", help="URL 模式健康检查路径，默认 /"),
    config_path: str | None = typer.Option(None, "--config", help="spec2manual.yaml 路径"),
    runs_dir: str | None = typer.Option(None, "--runs-dir", help="运行产物根目录"),
    operation_path: str | None = typer.Option(None, "--operation-path", help="手工操作路径 YAML"),
    seed_plan: str | None = typer.Option(None, "--seed-plan", help="造数规则 YAML"),
    offline: bool = typer.Option(False, "--offline", help="强制离线启发式（不调用 LLM）"),
    yes: bool = typer.Option(False, "--yes", "-y", help="跳过首次配置确认"),
    headed: bool = typer.Option(False, "--headed", help="显示浏览器窗口"),
    browser_channel: str = typer.Option("", "--browser-channel", help="msedge / chrome / 空白自动"),
    no_browser_install: bool = typer.Option(False, "--no-browser-install", help="禁止自动下载浏览器"),
    from_stage: str | None = typer.Option(None, "--from-stage", help="从指定阶段重跑：align/environment/execute/compose"),
    only_stage: str | None = typer.Option(None, "--only-stage", help="只运行指定阶段"),
    force: bool = typer.Option(False, "--force", help="强制重跑已完成阶段"),
    skip: list[str] | None = typer.Option(None, "--skip-stage", help="跳过阶段，可重复"),
    interactive: bool = typer.Option(False, "--interactive-takeover", help="遇到验证码/高危确认时暂停人工接管"),
    confirm_test_db: bool = typer.Option(False, "--confirm-test-db", help="显式确认目标数据库为开发/测试库"),
    keep_data: bool = typer.Option(False, "--keep-data", help="不回滚测试数据"),
    keep_running: bool = typer.Option(False, "--keep-running", help="保留目标服务进程"),
) -> None:
    """根据 PRD 与源码目录执行四阶段工作流。"""
    try:
        config = _load(config_path)
        _apply_run_overrides(
            config,
            prd=prd,
            source=source,
            url=url,
            program=program,
            program_args=program_arg or [],
            health_path=health_path,
            operation_path=operation_path,
            seed_plan=seed_plan,
            headed=headed,
            browser_channel=browser_channel,
            offline=offline,
            no_browser_install=no_browser_install,
        )
        prd_path = config.prd_path
        source_path = config.source_dir
        if prd_path is None and source_path is None:
            raise ConfigError(
                "至少需要 PRD 或源码目录之一。",
                hint="支持：--prd + --url、--prd + --source、仅 --source 三种输入模式。",
            )
        if prd_path is not None and not prd_path.exists():
            raise ConfigError(f"PRD 不存在：{prd_path}")
        if source_path is not None and not source_path.exists():
            raise ConfigError(f"源码目录不存在：{source_path}")
        if not (config.target.base_url or config.target.start_command or config.target.program) and source_path is None:
            raise ConfigError(
                "没有可运行的目标系统，也没有源码目录。",
                hint="请提供 --url、--program、target.start_command，或至少提供 --source 以生成源码模式手册。",
            )
        _confirm_database(config, explicit=confirm_test_db)
        if offline:
            config.llm.offline_mode = True
        available = any(
            provider_reachable(provider)
            for name, provider in config.llm.providers.items()
        )
        if not available and not config.llm.offline_mode:
            _print_first_run_panel()
            raise ConfigError(
                "AI 大模型尚未正确配置，任务不会启动。",
                hint=(
                    "请先运行 `spec2manual init` 或打开桌面工作台「设置」配置协议、Base URL、API Key 与模型；"
                    "如明确只做源码静态分析，请加 --offline。"
                ),
            )
        if config.llm.offline_mode and not offline:
            console.print("[yellow]当前配置为离线模式：仅生成规则/静态内容，不调用 AI 模型。[/yellow]")
        options = _stage_options(
            from_stage=from_stage,
            only_stage=only_stage,
            force=force,
            skip=skip or [],
            interactive=interactive,
            keep_data=keep_data,
            keep_running=keep_running,
            config_path=str(Path(config_path).resolve()) if config_path else "",
        )
        runs_root = _runs_root(runs_dir, config)
        engine = RunEngine.create(
            config,
            prd_path=prd_path,
            source_dir=source_path,
            options=options,
            runs_dir=runs_root,
            progress=_progress_printer,
        )
        state = engine.execute()
        console.print()
        _print_state(state, engine.run_dir)
        if state.status != "completed":
            raise typer.Exit(1)
    except typer.Exit:
        raise
    except KeyboardInterrupt:
        console.print("\n[yellow]已中断，检查点已保存。[/yellow]")
        raise typer.Exit(130) from None
    except Exception as exc:
        _fail(exc)


@app.command("resume")
def resume_command(
    run: str = typer.Argument(..., help="运行目录名、路径或唯一片段"),
    runs_dir: str | None = typer.Option(None, "--runs-dir", help="运行产物根目录"),
    config_path: str | None = typer.Option(None, "--config", help="覆盖配置路径"),
    from_stage: str | None = typer.Option(None, "--from-stage", help="从指定阶段重跑"),
    only_stage: str | None = typer.Option(None, "--only-stage", help="只运行指定阶段"),
    force: bool = typer.Option(False, "--force", help="强制重跑"),
    confirm_test_db: bool = typer.Option(False, "--confirm-test-db", help="显式确认目标数据库为开发/测试库"),
    keep_data: bool = typer.Option(False, "--keep-data", help="不回滚测试数据"),
    keep_running: bool = typer.Option(False, "--keep-running", help="保留目标服务"),
    headed: bool = typer.Option(False, "--headed", help="显示浏览器"),
    offline: bool = typer.Option(False, "--offline", help="明确允许离线启发式续跑"),
) -> None:
    """从检查点继续运行（阶段级断点续跑）。"""
    try:
        runs_root = _runs_root(runs_dir)
        run_dir = _resolve_run_dir(run, runs_root)
        store = RunStore(run_dir)
        state = store.load()
        config = _config_for_resume(run_dir, state, config_path)
        if headed:
            config.automation.headless = False
        if offline:
            config.llm.offline_mode = True
        available = any(provider_reachable(provider) for provider in config.llm.providers.values())
        if not available and not config.llm.offline_mode:
            _print_first_run_panel()
            raise ConfigError(
                "AI 大模型尚未正确配置，无法继续运行。",
                hint="请先在设置中配置模型与 API Key；如明确只做离线重排，请加 --offline。",
            )
        options = _stage_options(
            from_stage=from_stage,
            only_stage=only_stage,
            force=force,
            keep_data=keep_data,
            keep_running=keep_running,
            config_path=config_path or "",
        )
        needs_environment = (
            not state.stage_completed("environment") or "environment" in options.force_stages
        )
        if needs_environment:
            _confirm_database(config, explicit=confirm_test_db)
        engine = RunEngine.resume(config, run_dir, options=options, progress=_progress_printer)
        state = engine.execute()
        console.print()
        _print_state(state, run_dir)
        if state.status not in {"completed"}:
            raise typer.Exit(1)
    except typer.Exit:
        raise
    except KeyboardInterrupt:
        raise typer.Exit(130) from None
    except Exception as exc:
        _fail(exc)


@app.command("status")
def status_command(
    run: str = typer.Argument(..., help="运行目录名、路径或唯一片段"),
    runs_dir: str | None = typer.Option(None, "--runs-dir"),
    json_output: bool = typer.Option(False, "--json", help="输出 JSON"),
) -> None:
    """查看运行状态、阶段检查点与错误。"""
    try:
        run_dir = _resolve_run_dir(run, _runs_root(runs_dir))
        state = RunStore(run_dir).load()
        if json_output:
            console.print_json(json.dumps(state.summary(), ensure_ascii=False))
        else:
            _print_state(state, run_dir)
            console.print(f"[dim]state：{run_dir / 'state.json'}[/dim]")
    except typer.Exit:
        raise
    except Exception as exc:
        _fail(exc)


@app.command("clean")
def clean_command(
    run: str = typer.Argument(..., help="运行目录名、路径或唯一片段"),
    runs_dir: str | None = typer.Option(None, "--runs-dir"),
    config_path: str | None = typer.Option(None, "--config"),
    restore_backup: bool = typer.Option(True, "--restore-backup/--no-restore-backup", help="恢复任务开始前的整库备份"),
    force: bool = typer.Option(False, "--force", help="允许对 attach 的外部服务执行恢复"),
) -> None:
    """停止目标服务，恢复任务开始前的整库备份（或按会话清理测试数据）。"""
    try:
        run_dir = _resolve_run_dir(run, _runs_root(runs_dir))
        store = RunStore(run_dir)
        state = store.load()
        config = _config_for_resume(run_dir, state, config_path)
        report = _cleanup_run(
            run_dir, config, state, restore_backup=restore_backup, force=force
        )
        console.print_json(json.dumps(report, ensure_ascii=False, default=str))
    except typer.Exit:
        raise
    except Exception as exc:
        _fail(exc)


@app.command("restore")
def restore_command(
    run: str = typer.Argument(..., help="运行目录名、路径或唯一片段"),
    runs_dir: str | None = typer.Option(None, "--runs-dir"),
    config_path: str | None = typer.Option(None, "--config"),
    force: bool = typer.Option(False, "--force", help="允许对 attach 的外部服务执行恢复"),
) -> None:
    """一键恢复任务开始前备份的整个数据库。"""
    try:
        run_dir = _resolve_run_dir(run, _runs_root(runs_dir))
        store = RunStore(run_dir)
        state = store.load()
        config = _config_for_resume(run_dir, state, config_path)
        report = _cleanup_run(run_dir, config, state, restore_backup=True, force=force)
        console.print_json(json.dumps(report, ensure_ascii=False, default=str))
    except typer.Exit:
        raise
    except Exception as exc:
        _fail(exc)


def _cleanup_run(
    run_dir: Path,
    config: AppConfig,
    state: RunState,
    *,
    restore_backup: bool,
    force: bool,
) -> dict[str, Any]:
    report: dict[str, Any] = {}
    handle_data = state.environment or {}
    handle = EnvironmentHandle.from_dict(handle_data) if handle_data else None
    if handle and handle.running:
        if handle.attached and not force:
            raise ConfigError(
                "当前运行使用 attach 的外部服务；为避免在服务运行中恢复数据库，已拒绝操作。",
                hint="先手动停止外部服务，或确认风险后加 --force。",
            )
        report["environment"] = EnvironmentManager(config, run_dir).stop(handle)
        handle.running = False
        state.environment = handle.to_dict()
    db_data = state.database or {}
    service = DatabaseService(
        config,
        session_dir=ensure_dir(run_dir / "db_sessions"),
        run_dir=run_dir,
    )
    if restore_backup and db_data.get("backup_path"):
        from spec2manual.tools.db.backup import BackupInfo

        info = BackupInfo(
            backup_id=db_data.get("backup_id") or "pre-task",
            label="pre-task",
            path=db_data["backup_path"],
            format=db_data.get("backup_format") or "",
            backend="",
            size_bytes=int(db_data.get("backup_size") or 0),
            sha256=db_data.get("backup_sha256") or "",
            created_at=db_data.get("backup_created_at") or "",
            dsn_masked=db_data.get("backup_dsn_masked") or "",
        )
        report["database"] = {
            "restored_backup": True,
            "backup_path": info.path,
            **service.restore_backup(info),
        }
    elif db_data.get("session_id"):
        report["database"] = service.cleanup(
            DbCleanupInput(
                session_id=db_data["session_id"],
                dsn=db_data.get("dsn") or None,
                environment=db_data.get("environment") or "test",
                allow_writes=True,
            )
        )
    else:
        report["database"] = {"cleaned": False, "reason": "没有备份或造数会话"}
    report["cleaned_at"] = utc_now_iso()
    state.cleanup = {"manual": True, **report}
    RunStore(run_dir).save(state)
    return report


@app.command("package")
def package_command(
    run: str = typer.Argument(..., help="运行目录名、路径或唯一片段"),
    runs_dir: str | None = typer.Option(None, "--runs-dir"),
    output: str | None = typer.Option(None, "--output", help="zip 输出路径"),
    no_evidence: bool = typer.Option(False, "--no-evidence", help="不打包证据截图"),
) -> None:
    """把运行产物打包成单个交付 zip。"""
    try:
        from spec2manual.bundle import create_delivery_zip

        run_dir = _resolve_run_dir(run, _runs_root(runs_dir))
        destination = Path(output).expanduser().resolve() if output else None
        path = create_delivery_zip(run_dir, destination, include_evidence=not no_evidence)
        console.print(f"[green]交付包已生成：[/green]{path}")
    except Exception as exc:
        _fail(exc)


@app.command("init")
def init_command(
    provider: str = typer.Option("", "--provider", help="cloud / ollama / lmstudio / vllm / offline"),
    protocol: str = typer.Option("chat", "--protocol", help="chat / responses / anthropic / gemini"),
    base_url: str = typer.Option("", "--base-url", help="OpenAI 兼容 / Anthropic / Gemini Base URL"),
    model: str = typer.Option("", "--model", help="模型名称"),
    api_key: str = typer.Option("", "--api-key", help="API Key（推荐使用环境变量）"),
    vision: bool | None = typer.Option(None, "--vision/--no-vision", help="模型是否支持图片"),
    scope: str = typer.Option("user", "--scope", help="user 或 project 配置位置"),
    non_interactive: bool = typer.Option(False, "--non-interactive", help="无交互"),
    test: bool = typer.Option(False, "--test", help="保存后做一次真实调用测试"),
) -> None:
    """首次配置向导：云端 API 或本地 OpenAI 兼容模型。"""
    try:
        setup_logging(level="WARNING")
        if not provider:
            if non_interactive:
                raise ConfigError("非交互模式必须指定 --provider。")
            provider = _wizard_choose_provider()
        provider = provider.lower().strip()
        if provider in {"openai", "openai_compatible", "custom"}:
            provider = "cloud"
        if provider not in {"cloud", "ollama", "lmstudio", "vllm", "offline"}:
            raise ConfigError(f"未知 provider：{provider}")
        if provider == "offline":
            config = AppConfig()
            config.llm.offline_mode = True
            config_path = _init_target_path(scope)
            save_config(config, config_path)
            console.print(f"[green]已启用离线模式[/green]：{config_path}")
            console.print("运行：spec2manual demo  或  spec2manual run --prd ... --source ...")
            return

        defaults = {
            "cloud": ("https://api.openai.com/v1", "gpt-4o-mini"),
            "ollama": ("http://127.0.0.1:11434/v1", "qwen2.5:7b"),
            "lmstudio": ("http://127.0.0.1:1234/v1", "local-model"),
            "vllm": ("http://127.0.0.1:8000/v1", "local-model"),
        }
        if protocol == "anthropic":
            defaults["cloud"] = ("https://api.anthropic.com", "claude-3-5-sonnet-20241022")
        elif protocol == "gemini":
            defaults["cloud"] = ("https://generativelanguage.googleapis.com", "gemini-1.5-flash")
        default_base, default_model = defaults[provider]
        if not non_interactive:
            base_url = base_url or typer.prompt("Base URL", default=default_base)
            model = model or typer.prompt("模型名称", default=default_model)
            if provider == "cloud" and not api_key:
                api_key = getpass.getpass("API Key（输入不回显，可留空稍后用环境变量）：").strip()
            if vision is None:
                vision = typer.confirm("该模型支持图片输入（视觉）吗？", default=(provider == "cloud"))
        base_url = base_url or default_base
        model = model or default_model
        supports_vision = bool(vision) if vision is not None else (provider == "cloud")
        config = AppConfig()
        config.llm = LlmConfig(
            default_provider=provider,
            offline_mode=False,
            providers={
                provider: ProviderConfig(
                    type=provider,
                    protocol=protocol if protocol in {"chat", "responses", "anthropic", "gemini"} else "chat",
                    base_url=base_url,
                    model=model,
                    supports_vision=supports_vision,
                    api_key_env="SPEC2MANUAL_API_KEY",
                )
            },
            stages={stage: provider for stage in STAGES},
        )
        config_path = _init_target_path(scope)
        save_config(config, config_path)
        if api_key:
            env_path = config_path.parent / ".env"
            _append_env(env_path, "SPEC2MANUAL_API_KEY", api_key)
            os.environ.setdefault("SPEC2MANUAL_API_KEY", api_key)
            console.print(f"[green]API Key 已写入[/green]：{env_path}（请勿提交到 Git）")
        if test:
            from spec2manual.llm.router import LlmService

            service = LlmService(config)
            response = service.complete_text(
                "planning",
                system="你是连通性测试助手。",
                user="只回复两个字：正常。",
                strict=True,
                max_tokens=8,
            )
            console.print(f"[green]模型连通性测试通过[/green]：{response.text.strip()[:80] if response else '无返回'}")
            service.close()
        console.print(f"[green]配置已保存[/green]：{config_path}")
        console.print(
            "下一步：编辑 spec2manual.yaml 配置 project.prd / target.start_command / database.dsn，"
            "然后运行 [cyan]spec2manual run[/cyan]。"
        )
    except typer.Exit:
        raise
    except Exception as exc:
        _fail(exc)


@app.command("doctor")
def doctor_command(
    config_path: str | None = typer.Option(None, "--config"),
    check_browser: bool = typer.Option(True, "--browser/--no-browser", help="实际启动浏览器检查"),
    live: bool = typer.Option(False, "--live", help="真实调用一次 LLM"),
) -> None:
    """环境自检：Python、模型、后台浏览器、数据库沙箱。"""
    config: AppConfig | None = None
    try:
        config = _load(config_path)
    except Exception as exc:
        console.print(f"[yellow]配置未加载：{exc}[/yellow]")
    table = Table(title="Spec2Manual Doctor", header_style="bold cyan")
    table.add_column("项目")
    table.add_column("状态")
    table.add_column("详情", overflow="fold")
    table.add_row("Python", "✅", f"{sys.version.split()[0]} · {sys.executable}")
    table.add_row("Spec2Manual", "✅", __version__)
    table.add_row("配置", "✅" if config else "❌", str(config.base_dir) if config else "无有效配置")
    try:
        import playwright

        table.add_row("Playwright", "✅", getattr(playwright, "__version__", "installed"))
    except Exception as exc:
        table.add_row("Playwright", "❌", str(exc))
    if config:
        for row in provider_status(config):
            status = "✅" if row["available"] else "⚠️"
            detail = f"{row['kind']} · {row['base_url']} · {row['model']}"
            if row["available"] and row["kind"] in {"ollama", "lmstudio", "vllm"}:
                try:
                    import httpx

                    probe_url = row["base_url"].rstrip("/") + "/models"
                    with httpx.Client(timeout=2.0) as client:
                        probe = client.get(probe_url)
                    if probe.status_code >= 400:
                        status = "⚠️"
                        detail += f" · 本地服务返回 HTTP {probe.status_code}"
                except Exception:
                    status = "⚠️"
                    detail += " · 本地服务未启动（配置存在但不可连接）"
            if row["issue"]:
                detail += f" · {row['issue']}"
            table.add_row(f"LLM/{row['name']}", status, detail)
        if live and config.llm.offline_mode:
            table.add_row("LLM 实测", "⏭", "offline_mode=true")
        elif live:
            try:
                from spec2manual.llm.router import LlmService

                service = LlmService(config)
                response = service.complete_text(
                    "planning", system="连通性测试", user="只回复：正常。", strict=True, max_tokens=8
                )
                table.add_row("LLM 实测", "✅", (response.text.strip()[:60] if response else "无返回"))
                service.close()
            except Exception as exc:
                table.add_row("LLM 实测", "❌", str(exc))
        if check_browser:
            try:
                from spec2manual.automation.browser import BrowserSession

                original = config.automation.auto_install_browser
                config.automation.auto_install_browser = False
                session = BrowserSession(config).start()
                info = session.info
                session.close()
                table.add_row("浏览器", "✅", f"{info.get('channel')} · {info.get('version')}")
                config.automation.auto_install_browser = original
            except Exception as exc:
                table.add_row("浏览器", "❌", str(exc))
        try:
            if config.database.dsn:
                service = DatabaseService(
                    config, session_dir=app_home() / "doctor_sessions"
                )
                result = service.test(DbTestInput())
                table.add_row("数据库", "✅", f"{result['target']['backend']} · {result['table_count']} 张表")
            else:
                table.add_row("数据库", "⏭", "未配置 database.dsn")
        except Exception as exc:
            table.add_row("数据库", "⚠️", str(exc))
        try:
            from spec2manual.tools.screenshot.service import ScreenshotService

            status_data = ScreenshotService(config.screenshot).status()
            table.add_row(
                "截图标注",
                "✅",
                f"Pillow · {status_data.get('annotations')} · font={status_data.get('font')}",
            )
        except Exception as exc:
            table.add_row("截图标注", "⚠️", str(exc))
    console.print(table)
    if not config:
        console.print("[yellow]运行 [cyan]spec2manual init[/cyan] 配置模型，或 [cyan]spec2manual demo[/cyan] 直接体验。[/yellow]")


@app.command("setup")
def setup_command(
    browsers: bool = typer.Option(False, "--browsers", help="下载 Playwright Chromium"),
    check: bool = typer.Option(False, "--check", help="只检查浏览器"),
) -> None:
    """安装运行依赖（浏览器驱动等）。"""
    try:
        if check:
            from spec2manual.automation.browser import BrowserSession

            config = _load()
            session = BrowserSession(config).start()
            console.print(f"[green]浏览器可用：[/green]{session.info}")
            session.close()
            return
        if browsers or not check:
            if getattr(sys, "frozen", False):
                raise ConfigError("发布版已内置 Chromium；如浏览器损坏，请重新解压发布包。")
            console.print("[cyan]安装 Playwright Chromium（首次约 1-2 分钟）…[/cyan]")
            result = subprocess.run(
                [sys.executable, "-m", "playwright", "install", "chromium"],
                check=False,
            )
            if result.returncode != 0:
                raise RuntimeError("playwright install 失败，请检查网络或代理。")
            console.print("[green]浏览器安装完成。[/green]")
    except Exception as exc:
        _fail(exc)


@tools_app.command("list")
def tools_list(
    tag: str | None = typer.Option(None, "--tag", help="db / screenshot"),
    json_output: bool = typer.Option(False, "--json"),
) -> None:
    """列出内置工具及 JSON Schema。"""
    registry = build_default_registry()
    schemas = registry.schemas(tag)
    if json_output:
        console.print_json(json.dumps(schemas, ensure_ascii=False))
        return
    table = Table(title="内置工具", header_style="bold cyan")
    table.add_column("名称")
    table.add_column("说明", overflow="fold")
    table.add_column("标签")
    for spec in registry.list(tag):
        table.add_row(spec.name, spec.description, ", ".join(spec.tags))
    console.print(table)


@tools_app.command("call")
def tools_call(
    name: str = typer.Argument(..., help="工具名称"),
    args_json: str = typer.Option("{}", "--args", help="输入 JSON 或 @file.json"),
    config_path: str | None = typer.Option(None, "--config"),
    json_output: bool = typer.Option(False, "--json"),
) -> None:
    """调用内置工具（数据库 / 截图标注）。"""
    try:
        config = _load(config_path)
        payload: Any
        if args_json.startswith("@"):
            payload = json.loads(Path(args_json[1:]).read_text(encoding="utf-8"))
        else:
            payload = json.loads(args_json)
        if not isinstance(payload, dict):
            raise ConfigError("--args 必须是 JSON 对象。")
        ctx = ToolContext(
            config=config,
            base_dir=config.base_dir,
            session_dir=ensure_dir(app_home() / "tool_sessions"),
        )
        result = build_default_registry().call(name, payload, ctx)
        data = result.to_dict()
        if json_output:
            console.print_json(json.dumps(data, ensure_ascii=False, default=str))
        else:
            console.print(f"[bold]{'✅' if result.ok else '❌'} {name}[/bold] {result.message or result.error}")
            console.print_json(json.dumps(data, ensure_ascii=False, default=str))
        if not result.ok:
            raise typer.Exit(1)
    except typer.Exit:
        raise
    except Exception as exc:
        _fail(exc)


@app.command(
    "run-py",
    hidden=True,
    context_settings={"allow_extra_args": True, "ignore_unknown_options": True},
)
def run_py_command(ctx: typer.Context) -> None:
    """Hidden frozen-runtime helper: execute a Python script or module."""
    import runpy

    args = list(ctx.args)
    if not args:
        console.print("[red]run-py 需要脚本路径或 -m 模块名。[/red]")
        raise typer.Exit(2)
    try:
        if args[0] == "-m" and len(args) >= 2:
            module = args[1]
            sys.argv = [module, *args[2:]]
            runpy.run_module(module, run_name="__main__", alter_sys=True)
        else:
            script = args[0]
            sys.argv = [script, *args[1:]]
            runpy.run_path(script, run_name="__main__")
    except SystemExit:
        raise
    except Exception as exc:
        print(f"run-py error: {type(exc).__name__}: {exc}", file=sys.stderr)
        raise typer.Exit(1) from exc


@app.command("mcp")
def mcp_command(
    config_path: str | None = typer.Option(None, "--config"),
) -> None:
    """以 MCP stdio 服务暴露内置数据库与截图工具。"""
    try:
        config = _load(config_path)
        setup_logging(level="WARNING", json_console=True)
        from spec2manual.mcp_server import run_mcp_server

        code = run_mcp_server(config, config_path=config_path or "")
    except Exception as exc:
        # stderr only: stdout is reserved for MCP JSON-RPC.
        print(f"spec2manual mcp error: {exc}", file=sys.stderr)
        raise typer.Exit(1) from None
    raise typer.Exit(code)


# --------------------------------------------------------------------------- init helpers
def _wizard_choose_provider() -> str:
    console.print(
        Panel(
            "\n".join(
                [
                    "[bold]选择模型接入方式[/bold]",
                    "1. 云端 OpenAI 兼容 API（OpenAI / DeepSeek / Qwen / Moonshot 等）",
                    "2. 本机 Ollama",
                    "3. 本机 LM Studio",
                    "4. 本机 vLLM",
                    "5. 暂不配置（离线启发式）",
                ]
            ),
            title="Spec2Manual 首次配置",
            border_style="cyan",
        )
    )
    choice = typer.prompt("请输入序号", default="2")
    return {
        "1": "cloud",
        "2": "ollama",
        "3": "lmstudio",
        "4": "vllm",
        "5": "offline",
    }.get(choice.strip(), "ollama")


def _init_target_path(scope: str) -> Path:
    if scope not in {"user", "project"}:
        raise ConfigError("--scope 仅支持 user / project")
    if scope == "project":
        return (Path.cwd() / "spec2manual.yaml").resolve()
    path = user_config_path()
    ensure_dir(path.parent)
    return path


def _append_env(path: Path, key: str, value: str) -> None:
    ensure_dir(path.parent)
    lines: list[str] = []
    if path.exists():
        text = path.read_text(encoding="utf-8")
        lines = [
            line for line in text.splitlines()
            if not line.strip().startswith(f"{key}=")
        ]
    lines.append(f"{key}={value}")
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")


def _progress_printer(stage: str, message: str, fields: dict[str, Any]) -> None:
    title = STAGE_TITLES.get(stage, stage)
    console.print(f"[dim]{title}[/dim] · {message}", highlight=False)
