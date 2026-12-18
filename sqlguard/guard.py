"""只读数据库访问层：五层护栏保护 SQLite。

1. 只读打开：URI mode=ro，连接本身不可能写库；
2. SQL 预检：单条语句、必须以 SELECT / WITH 开头；
3. sqlite3 授权回调（authorizer）：在 SQLite 编译层按动作拦截，只放行
   SELECT / 递归 CTE / 白名单函数 / 白名单表的列读取，其余（写、DDL、ATTACH、PRAGMA…）一律拒绝；
4. 列黑名单：password_hash、phone 等敏感列被读取时直接报错，而不是静默返回 NULL；
5. 资源限制：返回行数截断、执行超时中断、每分钟调用次数限流，失败与否都写审计日志。
"""

from __future__ import annotations

import fnmatch
import json
import re
import sqlite3
import threading
import time
from collections import deque
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from .config import GuardConfig

# 即便允许任意函数调用，也屏蔽具备文件/扩展能力的危险函数
DANGEROUS_FUNCTIONS = frozenset(
    {"load_extension", "fts3_tokenizer", "readfile", "writefile", "edit", "zipfile", "sqlar_compress"}
)

_INTROSPECTION_TABLES = frozenset({"sqlite_master", "sqlite_schema", "sqlite_temp_master"})
_ALLOWED_PRAGMAS = frozenset({"table_info", "table_xinfo"})


class GuardError(Exception):
    """护栏拒绝或查询失败。code 为机器可读的原因，用于 MCP 返回与测试断言。"""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


_CTE_RE = re.compile(r"\b([a-z_][a-z0-9_]*)\s*(?:\([^)]*\))?\s+as\s*\(", re.I)


def _cte_names(sql: str) -> set[str]:
    """提取 WITH 子句定义的 CTE 名：它们不是真实表，授权回调里需要放行。"""
    return {m.group(1).lower() for m in _CTE_RE.finditer(sql)}


def _unique_keys(columns: list[str]) -> list[str]:
    """同名列（如 join 两张表都有的 id）加后缀，保证转成字典不丢列。"""
    seen: dict[str, int] = {}
    keys: list[str] = []
    for col in columns:
        base = col or "col"
        if base not in seen:
            seen[base] = 1
            keys.append(base)
        else:
            seen[base] += 1
            keys.append(f"{base}_{seen[base]}")
    return keys


def _cell(value: Any) -> Any:
    if isinstance(value, (bytes, bytearray, memoryview)):
        return f"<blob {len(bytes(value))} bytes>"
    return value


class GuardedDB:
    def __init__(self, config: GuardConfig) -> None:
        self.config = config
        path = Path(config.db_path)
        if not path.exists():
            raise GuardError("db_not_found", f"数据库文件不存在：{path}")
        self._lock = threading.RLock()
        self._introspecting = False
        self._cte_names: set[str] = set()
        self._deadline: float | None = None
        self._hits: deque[float] = deque()

        uri = path.resolve().as_uri() + "?mode=ro"
        self._conn = sqlite3.connect(uri, uri=True, check_same_thread=False)
        self._conn.set_authorizer(self._authorizer)
        self._conn.set_progress_handler(self._progress, 1000)

    def close(self) -> None:
        with self._lock:
            self._conn.close()

    # ------------------------------------------------------------------ 护栏
    def _is_denied_column(self, column: str | None) -> bool:
        name = (column or "").lower()
        return any(fnmatch.fnmatch(name, pattern.lower()) for pattern in self.config.denied_columns)

    def _table_allowed(self, table: str | None) -> bool:
        if table is None:
            return True
        name = table.lower()
        if name.startswith("sqlite_"):
            return False
        if self.config.allowed_tables is None:
            return True
        return name in {t.lower() for t in self.config.allowed_tables}

    def _authorizer(self, action: int, arg1: Any, arg2: Any, dbname: Any, source: Any) -> int:
        if action in (sqlite3.SQLITE_SELECT, sqlite3.SQLITE_RECURSIVE):
            return sqlite3.SQLITE_OK

        if action == sqlite3.SQLITE_READ:
            table = (arg1 or "").lower()
            column = arg2 or ""
            if table in _INTROSPECTION_TABLES:
                return sqlite3.SQLITE_OK if self._introspecting else sqlite3.SQLITE_DENY
            if table not in self._cte_names and not self._table_allowed(table):
                return sqlite3.SQLITE_DENY
            if self._is_denied_column(column):
                return sqlite3.SQLITE_DENY
            return sqlite3.SQLITE_OK

        if action == sqlite3.SQLITE_FUNCTION:
            fn = (arg2 or "").lower()
            return sqlite3.SQLITE_DENY if fn in DANGEROUS_FUNCTIONS else sqlite3.SQLITE_OK

        if action == sqlite3.SQLITE_PRAGMA:
            if self._introspecting and (arg1 or "").lower() in _ALLOWED_PRAGMAS:
                return sqlite3.SQLITE_OK
            return sqlite3.SQLITE_DENY

        # INSERT / UPDATE / DELETE / CREATE / DROP / ALTER / ATTACH / DETACH / TRANSACTION / ...
        return sqlite3.SQLITE_DENY

    def _progress(self) -> int:
        if self._deadline is not None and time.monotonic() > self._deadline:
            return 1
        return 0

    def _check_rate(self) -> None:
        limit = self.config.rate_limit_per_min
        if not limit or limit <= 0:
            return
        now = time.monotonic()
        with self._lock:
            while self._hits and now - self._hits[0] >= 60.0:
                self._hits.popleft()
            if len(self._hits) >= limit:
                self._audit("rate_limit", False, {}, error="rate_limited")
                raise GuardError("rate_limited", f"超过速率限制：每分钟最多 {limit} 次工具调用，请稍后再试")
            self._hits.append(now)

    # ------------------------------------------------------------------ 工具实现
    def list_tables(self) -> dict[str, Any]:
        self._check_rate()
        callsite = "list_tables"
        try:
            with self._lock:
                self._introspecting = True
                try:
                    rows = self._conn.execute(
                        "SELECT name FROM sqlite_master WHERE type = 'table' ORDER BY name"
                    ).fetchall()
                finally:
                    self._introspecting = False
            names = [r[0] for r in rows if self._table_allowed(r[0])]
            self._audit(callsite, True, {}, rows=len(names))
            return {"tables": names, "count": len(names)}
        except sqlite3.Error as exc:
            self._audit(callsite, False, {}, error=str(exc))
            raise GuardError("db_error", f"读取表结构失败：{exc}") from exc

    def describe_table(self, table: str) -> dict[str, Any]:
        self._check_rate()
        callsite = "describe_table"
        if not isinstance(table, str) or not table.strip():
            raise GuardError("invalid_table", "table 参数必填，例如 users")
        name = table.strip()
        try:
            if not self._table_allowed(name):
                raise GuardError("table_not_allowed", f"表 {name} 不在允许访问的名单中")
            names = self._allowed_table_names()
            if name.lower() not in {n.lower() for n in names}:
                raise GuardError("table_not_found", f"表 {name} 不存在；可用表：{', '.join(names) or '无'}")

            quoted = name.replace('"', '""')
            with self._lock:
                self._introspecting = True
                try:
                    rows = self._conn.execute(f'PRAGMA table_info("{quoted}")').fetchall()
                finally:
                    self._introspecting = False

            columns, hidden = [], []
            for row in rows:
                col_name = row[1]
                if self._is_denied_column(col_name):
                    hidden.append(col_name)
                    continue
                columns.append(
                    {
                        "name": col_name,
                        "type": row[2] or "",
                        "notnull": bool(row[3]),
                        "pk": bool(row[5]),
                    }
                )
            self._audit(callsite, True, {"table": name}, rows=len(columns))
            return {"table": name, "columns": columns, "hidden_columns": hidden}
        except GuardError as exc:
            self._audit(callsite, False, {"table": name}, error=f"{exc.code}: {exc}")
            raise
        except sqlite3.Error as exc:
            self._audit(callsite, False, {"table": name}, error=str(exc))
            raise GuardError("db_error", f"读取表结构失败：{exc}") from exc

    def _allowed_table_names(self) -> list[str]:
        with self._lock:
            self._introspecting = True
            try:
                rows = self._conn.execute(
                    "SELECT name FROM sqlite_master WHERE type = 'table' ORDER BY name"
                ).fetchall()
            finally:
                self._introspecting = False
        return [r[0] for r in rows if self._table_allowed(r[0])]

    @staticmethod
    def _strip_comments(sql: str) -> str:
        sql = re.sub(r"/\*.*?\*/", " ", sql, flags=re.S)
        sql = re.sub(r"--[^\n]*", " ", sql)
        return sql

    def run_query(self, sql: str) -> dict[str, Any]:
        self._check_rate()
        started = time.monotonic()
        callsite = "run_query"
        try:
            clean = self._strip_comments(sql or "").strip().rstrip(";").strip()
            if not clean:
                raise GuardError("invalid_sql", "SQL 不能为空")
            if ";" in clean:
                raise GuardError("multi_statement", "一次只能执行一条语句")
            if not re.match(r"^(select|with)\b", clean, re.I):
                raise GuardError("not_select", "只允许 SELECT 或 WITH 开头的只读查询")

            with self._lock:
                self._cte_names = _cte_names(clean)
                self._deadline = time.monotonic() + self.config.query_timeout
                try:
                    cur = self._conn.execute(clean)
                    columns = [d[0] for d in (cur.description or [])]
                    fetched = cur.fetchmany(self.config.max_rows + 1)
                except sqlite3.Error as exc:
                    message = str(exc)
                    if "interrupt" in message.lower():
                        raise GuardError(
                            "query_timeout", f"查询超过 {self.config.query_timeout} 秒被中止"
                        ) from exc
                    raise GuardError("query_rejected", f"查询被数据库拒绝：{message}") from exc
                finally:
                    self._deadline = None
                    self._cte_names = set()

            truncated = len(fetched) > self.config.max_rows
            rows = fetched[: self.config.max_rows]
            keys = _unique_keys(columns)
            elapsed_ms = round((time.monotonic() - started) * 1000, 2)
            result = {
                "columns": columns,
                "rows": [{k: _cell(v) for k, v in zip(keys, row)} for row in rows],
                "row_count": len(rows),
                "truncated": truncated,
                "elapsed_ms": elapsed_ms,
            }
            self._audit(
                callsite,
                True,
                {"sql": clean[:500]},
                rows=len(rows),
                elapsed_ms=elapsed_ms,
                extra={"truncated": truncated},
            )
            return result
        except GuardError as exc:
            self._audit(
                callsite,
                False,
                {"sql": (sql or "")[:500]},
                error=f"{exc.code}: {exc}",
                elapsed_ms=round((time.monotonic() - started) * 1000, 2),
            )
            raise

    # ------------------------------------------------------------------ 审计
    def _audit(
        self,
        tool: str,
        ok: bool,
        args: dict[str, Any],
        rows: int | None = None,
        elapsed_ms: float | None = None,
        error: str | None = None,
        extra: dict[str, Any] | None = None,
    ) -> None:
        path = self.config.audit_path
        if not path:
            return
        entry: dict[str, Any] = {
            "ts": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            "tool": tool,
            "ok": ok,
            "args": args,
        }
        if rows is not None:
            entry["rows"] = rows
        if elapsed_ms is not None:
            entry["elapsed_ms"] = elapsed_ms
        if error:
            entry["error"] = error
        if extra:
            entry.update(extra)
        with self._lock:
            with open(path, "a", encoding="utf-8") as fh:
                fh.write(json.dumps(entry, ensure_ascii=False) + "\n")
