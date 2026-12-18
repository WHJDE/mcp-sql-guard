import io
import json
import subprocess
import sys

from sqlguard.mcp import MCPServer


def _req(method, params=None, msg_id=1):
    message = {"jsonrpc": "2.0", "id": msg_id, "method": method}
    if params is not None:
        message["params"] = params
    return message


def _server(make_db):
    return MCPServer(make_db())


def test_initialize_echoes_protocol_and_advertises_tools(make_db):
    server = _server(make_db)
    resp = server.handle(
        _req(
            "initialize",
            {"protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": "pytest", "version": "1"}},
        )
    )
    assert resp["jsonrpc"] == "2.0" and resp["id"] == 1
    result = resp["result"]
    assert result["protocolVersion"] == "2025-06-18"
    assert result["serverInfo"]["name"] == "mcp-sql-guard"
    assert "tools" in result["capabilities"]
    assert "instructions" in result


def test_initialize_without_protocol_version_uses_default(make_db):
    resp = _server(make_db).handle(_req("initialize", {}))
    assert resp["result"]["protocolVersion"] == "2024-11-05"


def test_notifications_get_no_response(make_db):
    server = _server(make_db)
    assert server.handle({"jsonrpc": "2.0", "method": "notifications/initialized"}) is None
    assert server.handle({"jsonrpc": "2.0", "method": "notifications/cancelled", "params": {}}) is None


def test_ping_and_tools_list(make_db):
    server = _server(make_db)
    assert server.handle(_req("ping", msg_id=7))["result"] == {}
    tools = server.handle(_req("tools/list"))["result"]["tools"]
    assert [t["name"] for t in tools] == ["list_tables", "describe_table", "run_query"]
    by_name = {t["name"]: t for t in tools}
    assert by_name["describe_table"]["inputSchema"]["required"] == ["table"]
    assert by_name["run_query"]["inputSchema"]["required"] == ["sql"]
    assert by_name["list_tables"]["inputSchema"]["properties"] == {}


def test_tools_call_list_tables(make_db):
    server = _server(make_db)
    resp = server.handle(_req("tools/call", {"name": "list_tables", "arguments": {}}))
    result = resp["result"]
    assert result["isError"] is False
    payload = json.loads(result["content"][0]["text"])
    assert payload == {"tables": ["orders", "users"], "count": 2}


def test_tools_call_describe_table(make_db):
    server = _server(make_db)
    resp = server.handle(_req("tools/call", {"name": "describe_table", "arguments": {"table": "users"}}))
    payload = json.loads(resp["result"]["content"][0]["text"])
    assert payload["hidden_columns"] == ["phone", "password_hash"]
    assert [c["name"] for c in payload["columns"]] == ["id", "name", "city"]


def test_tools_call_describe_table_missing_argument(make_db):
    server = _server(make_db)
    resp = server.handle(_req("tools/call", {"name": "describe_table", "arguments": {}}))
    assert resp["result"]["isError"] is True
    assert "[invalid_table]" in resp["result"]["content"][0]["text"]


def test_tools_call_run_query_success(make_db):
    server = _server(make_db)
    resp = server.handle(
        _req("tools/call", {"name": "run_query", "arguments": {"sql": "SELECT city FROM users WHERE id = 1"}})
    )
    result = resp["result"]
    assert result["isError"] is False
    payload = json.loads(result["content"][0]["text"])
    assert payload["rows"] == [{"city": "杭州"}]
    assert payload["row_count"] == 1 and payload["truncated"] is False


def test_tools_call_run_query_denied_column_returns_is_error(make_db):
    server = _server(make_db)
    resp = server.handle(
        _req("tools/call", {"name": "run_query", "arguments": {"sql": "SELECT phone FROM users"}})
    )
    result = resp["result"]
    assert result["isError"] is True
    assert "[query_rejected]" in result["content"][0]["text"]


def test_tools_call_run_query_write_returns_not_select(make_db):
    server = _server(make_db)
    resp = server.handle(
        _req("tools/call", {"name": "run_query", "arguments": {"sql": "DROP TABLE users"}})
    )
    assert resp["result"]["isError"] is True
    assert "[not_select]" in resp["result"]["content"][0]["text"]


def test_tools_call_unknown_tool_and_unknown_method(make_db):
    server = _server(make_db)
    unknown_tool = server.handle(_req("tools/call", {"name": "delete_everything", "arguments": {}}))
    assert unknown_tool["result"]["isError"] is True
    assert "未知工具" in unknown_tool["result"]["content"][0]["text"]

    unknown_method = server.handle(_req("resources/list", msg_id=9))
    assert unknown_method["error"]["code"] == -32601


def test_invalid_request_and_bad_params(make_db):
    server = _server(make_db)
    assert server.handle("not a dict")["error"]["code"] == -32600
    assert server.handle({"jsonrpc": "2.0", "id": 3})["error"]["code"] == -32600
    assert server.handle({"jsonrpc": "2.0", "id": 4, "method": "tools/call", "params": "oops"})["error"]["code"] == -32602
    bad_args = server.handle(_req("tools/call", {"name": "run_query", "arguments": ["SELECT 1"]}))
    assert bad_args["result"]["isError"] is True


def test_serve_stdio_roundtrip(make_db):
    server = _server(make_db)
    lines = [
        "",
        "not json at all",
        json.dumps(_req("initialize", {"protocolVersion": "2025-06-18"}, msg_id=1)),
        json.dumps({"jsonrpc": "2.0", "method": "notifications/initialized"}),
        json.dumps(_req("tools/call", {"name": "run_query", "arguments": {"sql": "SELECT COUNT(*) AS n FROM orders"}}, msg_id=2)),
        json.dumps(_req("no/such/method", msg_id=3)),
        json.dumps([_req("ping", msg_id=4)]),
    ]
    out = io.StringIO()
    server.serve(io.StringIO("\n".join(lines) + "\n"), out)
    responses = [json.loads(line) for line in out.getvalue().splitlines()]
    # 空行与通知没有响应：共 5 条（parse error + initialize + tools/call + method not found + 批量）
    assert len(responses) == 5
    assert responses[0]["error"]["code"] == -32700 and responses[0]["id"] is None
    assert responses[1]["id"] == 1 and "serverInfo" in responses[1]["result"]
    payload = json.loads(responses[2]["result"]["content"][0]["text"])
    assert payload["rows"] == [{"n": 25}]
    assert responses[3]["error"]["code"] == -32601
    assert isinstance(responses[4], list) and responses[4][0]["id"] == 4


def test_cli_print_config(tmp_path, capsys):
    from sqlguard.__main__ import main

    db = tmp_path / "x.db"
    db.write_bytes(b"")
    code = main(
        [
            "--db",
            str(db),
            "--allowed-tables",
            "orders, users",
            "--deny-columns",
            "email,phone",
            "--print-config",
        ]
    )
    assert code == 0
    printed = json.loads(capsys.readouterr().out)
    assert printed["allowed_tables"] == ["orders", "users"]
    assert "email" in printed["denied_columns"] and "phone" in printed["denied_columns"]
    assert printed["denied_columns"].count("phone") == 1  # 与默认黑名单去重合并


def test_cli_requires_db(capsys):
    from sqlguard.__main__ import main

    assert main([]) == 2
    assert "--db" in capsys.readouterr().err


def test_cli_missing_db_file_returns_error(tmp_path, capsys):
    from sqlguard.__main__ import main

    assert main(["--db", str(tmp_path / "nope.db")]) == 1
    assert "db_not_found" in capsys.readouterr().err


def test_cli_subprocess_stdio_end_to_end(db_path, tmp_path):
    audit = tmp_path / "audit.jsonl"
    requests = "\n".join(
        [
            json.dumps(_req("initialize", {"protocolVersion": "2025-06-18"}, msg_id=1)),
            json.dumps({"jsonrpc": "2.0", "method": "notifications/initialized"}),
            json.dumps(_req("tools/list", msg_id=2)),
            json.dumps(
                _req("tools/call", {"name": "run_query", "arguments": {"sql": "SELECT name, city FROM users LIMIT 2"}}, msg_id=3)
            ),
            json.dumps(
                _req("tools/call", {"name": "run_query", "arguments": {"sql": "SELECT password_hash FROM users"}}, msg_id=4)
            ),
        ]
    ) + "\n"
    proc = subprocess.run(
        [sys.executable, "-m", "sqlguard", "--db", db_path, "--audit", str(audit), "--rate-limit", "0"],
        input=requests,
        capture_output=True,
        text=True,
        encoding="utf-8",
        cwd=str(__import__("pathlib").Path(__file__).resolve().parent.parent),
        timeout=30,
    )
    assert proc.returncode == 0, proc.stderr
    responses = [json.loads(line) for line in proc.stdout.splitlines() if line.strip()]
    assert len(responses) == 4
    assert responses[0]["id"] == 1
    assert len(responses[1]["result"]["tools"]) == 3
    ok = json.loads(responses[2]["result"]["content"][0]["text"])
    assert ok["row_count"] == 2 and ok["rows"][0]["name"] == "张伟"
    assert responses[3]["result"]["isError"] is True
    audit_lines = [json.loads(line) for line in audit.read_text(encoding="utf-8").splitlines()]
    assert len(audit_lines) == 2 and audit_lines[1]["ok"] is False
