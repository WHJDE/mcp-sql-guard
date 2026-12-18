"""MCP（Model Context Protocol）stdio 服务端：JSON-RPC 2.0，按行收发。

支持的方法：
    initialize / notifications/initialized / ping / tools/list / tools/call
stdout 只输出协议消息，日志一律走 stderr。
"""

from __future__ import annotations

import json
import sys
from typing import Any, TextIO

from . import __version__
from .guard import GuardError, GuardedDB

TOOLS: list[dict[str, Any]] = [
    {
        "name": "list_tables",
        "description": "列出当前只读连接允许查询的数据表。敏感表/列已按服务端配置过滤，看不到的表也查不了。",
        "inputSchema": {"type": "object", "properties": {}, "additionalProperties": False},
    },
    {
        "name": "describe_table",
        "description": "查看一张表的列名、类型、是否主键。被屏蔽的敏感列只出现在 hidden_columns 中，不可查询。",
        "inputSchema": {
            "type": "object",
            "properties": {"table": {"type": "string", "description": "表名，必须来自 list_tables"}},
            "required": ["table"],
            "additionalProperties": False,
        },
    },
    {
        "name": "run_query",
        "description": (
            "执行一条只读 SELECT / WITH 查询并返回 JSON（columns/rows/row_count/truncated）。"
            "限制：单条语句；仅允许白名单表；敏感列会被拒绝；最多返回服务端配置的行数（超出截断）；超时会被中断。"
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "sql": {"type": "string", "description": "单条 SELECT 或 WITH 查询语句，不要包含多条语句"}
            },
            "required": ["sql"],
            "additionalProperties": False,
        },
    },
]


class MCPServer:
    def __init__(self, db: GuardedDB, name: str = "mcp-sql-guard", version: str = __version__) -> None:
        self.db = db
        self.name = name
        self.version = version

    # ------------------------------------------------------------------ 协议
    @staticmethod
    def _error(msg_id: Any, code: int, message: str) -> dict[str, Any]:
        return {"jsonrpc": "2.0", "id": msg_id, "error": {"code": code, "message": message}}

    @staticmethod
    def _result(msg_id: Any, result: Any) -> dict[str, Any]:
        return {"jsonrpc": "2.0", "id": msg_id, "result": result}

    @staticmethod
    def _tool_result(text: str, is_error: bool = False) -> dict[str, Any]:
        return {"content": [{"type": "text", "text": text}], "isError": is_error}

    def _call_tool(self, params: dict[str, Any]) -> dict[str, Any]:
        name = params.get("name")
        arguments = params.get("arguments")
        if arguments is None:
            arguments = {}
        if not isinstance(arguments, dict):
            return self._tool_result("arguments 必须是对象", is_error=True)

        try:
            if name == "list_tables":
                data = self.db.list_tables()
            elif name == "describe_table":
                data = self.db.describe_table(arguments.get("table", ""))
            elif name == "run_query":
                data = self.db.run_query(arguments.get("sql", ""))
            else:
                return self._tool_result(f"未知工具：{name}；可用工具：list_tables, describe_table, run_query", is_error=True)
        except GuardError as exc:
            return self._tool_result(f"[{exc.code}] {exc.message}", is_error=True)
        return self._tool_result(json.dumps(data, ensure_ascii=False))

    def handle(self, message: Any) -> dict[str, Any] | None:
        if not isinstance(message, dict):
            return self._error(None, -32600, "Invalid Request")
        method = message.get("method")
        msg_id = message.get("id")
        is_notification = "id" not in message

        if not isinstance(method, str):
            return None if is_notification else self._error(msg_id, -32600, "Invalid Request")

        # 通知（notifications/initialized、notifications/cancelled 等）没有响应
        if is_notification:
            return None

        params = message.get("params") or {}
        if not isinstance(params, dict):
            return self._error(msg_id, -32602, "Invalid params")

        if method == "initialize":
            protocol = params.get("protocolVersion") or "2024-11-05"
            return self._result(
                msg_id,
                {
                    "protocolVersion": protocol,
                    "capabilities": {"tools": {"listChanged": False}},
                    "serverInfo": {"name": self.name, "version": self.version},
                    "instructions": (
                        "这是一个只读 SQLite 数据库。先用 list_tables 和 describe_table 了解结构，"
                        "再用 run_query 执行单条 SELECT；被拒绝的表、列或写操作会返回带错误码的说明。"
                    ),
                },
            )
        if method == "ping":
            return self._result(msg_id, {})
        if method == "tools/list":
            return self._result(msg_id, {"tools": TOOLS})
        if method == "tools/call":
            return self._result(msg_id, self._call_tool(params))
        return self._error(msg_id, -32601, f"Method not found: {method}")

    # ------------------------------------------------------------------ 收发
    @staticmethod
    def _write(stream: TextIO, payload: Any) -> None:
        stream.write(json.dumps(payload, ensure_ascii=False) + "\n")
        stream.flush()

    def serve(self, stdin: TextIO | None = None, stdout: TextIO | None = None) -> None:
        stdin = stdin if stdin is not None else sys.stdin
        stdout = stdout if stdout is not None else sys.stdout
        for raw in stdin:
            line = raw.strip()
            if not line:
                continue
            try:
                message = json.loads(line)
            except json.JSONDecodeError:
                self._write(stdout, self._error(None, -32700, "Parse error"))
                continue
            if isinstance(message, list):
                responses = [r for r in (self.handle(m) for m in message) if r is not None]
                if responses:
                    self._write(stdout, responses)
                continue
            response = self.handle(message)
            if response is not None:
                self._write(stdout, response)
