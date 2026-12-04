"""Minimal, dependency-free MCP stdio server exposing built-in tools.

This lets Claude Desktop / Cursor / other MCP clients use the same audited DB and
screenshot tools as the workflow. The server never accepts arbitrary SQL for
writes; DB tools retain the sandbox policy.
"""

from __future__ import annotations

import json
import logging
import sys
from typing import Any

from spec2manual import __version__
from spec2manual.config import AppConfig
from spec2manual.paths import app_home
from spec2manual.tools.registry import ToolContext, ToolResult, build_default_registry

logger = logging.getLogger("spec2manual.mcp")

SUPPORTED_PROTOCOLS = ["2024-11-05", "2025-03-26", "2025-06-18", "2025-11-25"]
DEFAULT_PROTOCOL = "2025-06-18"


class McpServer:
    def __init__(self, config: AppConfig, *, config_path: str = "") -> None:
        self.config = config
        self.config_path = config_path
        self.registry = build_default_registry()
        session_dir = app_home() / "mcp_sessions"
        self.ctx = ToolContext(
            config=config,
            base_dir=config.base_dir,
            session_dir=session_dir,
            logger=logging.getLogger("spec2manual.mcp.tools"),
        )
        self.initialized = False

    def serve(self) -> int:
        logger.info("Spec2Manual MCP server started (stdio)")
        for raw_line in sys.stdin.buffer:
            line = raw_line.decode("utf-8", errors="replace").strip()
            if not line:
                continue
            try:
                request = json.loads(line)
            except json.JSONDecodeError as exc:
                self._write_error(None, -32700, f"Parse error: {exc}")
                continue
            if isinstance(request, list):
                self._write_error(None, -32600, "JSON-RPC batching is not supported")
                continue
            self._handle(request)
        logger.info("Spec2Manual MCP server stopped")
        return 0

    def _handle(self, request: dict[str, Any]) -> None:
        method = str(request.get("method", ""))
        request_id = request.get("id")
        params = request.get("params") or {}
        try:
            if method == "initialize":
                requested = str(params.get("protocolVersion", ""))
                version = requested if requested in SUPPORTED_PROTOCOLS else DEFAULT_PROTOCOL
                self.initialized = True
                self._write_result(
                    request_id,
                    {
                        "protocolVersion": version,
                        "capabilities": {"tools": {"listChanged": False}},
                        "serverInfo": {"name": "spec2manual", "version": __version__},
                        "instructions": (
                            "Spec2Manual 内置数据库沙箱、测试数据生成、Pillow 截图标注工具。"
                            "写库前必须显式设置 allow_writes=true，且仅允许测试/QA 环境。"
                        ),
                    },
                )
                return
            if method == "notifications/initialized" or method.startswith("notifications/"):
                return
            if method == "ping":
                self._write_result(request_id, {})
                return
            if method == "tools/list":
                self._write_result(request_id, {"tools": self.registry.schemas()})
                return
            if method == "tools/call":
                name = str(params.get("name", ""))
                arguments = params.get("arguments") or {}
                if not isinstance(arguments, dict):
                    self._write_error(request_id, -32602, "arguments must be an object")
                    return
                result: ToolResult = self.registry.call(name, arguments, self.ctx)
                payload = result.to_dict()
                text = json.dumps(payload, ensure_ascii=False, indent=2)
                self._write_result(
                    request_id,
                    {
                        "content": [{"type": "text", "text": text}],
                        "structuredContent": payload,
                        "isError": not result.ok,
                    },
                )
                return
            if method == "server/discover":
                self._write_result(
                    request_id,
                    {
                        "supportedVersions": SUPPORTED_PROTOCOLS,
                        "capabilities": {"tools": {"listChanged": False}},
                        "serverInfo": {"name": "spec2manual", "version": __version__},
                        "resultType": "complete",
                    },
                )
                return
            self._write_error(request_id, -32601, f"Method not found: {method}")
        except Exception as exc:
            logger.exception("MCP request failed")
            self._write_error(request_id, -32603, f"Internal error: {exc}")

    @staticmethod
    def _write_result(request_id: Any, result: dict[str, Any]) -> None:
        if request_id is None:
            return
        payload = {"jsonrpc": "2.0", "id": request_id, "result": result}
        sys.stdout.write(json.dumps(payload, ensure_ascii=False) + "\n")
        sys.stdout.flush()

    @staticmethod
    def _write_error(request_id: Any, code: int, message: str) -> None:
        payload = {"jsonrpc": "2.0", "id": request_id, "error": {"code": code, "message": message}}
        sys.stdout.write(json.dumps(payload, ensure_ascii=False) + "\n")
        sys.stdout.flush()


def run_mcp_server(config: AppConfig, *, config_path: str = "") -> int:
    for name in ("spec2manual", "spec2manual.mcp"):
        logging.getLogger(name).setLevel(logging.INFO)
    return McpServer(config, config_path=config_path).serve()
