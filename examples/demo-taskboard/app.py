"""Zero-dependency demo app used by `spec2manual demo`.

A tiny project task board with SQLite, JSON APIs and stable data-testid hooks.
It deliberately uses only the Python standard library so the one-download demo
needs no package manager or framework.
"""

from __future__ import annotations

import argparse
import json
import mimetypes
import sqlite3
import threading
import uuid
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

ROOT = Path(__file__).resolve().parent
TEMPLATES = ROOT / "templates"
STATIC = ROOT / "static"
SESSIONS: dict[str, int] = {}
SESSION_LOCK = threading.Lock()

STATUS_LABELS = {"todo": "待处理", "in_progress": "进行中", "done": "已完成"}


def db_connect(db_path: Path) -> sqlite3.Connection:
    conn = sqlite3.connect(str(db_path), timeout=10)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    return conn


def init_db(db_path: Path) -> None:
    db_path.parent.mkdir(parents=True, exist_ok=True)
    schema = (ROOT / "schema.sql").read_text(encoding="utf-8")
    with db_connect(db_path) as conn:
        conn.executescript(schema)


def current_user(handler: BaseHTTPRequestHandler) -> dict | None:
    cookie = handler.headers.get("Cookie", "")
    token = ""
    for part in cookie.split(";"):
        key, _, value = part.strip().partition("=")
        if key == "sid":
            token = value
            break
    if not token:
        return None
    with SESSION_LOCK:
        user_id = SESSIONS.get(token)
    if not user_id:
        return None
    with db_connect(handler.server.db_path) as conn:  # type: ignore[attr-defined]
        row = conn.execute(
            "SELECT id, username, display_name, role FROM users WHERE id=?", (user_id,)
        ).fetchone()
        return dict(row) if row else None


class Handler(BaseHTTPRequestHandler):
    server_version = "TaskBoardDemo/1.0"

    def log_message(self, fmt: str, *args) -> None:
        # Keep target logs useful but compact.
        print(f"[taskboard] {self.address_string()} {fmt % args}", flush=True)

    @property
    def db_path(self) -> Path:
        return self.server.db_path  # type: ignore[attr-defined]

    # ------------------------------------------------------------------ helpers
    def send_json(self, status: int, payload: dict) -> None:
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def send_html(self, status: int, text: str) -> None:
        body = text.encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def read_json(self) -> dict:
        length = int(self.headers.get("Content-Length", "0") or 0)
        if length <= 0:
            return {}
        raw = self.rfile.read(length)
        try:
            data = json.loads(raw.decode("utf-8"))
            return data if isinstance(data, dict) else {}
        except Exception:
            return {}

    def redirect(self, location: str, *, cookie: str | None = None) -> None:
        self.send_response(HTTPStatus.SEE_OTHER)
        self.send_header("Location", location)
        if cookie:
            self.send_header("Set-Cookie", cookie)
        self.end_headers()

    def require_user(self) -> dict | None:
        user = current_user(self)
        if not user:
            self.send_json(401, {"ok": False, "error": "请先登录"})
            return None
        return user

    # ------------------------------------------------------------------ routes
    def do_GET(self) -> None:
        parsed = urlparse(self.path)
        path = parsed.path
        try:
            if path == "/health":
                self.send_json(200, self.health_payload())
                return
            if path == "/favicon.ico":
                self.send_response(204)
                self.end_headers()
                return
            if path.startswith("/static/"):
                self.serve_static(path)
                return
            if path == "/":
                if current_user(self):
                    self.redirect("/dashboard")
                else:
                    self.send_html(200, (TEMPLATES / "login.html").read_text(encoding="utf-8"))
                return
            if path == "/dashboard":
                if not current_user(self):
                    self.redirect("/")
                else:
                    self.send_html(200, (TEMPLATES / "app.html").read_text(encoding="utf-8"))
                return
            if path == "/api/me":
                user = self.require_user()
                if not user:
                    return
                self.send_json(200, {"ok": True, "user": user, "statuses": STATUS_LABELS})
                return
            if path == "/api/bootstrap":
                self.api_bootstrap()
                return
            if path == "/api/tasks":
                self.api_tasks(parse_qs(parsed.query))
                return
            self.send_json(404, {"ok": False, "error": "Not found"})
        except BrokenPipeError:
            return
        except Exception as exc:
            print(f"[taskboard] GET error: {exc}", flush=True)
            self.send_json(500, {"ok": False, "error": str(exc)})

    def do_POST(self) -> None:
        parsed = urlparse(self.path)
        path = parsed.path
        try:
            if path == "/api/login":
                self.api_login()
                return
            if path == "/api/logout":
                self.api_logout()
                return
            if path == "/api/tasks":
                self.api_create_task()
                return
            if path.startswith("/api/tasks/") and path.endswith("/complete"):
                task_id = path.removeprefix("/api/tasks/").removesuffix("/complete").strip("/")
                self.api_complete_task(task_id)
                return
            self.send_json(404, {"ok": False, "error": "Not found"})
        except BrokenPipeError:
            return
        except Exception as exc:
            print(f"[taskboard] POST error: {exc}", flush=True)
            self.send_json(500, {"ok": False, "error": str(exc)})

    # ------------------------------------------------------------------ static
    def serve_static(self, path: str) -> None:
        relative = Path(path.removeprefix("/static/"))
        target = (STATIC / relative).resolve()
        if STATIC.resolve() not in target.parents or not target.exists():
            self.send_json(404, {"ok": False, "error": "Static not found"})
            return
        mime = mimetypes.guess_type(str(target))[0] or "application/octet-stream"
        body = target.read_bytes()
        self.send_response(200)
        self.send_header("Content-Type", mime)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-cache")
        self.end_headers()
        self.wfile.write(body)

    # ------------------------------------------------------------------ health
    def health_payload(self) -> dict:
        table_count = 0
        try:
            with db_connect(self.db_path) as conn:
                table_count = conn.execute(
                    "SELECT COUNT(*) FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'"
                ).fetchone()[0]
        except Exception:
            pass
        return {
            "ok": True,
            "app": "taskboard",
            "db": str(self.db_path),
            "tables": table_count,
            "statuses": STATUS_LABELS,
        }

    # ------------------------------------------------------------------ auth
    def api_login(self) -> None:
        data = self.read_json()
        username = str(data.get("username", "")).strip()
        password = str(data.get("password", ""))
        with db_connect(self.db_path) as conn:
            row = conn.execute(
                "SELECT id, username, display_name, role FROM users WHERE username=? AND password=?",
                (username, password),
            ).fetchone()
        if not row:
            self.send_json(401, {"ok": False, "error": "用户名或密码错误"})
            return
        token = uuid.uuid4().hex
        with SESSION_LOCK:
            SESSIONS[token] = int(row["id"])
        self._send_login(dict(row), token)

    def _send_login(self, row: dict, token: str) -> None:
        body = json.dumps(
            {"ok": True, "user": dict(row), "redirect": "/dashboard"},
            ensure_ascii=False,
        ).encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Set-Cookie", f"sid={token}; Path=/; HttpOnly; SameSite=Lax")
        self.end_headers()
        self.wfile.write(body)

    def api_logout(self) -> None:
        cookie = self.headers.get("Cookie", "")
        for part in cookie.split(";"):
            key, _, value = part.strip().partition("=")
            if key == "sid":
                with SESSION_LOCK:
                    SESSIONS.pop(value, None)
        self.send_json(200, {"ok": True})

    # ------------------------------------------------------------------ data
    def api_bootstrap(self) -> None:
        user = self.require_user()
        if not user:
            return
        with db_connect(self.db_path) as conn:
            projects = [dict(row) for row in conn.execute("SELECT * FROM projects ORDER BY id")]
            users = [
                dict(row)
                for row in conn.execute(
                    "SELECT id, username, display_name, role FROM users ORDER BY id"
                )
            ]
            stats = {
                row["status"]: row["cnt"]
                for row in conn.execute("SELECT status, COUNT(*) AS cnt FROM tasks GROUP BY status")
            }
        self.send_json(
            200,
            {
                "ok": True,
                "user": user,
                "projects": projects,
                "users": users,
                "stats": {
                    "todo": stats.get("todo", 0),
                    "in_progress": stats.get("in_progress", 0),
                    "done": stats.get("done", 0),
                },
                "statusLabels": STATUS_LABELS,
            },
        )

    def api_tasks(self, query: dict) -> None:
        if not self.require_user():
            return
        q = str((query.get("q") or [""])[0]).strip()
        status = str((query.get("status") or ["all"])[0]).strip()
        sql = """
            SELECT t.id, t.project_id, t.title, t.description, t.assignee_id,
                   t.priority, t.status, t.created_at, t.completed_at,
                   p.name AS project_name, COALESCE(u.display_name, '未分配') AS assignee_name
            FROM tasks t
            JOIN projects p ON p.id = t.project_id
            LEFT JOIN users u ON u.id = t.assignee_id
            WHERE 1=1
        """
        params: list = []
        if status and status != "all":
            sql += " AND t.status = ?"
            params.append(status)
        if q:
            sql += " AND (t.title LIKE ? OR t.description LIKE ?)"
            like = f"%{q}%"
            params.extend([like, like])
        sql += " ORDER BY CASE t.status WHEN 'todo' THEN 0 WHEN 'in_progress' THEN 1 ELSE 2 END, t.id DESC"
        with db_connect(self.db_path) as conn:
            rows = [dict(row) for row in conn.execute(sql, params)]
        for row in rows:
            row["status_label"] = STATUS_LABELS.get(row["status"], row["status"])
        self.send_json(200, {"ok": True, "tasks": rows, "count": len(rows), "q": q, "status": status})

    def api_create_task(self) -> None:
        user = self.require_user()
        if not user:
            return
        data = self.read_json()
        title = str(data.get("title", "")).strip()
        description = str(data.get("description", "")).strip()
        priority = str(data.get("priority", "medium")).strip()
        project_id = data.get("project_id")
        assignee_id = data.get("assignee_id") or user["id"]
        if not title:
            self.send_json(400, {"ok": False, "error": "任务标题不能为空"})
            return
        if len(title) > 120:
            self.send_json(400, {"ok": False, "error": "任务标题不能超过 120 个字符"})
            return
        if priority not in {"low", "medium", "high"}:
            self.send_json(400, {"ok": False, "error": "优先级不合法"})
            return
        with db_connect(self.db_path) as conn:
            project = conn.execute("SELECT id, name FROM projects WHERE id=?", (project_id,)).fetchone()
            if not project:
                self.send_json(400, {"ok": False, "error": "请选择有效项目"})
                return
            assignee = conn.execute("SELECT id FROM users WHERE id=?", (assignee_id,)).fetchone()
            if not assignee:
                self.send_json(400, {"ok": False, "error": "负责人不存在"})
                return
            cursor = conn.execute(
                """INSERT INTO tasks(project_id, title, description, assignee_id, priority, status)
                   VALUES (?, ?, ?, ?, ?, 'todo')""",
                (project_id, title, description, assignee_id, priority),
            )
            task_id = cursor.lastrowid
            conn.commit()
            row = conn.execute(
                """SELECT t.*, p.name AS project_name, u.display_name AS assignee_name
                   FROM tasks t JOIN projects p ON p.id=t.project_id
                   LEFT JOIN users u ON u.id=t.assignee_id WHERE t.id=?""",
                (task_id,),
            ).fetchone()
        task = dict(row)
        task["status_label"] = STATUS_LABELS.get(task["status"], task["status"])
        self.send_json(201, {"ok": True, "task": task, "message": "任务创建成功"})

    def api_complete_task(self, task_id: str) -> None:
        if not self.require_user():
            return
        if not task_id.isdigit():
            self.send_json(400, {"ok": False, "error": "任务 ID 不合法"})
            return
        with db_connect(self.db_path) as conn:
            row = conn.execute("SELECT id, status FROM tasks WHERE id=?", (int(task_id),)).fetchone()
            if not row:
                self.send_json(404, {"ok": False, "error": "任务不存在"})
                return
            conn.execute(
                "UPDATE tasks SET status='done', completed_at=datetime('now','localtime') WHERE id=?",
                (int(task_id),),
            )
            conn.commit()
            task = conn.execute(
                """SELECT t.*, p.name AS project_name, COALESCE(u.display_name, '未分配') AS assignee_name
                   FROM tasks t JOIN projects p ON p.id=t.project_id
                   LEFT JOIN users u ON u.id=t.assignee_id WHERE t.id=?""",
                (int(task_id),),
            ).fetchone()
        payload = dict(task)
        payload["status_label"] = "已完成"
        self.send_json(200, {"ok": True, "task": payload, "message": "任务已完成"})


def main() -> None:
    parser = argparse.ArgumentParser(description="Spec2Manual demo taskboard")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, required=True)
    parser.add_argument("--db", default="data/app.db")
    args = parser.parse_args()

    db_path = Path(args.db)
    if not db_path.is_absolute():
        db_path = (ROOT / db_path).resolve()
    init_db(db_path)
    server = ThreadingHTTPServer((args.host, args.port), Handler)
    server.db_path = db_path  # type: ignore[attr-defined]
    print(f"[taskboard] listening on http://{args.host}:{args.port} db={db_path}", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()


if __name__ == "__main__":
    main()
