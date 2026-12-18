import sqlite3
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from sqlguard.config import GuardConfig  # noqa: E402
from sqlguard.guard import GuardedDB  # noqa: E402

USERS = [
    (1, "张伟", "13812345678", "pbkdf2$sha256$10000$ab12$9f0c", "杭州"),
    (2, "李娜", "13998765432", "pbkdf2$sha256$10000$cd34$4a81", "上海"),
    (3, "王芳", "15011112222", "pbkdf2$sha256$10000$ef56$7b22", "南京"),
    (4, "刘洋", "18600001111", "pbkdf2$sha256$10000$gh78$1c9d", "广州"),
    (5, "陈晨", "17700002222", "pbkdf2$sha256$10000$ij90$5e3f", "成都"),
    (6, "赵敏", "15855556666", "pbkdf2$sha256$10000$kl12$8d64", "北京"),
    (7, "孙磊", "13344445555", "pbkdf2$sha256$10000$mn34$2a17", "西安"),
    (8, "周婷", "13633334444", "pbkdf2$sha256$10000$op56$6f0b", "武汉"),
]
PRODUCTS = ["无线耳机", "机械键盘", "升降桌", "显示器支架", "降噪耳机"]
STATUS = ["paid", "paid", "shipped", "refunded", "pending"]


@pytest.fixture()
def db_path(tmp_path):
    path = tmp_path / "demo.db"
    conn = sqlite3.connect(path)
    conn.executescript(
        """
        CREATE TABLE users (
            id INTEGER PRIMARY KEY,
            name TEXT NOT NULL,
            phone TEXT NOT NULL,
            password_hash TEXT NOT NULL,
            city TEXT
        );
        CREATE TABLE orders (
            id INTEGER PRIMARY KEY,
            user_id INTEGER NOT NULL,
            product TEXT NOT NULL,
            amount REAL NOT NULL,
            status TEXT NOT NULL
        );
        """
    )
    conn.executemany("INSERT INTO users VALUES (?,?,?,?,?)", USERS)
    conn.executemany(
        "INSERT INTO orders VALUES (?,?,?,?,?)",
        [
            (i, (i - 1) % 8 + 1, PRODUCTS[i % 5], round(100 + i * 37.5, 2), STATUS[i % 5])
            for i in range(1, 26)
        ],
    )
    conn.commit()
    conn.close()
    return str(path)


@pytest.fixture()
def make_db(db_path):
    """按需构造 GuardedDB，默认关闭限流与审计，测试里按需覆盖。"""

    def _make(**overrides):
        overrides.setdefault("rate_limit_per_min", 0)
        overrides.setdefault("audit_path", None)
        return GuardedDB(GuardConfig(db_path=db_path, **overrides))

    return _make


@pytest.fixture()
def guarded(make_db):
    db = make_db()
    yield db
    db.close()
