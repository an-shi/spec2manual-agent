"""Lightweight Tkinter desktop shell.

Pages: Sessions, New Task, Settings, Run. The agent runs in a background thread
while its browser is headless, so the user can continue working elsewhere.
"""

from __future__ import annotations

import logging
import os
import queue
import shutil
import subprocess
import sys
import threading
import time
import tkinter as tk
from pathlib import Path
from tkinter import filedialog, messagebox, scrolledtext, ttk
from typing import Any

from spec2manual.bundle import create_delivery_zip
from spec2manual.config import AppConfig, LlmConfig, ProviderConfig, load_config, save_config
from spec2manual.gui.sessions import SessionRecord, SessionStore
from spec2manual.llm.router import provider_reachable
from spec2manual.paths import app_home, user_config_path
from spec2manual.utils import ensure_dir
from spec2manual.workflow.engine import RunEngine
from spec2manual.workflow.models import StageOptions

LOG = logging.getLogger("spec2manual.gui")

SIDEBAR = "#0d1d3a"
SIDEBAR_SOFT = "#162b52"
ACCENT = "#2b6be4"
CANVAS = "#f4f6fb"
CARD = "#ffffff"
LINE = "#e4e9f2"
TEXT = "#172033"
MUTED = "#7c8799"


def _append_env(path: Path, key: str, value: str) -> None:
    ensure_dir(path.parent)
    lines: list[str] = []
    if path.exists():
        lines = [
            line for line in path.read_text(encoding="utf-8").splitlines()
            if not line.strip().startswith(f"{key}=")
        ]
    lines.append(f"{key}={value}")
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")


def _open_path(path: Path) -> None:
    if not path.exists():
        messagebox.showwarning("路径不存在", str(path))
        return
    try:
        if sys.platform == "win32":
            os.startfile(str(path))  # type: ignore[attr-defined]
        elif sys.platform == "darwin":
            subprocess.Popen(["open", str(path)])
        else:
            subprocess.Popen(["xdg-open", str(path)])
    except Exception as exc:
        messagebox.showerror("无法打开", f"{path}\n{exc}")


class QueueLogHandler(logging.Handler):
    def __init__(self, messages: queue.Queue[tuple[str, Any]]) -> None:
        super().__init__()
        self.messages = messages

    def emit(self, record: logging.LogRecord) -> None:
        try:
            self.messages.put(("log", self.format(record)))
        except Exception:
            pass


class DesktopApp:
    def __init__(self, root: tk.Tk, *, config_path: str | None = None) -> None:
        self.root = root
        self.session_store = SessionStore()
        self.config_path = config_path
        self.config = self._load_settings()
        self.current_session: SessionRecord | None = None
        self.worker: threading.Thread | None = None
        self.messages: queue.Queue[tuple[str, Any]] = queue.Queue()
        self.log_handler: QueueLogHandler | None = None
        self.last_zip: Path | None = None
        self.running = False
        self._ai_probe_cache: tuple[float, bool] | None = None

        root.title("Spec2Manual Agent · 自动化操作手册")
        root.geometry("1180x760")
        root.minsize(1000, 680)
        root.configure(bg=CANVAS)
        root.protocol("WM_DELETE_WINDOW", self._on_close)
        self._style()
        self._build_shell()
        self._show_sessions()
        self._schedule_poll()

    # ------------------------------------------------------------------ config
    def _load_settings(self) -> AppConfig:
        try:
            return load_config(self.config_path, project_dir=app_home())
        except Exception:
            return AppConfig().set_base_dir(app_home())

    def _style(self) -> None:
        style = ttk.Style(self.root)
        try:
            style.theme_use("clam")
        except tk.TclError:
            pass
        style.configure(".", font=("Microsoft YaHei UI", 10), background=CANVAS, foreground=TEXT)
        style.configure("TFrame", background=CANVAS)
        style.configure("Card.TFrame", background=CARD)
        style.configure("TLabel", background=CANVAS, foreground=TEXT)
        style.configure("Card.TLabel", background=CARD, foreground=TEXT)
        style.configure("Muted.TLabel", background=CANVAS, foreground=MUTED)
        style.configure("CardMuted.TLabel", background=CARD, foreground=MUTED)
        style.configure("Title.TLabel", font=("Microsoft YaHei UI", 22, "bold"), background=CANVAS)
        style.configure("Section.TLabel", font=("Microsoft YaHei UI", 12, "bold"), background=CARD)
        style.configure("Accent.TButton", background=ACCENT, foreground="white", padding=(14, 9), borderwidth=0)
        style.map("Accent.TButton", background=[("active", "#1d56c7")])
        style.configure("Ghost.TButton", background=CARD, padding=(10, 6))
        style.configure("Treeview", rowheight=30, background=CARD, fieldbackground=CARD, borderwidth=0)
        style.configure("Treeview.Heading", font=("Microsoft YaHei UI", 9, "bold"), background="#eef2f9")
        style.configure("TEntry", padding=7)
        style.configure("TCombobox", padding=6)
        style.configure("Horizontal.TProgressbar", background=ACCENT, troughcolor="#dbe4f3")

    # ------------------------------------------------------------------ shell
    def _build_shell(self) -> None:
        self.sidebar = tk.Frame(self.root, bg=SIDEBAR, width=236)
        self.sidebar.pack(side="left", fill="y")
        self.sidebar.pack_propagate(False)

        brand = tk.Frame(self.sidebar, bg=SIDEBAR)
        brand.pack(fill="x", padx=20, pady=(24, 30))
        mark = tk.Label(brand, text="S", bg=ACCENT, fg="white", width=3, height=1,
                        font=("Microsoft YaHei UI", 15, "bold"))
        mark.pack(side="left", padx=(0, 10))
        meta = tk.Frame(brand, bg=SIDEBAR)
        meta.pack(side="left")
        tk.Label(meta, text="Spec2Manual", bg=SIDEBAR, fg="white",
                 font=("Microsoft YaHei UI", 13, "bold")).pack(anchor="w")
        tk.Label(meta, text="AUTOMATION STUDIO", bg=SIDEBAR, fg="#7e9bcb",
                 font=("Segoe UI", 7)).pack(anchor="w")

        self.nav_buttons: dict[str, tk.Button] = {}
        for key, label, icon in (
            ("sessions", "会话", "▦"),
            ("task", "新建任务", "＋"),
            ("settings", "设置", "⚙"),
        ):
            button = tk.Button(
                self.sidebar, text=f"  {icon}   {label}", anchor="w", bg=SIDEBAR, fg="#aebbd2",
                activebackground=SIDEBAR_SOFT, activeforeground="white", bd=0,
                font=("Microsoft YaHei UI", 11), padx=14, pady=11, cursor="hand2",
                command=lambda k=key: self._navigate(k),
            )
            button.pack(fill="x", padx=12, pady=3)
            self.nav_buttons[key] = button

        note = tk.Frame(self.sidebar, bg=SIDEBAR_SOFT)
        note.pack(side="bottom", fill="x", padx=16, pady=18)
        tk.Label(note, text="后台浏览器", bg=SIDEBAR_SOFT, fg="#8fb9ff",
                 font=("Microsoft YaHei UI", 9, "bold")).pack(anchor="w", padx=12, pady=(10, 2))
        tk.Label(
            note, text="任务在无头浏览器中运行\n不抢焦点，可继续处理其他工作",
            bg=SIDEBAR_SOFT, fg="#a9b7cd", justify="left",
            font=("Microsoft YaHei UI", 8),
        ).pack(anchor="w", padx=12, pady=(0, 10))

        self.content = tk.Frame(self.root, bg=CANVAS)
        self.content.pack(side="left", fill="both", expand=True)
        self.page_header = tk.Frame(self.content, bg=CANVAS)
        self.page_header.pack(fill="x", padx=32, pady=(26, 8))
        self.page_body = tk.Frame(self.content, bg=CANVAS)
        self.page_body.pack(fill="both", expand=True, padx=32, pady=(6, 24))

    def _navigate(self, key: str) -> None:
        if self.running:
            messagebox.showinfo("任务运行中", "任务完成前请留在运行页；后台浏览器不会影响你使用其他应用。")
            return
        for name, button in self.nav_buttons.items():
            button.configure(bg=SIDEBAR_SOFT if name == key else SIDEBAR,
                             fg="white" if name == key else "#aebbd2")
        for child in self.page_header.winfo_children():
            child.destroy()
        for child in self.page_body.winfo_children():
            child.destroy()
        title, subtitle = {
            "sessions": ("会话", "按项目组织任务；每个项目可以有多个会话"),
            "task": ("新建任务", "填写现有资源，Agent 自动选择 PRD/源码/网址/程序处理路径"),
            "settings": ("设置", "模型、后台浏览器、数据库与产物目录"),
        }.get(key, ("", ""))
        tk.Label(self.page_header, text=title, bg=CANVAS, fg=TEXT,
                 font=("Microsoft YaHei UI", 22, "bold")).pack(anchor="w")
        tk.Label(self.page_header, text=subtitle, bg=CANVAS, fg=MUTED,
                 font=("Microsoft YaHei UI", 9)).pack(anchor="w", pady=(3, 0))
        if key == "sessions":
            self._show_sessions()
        elif key == "task":
            self.current_session = None
            self._show_task()
        else:
            self._show_settings()

    # ------------------------------------------------------------------ sessions
    def _show_sessions(self) -> None:
        self._navigate_base("sessions")
        if not self._ai_ready():
            self._ai_warning()
        top = ttk.Frame(self.page_body, style="Card.TFrame")
        top.pack(fill="x", pady=(4, 12))
        ttk.Label(top, text="项目 / 会话", style="Section.TLabel").pack(side="left", padx=18, pady=14)
        ttk.Button(top, text="＋ 新建任务", style="Accent.TButton",
                   command=lambda: self._navigate("task")).pack(side="right", padx=14, pady=10)
        ttk.Button(top, text="刷新", style="Ghost.TButton",
                   command=self._show_sessions).pack(side="right", padx=6, pady=10)

        table_frame = ttk.Frame(self.page_body, style="Card.TFrame")
        table_frame.pack(fill="both", expand=True)
        columns = ("project", "name", "mode", "status", "updated")
        self.session_tree = ttk.Treeview(table_frame, columns=columns, show="headings", height=14)
        headings = {
            "project": ("项目", 170), "name": ("会话", 220), "mode": ("输入模式", 180),
            "status": ("状态", 100), "updated": ("更新时间", 170),
        }
        for column, (label, width) in headings.items():
            self.session_tree.heading(column, text=label)
            self.session_tree.column(column, width=width, anchor="w")
        scrollbar = ttk.Scrollbar(table_frame, orient="vertical", command=self.session_tree.yview)
        self.session_tree.configure(yscrollcommand=scrollbar.set)
        self.session_tree.pack(side="left", fill="both", expand=True, padx=(16, 0), pady=14)
        scrollbar.pack(side="right", fill="y", padx=(0, 12), pady=14)
        self.session_tree.bind("<Double-1>", lambda _event: self._edit_selected())
        for session in self.session_store.list():
            self.session_tree.insert("", "end", iid=session.id, values=session.to_row())

        actions = ttk.Frame(self.page_body, style="Card.TFrame")
        actions.pack(fill="x", pady=(12, 0))
        for label, command in (
            ("运行选中", self._run_selected),
            ("编辑", self._edit_selected),
            ("打开运行目录", self._open_selected_run),
            ("打开交付包", self._open_selected_zip),
            ("删除", self._delete_selected),
        ):
            ttk.Button(actions, text=label, style="Ghost.TButton", command=command).pack(
                side="left", padx=8, pady=10
            )
        if not self.session_store.list():
            empty = ttk.Label(
                self.page_body,
                text="还没有会话。点击「新建任务」开始。\n支持 PRD+网址、PRD+源码、仅源码，以及桌面程序。",
                style="Muted.TLabel", justify="center",
            )
            empty.pack(pady=20)

    def _ai_warning(self) -> None:
        warn = tk.Frame(self.page_body, bg="#fff4d6", highlightbackground="#f0c36d", highlightthickness=1)
        warn.pack(fill="x", pady=(0, 10))
        tk.Label(
            warn, text="AI 模型尚未正确配置：新建/运行任务前请先在设置中配置模型并测试连接。",
            bg="#fff4d6", fg="#8a5a00", font=("Microsoft YaHei UI", 9),
        ).pack(side="left", padx=12, pady=8)
        tk.Button(
            warn, text="去设置", bd=0, bg="#f5c451", fg="#3a2600",
            activebackground="#eab63e", cursor="hand2", padx=10, pady=3,
            command=lambda: self._navigate("settings"),
        ).pack(side="right", padx=10, pady=5)

    def _navigate_base(self, key: str) -> None:
        # Header/body are rebuilt by _navigate, but subpages call this after
        # clearing; keep nav highlighting without rebuilding page content.
        for name, button in self.nav_buttons.items():
            button.configure(bg=SIDEBAR_SOFT if name == key else SIDEBAR,
                             fg="white" if name == key else "#aebbd2")

    def _selected_session(self) -> SessionRecord | None:
        selection = self.session_tree.selection() if hasattr(self, "session_tree") else ()
        if not selection:
            messagebox.showinfo("选择会话", "请先选择一个会话。")
            return None
        return self.session_store.get(selection[0])

    def _run_selected(self) -> None:
        session = self._selected_session()
        if session:
            self.start_session(session)

    def _edit_selected(self) -> None:
        session = self._selected_session()
        if session:
            self.current_session = session
            self._show_task(session)

    def _open_selected_run(self) -> None:
        session = self._selected_session()
        if session and session.run_dir:
            _open_path(Path(session.run_dir))
        elif session:
            messagebox.showinfo("暂无运行", "该会话还没有运行产物。")

    def _open_selected_zip(self) -> None:
        session = self._selected_session()
        if session and session.output_zip:
            _open_path(Path(session.output_zip))
        elif session:
            messagebox.showinfo("暂无交付包", "该会话还没有生成交付包。")

    def _delete_selected(self) -> None:
        session = self._selected_session()
        if session and messagebox.askyesno("删除会话", f"确定删除会话「{session.name}」？\n不会删除已生成的运行产物。"):
            self.session_store.delete(session.id)
            self._show_sessions()

    # ------------------------------------------------------------------ task form
    def _show_task(self, session: SessionRecord | None = None) -> None:
        self._navigate_base("task")
        for child in self.page_header.winfo_children():
            child.destroy()
        tk.Label(self.page_header, text="新建任务", bg=CANVAS, fg=TEXT,
                 font=("Microsoft YaHei UI", 22, "bold")).pack(anchor="w")
        tk.Label(self.page_header, text="填写任意组合，系统自动识别：PRD+网址 / PRD+源码 / 仅源码 / 桌面程序",
                 bg=CANVAS, fg=MUTED, font=("Microsoft YaHei UI", 9)).pack(anchor="w", pady=(3, 0))
        for child in self.page_body.winfo_children():
            child.destroy()
        if not self._ai_ready():
            self._ai_warning()

        session = session or self.current_session or SessionRecord(
            database_dsn=self.config.database.dsn,
            database_environment=self.config.database.environment,
            database_allow_writes=self.config.database.allow_writes,
            target_cwd=str(self.config.base_dir),
        )
        self.current_session = session
        self.vars: dict[str, tk.Variable] = {
            "project": tk.StringVar(value=session.project),
            "name": tk.StringVar(value=session.name),
            "prd": tk.StringVar(value=session.prd),
            "source_dir": tk.StringVar(value=session.source_dir),
            "url": tk.StringVar(value=session.url),
            "program": tk.StringVar(value=session.program),
            "program_args": tk.StringVar(value=" ".join(session.program_args)),
            "operation_path": tk.StringVar(value=session.operation_path),
            "seed_plan": tk.StringVar(value=session.seed_plan),
            "target_start_command": tk.StringVar(value=session.target_start_command),
            "target_cwd": tk.StringVar(value=session.target_cwd),
            "target_health_path": tk.StringVar(value=session.target_health_path),
            "database_dsn": tk.StringVar(value=session.database_dsn),
            "database_environment": tk.StringVar(value=session.database_environment),
            "database_allow_writes": tk.BooleanVar(value=session.database_allow_writes),
        }
        card = ttk.Frame(self.page_body, style="Card.TFrame")
        card.pack(fill="both", expand=True)
        canvas = tk.Canvas(card, bg=CARD, highlightthickness=0)
        scrollbar = ttk.Scrollbar(card, orient="vertical", command=canvas.yview)
        form = ttk.Frame(canvas, style="Card.TFrame")
        form.bind("<Configure>", lambda _e: canvas.configure(scrollregion=canvas.bbox("all")))
        canvas.create_window((0, 0), window=form, anchor="nw")
        canvas.configure(yscrollcommand=scrollbar.set)
        canvas.pack(side="left", fill="both", expand=True, padx=(24, 0), pady=18)
        scrollbar.pack(side="right", fill="y", pady=18)

        row = 0
        def heading(text: str) -> None:
            nonlocal row
            ttk.Label(form, text=text, style="Section.TLabel").grid(
                row=row, column=0, columnspan=3, sticky="w", pady=(16 if row else 0, 8)
            )
            row += 1

        def entry(key: str, label: str, placeholder: str = "", browse: str = "") -> None:
            nonlocal row
            ttk.Label(form, text=label, style="Card.TLabel").grid(row=row, column=0, sticky="w", pady=5)
            widget = ttk.Entry(form, textvariable=self.vars[key], width=70)
            widget.grid(row=row, column=1, sticky="ew", padx=(12, 8), pady=5)
            if browse == "file":
                ttk.Button(form, text="选择", style="Ghost.TButton",
                           command=lambda k=key: self._browse_file(k)).grid(row=row, column=2, pady=5)
            elif browse == "dir":
                ttk.Button(form, text="选择", style="Ghost.TButton",
                           command=lambda k=key: self._browse_dir(k)).grid(row=row, column=2, pady=5)
            elif placeholder:
                ttk.Label(form, text=placeholder, style="CardMuted.TLabel").grid(
                    row=row, column=2, sticky="w", pady=5
                )
            row += 1

        heading("会话")
        entry("project", "项目名称", "例如：客户成功任务台")
        entry("name", "会话名称", "例如：验收环境 · 任务闭环")
        heading("输入资源（至少提供 PRD 或源码其一）")
        entry("prd", "需求规格 PRD", "md / txt / docx / pdf", "file")
        entry("source_dir", "源码目录", "可选；仅源码模式也支持", "dir")
        entry("url", "系统网址", "已运行系统的 URL；留空则按配置启动")
        entry("program", "软件程序", "桌面程序 exe 路径；使用桌面截屏模式", "file")
        entry("program_args", "程序参数", "多个参数用空格分隔")
        heading("执行入口（可选）")
        entry("target_start_command", "启动命令", "例如：{python} app.py --port {port}", "")
        entry("target_cwd", "工作目录", "", "dir")
        entry("target_health_path", "健康检查路径", "URL 模式默认 /")
        entry("operation_path", "操作路径 YAML", "可选，人工维护更稳定", "file")
        entry("seed_plan", "造数规则 YAML", "可选", "file")
        heading("数据库（可选；备份自动静默执行）")
        entry("database_dsn", "DSN", "例如：sqlite:///data/app.db", "")
        ttk.Label(form, text="环境", style="Card.TLabel").grid(row=row, column=0, sticky="w", pady=5)
        ttk.Combobox(form, textvariable=self.vars["database_environment"],
                     values=["test", "testing", "qa", "ci"], width=20).grid(
            row=row, column=1, sticky="w", padx=(12, 8), pady=5
        )
        row += 1
        ttk.Checkbutton(form, text="允许写入测试数据（仍需测试环境）",
                        variable=self.vars["database_allow_writes"]).grid(
            row=row, column=1, sticky="w", padx=(12, 8), pady=5
        )
        row += 1
        ttk.Label(
            form, text="任务开始前会自动备份整库；备份失败则任务不会进入手册合成。",
            style="CardMuted.TLabel",
        ).grid(row=row, column=1, sticky="w", padx=(12, 8), pady=(0, 10))
        row += 1
        form.columnconfigure(1, weight=1)

        footer = ttk.Frame(self.page_body, style="Card.TFrame")
        footer.pack(fill="x", pady=(12, 0))
        ttk.Button(footer, text="保存会话", style="Ghost.TButton",
                   command=lambda: self._save_session(show_message=True)).pack(side="left", padx=10, pady=10)
        ttk.Button(footer, text="开始任务  →", style="Accent.TButton",
                   command=self._start_from_form).pack(side="right", padx=10, pady=10)
        ttk.Button(footer, text="返回会话", style="Ghost.TButton",
                   command=self._show_sessions).pack(side="right", padx=4, pady=10)

    def _browse_file(self, key: str) -> None:
        path = filedialog.askopenfilename(
            title="选择文件",
            filetypes=[
                ("文档", "*.md *.txt *.docx *.pdf"),
                ("YAML", "*.yaml *.yml"),
                ("所有文件", "*.*"),
            ],
        )
        if path:
            self.vars[key].set(path)

    def _browse_dir(self, key: str) -> None:
        path = filedialog.askdirectory(title="选择目录")
        if path:
            self.vars[key].set(path)

    def _session_from_form(self) -> SessionRecord:
        session = self.current_session or SessionRecord()
        session.project = str(self.vars["project"].get()).strip() or "未命名项目"
        session.name = str(self.vars["name"].get()).strip() or "未命名会话"
        session.prd = str(self.vars["prd"].get()).strip()
        session.source_dir = str(self.vars["source_dir"].get()).strip()
        session.url = str(self.vars["url"].get()).strip()
        session.program = str(self.vars["program"].get()).strip()
        session.program_args = str(self.vars["program_args"].get()).split()
        session.operation_path = str(self.vars["operation_path"].get()).strip()
        session.seed_plan = str(self.vars["seed_plan"].get()).strip()
        session.target_start_command = str(self.vars["target_start_command"].get()).strip()
        session.target_cwd = str(self.vars["target_cwd"].get()).strip()
        session.target_health_path = str(self.vars["target_health_path"].get()).strip()
        session.database_dsn = str(self.vars["database_dsn"].get()).strip()
        session.database_environment = str(self.vars["database_environment"].get()).strip() or "test"
        session.database_allow_writes = bool(self.vars["database_allow_writes"].get())
        return session

    def _save_session(self, *, show_message: bool = False) -> SessionRecord:
        session = self._session_from_form()
        self.current_session = self.session_store.upsert(session)
        if show_message:
            messagebox.showinfo("已保存", f"会话「{session.name}」已保存。")
        if not self._ai_ready():
            messagebox.showwarning(
                "AI 模型未配置",
                "会话已保存，但 AI 模型尚未就绪。运行任务前请到「设置」完成模型配置并测试连接。",
            )
        return self.current_session

    def _start_from_form(self) -> None:
        session = self._save_session()
        self.start_session(session)

    # ------------------------------------------------------------------ settings
    def _show_settings(self) -> None:
        self._navigate_base("settings")
        cfg = self.config
        _, provider = cfg.llm.provider_for("planning") if cfg.llm.providers else ("cloud", ProviderConfig(type="cloud"))
        card = ttk.Frame(self.page_body, style="Card.TFrame")
        card.pack(fill="both", expand=True)
        canvas = tk.Canvas(card, bg=CARD, highlightthickness=0)
        scrollbar = ttk.Scrollbar(card, orient="vertical", command=canvas.yview)
        form = ttk.Frame(canvas, style="Card.TFrame")
        form.bind("<Configure>", lambda _e: canvas.configure(scrollregion=canvas.bbox("all")))
        canvas.create_window((0, 0), window=form, anchor="nw")
        canvas.configure(yscrollcommand=scrollbar.set)
        canvas.pack(side="left", fill="both", expand=True, padx=(24, 0), pady=18)
        scrollbar.pack(side="right", fill="y", pady=18)

        self.set_vars: dict[str, tk.Variable] = {
            "provider": tk.StringVar(value=provider.type if not cfg.llm.offline_mode else "offline"),
            "protocol": tk.StringVar(value=provider.protocol),
            "label": tk.StringVar(value=provider.label or "默认连接"),
            "base_url": tk.StringVar(value=provider.base_url),
            "model": tk.StringVar(value=provider.model),
            "models": tk.StringVar(value=", ".join(provider.models or ([provider.model] if provider.model else []))),
            "api_key": tk.StringVar(value=""),
            "api_keys_extra": tk.StringVar(value=""),
            "vision": tk.BooleanVar(value=provider.supports_vision),
            "json_mode": tk.BooleanVar(value=provider.supports_json_mode),
            "headers": tk.StringVar(value=", ".join(f"{k}: {v}" for k, v in provider.extra_headers.items())),
            "runs_dir": tk.StringVar(value=str(cfg.resolve_path(cfg.workflow.runs_dir))),
            "headless": tk.BooleanVar(value=cfg.automation.headless),
            "browser_channel": tk.StringVar(value=cfg.automation.browser_channel),
            "dsn": tk.StringVar(value=cfg.database.dsn),
            "env": tk.StringVar(value=cfg.database.environment),
            "allow_writes": tk.BooleanVar(value=cfg.database.allow_writes),
        }
        self.ai_test_label: ttk.Label | None = None
        row = 0
        def section(text: str) -> None:
            nonlocal row
            ttk.Label(form, text=text, style="Section.TLabel").grid(
                row=row, column=0, columnspan=3, sticky="w", pady=(16 if row else 0, 7)
            )
            row += 1
        def add_entry(key: str, label: str, browse: str = "", show: str = "") -> None:
            nonlocal row
            ttk.Label(form, text=label, style="Card.TLabel").grid(row=row, column=0, sticky="w", pady=4)
            widget = ttk.Entry(form, textvariable=self.set_vars[key], width=64, show=show)
            widget.grid(row=row, column=1, sticky="ew", padx=(12, 8), pady=4)
            if browse == "dir":
                ttk.Button(form, text="选择", style="Ghost.TButton",
                           command=lambda k=key: self._browse_dir_settings(k)).grid(row=row, column=2, pady=4)
            row += 1

        section("连接")
        ttk.Label(form, text="连接名称", style="Card.TLabel").grid(row=row, column=0, sticky="w", pady=4)
        ttk.Entry(form, textvariable=self.set_vars["label"], width=30).grid(
            row=row, column=1, sticky="w", padx=(12, 8), pady=4
        )
        row += 1
        ttk.Label(form, text="接入方式", style="Card.TLabel").grid(row=row, column=0, sticky="w", pady=4)
        ttk.Combobox(
            form, textvariable=self.set_vars["provider"], width=24,
            values=["cloud", "ollama", "lmstudio", "vllm", "offline"],
        ).grid(row=row, column=1, sticky="w", padx=(12, 8), pady=4)
        row += 1
        ttk.Label(form, text="协议", style="Card.TLabel").grid(row=row, column=0, sticky="w", pady=4)
        ttk.Combobox(
            form, textvariable=self.set_vars["protocol"], width=24,
            values=["chat", "responses", "anthropic", "gemini"],
        ).grid(row=row, column=1, sticky="w", padx=(12, 8), pady=4)
        row += 1
        add_entry("base_url", "地址 / Base URL")
        add_entry("api_key", "API Key（留空则使用环境变量）", show="*")
        add_entry("api_keys_extra", "额外 Key（逗号分隔，可自动轮换）", show="*")
        section("模型")
        ttk.Label(form, text="默认模型", style="Card.TLabel").grid(row=row, column=0, sticky="w", pady=4)
        ttk.Combobox(form, textvariable=self.set_vars["model"], width=42).grid(
            row=row, column=1, sticky="w", padx=(12, 8), pady=4
        )
        ttk.Button(form, text="从上游获取", style="Ghost.TButton",
                   command=self._fetch_models).grid(row=row, column=2, pady=4)
        row += 1
        add_entry("models", "模型列表（逗号分隔）")
        ttk.Checkbutton(form, text="支持图片输入（视觉）", variable=self.set_vars["vision"]).grid(
            row=row, column=1, sticky="w", padx=(12, 8), pady=4
        )
        row += 1
        ttk.Checkbutton(form, text="兼容 JSON 模式（上游 400 时自动关闭）",
                        variable=self.set_vars["json_mode"]).grid(
            row=row, column=1, sticky="w", padx=(12, 8), pady=4
        )
        row += 1
        add_entry("headers", "自定义请求头（key: value, key2: value2）")

        test_row = ttk.Frame(form, style="Card.TFrame")
        test_row.grid(row=row, column=0, columnspan=3, sticky="w", pady=(6, 2))
        ttk.Button(test_row, text="测试连接（约 8 tokens）", style="Ghost.TButton",
                   command=self._test_ai_connection).pack(side="left")
        self.ai_test_label = ttk.Label(test_row, text="尚未测试", style="CardMuted.TLabel")
        self.ai_test_label.pack(side="left", padx=12)
        row += 1

        section("产出与浏览器")
        add_entry("runs_dir", "运行目录", "dir")
        add_entry("browser_channel", "浏览器渠道（msedge/chrome/空=自动）")
        ttk.Checkbutton(form, text="后台无头浏览器（推荐；不抢焦点，可继续处理其他工作）",
                        variable=self.set_vars["headless"]).grid(
            row=row, column=1, sticky="w", padx=(12, 8), pady=4
        )
        row += 1

        section("数据库")
        add_entry("dsn", "DSN（留空表示本任务无数据库操作）")
        ttk.Label(form, text="环境", style="Card.TLabel").grid(row=row, column=0, sticky="w", pady=4)
        ttk.Combobox(form, textvariable=self.set_vars["env"], width=20,
                     values=["test", "testing", "qa", "ci"]).grid(
            row=row, column=1, sticky="w", padx=(12, 8), pady=4
        )
        row += 1
        ttk.Checkbutton(form, text="允许写入测试数据", variable=self.set_vars["allow_writes"]).grid(
            row=row, column=1, sticky="w", padx=(12, 8), pady=4
        )
        row += 1
        ttk.Label(
            form,
            text="桌面任务自动备份整库并静默恢复；沙箱仍拒绝生产环境与非白名单主机。",
            style="CardMuted.TLabel",
        ).grid(row=row, column=1, sticky="w", padx=(12, 8), pady=6)
        row += 1
        form.columnconfigure(1, weight=1)

        footer = ttk.Frame(self.page_body, style="Card.TFrame")
        footer.pack(fill="x", pady=(12, 0))
        ttk.Button(footer, text="保存设置", style="Accent.TButton", command=self._save_settings).pack(
            side="right", padx=10, pady=10
        )
        ttk.Button(footer, text="打开配置目录", style="Ghost.TButton",
                   command=lambda: _open_path(app_home())).pack(side="left", padx=10, pady=10)

    def _browse_dir_settings(self, key: str) -> None:
        path = filedialog.askdirectory(title="选择目录")
        if path:
            self.set_vars[key].set(path)

    def _provider_from_settings(self) -> ProviderConfig | None:
        kind = str(self.set_vars["provider"].get()).strip()
        if kind == "offline":
            return None
        models_text = str(self.set_vars["models"].get()).strip()
        models = [item.strip() for item in models_text.replace("\n", ",").split(",") if item.strip()]
        default_model = str(self.set_vars["model"].get()).strip() or (models[0] if models else "")
        if not models and default_model:
            models = [default_model]
        extra_keys = [
            item.strip()
            for item in str(self.set_vars["api_keys_extra"].get()).split(",")
            if item.strip()
        ]
        headers: dict[str, str] = {}
        for part in str(self.set_vars["headers"].get()).split(","):
            if ":" in part:
                key, value = part.split(":", 1)
                if key.strip():
                    headers[key.strip()] = value.strip()
        return ProviderConfig(
            type=kind,
            label=str(self.set_vars["label"].get()).strip(),
            protocol=str(self.set_vars["protocol"].get()).strip() or "chat",
            base_url=str(self.set_vars["base_url"].get()).strip(),
            model=default_model,
            models=models,
            api_key=str(self.set_vars["api_key"].get()).strip(),
            api_keys=extra_keys,
            supports_vision=bool(self.set_vars["vision"].get()),
            supports_json_mode=bool(self.set_vars["json_mode"].get()),
            extra_headers=headers,
        )

    def _fetch_models(self) -> None:
        provider = self._provider_from_settings()
        if provider is None:
            messagebox.showinfo("离线模式", "离线模式没有上游模型列表。")
            return
        try:
            from spec2manual.llm.openai_compat import OpenAICompatProvider

            client = OpenAICompatProvider("settings", provider)
            try:
                models = client.list_models()
            finally:
                client.close()
            if models:
                self.set_vars["models"].set(", ".join(models[:100]))
                if not str(self.set_vars["model"].get()).strip():
                    self.set_vars["model"].set(models[0])
                messagebox.showinfo("模型列表", f"获取到 {len(models)} 个模型。")
            else:
                messagebox.showwarning("模型列表", "上游未返回模型列表，请检查协议与地址。")
        except Exception as exc:
            messagebox.showerror("获取失败", str(exc))

    def _test_ai_connection(self) -> None:
        provider = self._provider_from_settings()
        if provider is None:
            if self.ai_test_label:
                self.ai_test_label.configure(text="离线模式：不调用模型")
            return
        if self.ai_test_label:
            self.ai_test_label.configure(text="测试中…（极小请求，约 8 tokens）")

        def worker() -> None:
            try:
                from spec2manual.llm.router import LlmService

                result = LlmService(AppConfig()).test_provider(provider)
                self.messages.put(("ai_test_ok", result))
            except Exception as exc:
                self.messages.put(("ai_test_error", exc))

        threading.Thread(target=worker, daemon=True).start()

    def _save_settings(self) -> None:
        provider = self._provider_from_settings()
        config = AppConfig()
        config.set_base_dir(app_home())
        if provider is None:
            config.llm.offline_mode = True
        else:
            config.llm = LlmConfig(
                default_provider="primary",
                offline_mode=False,
                providers={"primary": provider},
                stages={stage: "primary" for stage in ("planning", "extraction", "writing", "vision")},
            )
            primary_key = str(self.set_vars["api_key"].get()).strip()
            extra_keys = str(self.set_vars["api_keys_extra"].get()).strip()
            if primary_key:
                _append_env(app_home() / ".env", "SPEC2MANUAL_API_KEY", primary_key)
                os.environ["SPEC2MANUAL_API_KEY"] = primary_key
            if extra_keys:
                _append_env(app_home() / ".env", "SPEC2MANUAL_API_KEYS", extra_keys)
                os.environ["SPEC2MANUAL_API_KEYS"] = extra_keys
        config.workflow.runs_dir = str(self.set_vars["runs_dir"].get()).strip() or "runs"
        config.automation.headless = bool(self.set_vars["headless"].get())
        config.automation.browser_channel = str(self.set_vars["browser_channel"].get()).strip()
        config.database.dsn = str(self.set_vars["dsn"].get()).strip()
        config.database.environment = str(self.set_vars["env"].get()).strip() or "test"
        config.database.allow_writes = bool(self.set_vars["allow_writes"].get())
        config.database.require_confirmation = False
        config.database.confirmed_test_database = True
        save_config(config, user_config_path())
        self.config = load_config(project_dir=app_home())
        self._ai_probe_cache = None
        messagebox.showinfo("设置已保存", f"配置已写入：\n{user_config_path()}")
        if not self._ai_ready():
            messagebox.showwarning(
                "AI 尚未就绪",
                "配置已保存，但当前规划模型仍不可用。新建任务前请先完成 API Key/地址/模型设置并测试连接。",
            )

    def _ai_ready(self) -> bool:
        if self.config.llm.offline_mode:
            return False
        now = time.monotonic()
        if self._ai_probe_cache and now - self._ai_probe_cache[0] < 5.0:
            return self._ai_probe_cache[1]
        try:
            _, provider = self.config.llm.provider_for("planning")
            ready = provider_reachable(provider)
        except Exception:
            ready = False
        self._ai_probe_cache = (now, ready)
        return ready

    # ------------------------------------------------------------------ run
    def start_session(self, session: SessionRecord) -> None:
        if self.running:
            messagebox.showwarning("任务运行中", "请等待当前任务完成。")
            return
        if not self._ai_ready():
            messagebox.showerror(
                "AI 模型未配置",
                "当前没有可用的规划模型。未正确设置 AI 前不会启动任务，避免产出没有 AI 内容的手册。\n\n"
                "请先在「设置」填写协议/地址/API Key/模型，并点击「测试连接」。",
            )
            self._navigate("settings")
            return
        if not session.prd and not session.source_dir:
            messagebox.showerror("资源不足", "至少需要 PRD 或源码目录之一。")
            return
        if session.prd and not Path(session.prd).exists():
            messagebox.showerror("PRD 不存在", session.prd)
            return
        if session.source_dir and not Path(session.source_dir).exists():
            messagebox.showerror("源码目录不存在", session.source_dir)
            return
        config = self._config_for_session(session)
        self.running = True
        self.current_session = session
        session.status = "running"
        session.error = ""
        self.session_store.upsert(session)
        self._show_run_page(session)
        self.messages = queue.Queue()
        self.worker = threading.Thread(
            target=self._run_worker, args=(config, session), daemon=True
        )
        self.log_handler = QueueLogHandler(self.messages)
        self.log_handler.setFormatter(logging.Formatter("%(asctime)s  %(message)s", "%H:%M:%S"))
        logging.getLogger("spec2manual").addHandler(self.log_handler)
        self.worker.start()

    def _config_for_session(self, session: SessionRecord) -> AppConfig:
        config = self.config.model_copy(deep=True)
        config.set_base_dir(app_home())
        config.project.name = session.project
        config.project.prd = session.prd
        config.project.source_dir = session.source_dir
        config.project.operation_path = session.operation_path
        config.project.seed_plan = session.seed_plan
        config.target.base_url = session.url
        config.target.start_command = session.target_start_command
        config.target.cwd = session.target_cwd or session.source_dir or "."
        config.target.health_path = session.target_health_path or ("/" if session.url else "/health")
        config.target.program = session.program
        config.target.program_args = session.program_args
        config.database.dsn = session.database_dsn or config.database.dsn
        config.database.environment = session.database_environment
        config.database.allow_writes = session.database_allow_writes
        config.database.require_confirmation = False  # silent desktop workflow
        config.database.confirmed_test_database = True
        config.screenshot.native.dpi_aware = True
        config.workflow.runs_dir = str(self.config.resolve_path(self.config.workflow.runs_dir))
        return config

    def _run_worker(self, config: AppConfig, session: SessionRecord) -> None:
        engine: RunEngine | None = None
        try:
            prd_path = Path(config.project.prd) if config.project.prd else None
            source_dir = Path(config.project.source_dir) if config.project.source_dir else None
            runs_dir = config.resolve_path(config.workflow.runs_dir)
            engine = RunEngine.create(
                config,
                prd_path=prd_path,
                source_dir=source_dir,
                options=StageOptions(cleanup=True, config_path=str(user_config_path())),
                runs_dir=runs_dir,
                progress=lambda stage, message, fields: self.messages.put(
                    ("progress", (stage, message))
                ),
            )
            state = engine.execute()
            zip_path = create_delivery_zip(engine.run_dir)
            self.messages.put(("done", (state, engine.run_dir, zip_path)))
        except Exception as exc:
            self.messages.put(("error", (exc, engine.run_dir if engine else None)))
        finally:
            self.messages.put(("worker_done", None))

    def _show_run_page(self, session: SessionRecord) -> None:
        self._navigate_base("task")
        for child in self.page_header.winfo_children():
            child.destroy()
        for child in self.page_body.winfo_children():
            child.destroy()
        tk.Label(self.page_header, text="任务运行中", bg=CANVAS, fg=TEXT,
                 font=("Microsoft YaHei UI", 22, "bold")).pack(anchor="w")
        self.run_status = tk.Label(self.page_header, text=f"会话：{session.name} · 准备启动…",
                                   bg=CANVAS, fg=MUTED, font=("Microsoft YaHei UI", 9))
        self.run_status.pack(anchor="w", pady=(3, 0))
        card = ttk.Frame(self.page_body, style="Card.TFrame")
        card.pack(fill="both", expand=True)
        self.progress = ttk.Progressbar(card, mode="indeterminate")
        self.progress.pack(fill="x", padx=22, pady=(20, 10))
        self.progress.start(12)
        self.run_log = scrolledtext.ScrolledText(
            card, bg="#0f172a", fg="#dbeafe", insertbackground="white",
            font=("Consolas", 9), relief="flat", padx=14, pady=12,
        )
        self.run_log.pack(fill="both", expand=True, padx=22, pady=(0, 16))
        self.run_log.insert("end", "Spec2Manual Agent 已启动。\n后台浏览器为无头模式，不会抢占当前窗口。\n\n")
        actions = ttk.Frame(self.page_body, style="Card.TFrame")
        actions.pack(fill="x", pady=(12, 0))
        self.open_run_button = ttk.Button(actions, text="打开运行目录", style="Ghost.TButton", state="disabled",
                                          command=lambda: _open_path(Path(session.run_dir)) if session.run_dir else None)
        self.open_run_button.pack(side="left", padx=10, pady=10)
        self.save_zip_button = ttk.Button(actions, text="保存交付包", style="Accent.TButton", state="disabled",
                                          command=self._save_last_zip)
        self.save_zip_button.pack(side="right", padx=10, pady=10)
        ttk.Button(actions, text="返回会话", style="Ghost.TButton", command=self._back_to_sessions).pack(
            side="right", padx=4, pady=10
        )

    def _back_to_sessions(self) -> None:
        if self.running:
            messagebox.showinfo("任务运行中", "任务完成前请留在运行页。")
            return
        self._show_sessions()

    def _log(self, text: str) -> None:
        if hasattr(self, "run_log"):
            self.run_log.insert("end", text.rstrip() + "\n")
            self.run_log.see("end")

    def _schedule_poll(self) -> None:
        self._poll_messages()
        self.root.after(120, self._schedule_poll)

    def _poll_messages(self) -> None:
        while True:
            try:
                kind, payload = self.messages.get_nowait()
            except queue.Empty:
                return
            if kind == "log":
                self._log(str(payload))
            elif kind == "progress":
                stage, message = payload
                if hasattr(self, "run_status"):
                    self.run_status.configure(text=f"阶段：{stage} · {message}")
                self._log(message)
            elif kind == "done":
                state, run_dir, zip_path = payload
                self._on_task_done(state, run_dir, zip_path)
            elif kind == "ai_test_ok":
                result = payload
                if self.ai_test_label:
                    self.ai_test_label.configure(
                        text=f"✅ {result['latency_ms']} ms · {result['model']} · {result['usage']}"
                    )
                messagebox.showinfo(
                    "连接成功",
                    f"模型：{result['model']}\n协议：{result['protocol']}\n"
                    f"延迟：{result['latency_ms']} ms\n回复：{result['text']}",
                )
            elif kind == "ai_test_error":
                exc = payload
                if self.ai_test_label:
                    self.ai_test_label.configure(text=f"❌ {exc}")
                messagebox.showerror("连接失败", str(exc))
            elif kind == "error":
                exc, run_dir = payload
                self._on_task_error(exc, run_dir)
            elif kind == "worker_done":
                self.running = False
                if self.log_handler:
                    logging.getLogger("spec2manual").removeHandler(self.log_handler)
                    self.log_handler = None

    def _on_task_done(self, state, run_dir: Path, zip_path: Path) -> None:
        if hasattr(self, "progress"):
            self.progress.stop()
        self.last_zip = zip_path
        session = self.current_session
        if session:
            session.run_id = state.run_id
            session.run_dir = str(run_dir)
            session.output_zip = str(zip_path)
            session.status = state.status
            session.error = "；".join(state.errors[:3])
            self.session_store.upsert(session)
        if hasattr(self, "run_status"):
            self.run_status.configure(text=f"任务完成 · {state.status} · 交付包已生成")
        self._log(f"\n完成：{state.status}\n交付包：{zip_path}\n")
        if hasattr(self, "open_run_button"):
            self.open_run_button.configure(
                state="normal", command=lambda: _open_path(run_dir)
            )
        if hasattr(self, "save_zip_button"):
            self.save_zip_button.configure(state="normal")
        self.root.after(250, self._save_output_dialog)

    def _on_task_error(self, exc: Exception, run_dir: Path | None) -> None:
        if hasattr(self, "progress"):
            self.progress.stop()
        self.running = False
        session = self.current_session
        if session:
            session.status = "failed"
            session.error = str(exc)
            if run_dir:
                session.run_dir = str(run_dir)
            self.session_store.upsert(session)
        self._log(f"\n任务失败：{exc}\n")
        if hasattr(self, "run_status"):
            self.run_status.configure(text="任务失败，请查看日志或运行目录")
        messagebox.showerror("任务失败", str(exc))

    def _save_output_dialog(self) -> None:
        if not self.last_zip or not self.last_zip.exists():
            return
        session = self.current_session
        initial = f"{session.project if session else 'Spec2Manual'}-交付物.zip"
        path = filedialog.asksaveasfilename(
            parent=self.root,
            title="保存交付包",
            initialdir=str(self.last_zip.parent),
            initialfile=initial,
            defaultextension=".zip",
            filetypes=[("ZIP 压缩包", "*.zip")],
        )
        if not path:
            self._log(f"已保留交付包：{self.last_zip}")
            return
        try:
            shutil.copy2(self.last_zip, path)
            if session:
                session.output_zip = path
                self.session_store.upsert(session)
            messagebox.showinfo("交付包已保存", path)
        except Exception as exc:
            messagebox.showerror("保存失败", str(exc))

    def _save_last_zip(self) -> None:
        self._save_output_dialog()

    def _on_close(self) -> None:
        if self.running:
            messagebox.showinfo(
                "任务仍在运行",
                "Agent 正在后台处理任务。请等待完成后再关闭窗口。\n"
                "任务不会抢占当前焦点，你可以切换到其他应用继续工作。",
            )
            return
        self.root.destroy()


def _hide_console_window() -> None:
    if sys.platform != "win32":
        return
    try:
        import ctypes

        hwnd = ctypes.windll.kernel32.GetConsoleWindow()
        if hwnd:
            ctypes.windll.user32.ShowWindow(hwnd, 0)
    except Exception:
        pass


def launch(config_path: str | None = None, *, hide_console: bool = False) -> None:
    if hide_console:
        _hide_console_window()
    try:
        root = tk.Tk()
    except Exception as exc:
        print(f"无法启动桌面界面：{exc}", file=sys.stderr)
        print("请确认已安装 Tkinter（Windows 官方 Python 默认包含），或使用 spec2manual --help。", file=sys.stderr)
        return
    DesktopApp(root, config_path=config_path)
    root.mainloop()
