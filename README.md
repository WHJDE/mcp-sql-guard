# mcp-sql-guard

[![tests](https://github.com/WHJDE/mcp-sql-guard/actions/workflows/ci.yml/badge.svg)](https://github.com/WHJDE/mcp-sql-guard/actions/workflows/ci.yml)
[![python](https://img.shields.io/badge/python-3.10%2B-3776ab)](https://www.python.org/)
[![MCP](https://img.shields.io/badge/MCP-stdio%20%C2%B7%20JSON--RPC%202.0-6b4fbb)](https://modelcontextprotocol.io/)
[![license](https://img.shields.io/badge/license-MIT-green)](LICENSE)

**给 AI Agent 用的只读 SQLite MCP 服务**：让 Claude Desktop / Cursor / Cline / 自研 Agent 直接查你的数据库，同时用五层护栏保证它**只能读、读不到敏感列、不会被一条 SQL 拖垮、每次操作都有审计**。

零第三方依赖（纯 Python 标准库），`pip install` 都不需要，配置好 `command` 就能接进任何支持 MCP 的客户端。

> **English summary**: A read-only SQLite MCP server for AI agents. Five defence layers — read-only connection, SQL pre-check, `sqlite3` authorizer, sensitive-column denylist, timeout/rate-limit/audit — all standard library, speaking JSON-RPC 2.0 over stdio (`initialize`, `tools/list`, `tools/call`), 55 tests.

## 为什么需要它

让 AI 查数据库，最常见的翻车方式不是“查不到”，而是：

- 它生成的 SQL **带写操作**（`UPDATE` / `DROP` / `ATTACH`），或者一条 `SELECT` 里塞了多条语句；
- 它 `SELECT *` 把 `password_hash`、`phone`、`id_card` 全捞进模型上下文；
- 它写出递归 CTE 或笛卡尔积，把库拖死；
- 被拒绝、被限流之后，你**不知道它到底试过什么**。

mcp-sql-guard 把这些问题逐条堵死，而且每层都能单独验证（见测试）。

## 五层护栏

| 层 | 机制 | 拦什么 |
|---|---|---|
| 1 | URI `?mode=ro` 只读连接 | 连接本身无法写库，即使前面几层全失效 |
| 2 | SQL 预检 | 必须单条语句、必须以 `SELECT` / `WITH` 开头（去注释后再判） |
| 3 | `sqlite3` 授权回调（authorizer） | 在 SQLite 编译层按动作放行：只允许 SELECT / 递归 CTE / 白名单函数 / 白名单表的列读取；INSERT、UPDATE、DELETE、CREATE、DROP、ALTER、ATTACH、PRAGMA、事务一律 `SQLITE_DENY`；`load_extension` 等危险函数也拒绝 |
| 4 | 列黑名单 | `password*`、`*_hash`、`*secret*`、`*token*`、`phone*`、`id_card` 等命中即报错（`access to users.phone is prohibited`），**不会静默返回 NULL**；`describe_table` 只列出列名并标注 `hidden_columns` |
| 5 | 资源与审计 | 超出 `max_rows` 截断并标记 `truncated`；超时用 progress handler 强制中断；每分钟调用次数限流；成功与失败都写 JSONL 审计日志 |

> 实测中被拒的查询：`SELECT * FROM users`（含敏感列）、`SELECT name FROM users WHERE phone='…'`、`WITH x AS (SELECT 1) DELETE FROM orders`、`SELECT 1; DROP TABLE users`、`ATTACH`、`PRAGMA table_info(users)`、`SELECT name FROM sqlite_master` —— 全部返回带错误码的拒绝说明，且数据库内容未被改动。

## 快速开始

```bash
# 1) 生成演示数据库（users 8 行、orders 40 行，含 phone / password_hash 敏感列）
python examples/init_demo.py

# 2) 直接跑起来（stdio 上的 MCP 服务，监听标准输入输出）
python -m sqlguard --db examples/demo.db --audit audit.jsonl
```

### 接入 MCP 客户端

**Claude Desktop**（`claude_desktop_config.json`）、**Cursor**（`mcp.json`）或任何支持 stdio MCP 的客户端，填入：

```json
{
  "mcpServers": {
    "sql-guard": {
      "command": "python",
      "args": [
        "-m", "sqlguard",
        "--db", "C:/Users/you/project/demo.db",
        "--audit", "C:/Users/you/project/audit.jsonl",
        "--max-rows", "100",
        "--timeout", "3",
        "--rate-limit", "60"
      ]
    }
  }
}
```

> 如果 `python` 不在客户端进程的 PATH 里，把 `command` 换成 python 解释器的绝对路径；`cwd` 不是本项目目录时，`-m sqlguard` 需要设置 `PYTHONPATH` 指向本项目根目录，或改用 `"command": "python", "args": ["C:/path/to/mcp-sql-guard/run_mcp.py", ...]`（见仓库根目录 `run_mcp.py`）。

接入后 Agent 会看到三个工具：

| 工具 | 作用 | 返回 |
|---|---|---|
| `list_tables` | 列出允许查询的表 | `{"tables": ["orders","users"], "count": 2}` |
| `describe_table(table)` | 查看列名/类型/主键；敏感列只出现在 `hidden_columns` | `{"table":"users","columns":[...],"hidden_columns":["phone","password_hash"]}` |
| `run_query(sql)` | 执行单条只读查询 | `{"columns":[...],"rows":[{...}],"row_count":n,"truncated":false,"elapsed_ms":0.5}` |

被拒绝时返回 `isError: true` 与 `[错误码] 说明`，例如 `[query_rejected] 查询被数据库拒绝：access to users.phone is prohibited`、`[not_select] 只允许 SELECT 或 WITH 开头的只读查询`、`[rate_limited] 超过速率限制…`、`[query_timeout] 查询超过 3.0 秒被中止`。

### 用 JSON-RPC 手动验证

```bash
printf '%s\n' \
'{"jsonrpc":"2.0","id":1,"method":"initialize","params":{"protocolVersion":"2025-06-18","capabilities":{},"clientInfo":{"name":"cli","version":"1"}}}' \
'{"jsonrpc":"2.0","method":"notifications/initialized"}' \
'{"jsonrpc":"2.0","id":2,"method":"tools/call","params":{"name":"run_query","arguments":{"sql":"SELECT status, COUNT(*) AS cnt, ROUND(SUM(amount),2) AS total FROM orders GROUP BY status ORDER BY total DESC"}}}' \
'{"jsonrpc":"2.0","id":3,"method":"tools/call","params":{"name":"run_query","arguments":{"sql":"SELECT name, phone FROM users LIMIT 3"}}}' \
| python -m sqlguard --db examples/demo.db --audit audit.jsonl
```

第 2 条返回各状态订单数与金额合计；第 3 条返回 `isError: true`，原因是 `phone` 在敏感列黑名单里。

## 配置

命令行参数都有同名环境变量，便于在容器/托管环境里配置：

| 参数 | 环境变量 | 默认 | 说明 |
|---|---|---|---|
| `--db` | `SQLGUARD_DB` | 必填 | SQLite 文件路径（不存在会直接报错退出） |
| `--allowed-tables` | `SQLGUARD_ALLOWED_TABLES` | 全部用户表 | 逗号分隔的白名单，如 `orders,users` |
| `--deny-columns` | `SQLGUARD_DENY_COLUMNS` | 见下 | 额外屏蔽的列通配符，与默认黑名单合并去重 |
| `--max-rows` | `SQLGUARD_MAX_ROWS` | `100` | 单次查询最多返回行数 |
| `--timeout` | `SQLGUARD_TIMEOUT` | `3` | 单条查询超时秒数 |
| `--rate-limit` | `SQLGUARD_RATE_LIMIT` | `60` | 每分钟最多工具调用次数，`0` 不限 |
| `--audit` | `SQLGUARD_AUDIT` | 不记录 | 审计日志 JSONL 路径 |
| `--print-config` | — | — | 打印生效配置后退出（调试用） |

默认列黑名单：`password*`、`*password*`、`*_hash`、`*secret*`、`*token*`、`salt`、`id_card`、`id_number`、`bank_card`、`phone*`（`fnmatch` 通配符，忽略大小写）。

审计日志每行一条 JSON：

```json
{"ts":"2026-12-18T06:27:52+00:00","tool":"run_query","ok":false,"args":{"sql":"DELETE FROM orders"},"elapsed_ms":0.03,"error":"not_select: 只允许 SELECT 或 WITH 开头的只读查询"}
```

## 测试

```bash
pip install -r requirements-dev.txt
pytest -q
# 55 passed
```

测试覆盖：只读/写操作/多语句/注释/`sqlite_master`/`PRAGMA`/`ATTACH` 的拒绝，敏感列在 SELECT、WHERE、`SELECT *`、`describe_table` 中的表现，白名单模式与 CTE，行数截断与 `truncated` 标记，超时中断且连接可恢复，限流，审计日志内容，MCP 协议（initialize / 通知无响应 / tools/list / tools/call / 错误码 / 批量 / 解析错误），CLI 参数与真实子进程 stdio 端到端。

## 设计说明与已知边界

- **为什么用 authorizer 而不是正则拦 SQL**：正则永远堵不完（注释、大小写、`WITH … DELETE`、子查询、CTE 别名）；authorizer 是 SQLite 编译层回调，按“动作 + 表 + 列”裁决，绕不过去。SQL 预检只是第一道快速失败与友好报错。
- **`allowed_tables` 与 CTE**：开启表白名单时，`WITH` 定义的 CTE 名会被自动识别并放行（CTE 内的真实表读取仍受白名单约束）。
- **敏感列策略是“拒绝”而非“置空”**：让 Agent 知道这条路走不通，比悄悄返回 `NULL` 更不容易产生错误结论；代价是 `SELECT *` 在有敏感列的表上不可用，需显式列出所需列（`describe_table` 会告诉它有哪些列）。
- **只支持 SQLite**：其他数据库可复用同样的分层思路（连接只读 + 数据库授权 + 列黑名单 + 资源限制 + 审计）；
- 审计日志只追加、不轮转，长期运行请配合日志切割。

## 目录结构

```
sqlguard/
  config.py   GuardConfig 护栏配置
  guard.py    GuardedDB：只读连接、authorizer、限流、超时、审计
  mcp.py      MCPServer：JSON-RPC 2.0 stdio 协议与三个工具定义
  __main__.py 命令行入口
examples/init_demo.py  生成演示数据库 demo.db
run_mcp.py             供 MCP 客户端直接以绝对路径启动的入口
tests/                 55 个 pytest 用例
```

## License

MIT
