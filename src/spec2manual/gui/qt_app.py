"""PySide6 desktop studio UI.

This is the primary desktop shell. Tkinter remains only as a fallback for
environments where Qt cannot be installed.
"""

from __future__ import annotations

import logging
import os
import queue
import shutil
import sys
import threading
import time
from pathlib import Path
from typing import Any

from PySide6.QtCore import Qt, QTimer, QUrl
from PySide6.QtGui import QDesktopServices, QFont
from PySide6.QtWidgets import (
    QAbstractItemView,
    QApplication,
    QCheckBox,
    QComboBox,
    QFileDialog,
    QFrame,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QMainWindow,
    QMessageBox,
    QProgressBar,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QStackedWidget,
    QTableWidget,
    QTableWidgetItem,
    QTextEdit,
    QVBoxLayout,
    QWidget,
)

from spec2manual.bundle import create_delivery_zip
from spec2manual.config import AppConfig, LlmConfig, ProviderConfig, load_config, save_config
from spec2manual.gui.sessions import SessionRecord, SessionStore
from spec2manual.llm.router import provider_reachable
from spec2manual.paths import app_home, user_config_path
from spec2manual.utils import ensure_dir
from spec2manual.workflow.engine import RunEngine
from spec2manual.workflow.models import StageOptions

LOG = logging.getLogger("spec2manual.gui.qt")

SIDEBAR = "#0b1830"
SIDEBAR_ACTIVE = "#1b3158"
ACCENT = "#2f63e8"
CANVAS = "#f3f6fb"
CARD = "#ffffff"
LINE = "#e3e9f3"
TEXT = "#15233d"
MUTED = "#7d899c"
WARN_BG = "#fff6df"
WARN_LINE = "#f0c36d"
WARN_TEXT = "#7a5200"


STYLE = f"""
QMainWindow, QWidget#ContentRoot {{ background: {CANVAS}; }}
QWidget {{ color: {TEXT}; font-family: "Microsoft YaHei UI", "Segoe UI", sans-serif; font-size: 13px; }}
QWidget#Sidebar {{ background: {SIDEBAR}; }}
QLabel#BrandTitle {{ color: white; font-size: 16px; font-weight: 700; }}
QLabel#BrandSub {{ color: #7894c0; font-size: 9px; letter-spacing: 1px; }}
QLabel#SidebarNote {{ color: #9eb0ca; font-size: 11px; }}
QLabel#PageTitle {{ font-size: 25px; font-weight: 700; color: {TEXT}; }}
QLabel#PageSubtitle {{ color: {MUTED}; font-size: 12px; }}
QLabel#Section {{ font-size: 14px; font-weight: 700; color: {TEXT}; }}
QLabel#Muted {{ color: {MUTED}; font-size: 11px; }}
QLabel#StatusGood {{ color: #168a5b; font-weight: 600; }}
QLabel#StatusBad {{ color: #c8372d; font-weight: 600; }}
QFrame#Card {{ background: {CARD}; border: 1px solid {LINE}; border-radius: 14px; }}
QFrame#Banner {{ background: {WARN_BG}; border: 1px solid {WARN_LINE}; border-radius: 10px; }}
QLabel#BannerText {{ color: {WARN_TEXT}; font-size: 12px; }}
QPushButton {{ border: 1px solid {LINE}; background: white; border-radius: 8px; padding: 8px 13px; color: {TEXT}; }}
QPushButton:hover {{ background: #f7f9fd; border-color: #c8d5ea; }}
QPushButton#Primary {{ background: {ACCENT}; border: 1px solid {ACCENT}; color: white; font-weight: 600; padding: 10px 18px; }}
QPushButton#Primary:hover {{ background: #2555cf; }}
QPushButton#Primary:disabled {{ background: #9eb3df; border-color: #9eb3df; }}
QPushButton#Nav {{ background: transparent; border: 0; color: #aab9cf; text-align: left; padding: 11px 16px; border-radius: 8px; font-size: 13px; }}
QPushButton#Nav:hover {{ background: #142847; color: white; }}
QPushButton#Nav:checked {{ background: {SIDEBAR_ACTIVE}; color: white; font-weight: 600; }}
QPushButton#Danger {{ color: #c8372d; }}
QLineEdit, QComboBox, QTextEdit {{ background: #fbfcff; border: 1px solid {LINE}; border-radius: 8px; padding: 8px 10px; selection-background-color: #bcd0ff; }}
QLineEdit:focus, QComboBox:focus, QTextEdit:focus {{ border-color: #8fb0ff; }}
QComboBox QAbstractItemView {{ background: white; border: 1px solid {LINE}; selection-background-color: #e7efff; }}
QTableWidget {{ background: white; border: 1px solid {LINE}; border-radius: 10px; gridline-color: #eef2f8; selection-background-color: #eaf0ff; selection-color: {TEXT}; }}
QHeaderView::section {{ background: #f0f4fb; color: #5f6f86; border: 0; padding: 8px; font-weight: 600; }}
QProgressBar {{ border: 0; background: #e3eaf6; border-radius: 4px; height: 7px; text-align: center; }}
QProgressBar::chunk {{ background: {ACCENT}; border-radius: 4px; }}
QScrollArea {{ border: 0; background: transparent; }}
QScrollArea > QWidget > QWidget {{ background: transparent; }}
QTextEdit#RunLog {{ background: #0d172a; color: #dbeafe; border: 0; border-radius: 10px; font-family: "Cascadia Mono", "Consolas", monospace; font-size: 12px; padding: 10px; }}
QCheckBox {{ color: {TEXT}; spacing: 7px; }}
"""


class QueueLogHandler(logging.Handler):
    def __init__(self, messages: queue.Queue[tuple[str, Any]]) -> None:
        super().__init__()
        self.messages = messages

    def emit(self, record: logging.LogRecord) -> None:
        try:
            self.messages.put(("log", self.format(record)))
        except Exception:
            pass


def _open_path(path: Path, parent: QWidget | None = None) -> None:
    if not path.exists():
        QMessageBox.warning(parent, "路径不存在", str(path))
        return
    QDesktopServices.openUrl(QUrl.fromLocalFile(str(path)))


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


class QtDesktopApp(QMainWindow):
    def __init__(self, *, config_path: str | None = None) -> None:
        super().__init__()
        self.config_path = config_path
        self.config = self._load_config()
        self.store = SessionStore()
        self.current_session: SessionRecord | None = None
        self.current_page = ""
        self.pages: dict[str, QWidget] = {}
        self.task_inputs: dict[str, Any] = {}
        self.settings_inputs: dict[str, Any] = {}
        self.settings_test_label: QLabel | None = None
        self.run_status: QLabel | None = None
        self.run_log: QTextEdit | None = None
        self.progress: QProgressBar | None = None
        self.open_run_button: QPushButton | None = None
        self.save_zip_button: QPushButton | None = None
        self.last_zip: Path | None = None
        self.worker: threading.Thread | None = None
        self.running = False
        self.messages: queue.Queue[tuple[str, Any]] = queue.Queue()
        self.log_handler: QueueLogHandler | None = None
        self._ai_probe_cache: tuple[float, bool] | None = None
        self.nav_buttons: dict[str, QPushButton] = {}

        self.setWindowTitle("Spec2Manual Agent · Automation Studio")
        self.resize(1240, 820)
        self.setMinimumSize(1080, 720)
        self.setStyleSheet(STYLE)
        self._build_shell()
        self._show_page("sessions")
        self.timer = QTimer(self)
        self.timer.timeout.connect(self._poll)
        self.timer.start(140)

    # ------------------------------------------------------------------ config
    def _load_config(self) -> AppConfig:
        try:
            return load_config(self.config_path, project_dir=app_home())
        except Exception:
            return AppConfig().set_base_dir(app_home())

    def _build_shell(self) -> None:
        root = QWidget()
        root.setObjectName("ContentRoot")
        self.setCentralWidget(root)
        layout = QHBoxLayout(root)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)

        sidebar = QWidget()
        sidebar.setObjectName("Sidebar")
        sidebar.setFixedWidth(238)
        side = QVBoxLayout(sidebar)
        side.setContentsMargins(18, 24, 18, 18)
        side.setSpacing(5)

        brand_row = QHBoxLayout()
        mark = QLabel("S")
        mark.setFixedSize(42, 42)
        mark.setAlignment(Qt.AlignmentFlag.AlignCenter)
        mark.setStyleSheet(f"background:{ACCENT}; color:white; border-radius:12px; font-size:20px; font-weight:800;")
        brand_row.addWidget(mark)
        brand_text = QVBoxLayout()
        title = QLabel("Spec2Manual")
        title.setObjectName("BrandTitle")
        sub = QLabel("AUTOMATION STUDIO")
        sub.setObjectName("BrandSub")
        brand_text.addWidget(title)
        brand_text.addWidget(sub)
        brand_row.addLayout(brand_text)
        brand_row.addStretch()
        side.addLayout(brand_row)
        side.addSpacing(24)

        for key, label in (("sessions", "▦   会话"), ("task", "＋   新建任务"), ("settings", "⚙   设置")):
            button = QPushButton(label)
            button.setObjectName("Nav")
            button.setCheckable(True)
            button.setCursor(Qt.CursorShape.PointingHandCursor)
            button.clicked.connect(lambda _checked=False, k=key: self._show_page(k))
            self.nav_buttons[key] = button
            side.addWidget(button)
        side.addStretch()

        note = QLabel(
            "后台浏览器\n"
            "Agent 使用无头浏览器执行任务，\n"
            "不会抢占当前窗口焦点。\n\n"
            "任务完成后自动打包并弹出保存窗口。"
        )
        note.setObjectName("SidebarNote")
        note.setWordWrap(True)
        side.addWidget(note)
        layout.addWidget(sidebar)

        content = QWidget()
        content.setObjectName("ContentRoot")
        self.content_layout = QVBoxLayout(content)
        self.content_layout.setContentsMargins(30, 24, 30, 22)
        self.content_layout.setSpacing(12)
        header = QVBoxLayout()
        header.setSpacing(3)
        self.page_title = QLabel("会话")
        self.page_title.setObjectName("PageTitle")
        self.page_subtitle = QLabel("按项目组织任务；每个项目可以有多个会话")
        self.page_subtitle.setObjectName("PageSubtitle")
        header.addWidget(self.page_title)
        header.addWidget(self.page_subtitle)
        self.content_layout.addLayout(header)
        self.stack = QStackedWidget()
        self.stack.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        self.content_layout.addWidget(self.stack, 1)
        layout.addWidget(content, 1)

    def _show_page(self, key: str, *, preserve_session: bool = False) -> None:
        if self.running:
            QMessageBox.information(self, "任务运行中", "任务完成前请留在运行页；后台浏览器不会影响你使用其他应用。")
            return
        for name, button in self.nav_buttons.items():
            button.setChecked(name == key)
        self.current_page = key
        if key == "task" and not preserve_session:
            self.current_session = None
        if key == "sessions":
            self._build_sessions()
        elif key == "task":
            self._build_task()
        elif key == "settings":
            self._build_settings()
        self.page_title.setText({"sessions": "会话", "task": "新建任务", "settings": "设置"}.get(key, ""))
        self.page_subtitle.setText(
            {
                "sessions": "按项目组织任务；每个项目可以有多个会话",
                "task": "填写现有资源，Agent 自动选择 PRD/源码/网址/程序处理路径",
                "settings": "模型、协议、API Key、后台浏览器与数据库",
            }.get(key, "")
        )

    def _new_page(self, key: str) -> tuple[QWidget, QVBoxLayout]:
        old = self.pages.pop(key, None)
        if old is not None:
            self.stack.removeWidget(old)
            old.deleteLater()
        page = QWidget()
        page.setObjectName("ContentRoot")
        layout = QVBoxLayout(page)
        layout.setContentsMargins(0, 4, 0, 0)
        layout.setSpacing(12)
        self.stack.addWidget(page)
        self.pages[key] = page
        self.stack.setCurrentWidget(page)
        return page, layout

    @staticmethod
    def _clear_layout(layout) -> None:
        while layout.count():
            item = layout.takeAt(0)
            widget = item.widget()
            if widget is not None:
                widget.deleteLater()
            child = item.layout()
            if child is not None:
                QtDesktopApp._clear_layout(child)

    def _ai_ready(self) -> bool:
        if self.config.llm.offline_mode:
            return False
        now = time.monotonic()
        if self._ai_probe_cache and now - self._ai_probe_cache[0] < 5:
            return self._ai_probe_cache[1]
        try:
            _, provider = self.config.llm.provider_for("planning")
            ready = provider_reachable(provider)
        except Exception:
            ready = False
        self._ai_probe_cache = (now, ready)
        return ready

    def _banner(self, layout: QVBoxLayout) -> None:
        if self._ai_ready():
            return
        banner = QFrame()
        banner.setObjectName("Banner")
        row = QHBoxLayout(banner)
        row.setContentsMargins(13, 9, 10, 9)
        text = QLabel("AI 模型尚未正确配置：新建/运行任务前请先在设置中配置模型并测试连接。")
        text.setObjectName("BannerText")
        row.addWidget(text)
        row.addStretch()
        button = QPushButton("去设置")
        button.setStyleSheet("background:#f5c451; border:0; color:#3a2600; padding:5px 12px;")
        button.clicked.connect(lambda: self._show_page("settings"))
        row.addWidget(button)
        layout.addWidget(banner)

    # ------------------------------------------------------------------ sessions
    def _build_sessions(self) -> None:
        _, layout = self._new_page("sessions")
        self._banner(layout)
        card = QFrame()
        card.setObjectName("Card")
        card_layout = QVBoxLayout(card)
        card_layout.setContentsMargins(18, 14, 18, 14)
        card_layout.setSpacing(10)
        top = QHBoxLayout()
        heading = QLabel("项目 / 会话")
        heading.setObjectName("Section")
        top.addWidget(heading)
        top.addStretch()
        new_button = QPushButton("＋ 新建任务")
        new_button.setObjectName("Primary")
        new_button.clicked.connect(lambda: self._show_page("task"))
        top.addWidget(new_button)
        refresh = QPushButton("刷新")
        refresh.clicked.connect(self._build_sessions)
        top.addWidget(refresh)
        card_layout.addLayout(top)

        self.session_table = QTableWidget(0, 5)
        self.session_table.setHorizontalHeaderLabels(["项目", "会话", "输入模式", "状态", "更新时间"])
        self.session_table.verticalHeader().setVisible(False)
        self.session_table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.session_table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.session_table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.session_table.setAlternatingRowColors(True)
        header = self.session_table.horizontalHeader()
        for index in range(5):
            header.setSectionResizeMode(index, QHeaderView.ResizeMode.Stretch)
        self.session_table.doubleClicked.connect(lambda _index: self._edit_selected())
        for session in self.store.list():
            row = self.session_table.rowCount()
            self.session_table.insertRow(row)
            for col, value in enumerate(session.to_row()):
                item = QTableWidgetItem(value)
                if col == 0:
                    item.setData(Qt.ItemDataRole.UserRole, session.id)
                self.session_table.setItem(row, col, item)
        card_layout.addWidget(self.session_table, 1)
        layout.addWidget(card, 1)

        actions = QHBoxLayout()
        for label, handler, danger in (
            ("运行选中", self._run_selected, False),
            ("编辑", self._edit_selected, False),
            ("打开运行目录", self._open_selected_run, False),
            ("打开交付包", self._open_selected_zip, False),
            ("删除", self._delete_selected, True),
        ):
            button = QPushButton(label)
            if danger:
                button.setObjectName("Danger")
            button.clicked.connect(handler)
            actions.addWidget(button)
        actions.addStretch()
        layout.addLayout(actions)

    def _selected_session(self) -> SessionRecord | None:
        row = self.session_table.currentRow() if hasattr(self, "session_table") else -1
        if row < 0:
            QMessageBox.information(self, "选择会话", "请先选择一个会话。")
            return None
        item = self.session_table.item(row, 0)
        session_id = item.data(Qt.ItemDataRole.UserRole) if item else None
        return self.store.get(session_id) if session_id else None

    def _run_selected(self) -> None:
        session = self._selected_session()
        if session:
            self.start_session(session)

    def _edit_selected(self) -> None:
        session = self._selected_session()
        if session:
            self.current_session = session
            self._show_page("task", preserve_session=True)

    def _open_selected_run(self) -> None:
        session = self._selected_session()
        if session and session.run_dir:
            _open_path(Path(session.run_dir), self)
        elif session:
            QMessageBox.information(self, "暂无运行", "该会话还没有运行产物。")

    def _open_selected_zip(self) -> None:
        session = self._selected_session()
        if session and session.output_zip:
            _open_path(Path(session.output_zip), self)
        elif session:
            QMessageBox.information(self, "暂无交付包", "该会话还没有生成交付包。")

    def _delete_selected(self) -> None:
        session = self._selected_session()
        if session and QMessageBox.question(
            self, "删除会话", f"确定删除会话「{session.name}」？\n不会删除已生成的运行产物。"
        ) == QMessageBox.StandardButton.Yes:
            self.store.delete(session.id)
            self._build_sessions()

    # ------------------------------------------------------------------ task form
    def _build_task(self) -> None:
        self._banner_once_task = True
        _, page_layout = self._new_page("task")
        self._banner(page_layout)
        session = self.current_session or SessionRecord(
            database_dsn=self.config.database.dsn,
            database_environment=self.config.database.environment,
            database_allow_writes=self.config.database.allow_writes,
            target_cwd=str(self.config.base_dir),
        )
        self.current_session = session
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        container = QWidget()
        form_layout = QVBoxLayout(container)
        form_layout.setContentsMargins(18, 14, 18, 16)
        form_layout.setSpacing(10)
        self.task_inputs = {}
        self._task_mode_label: QLabel | None = None

        def section(text: str) -> None:
            label = QLabel(text)
            label.setObjectName("Section")
            form_layout.addWidget(label)

        def add_line(key: str, label: str, placeholder: str = "", browse: str = "", value: str = "") -> None:
            row = QHBoxLayout()
            row.setSpacing(8)
            caption = QLabel(label)
            caption.setFixedWidth(150)
            edit = QLineEdit(value)
            edit.setPlaceholderText(placeholder)
            self.task_inputs[key] = edit
            edit.textChanged.connect(self._refresh_mode_label)
            row.addWidget(caption)
            row.addWidget(edit, 1)
            if browse:
                button = QPushButton("选择")
                button.setFixedWidth(58)
                if browse == "file":
                    button.clicked.connect(lambda _=False, k=key: self._browse_file(k))
                else:
                    button.clicked.connect(lambda _=False, k=key: self._browse_dir(k))
                row.addWidget(button)
            form_layout.addLayout(row)

        section("会话")
        add_line("project", "项目名称", "例如：客户成功任务台", value=session.project)
        add_line("name", "会话名称", "例如：验收环境 · 任务闭环", value=session.name)
        section("输入资源（PRD 或源码至少其一）")
        add_line("prd", "需求规格 PRD", "md / txt / docx / pdf", "file", session.prd)
        add_line("source_dir", "源码目录", "仅源码也可以", "dir", session.source_dir)
        add_line("url", "系统网址", "例如 http://127.0.0.1:8000", value=session.url)
        add_line("program", "软件程序", "桌面程序 exe 路径", "file", session.program)
        add_line("program_args", "程序参数", "多个参数用空格分隔", value=" ".join(session.program_args))
        section("执行入口（可选）")
        add_line("target_start_command", "启动命令", "例如 {python} app.py --port {port}", value=session.target_start_command)
        add_line("target_cwd", "工作目录", "留空使用源码目录", "dir", session.target_cwd)
        add_line("target_health_path", "健康检查路径", "URL 模式默认 /", value=session.target_health_path)
        add_line("operation_path", "操作路径 YAML", "可选，人工维护更稳定", "file", session.operation_path)
        add_line("seed_plan", "造数规则 YAML", "可选", "file", session.seed_plan)

        section("数据库（可选；备份自动静默执行）")
        add_line("database_dsn", "DSN", "例如 sqlite:///data/app.db", value=session.database_dsn)
        db_row = QHBoxLayout()
        db_row.setSpacing(8)
        caption = QLabel("环境")
        caption.setFixedWidth(150)
        env = QComboBox()
        env.addItems(["test", "testing", "qa", "ci"])
        env.setCurrentText(session.database_environment)
        self.task_inputs["database_environment"] = env
        db_row.addWidget(caption)
        db_row.addWidget(env)
        db_row.addStretch()
        form_layout.addLayout(db_row)
        allow = QCheckBox("允许写入测试数据（仍需测试环境）")
        allow.setChecked(session.database_allow_writes)
        self.task_inputs["database_allow_writes"] = allow
        form_layout.addWidget(allow)
        hint = QLabel("任务开始前自动备份整库；备份失败则任务不会进入手册合成。")
        hint.setObjectName("Muted")
        form_layout.addWidget(hint)

        self._task_mode_label = QLabel()
        self._task_mode_label.setObjectName("Muted")
        form_layout.addWidget(self._task_mode_label)
        self._refresh_mode_label()
        form_layout.addStretch()
        scroll.setWidget(container)
        page_layout.addWidget(scroll, 1)

        footer = QHBoxLayout()
        back = QPushButton("返回会话")
        back.clicked.connect(lambda: self._show_page("sessions"))
        footer.addWidget(back)
        footer.addStretch()
        save = QPushButton("保存会话")
        save.clicked.connect(lambda: self._save_task(show_message=True))
        footer.addWidget(save)
        start = QPushButton("开始任务  →")
        start.setObjectName("Primary")
        start.clicked.connect(self._start_from_task)
        footer.addWidget(start)
        page_layout.addLayout(footer)

    def _refresh_mode_label(self) -> None:
        if not self._task_mode_label:
            return
        prd = self.task_inputs.get("prd")
        source = self.task_inputs.get("source_dir")
        url = self.task_inputs.get("url")
        program = self.task_inputs.get("program")
        if program and program.text().strip():
            text = "模式：PRD/源码 + 桌面程序（Pillow 截屏）"
        elif url and url.text().strip():
            text = "模式：PRD/源码 + 已运行网址（后台 Playwright）"
        elif source and source.text().strip() and prd and prd.text().strip():
            text = "模式：PRD + 源码"
        elif source and source.text().strip():
            text = "模式：仅源码（没有运行入口时生成静态手册）"
        elif prd and prd.text().strip():
            text = "模式：仅 PRD（需要配置 target 或 URL）"
        else:
            text = "模式：尚未选择输入资源"
        self._task_mode_label.setText(text)

    def _browse_file(self, key: str) -> None:
        path, _ = QFileDialog.getOpenFileName(
            self, "选择文件", "", "文档 (*.md *.txt *.docx *.pdf *.yaml *.yml);;所有文件 (*.*)"
        )
        if path:
            self.task_inputs[key].setText(path)

    def _browse_dir(self, key: str) -> None:
        path = QFileDialog.getExistingDirectory(self, "选择目录")
        if path:
            self.task_inputs[key].setText(path)

    def _session_from_task(self) -> SessionRecord:
        session = self.current_session or SessionRecord()
        session.project = self.task_inputs["project"].text().strip() or "未命名项目"
        session.name = self.task_inputs["name"].text().strip() or "未命名会话"
        session.prd = self.task_inputs["prd"].text().strip()
        session.source_dir = self.task_inputs["source_dir"].text().strip()
        session.url = self.task_inputs["url"].text().strip()
        session.program = self.task_inputs["program"].text().strip()
        session.program_args = self.task_inputs["program_args"].text().split()
        session.operation_path = self.task_inputs["operation_path"].text().strip()
        session.seed_plan = self.task_inputs["seed_plan"].text().strip()
        session.target_start_command = self.task_inputs["target_start_command"].text().strip()
        session.target_cwd = self.task_inputs["target_cwd"].text().strip()
        session.target_health_path = self.task_inputs["target_health_path"].text().strip()
        session.database_dsn = self.task_inputs["database_dsn"].text().strip()
        session.database_environment = self.task_inputs["database_environment"].currentText()
        session.database_allow_writes = self.task_inputs["database_allow_writes"].isChecked()
        return session

    def _save_task(self, *, show_message: bool = False) -> SessionRecord:
        session = self._session_from_task()
        self.current_session = self.store.upsert(session)
        if show_message:
            QMessageBox.information(self, "已保存", f"会话「{session.name}」已保存。")
        if not self._ai_ready():
            QMessageBox.warning(
                self,
                "AI 模型未配置",
                "会话已保存，但 AI 模型尚未就绪。运行任务前请在「设置」完成模型配置并测试连接。",
            )
        return self.current_session

    def _start_from_task(self) -> None:
        session = self._save_task()
        self.start_session(session)

    # ------------------------------------------------------------------ settings
    def _build_settings(self) -> None:
        _, page_layout = self._new_page("settings")
        cfg = self.config
        _, provider = cfg.llm.provider_for("planning") if cfg.llm.providers else ("cloud", ProviderConfig(type="cloud"))
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        container = QWidget()
        layout = QVBoxLayout(container)
        layout.setContentsMargins(18, 14, 18, 18)
        layout.setSpacing(9)
        self.settings_inputs = {}
        self.settings_test_label = QLabel("尚未测试")
        self.settings_test_label.setObjectName("Muted")

        def section(text: str) -> None:
            label = QLabel(text)
            label.setObjectName("Section")
            label.setContentsMargins(0, 12, 0, 0)
            layout.addWidget(label)

        def add_line(key: str, label: str, value: str = "", *, password: bool = False, browse: str = "") -> QLineEdit:
            row = QHBoxLayout()
            row.setSpacing(8)
            caption = QLabel(label)
            caption.setFixedWidth(170)
            edit = QLineEdit(value)
            if password:
                edit.setEchoMode(QLineEdit.EchoMode.Password)
                edit.setPlaceholderText("留空则使用环境变量")
            self.settings_inputs[key] = edit
            row.addWidget(caption)
            row.addWidget(edit, 1)
            if browse:
                button = QPushButton("选择")
                button.setFixedWidth(58)
                button.clicked.connect(lambda _=False, k=key: self._browse_settings_dir(k))
                row.addWidget(button)
            layout.addLayout(row)
            return edit

        section("连接")
        row = QHBoxLayout()
        row.setSpacing(8)
        row.addWidget(QLabel("连接名称"))
        label_edit = QLineEdit(provider.label or "默认连接")
        self.settings_inputs["label"] = label_edit
        row.addWidget(label_edit, 1)
        row.addWidget(QLabel("接入方式"))
        provider_combo = QComboBox()
        provider_combo.addItems(["cloud", "ollama", "lmstudio", "vllm", "offline"])
        provider_combo.setCurrentText(provider.type if not cfg.llm.offline_mode else "offline")
        self.settings_inputs["provider"] = provider_combo
        row.addWidget(provider_combo)
        layout.addLayout(row)
        row = QHBoxLayout()
        row.addWidget(QLabel("协议"))
        protocol = QComboBox()
        protocol.addItems(["chat", "responses", "anthropic", "gemini"])
        protocol.setCurrentText(provider.protocol)
        self.settings_inputs["protocol"] = protocol
        row.addWidget(protocol)
        row.addStretch()
        layout.addLayout(row)
        add_line("base_url", "地址 / Base URL", provider.base_url)
        add_line("api_key", "API Key", password=True)
        add_line("api_keys_extra", "额外 Key（逗号分隔）", password=True)
        section("模型")
        model_row = QHBoxLayout()
        model_row.setSpacing(8)
        model_row.addWidget(QLabel("默认模型"))
        model = QComboBox()
        model.setEditable(True)
        model.addItems(provider.models or ([provider.model] if provider.model else []))
        model.setCurrentText(provider.model)
        self.settings_inputs["model"] = model
        model_row.addWidget(model, 1)
        fetch = QPushButton("从上游获取")
        fetch.clicked.connect(self._fetch_models)
        model_row.addWidget(fetch)
        layout.addLayout(model_row)
        models_edit = add_line("models", "模型列表（逗号分隔）", ", ".join(provider.models or []))
        models_edit.setPlaceholderText("模型名回车或从上游获取")
        vision = QCheckBox("支持图片输入（视觉）")
        vision.setChecked(provider.supports_vision)
        self.settings_inputs["vision"] = vision
        layout.addWidget(vision)
        json_mode = QCheckBox("兼容 JSON 模式（上游 400 时自动关闭）")
        json_mode.setChecked(provider.supports_json_mode)
        self.settings_inputs["json_mode"] = json_mode
        layout.addWidget(json_mode)
        add_line("headers", "自定义请求头", ", ".join(f"{k}: {v}" for k, v in provider.extra_headers.items()))
        test_row = QHBoxLayout()
        test = QPushButton("测试连接（约 8 tokens）")
        test.clicked.connect(self._test_ai_connection)
        test_row.addWidget(test)
        test_row.addWidget(self.settings_test_label)
        test_row.addStretch()
        layout.addLayout(test_row)

        section("产出与浏览器")
        add_line("runs_dir", "运行目录", str(cfg.resolve_path(cfg.workflow.runs_dir)), browse="dir")
        add_line("browser_channel", "浏览器渠道", cfg.automation.browser_channel)
        headless = QCheckBox("后台无头浏览器（推荐；不抢焦点，可继续处理其他工作）")
        headless.setChecked(cfg.automation.headless)
        self.settings_inputs["headless"] = headless
        layout.addWidget(headless)

        section("数据库")
        add_line("dsn", "DSN（留空表示无数据库操作）", cfg.database.dsn)
        db_row = QHBoxLayout()
        db_row.addWidget(QLabel("环境"))
        env = QComboBox()
        env.addItems(["test", "testing", "qa", "ci"])
        env.setCurrentText(cfg.database.environment)
        self.settings_inputs["env"] = env
        db_row.addWidget(env)
        allow = QCheckBox("允许写入测试数据")
        allow.setChecked(cfg.database.allow_writes)
        self.settings_inputs["allow_writes"] = allow
        db_row.addWidget(allow)
        db_row.addStretch()
        layout.addLayout(db_row)
        hint = QLabel("桌面任务自动备份整库并静默恢复；沙箱仍拒绝生产环境与非白名单主机。")
        hint.setObjectName("Muted")
        layout.addWidget(hint)
        layout.addStretch()
        scroll.setWidget(container)
        page_layout.addWidget(scroll, 1)

        footer = QHBoxLayout()
        open_config = QPushButton("打开配置目录")
        open_config.clicked.connect(lambda: _open_path(app_home(), self))
        footer.addWidget(open_config)
        footer.addStretch()
        save = QPushButton("保存设置")
        save.setObjectName("Primary")
        save.clicked.connect(self._save_settings)
        footer.addWidget(save)
        page_layout.addLayout(footer)

    def _browse_settings_dir(self, key: str) -> None:
        path = QFileDialog.getExistingDirectory(self, "选择目录")
        if path:
            self.settings_inputs[key].setText(path)

    def _provider_from_settings(self) -> ProviderConfig | None:
        kind = self.settings_inputs["provider"].currentText().strip()
        if kind == "offline":
            return None
        models = [
            item.strip()
            for item in self.settings_inputs["models"].text().replace("\n", ",").split(",")
            if item.strip()
        ]
        default_model = self.settings_inputs["model"].currentText().strip() or (models[0] if models else "")
        if not models and default_model:
            models = [default_model]
        headers: dict[str, str] = {}
        for part in self.settings_inputs["headers"].text().split(","):
            if ":" in part:
                key, value = part.split(":", 1)
                if key.strip():
                    headers[key.strip()] = value.strip()
        extra_keys = [item.strip() for item in self.settings_inputs["api_keys_extra"].text().split(",") if item.strip()]
        return ProviderConfig(
            type=kind,
            label=self.settings_inputs["label"].text().strip(),
            protocol=self.settings_inputs["protocol"].currentText().strip() or "chat",
            base_url=self.settings_inputs["base_url"].text().strip(),
            model=default_model,
            models=models,
            api_key=self.settings_inputs["api_key"].text().strip(),
            api_keys=extra_keys,
            supports_vision=self.settings_inputs["vision"].isChecked(),
            supports_json_mode=self.settings_inputs["json_mode"].isChecked(),
            extra_headers=headers,
        )

    def _fetch_models(self) -> None:
        provider = self._provider_from_settings()
        if provider is None:
            QMessageBox.information(self, "离线模式", "离线模式没有上游模型列表。")
            return
        if self.settings_test_label:
            self.settings_test_label.setText("正在获取模型列表…")

        def worker() -> None:
            try:
                from spec2manual.llm.openai_compat import OpenAICompatProvider

                client = OpenAICompatProvider("settings", provider)
                try:
                    models = client.list_models()
                finally:
                    client.close()
                self.messages.put(("models_ok", models))
            except Exception as exc:
                self.messages.put(("settings_error", exc))

        threading.Thread(target=worker, daemon=True).start()

    def _test_ai_connection(self) -> None:
        provider = self._provider_from_settings()
        if provider is None:
            if self.settings_test_label:
                self.settings_test_label.setText("离线模式：不调用模型")
            return
        if self.settings_test_label:
            self.settings_test_label.setText("测试中…（极小请求，约 8 tokens）")

        def worker() -> None:
            try:
                from spec2manual.llm.router import LlmService

                result = LlmService(AppConfig()).test_provider(provider)
                self.messages.put(("ai_test_ok", result))
            except Exception as exc:
                self.messages.put(("settings_error", exc))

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
            primary_key = self.settings_inputs["api_key"].text().strip()
            extra_keys = self.settings_inputs["api_keys_extra"].text().strip()
            if primary_key:
                _append_env(app_home() / ".env", "SPEC2MANUAL_API_KEY", primary_key)
                os.environ["SPEC2MANUAL_API_KEY"] = primary_key
            if extra_keys:
                _append_env(app_home() / ".env", "SPEC2MANUAL_API_KEYS", extra_keys)
                os.environ["SPEC2MANUAL_API_KEYS"] = extra_keys
        config.workflow.runs_dir = self.settings_inputs["runs_dir"].text().strip() or "runs"
        config.automation.headless = self.settings_inputs["headless"].isChecked()
        config.automation.browser_channel = self.settings_inputs["browser_channel"].text().strip()
        config.database.dsn = self.settings_inputs["dsn"].text().strip()
        config.database.environment = self.settings_inputs["env"].currentText()
        config.database.allow_writes = self.settings_inputs["allow_writes"].isChecked()
        config.database.require_confirmation = False
        config.database.confirmed_test_database = True
        save_config(config, user_config_path())
        self.config = load_config(project_dir=app_home())
        self._ai_probe_cache = None
        QMessageBox.information(self, "设置已保存", f"配置已写入：\n{user_config_path()}")
        if not self._ai_ready():
            QMessageBox.warning(
                self,
                "AI 尚未就绪",
                "配置已保存，但当前规划模型仍不可用。运行任务前请先完成 API Key/地址/模型设置并测试连接。",
            )

    # ------------------------------------------------------------------ run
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
        config.database.require_confirmation = False
        config.database.confirmed_test_database = True
        config.workflow.runs_dir = str(self.config.resolve_path(self.config.workflow.runs_dir))
        return config

    def start_session(self, session: SessionRecord) -> None:
        if self.running:
            QMessageBox.information(self, "任务运行中", "请等待当前任务完成。")
            return
        if not self._ai_ready():
            QMessageBox.critical(
                self,
                "AI 模型未配置",
                "当前没有可用的规划模型。未正确设置 AI 前不会启动任务，避免产出没有 AI 内容的手册。\n\n"
                "请先在「设置」填写协议/地址/API Key/模型，并点击「测试连接」。",
            )
            self._show_page("settings")
            return
        if not session.prd and not session.source_dir:
            QMessageBox.critical(self, "资源不足", "至少需要 PRD 或源码目录之一。")
            return
        if session.prd and not Path(session.prd).exists():
            QMessageBox.critical(self, "PRD 不存在", session.prd)
            return
        if session.source_dir and not Path(session.source_dir).exists():
            QMessageBox.critical(self, "源码目录不存在", session.source_dir)
            return
        config = self._config_for_session(session)
        self.running = True
        self.current_session = session
        session.status = "running"
        session.error = ""
        self.store.upsert(session)
        self._build_run_page(session)
        self.messages = queue.Queue()
        self.log_handler = QueueLogHandler(self.messages)
        self.log_handler.setFormatter(logging.Formatter("%(asctime)s  %(message)s", "%H:%M:%S"))
        logging.getLogger("spec2manual").addHandler(self.log_handler)
        self.worker = threading.Thread(target=self._run_worker, args=(config, session), daemon=True)
        self.worker.start()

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
                progress=lambda stage, message, fields: self.messages.put(("progress", (stage, message))),
            )
            state = engine.execute()
            zip_path = create_delivery_zip(engine.run_dir)
            self.messages.put(("done", (state, engine.run_dir, zip_path)))
        except Exception as exc:
            self.messages.put(("error", (exc, engine.run_dir if engine else None)))
        finally:
            self.messages.put(("worker_done", None))

    def _build_run_page(self, session: SessionRecord) -> None:
        _, layout = self._new_page("run")
        self.current_page = "run"
        self.page_title.setText("任务运行中")
        self.page_subtitle.setText(f"会话：{session.name} · 后台执行，不抢焦点")
        card = QFrame()
        card.setObjectName("Card")
        card_layout = QVBoxLayout(card)
        card_layout.setContentsMargins(18, 14, 18, 14)
        card_layout.setSpacing(10)
        self.run_status = QLabel("准备启动…")
        self.run_status.setObjectName("Muted")
        card_layout.addWidget(self.run_status)
        self.progress = QProgressBar()
        self.progress.setRange(0, 0)
        self.progress.setFixedHeight(7)
        card_layout.addWidget(self.progress)
        self.run_log = QTextEdit()
        self.run_log.setObjectName("RunLog")
        self.run_log.setReadOnly(True)
        self.run_log.append("Spec2Manual Agent 已启动。\n后台浏览器为无头模式，不会抢占当前窗口。\n")
        card_layout.addWidget(self.run_log, 1)
        layout.addWidget(card, 1)
        actions = QHBoxLayout()
        self.open_run_button = QPushButton("打开运行目录")
        self.open_run_button.clicked.connect(lambda: _open_path(Path(session.run_dir), self) if session.run_dir else None)
        actions.addWidget(self.open_run_button)
        back = QPushButton("返回会话")
        back.clicked.connect(self._back_to_sessions)
        actions.addWidget(back)
        actions.addStretch()
        self.save_zip_button = QPushButton("保存交付包")
        self.save_zip_button.setObjectName("Primary")
        self.save_zip_button.setEnabled(False)
        self.save_zip_button.clicked.connect(self._save_output_dialog)
        actions.addWidget(self.save_zip_button)
        layout.addLayout(actions)

    def _back_to_sessions(self) -> None:
        if self.running:
            QMessageBox.information(self, "任务运行中", "任务完成前请留在运行页。")
            return
        self._show_page("sessions")

    def _poll(self) -> None:
        while True:
            try:
                kind, payload = self.messages.get_nowait()
            except queue.Empty:
                break
            if kind == "log":
                if self.run_log and self.current_page == "run":
                    self.run_log.append(str(payload))
            elif kind == "progress":
                stage, message = payload
                if self.run_status:
                    self.run_status.setText(f"{stage} · {message}")
            elif kind == "done":
                self._on_task_done(*payload)
            elif kind == "error":
                self._on_task_error(*payload)
            elif kind == "worker_done":
                self.running = False
                if self.log_handler:
                    logging.getLogger("spec2manual").removeHandler(self.log_handler)
                    self.log_handler = None
            elif kind == "ai_test_ok":
                result = payload
                if self.current_page == "settings" and self.settings_test_label:
                    self.settings_test_label.setText(f"✅ {result['latency_ms']} ms · {result['model']}")
                QMessageBox.information(
                    self, "连接成功",
                    f"模型：{result['model']}\n协议：{result['protocol']}\n"
                    f"延迟：{result['latency_ms']} ms\n回复：{result['text']}\nusage：{result['usage']}",
                )
            elif kind == "models_ok":
                models = payload
                if self.current_page == "settings" and self.settings_test_label:
                    self.settings_test_label.setText(f"已获取 {len(models)} 个模型")
                    if "models" in self.settings_inputs:
                        self.settings_inputs["models"].setText(", ".join(models[:100]))
                    if "model" in self.settings_inputs and models and not self.settings_inputs["model"].currentText().strip():
                        self.settings_inputs["model"].setCurrentText(models[0])
                if not models:
                    QMessageBox.warning(self, "模型列表", "上游没有返回模型，请检查协议、地址和 Key。")
            elif kind == "settings_error":
                exc = payload
                if self.current_page == "settings" and self.settings_test_label:
                    self.settings_test_label.setText(f"❌ {exc}")
                QMessageBox.showerror("请求失败", str(exc))

    def _on_task_done(self, state, run_dir: Path, zip_path: Path) -> None:
        self.last_zip = zip_path
        session = self.current_session
        if session:
            session.run_id = state.run_id
            session.run_dir = str(run_dir)
            session.output_zip = str(zip_path)
            session.status = state.status
            session.error = "；".join(state.errors[:3])
            self.store.upsert(session)
        if self.run_status:
            self.run_status.setText(f"任务完成 · {state.status} · 交付包已生成")
        if self.progress:
            self.progress.setRange(0, 1)
            self.progress.setValue(1)
        if self.run_log:
            self.run_log.append(f"\n完成：{state.status}\n交付包：{zip_path}\n")
        if self.open_run_button:
            self.open_run_button.setEnabled(True)
            try:
                self.open_run_button.clicked.disconnect()
            except Exception:
                pass
            self.open_run_button.clicked.connect(lambda: _open_path(run_dir, self))
        if self.save_zip_button:
            self.save_zip_button.setEnabled(True)
        QTimer.singleShot(300, self._save_output_dialog)

    def _on_task_error(self, exc: Exception, run_dir: Path | None) -> None:
        self.running = False
        if self.progress:
            self.progress.setRange(0, 1)
            self.progress.setValue(0)
        session = self.current_session
        if session:
            session.status = "failed"
            session.error = str(exc)
            if run_dir:
                session.run_dir = str(run_dir)
            self.store.upsert(session)
        if self.run_status:
            self.run_status.setText("任务失败，请查看日志")
        if self.run_log:
            self.run_log.append(f"\n任务失败：{exc}\n")
        QMessageBox.critical(self, "任务失败", str(exc))

    def _save_output_dialog(self) -> None:
        if not self.last_zip or not self.last_zip.exists():
            return
        session = self.current_session
        initial = f"{session.project if session else 'Spec2Manual'}-交付物.zip"
        path, _ = QFileDialog.getSaveFileName(
            self, "保存交付包", str(self.last_zip.parent / initial), "ZIP 压缩包 (*.zip)"
        )
        if not path:
            if self.run_log:
                self.run_log.append(f"已保留交付包：{self.last_zip}")
            return
        try:
            shutil.copy2(self.last_zip, path)
            if session:
                session.output_zip = path
                self.store.upsert(session)
            QMessageBox.information(self, "交付包已保存", path)
        except Exception as exc:
            QMessageBox.critical(self, "保存失败", str(exc))

    def closeEvent(self, event) -> None:
        if self.running:
            QMessageBox.information(
                self,
                "任务运行中",
                "Agent 正在后台处理任务。请等待完成后再关闭窗口。\n"
                "任务不会抢占焦点，你可以切换到其他应用继续工作。",
            )
            event.ignore()
            return
        event.accept()


def launch(config_path: str | None = None, *, hide_console: bool = False) -> None:
    if hide_console:
        _hide_console_window()
    app = QApplication.instance() or QApplication(sys.argv)
    app.setApplicationName("Spec2Manual Agent")
    app.setOrganizationName("Spec2Manual")
    app.setFont(QFont("Microsoft YaHei UI", 10))
    window = QtDesktopApp(config_path=config_path)
    window.show()
    app.exec()
