"""Target application lifecycle: start, health-check, log capture, graceful stop."""

from __future__ import annotations

import logging
import os
import re
import shlex
import subprocess
import sys
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

import httpx

from spec2manual.config import AppConfig
from spec2manual.errors import WorkflowError
from spec2manual.utils import (
    clip_text,
    ensure_dir,
    find_free_port,
    kill_process_tree,
    port_is_open,
    render_template,
    utc_now_iso,
    wait_for_http,
)

logger = logging.getLogger("spec2manual.environment")


@dataclass
class EnvironmentHandle:
    pid: int | None
    port: int | None
    base_url: str
    health_url: str
    started_at: str
    command: list[str]
    log_file: str
    attached: bool = False
    running: bool = True

    def to_dict(self) -> dict[str, Any]:
        return {
            "pid": self.pid,
            "port": self.port,
            "base_url": self.base_url,
            "health_url": self.health_url,
            "started_at": self.started_at,
            "command": self.command,
            "log_file": self.log_file,
            "attached": self.attached,
            "running": self.running,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> EnvironmentHandle:
        return cls(
            pid=data.get("pid"),
            port=data.get("port"),
            base_url=data.get("base_url", ""),
            health_url=data.get("health_url", ""),
            started_at=data.get("started_at", ""),
            command=data.get("command", []),
            log_file=data.get("log_file", ""),
            attached=bool(data.get("attached", False)),
            running=bool(data.get("running", False)),
        )


def _split_command(command: str) -> list[str]:
    if not command.strip():
        return []
    if sys.platform == "win32":
        parts = shlex.split(command, posix=False)
        return [part[1:-1] if len(part) >= 2 and part[0] == part[-1] and part[0] in "\"'" else part for part in parts]
    return shlex.split(command)


def _tail(path: Path, lines: int = 40) -> str:
    try:
        content = path.read_text(encoding="utf-8", errors="ignore").splitlines()
        return "\n".join(content[-lines:])
    except OSError:
        return ""


class EnvironmentManager:
    def __init__(self, config: AppConfig, run_dir: Path) -> None:
        self.config = config
        self.run_dir = run_dir
        self.log_path = ensure_dir(run_dir / "logs") / "target-app.log"

    def _resolve_port(self) -> int:
        base_url = self.config.target.base_url
        match = re.search(r"\{port\}", base_url) or re.search(r"\{port\}", self.config.target.start_command)
        if match:
            return find_free_port()
        if base_url:
            parsed = urlparse(base_url)
            if parsed.port:
                return parsed.port
        return find_free_port()

    @staticmethod
    def _render_target(value: str, context: dict[str, Any]) -> str:
        """Support both {port} placeholders (target config) and {{ base_url }}."""
        rendered = render_template(value, context)
        return re.sub(
            r"\{(python|port|db|cwd|base_url|project)\}",
            lambda match: str(context.get(match.group(1), match.group(0))),
            rendered,
        )

    def _render_context(self, port: int) -> dict[str, Any]:
        db_path = ""
        if self.config.database.dsn.startswith("sqlite:///"):
            db_path = self.config.database.dsn[len("sqlite:///") :]
        python_cmd = f'"{sys.executable}"'
        if getattr(sys, "frozen", False):
            # The frozen exe is not a Python interpreter; route `{python}`
            # script/module launches through the hidden `run-py` command.
            python_cmd = f'"{sys.executable}" run-py'
        cwd = str(self.config.resolve_path(self.config.target.cwd or self.config.target.source_dir or "."))
        return {
            "port": port,
            "python": python_cmd,
            "db": f'"{db_path}"' if db_path else "",
            "cwd": f'"{cwd}"',
            "base_url": f"http://127.0.0.1:{port}",
            "project": self.config.project_name,
        }

    def start(self) -> EnvironmentHandle:
        target = self.config.target
        port = self._resolve_port()
        context = self._render_context(port)
        base_url = self._render_target(target.base_url or "http://127.0.0.1:{port}", context).rstrip("/")
        health_path = target.health_path or "/health"
        if not health_path.startswith("/"):
            health_path = "/" + health_path
        health_url = base_url + health_path
        command_text = self._render_target(target.start_command, context).strip()
        command = _split_command(command_text)
        log_file = str(self.log_path)
        cwd = self.config.resolve_path(target.cwd or target.source_dir or ".")
        env = os.environ.copy()
        env.update({k: str(v) for k, v in target.env.items()})
        env.setdefault("PYTHONUNBUFFERED", "1")
        env.setdefault("PYTHONUTF8", "1")
        env.setdefault("PYTHONIOENCODING", "utf-8")
        if not cwd.exists():
            raise WorkflowError(f"目标工作目录不存在：{cwd}")

        if target.program:
            program = self.config.resolve_path(target.program)
            if not program.exists():
                raise WorkflowError(f"桌面程序不存在：{program}")
            program_args = [self._render_target(str(arg), context) for arg in target.program_args]
            log_handle = self.log_path.open("a", encoding="utf-8", errors="replace")
            kwargs: dict[str, Any] = {
                "cwd": str(cwd),
                "env": env,
                "stdin": subprocess.DEVNULL,
                "stdout": log_handle,
                "stderr": subprocess.STDOUT,
            }
            if sys.platform == "win32":
                kwargs["creationflags"] = subprocess.CREATE_NEW_PROCESS_GROUP
            else:
                kwargs["start_new_session"] = True
            logger.info("启动桌面程序：%s %s", program, " ".join(program_args))
            try:
                process = subprocess.Popen([str(program), *program_args], **kwargs)
            except Exception as exc:
                log_handle.close()
                raise WorkflowError(f"桌面程序启动失败：{exc}") from exc
            log_handle.close()
            time.sleep(1.5)
            if process.poll() is not None:
                tail = _tail(self.log_path)
                raise WorkflowError(
                    f"桌面程序启动后立即退出（exit={process.returncode}）。\n最近日志：\n{clip_text(tail, 3000)}"
                )
            return EnvironmentHandle(
                pid=process.pid,
                port=None,
                base_url="",
                health_url="",
                started_at=utc_now_iso(),
                command=[str(program), *program_args],
                log_file=log_file,
                running=True,
            )

        if not command:
            if not base_url:
                raise WorkflowError("未配置 target.start_command、target.base_url 或 target.program。")
            logger.info("未提供启动命令，复用已运行服务：%s", base_url)
            if not wait_for_http(health_url, timeout_s=min(10, target.startup_timeout_s)):
                raise WorkflowError(
                    f"目标服务健康检查失败：{health_url}",
                    hint="请先启动目标系统，或在 target.start_command 中配置启动命令。",
                )
            return EnvironmentHandle(
                pid=None,
                port=port,
                base_url=base_url,
                health_url=health_url,
                started_at=utc_now_iso(),
                command=[],
                log_file=log_file,
                attached=True,
                running=True,
            )

        cwd = self.config.resolve_path(target.cwd or target.source_dir or ".")
        if not cwd.exists():
            raise WorkflowError(f"目标项目目录不存在：{cwd}")
        env = os.environ.copy()
        env.update({k: str(v) for k, v in target.env.items()})
        env.setdefault("PYTHONUNBUFFERED", "1")
        env.setdefault("PYTHONUTF8", "1")
        env.setdefault("PYTHONIOENCODING", "utf-8")
        if port:
            env.setdefault("PORT", str(port))

        self.log_path.write_text(
            f"# Spec2Manual target log\n# started: {utc_now_iso()}\n# cwd: {cwd}\n# command: {command}\n\n",
            encoding="utf-8",
        )
        log_handle = self.log_path.open("a", encoding="utf-8", errors="replace")
        kwargs: dict[str, Any] = {
            "cwd": str(cwd),
            "env": env,
            "stdin": subprocess.DEVNULL,
            "stdout": log_handle,
            "stderr": subprocess.STDOUT,
        }
        if sys.platform == "win32":
            kwargs["creationflags"] = (
                subprocess.CREATE_NEW_PROCESS_GROUP | subprocess.CREATE_NO_WINDOW
            )
        else:
            kwargs["start_new_session"] = True
        logger.info("启动目标服务：%s（cwd=%s, port=%s）", " ".join(command), cwd, port)
        try:
            process = subprocess.Popen(command, **kwargs)
        except FileNotFoundError as exc:
            log_handle.close()
            raise WorkflowError(
                f"启动命令不存在：{command[0]}",
                hint="确认依赖已安装，或使用绝对路径 / {python} 占位符。",
            ) from exc
        except Exception as exc:
            log_handle.close()
            raise WorkflowError(f"目标服务启动失败：{exc}") from exc
        log_handle.close()

        def stopped() -> bool:
            return process.poll() is not None

        healthy = wait_for_http(
            health_url,
            timeout_s=target.startup_timeout_s,
            should_stop=stopped,
        )
        if not healthy:
            tail = _tail(self.log_path)
            self.stop(
                EnvironmentHandle(
                    pid=process.pid,
                    port=port,
                    base_url=base_url,
                    health_url=health_url,
                    started_at=utc_now_iso(),
                    command=command,
                    log_file=log_file,
                )
            )
            log_handle.close()
            raise WorkflowError(
                f"目标服务在 {target.startup_timeout_s:.0f}s 内未通过健康检查：{health_url}\n"
                f"最近日志：\n{clip_text(tail, 3000)}",
                hint="检查 start_command、健康检查路径与应用启动日志。",
            )
        return EnvironmentHandle(
            pid=process.pid,
            port=port,
            base_url=base_url,
            health_url=health_url,
            started_at=utc_now_iso(),
            command=command,
            log_file=log_file,
            running=True,
        )

    def health(self, handle: EnvironmentHandle) -> bool:
        try:
            response = httpx.get(handle.health_url, timeout=2.0)
            return response.status_code < 500
        except Exception:
            return False

    def stop(self, handle: EnvironmentHandle) -> dict[str, Any]:
        if handle.attached or not handle.pid:
            handle.running = False
            return {"stopped": False, "reason": "attached/external", "pid": handle.pid}
        pid = int(handle.pid)
        # Desktop programs have no port; trust the recorded PID and terminate
        # the process tree. Web targets are additionally liveness-checked by port.
        alive = port_is_open("127.0.0.1", handle.port) if handle.port else True
        if not alive:
            handle.running = False
            return {"stopped": False, "reason": "already stopped", "pid": pid}
        logger.info("停止目标服务 pid=%s", pid)
        kill_process_tree(pid, timeout_s=self.config.target.shutdown_timeout_s)
        handle.running = False
        return {"stopped": True, "pid": pid, "base_url": handle.base_url}
