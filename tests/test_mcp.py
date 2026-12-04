from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path


def test_mcp_stdio_initialize_and_tools_list(tmp_path: Path):
    env = os.environ.copy()
    env["SPEC2MANUAL_HOME"] = str(tmp_path / "home")
    env["PYTHONUTF8"] = "1"
    requests = [
        {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "initialize",
            "params": {
                "protocolVersion": "2025-06-18",
                "capabilities": {},
                "clientInfo": {"name": "pytest", "version": "0"},
            },
        },
        {"jsonrpc": "2.0", "method": "notifications/initialized", "params": {}},
        {"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}},
        {"jsonrpc": "2.0", "id": 3, "method": "ping", "params": {}},
    ]
    input_text = "\n".join(json.dumps(item, ensure_ascii=False) for item in requests) + "\n"
    result = subprocess.run(
        [sys.executable, "-m", "spec2manual", "mcp"],
        input=input_text.encode("utf-8"),
        capture_output=True,
        timeout=30,
        env=env,
    )
    assert result.returncode == 0, result.stderr.decode("utf-8", errors="ignore")
    lines = [line for line in result.stdout.decode("utf-8").splitlines() if line.strip()]
    responses = [json.loads(line) for line in lines]
    by_id = {item.get("id"): item for item in responses}
    assert by_id[1]["result"]["serverInfo"]["name"] == "spec2manual"
    tools = by_id[2]["result"]["tools"]
    names = {tool["name"] for tool in tools}
    assert "db_seed_test_data" in names
    assert "db_backup" in names
    assert "db_restore_backup" in names
    assert "image_annotate" in names
    assert "db_validate" in names
    assert by_id[3]["result"] == {}


def test_mcp_rejects_dangerous_sql_via_validate(tmp_path: Path):
    env = os.environ.copy()
    env["SPEC2MANUAL_HOME"] = str(tmp_path / "home")
    # Create a tiny SQLite test DB so the tool gets past sandbox file checks.
    import sqlite3

    db = tmp_path / "test.db"
    with sqlite3.connect(db) as conn:
        conn.execute("CREATE TABLE users(id INTEGER PRIMARY KEY)")
    config = tmp_path / "spec2manual.yaml"
    config.write_text(
        f"""
database:
  dsn: "sqlite:///{db.as_posix()}"
  environment: test
  allow_writes: false
  allowed_sqlite_roots: ["{tmp_path.as_posix()}"]
""",
        encoding="utf-8",
    )
    requests = [
        {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "initialize",
            "params": {"protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": "pytest"}},
        },
        {
            "jsonrpc": "2.0",
            "id": 2,
            "method": "tools/call",
            "params": {
                "name": "db_validate",
                "arguments": {
                    "checks": [{"name": "bad", "sql": "DELETE FROM users WHERE id=1"}]
                },
            },
        },
    ]
    input_text = "\n".join(json.dumps(item) for item in requests) + "\n"
    result = subprocess.run(
        [sys.executable, "-m", "spec2manual", "mcp", "--config", str(config)],
        input=input_text.encode("utf-8"),
        capture_output=True,
        timeout=30,
        env=env,
    )
    lines = [line for line in result.stdout.decode("utf-8").splitlines() if line.strip()]
    response = next(json.loads(line) for line in lines if json.loads(line).get("id") == 2)
    structured = response["result"]["structuredContent"]
    assert structured["ok"] is False
    assert "仅允许" in structured["data"]["checks"][0]["reason"]
