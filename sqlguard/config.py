"""护栏配置。"""

from __future__ import annotations

from dataclasses import dataclass, field

# 默认屏蔽的敏感列（fnmatch 通配符，忽略大小写）：列在被读取时会被数据库直接拒绝
DEFAULT_DENIED_COLUMNS: tuple[str, ...] = (
    "password*",
    "*password*",
    "*_hash",
    "*secret*",
    "*token*",
    "salt",
    "id_card",
    "id_number",
    "bank_card",
    "phone*",
)


@dataclass
class GuardConfig:
    """GuardConfig 描述一个只读数据库连接的全部限制。

    - allowed_tables: None 表示允许全部用户表；否则只有名单内的表可读/可查结构；
    - denied_columns: 命中通配符的列，SELECT 时会被拒绝（不会静默返回 NULL）；
    - max_rows: 单次查询最多返回的行数，超出截断并标记 truncated；
    - query_timeout: 单条查询最多执行秒数，超时强制中断；
    - rate_limit_per_min: 每分钟最多工具调用次数，<=0 表示不限；
    - audit_path: 审计日志 JSONL 路径，None 表示不记录。
    """

    db_path: str
    allowed_tables: tuple[str, ...] | None = None
    denied_columns: tuple[str, ...] = field(default_factory=lambda: DEFAULT_DENIED_COLUMNS)
    max_rows: int = 100
    query_timeout: float = 3.0
    rate_limit_per_min: int = 60
    audit_path: str | None = None
