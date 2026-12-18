"""命令行入口：在 stdio 上启动 MCP 服务。

    python -m sqlguard --db examples/demo.db --audit audit.jsonl
"""

from __future__ import annotations

import argparse
import os
import sys

from . import __version__
from .config import DEFAULT_DENIED_COLUMNS, GuardConfig
from .guard import GuardError, GuardedDB
from .mcp import MCPServer


def _split(value: str) -> tuple[str, ...]:
    return tuple(item.strip() for item in value.split(",") if item.strip())


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="sqlguard", description="只读 SQLite MCP 服务（stdio）：让 AI Agent 安全地查你的数据库"
    )
    parser.add_argument("--db", default=os.environ.get("SQLGUARD_DB", ""), help="SQLite 数据库文件路径")
    parser.add_argument(
        "--allowed-tables",
        default=os.environ.get("SQLGUARD_ALLOWED_TABLES", ""),
        help="逗号分隔的表名白名单；缺省允许所有用户表",
    )
    parser.add_argument(
        "--deny-columns",
        default=os.environ.get("SQLGUARD_DENY_COLUMNS", ""),
        help="额外屏蔽的列名通配符（逗号分隔），会与默认黑名单合并",
    )
    parser.add_argument(
        "--max-rows", type=int, default=int(os.environ.get("SQLGUARD_MAX_ROWS", "100")), help="单次查询最多返回行数"
    )
    parser.add_argument(
        "--timeout", type=float, default=float(os.environ.get("SQLGUARD_TIMEOUT", "3")), help="单条查询超时秒数"
    )
    parser.add_argument(
        "--rate-limit",
        type=int,
        default=int(os.environ.get("SQLGUARD_RATE_LIMIT", "60")),
        help="每分钟最多工具调用次数，0 表示不限",
    )
    parser.add_argument(
        "--audit", default=os.environ.get("SQLGUARD_AUDIT", ""), help="审计日志 JSONL 路径；缺省不记录"
    )
    parser.add_argument("--print-config", action="store_true", help="打印生效配置后退出（调试用）")
    parser.add_argument("--version", action="version", version=f"sqlguard {__version__}")
    return parser


def config_from_args(args: argparse.Namespace) -> GuardConfig:
    denied = tuple(DEFAULT_DENIED_COLUMNS) + tuple(c for c in _split(args.deny_columns) if c not in DEFAULT_DENIED_COLUMNS)
    allowed = _split(args.allowed_tables) or None
    return GuardConfig(
        db_path=args.db,
        allowed_tables=allowed,
        denied_columns=denied,
        max_rows=args.max_rows,
        query_timeout=args.timeout,
        rate_limit_per_min=args.rate_limit,
        audit_path=args.audit or None,
    )


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    if not args.db:
        print("错误：必须通过 --db 或环境变量 SQLGUARD_DB 指定 SQLite 数据库文件", file=sys.stderr)
        return 2

    config = config_from_args(args)
    if args.print_config:
        import json

        print(
            json.dumps(
                {
                    "db_path": config.db_path,
                    "allowed_tables": config.allowed_tables,
                    "denied_columns": config.denied_columns,
                    "max_rows": config.max_rows,
                    "query_timeout": config.query_timeout,
                    "rate_limit_per_min": config.rate_limit_per_min,
                    "audit_path": config.audit_path,
                },
                ensure_ascii=False,
                indent=2,
            )
        )
        return 0

    try:
        db = GuardedDB(config)
    except GuardError as exc:
        print(f"错误：[{exc.code}] {exc.message}", file=sys.stderr)
        return 1

    # MCP 协议要求 UTF-8；Windows 控制台默认 GBK，这里显式切一下
    for stream in (sys.stdin, sys.stdout):
        if hasattr(stream, "reconfigure"):
            try:
                stream.reconfigure(encoding="utf-8")
            except Exception:  # pragma: no cover - 非标准流时忽略
                pass

    try:
        MCPServer(db).serve()
    except KeyboardInterrupt:  # pragma: no cover
        pass
    finally:
        db.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
