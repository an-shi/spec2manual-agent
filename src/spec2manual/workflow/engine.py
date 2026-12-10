"""Checkpointed multi-stage workflow engine with cleanup and resume."""

from __future__ import annotations

import logging
import time
from pathlib import Path
from typing import Any

from spec2manual.config import AppConfig, save_config
from spec2manual.env_manager import EnvironmentHandle, EnvironmentManager
from spec2manual.errors import WorkflowError
from spec2manual.llm.router import LlmService
from spec2manual.logging_utils import EventLog
from spec2manual.tools.db.models import DbCleanupInput
from spec2manual.utils import atomic_write_json, ensure_dir, slugify, utc_now_iso
from spec2manual.workflow.context import ProgressCallback, RunContext
from spec2manual.workflow.control import RunControl
from spec2manual.workflow.models import StageOptions
from spec2manual.workflow.stages.base import stage_registry
from spec2manual.workflow.state import STAGE_ORDER, RunState, RunStore

logger = logging.getLogger("spec2manual.workflow.engine")
STAGE_DEPENDENCIES = {
    "align": (),
    "environment": ("align",),
    "execute": ("align", "environment"),
    "compose": ("align", "environment", "execute"),
}


class RunEngine:
    def __init__(
        self,
        *,
        config: AppConfig,
        state: RunState,
        run_dir: Path,
        options: StageOptions | None = None,
        progress: ProgressCallback | None = None,
        control: RunControl | None = None,
    ) -> None:
        self.config = config
        self.run_dir = run_dir.resolve()
        self.store = RunStore(self.run_dir)
        self.state = state
        self.options = options or StageOptions()
        self.progress = progress
        self.control = control or RunControl()
        self.llm = LlmService(config)
        self.events = EventLog(self.run_dir / "logs" / "events.jsonl")
        self.logger = logging.getLogger("spec2manual.workflow")
        self._file_handler: logging.Handler | None = None

    # ------------------------------------------------------------------ factory
    @classmethod
    def create(
        cls,
        config: AppConfig,
        *,
        prd_path: Path | None,
        source_dir: Path | None,
        options: StageOptions | None = None,
        runs_dir: Path | None = None,
        run_id: str | None = None,
        prepared_run_dir: Path | None = None,
        progress: ProgressCallback | None = None,
        control: RunControl | None = None,
    ) -> RunEngine:
        runs_dir = runs_dir or config.resolve_path(config.workflow.runs_dir)
        ensure_dir(runs_dir)
        if prepared_run_dir is not None:
            run_dir = ensure_dir(prepared_run_dir.resolve())
            run_id = run_dir.name
        else:
            if not run_id:
                run_id = f"{time.strftime('%Y%m%d-%H%M%S')}-{slugify(config.project_name)}"
            base = run_id
            suffix = 2
            while (runs_dir / run_id).exists():
                run_id = f"{base}-{suffix}"
                suffix += 1
            run_dir = ensure_dir(runs_dir / run_id)
        state = RunState.create(
            run_id,
            project=config.project_name,
            prd=str(prd_path) if prd_path else "",
            source_dir=str(source_dir) if source_dir else "",
            output_dir=str(run_dir / "output"),
        )
        state.inputs = {
            "base_dir": str(config.base_dir),
            "prd": str(prd_path) if prd_path else "",
            "source_dir": str(source_dir) if source_dir else "",
            "runs_dir": str(runs_dir),
            "config_path": options.config_path if options else "",
        }
        store = RunStore(run_dir)
        store.save(state)
        ensure_dir(run_dir / "artifacts")
        save_config(config, run_dir / "artifacts" / "config.resolved.yaml", include_secrets=False)
        atomic_write_json(run_dir / "artifacts" / "config.public.json", config.public_dict())
        engine = cls(
            config=config,
            state=state,
            run_dir=run_dir,
            options=options,
            progress=progress,
            control=control,
        )
        engine.events.emit("run_created", run_id=run_id, project=config.project_name)
        return engine

    @classmethod
    def resume(
        cls,
        config: AppConfig,
        run_dir: Path,
        *,
        options: StageOptions | None = None,
        progress: ProgressCallback | None = None,
        control: RunControl | None = None,
    ) -> RunEngine:
        store = RunStore(run_dir)
        state = store.load()
        state.status = "running"
        state.errors = []
        store.save(state)
        engine = cls(
            config=config,
            state=state,
            run_dir=run_dir,
            options=options,
            progress=progress,
            control=control,
        )
        engine.events.emit("run_resumed", run_id=state.run_id)
        return engine

    # ------------------------------------------------------------------ tty log
    def _attach_file_log(self) -> None:
        path = self.run_dir / "logs" / "run.log"
        ensure_dir(path.parent)
        handler = logging.FileHandler(path, encoding="utf-8")
        handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(name)s %(message)s"))
        handler.setLevel(logging.DEBUG)
        logging.getLogger("spec2manual").addHandler(handler)
        self._file_handler = handler

    def _detach_file_log(self) -> None:
        if self._file_handler is not None:
            try:
                logging.getLogger("spec2manual").removeHandler(self._file_handler)
                self._file_handler.close()
            except Exception:
                pass
            self._file_handler = None

    # ------------------------------------------------------------------ execute
    def execute(self) -> RunState:
        self._attach_file_log()
        stages = stage_registry()
        self.state.status = "running"
        self.state.errors = []
        self.state.finished_at = ""
        self.store.save(self.state)
        self.events.emit("run_started", run_id=self.state.run_id)
        failed = False
        interrupted = False
        try:
            for name in STAGE_ORDER:
                self.control.wait_if_paused()
                stage = stages[name]
                if not self._should_run(name):
                    self.logger.info("跳过阶段：%s（%s）", stage.title, name)
                    continue
                self.state.mark_stage(name, status="running")
                self.store.save(self.state)
                self.events.emit("stage_started", stage=name, title=stage.title)
                if self.progress:
                    self.progress(name, f"开始：{stage.title}", {})
                started = time.monotonic()
                try:
                    ctx = RunContext(
                        config=self.config,
                        state=self.state,
                        store=self.store,
                        options=self.options,
                        llm=self.llm,
                        run_dir=self.run_dir,
                        logger=logging.getLogger(f"spec2manual.workflow.{name}"),
                        events=self.events,
                        progress=self.progress,
                        control=self.control,
                    )
                    result = stage.run(ctx)
                    self.control.wait_if_paused()
                    self.state.artifacts.update(result.artifacts)
                    if result.context:
                        self.state.context.update(result.context)
                    self.state.mark_stage(
                        name,
                        status="completed",
                        artifacts=result.artifacts,
                        warnings=result.warnings,
                    )
                    self.store.save(self.state)
                    elapsed = time.monotonic() - started
                    self.events.emit(
                        "stage_completed",
                        stage=name,
                        elapsed_s=round(elapsed, 2),
                        artifacts=result.artifacts,
                        warnings=result.warnings,
                    )
                    self.logger.info("阶段完成：%s（%.1fs）", stage.title, elapsed)
                except KeyboardInterrupt:
                    self.state.mark_stage(name, status="failed", error="用户中断")
                    self.state.errors.append(f"{name}: 用户中断")
                    self.state.status = "interrupted"
                    self.store.save(self.state)
                    self.events.emit("stage_interrupted", stage=name)
                    interrupted = True
                    raise
                except Exception as exc:
                    failed = True
                    message = f"{type(exc).__name__}: {exc}"
                    self.state.mark_stage(name, status="failed", error=message)
                    self.state.errors.append(f"{name}: {message}")
                    self.store.save(self.state)
                    self.events.emit("stage_failed", stage=name, error=message)
                    self.logger.error("阶段失败：%s：%s", stage.title, exc)
                    if self.config.workflow.fail_fast:
                        for remaining in STAGE_ORDER[STAGE_ORDER.index(name) + 1 :]:
                            if self.state.stages[remaining].status == "pending":
                                self.state.mark_stage(
                                    remaining,
                                    status="skipped",
                                    error=f"前置阶段 {name} 失败",
                                )
                        self.store.save(self.state)
                        break
        finally:
            try:
                self._finalize(cleanup_enabled=self._cleanup_enabled())
            except Exception as exc:
                self.logger.error("清理阶段异常：%s", exc)
                self.state.errors.append(f"cleanup: {exc}")
            self.state.finished_at = utc_now_iso()
            statuses = [stage.status for stage in self.state.stages.values()]
            if interrupted:
                self.state.status = "interrupted"
            elif failed or "failed" in statuses:
                self.state.status = "failed"
            elif all(stage.status == "completed" for name, stage in self.state.stages.items() if name in STAGE_ORDER):
                self.state.status = "completed"
            else:
                self.state.status = "partial"
            self.state.llm = self.llm.health()
            self.store.save(self.state)
            self.events.emit(
                "run_finished",
                status=self.state.status,
                errors=self.state.errors,
                cleanup=self.state.cleanup,
            )
            self.llm.close()
            self._detach_file_log()
        return self.state

    def _should_run(self, name: str) -> bool:
        if self.options.only_stages and name not in self.options.only_stages:
            return False
        if name in self.options.skip_stages or name in self.config.workflow.skip_stages:
            return False
        if self.state.stage_completed(name) and name not in self.options.force_stages and name not in self.config.workflow.force_stages:
            return False
        for dependency in STAGE_DEPENDENCIES.get(name, ()):
            dep_state = self.state.stages.get(dependency)
            if dep_state is None or dep_state.status != "completed":
                self.logger.warning("跳过阶段 %s：前置阶段 %s 未完成", name, dependency)
                self.events.emit("stage_dependency_missing", stage=name, dependency=dependency)
                self.state.mark_stage(name, status="skipped", error=f"前置阶段 {dependency} 未完成")
                self.store.save(self.state)
                return False
        return True

    def _cleanup_enabled(self) -> bool:
        if self.options.cleanup is not None:
            return self.options.cleanup
        return self.config.workflow.cleanup_on_finish and self.config.database.cleanup_on_finish

    # ------------------------------------------------------------------ cleanup
    def _finalize(self, *, cleanup_enabled: bool) -> None:
        report: dict[str, Any] = {"enabled": cleanup_enabled, "started_at": utc_now_iso()}
        env_report: dict[str, Any] = {}
        db_report: dict[str, Any] = {}
        env_stop_failed = False
        env_data = self.state.environment or {}
        env_handle = EnvironmentHandle.from_dict(env_data) if env_data else None
        if env_handle and env_handle.running:
            if self.options.keep_running:
                env_report = {"stopped": False, "reason": "keep_running"}
            else:
                try:
                    env_report = EnvironmentManager(self.config, self.run_dir).stop(env_handle)
                except Exception as exc:
                    env_report = {"stopped": False, "error": str(exc)}
                    env_stop_failed = True
                    self.state.errors.append(f"停止目标服务失败：{exc}")
            if not self.options.keep_running:
                env_handle.running = False
                self.state.environment = env_handle.to_dict()
                self.store.save(self.state)
        report["environment"] = env_report

        db_data = self.state.database or {}
        if cleanup_enabled and db_data.get("session_id"):
            if self.options.keep_running:
                db_report = {"cleaned": False, "reason": "目标服务仍在运行；为避免破坏数据一致性已跳过回滚。"}
            elif env_handle is not None and env_handle.attached:
                db_report = {
                    "cleaned": False,
                    "reason": "使用外部已运行服务（attach），未自动回滚数据库；请停止服务后执行 clean。",
                }
            elif env_stop_failed:
                db_report = {
                    "cleaned": False,
                    "reason": "目标服务停止失败；为避免连接中恢复数据库，已跳过回滚。",
                }
            else:
                try:
                    from spec2manual.tools.db.backup import BackupInfo
                    from spec2manual.tools.db.engine import DatabaseService

                    service = DatabaseService(
                        self.config,
                        session_dir=ensure_dir(self.run_dir / "db_sessions"),
                        run_dir=self.run_dir,
                    )
                    if db_data.get("backup_path"):
                        backup_info = BackupInfo(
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
                        restore = service.restore_backup(backup_info)
                        db_report = {
                            "restored_backup": True,
                            "backup_path": db_data["backup_path"],
                            **restore,
                        }
                    elif db_data.get("session_id"):
                        db_report = service.cleanup(
                            DbCleanupInput(
                                session_id=db_data["session_id"],
                                dsn=db_data.get("dsn") or None,
                                environment=db_data.get("environment") or "test",
                                allow_writes=True,
                            )
                        )
                        db_report = {"cleaned": True, **db_report}
                    else:
                        db_report = {"cleaned": False, "reason": "没有造数会话或备份"}
                except Exception as exc:
                    db_report = {"cleaned": False, "error": str(exc)}
                    self.state.errors.append(f"测试数据回滚失败：{exc}")
                    self.logger.error("测试数据回滚失败：%s", exc)
        elif cleanup_enabled:
            db_report = {"cleaned": False, "reason": "没有造数会话"}
        report["database"] = db_report
        report["finished_at"] = utc_now_iso()
        if not cleanup_enabled:
            report["reason"] = "--keep-data / cleanup_on_finish=false"
        self.state.cleanup = report
        self.store.save(self.state)
        self.events.emit("cleanup_finished", **report)


# --------------------------------------------------------------------------- helpers
def resume_engine_from_config(config: AppConfig, run_dir: Path, options: StageOptions | None = None) -> RunEngine:
    state = RunStore(run_dir).load()
    if state.prd and not Path(state.prd).exists():
        raise WorkflowError(f"原运行使用的 PRD 已不存在：{state.prd}")
    return RunEngine.resume(config, run_dir, options=options)


def format_state_summary(state: RunState) -> list[tuple[str, str, str]]:
    rows: list[tuple[str, str, str]] = []
    for name in STAGE_ORDER:
        stage = state.stages.get(name)
        if not stage:
            continue
        rows.append((stage.title, stage.status, stage.error or ""))
    return rows
