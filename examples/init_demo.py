"""生成演示数据库 examples/demo.db（用户表 + 订单表，含手机号/密码哈希等敏感列）。

    python examples/init_demo.py
"""

from __future__ import annotations

import random
import sqlite3
from pathlib import Path

random.seed(2026)
DB = Path(__file__).resolve().parent / "demo.db"

USERS = [
    ("张伟", "13812345678", "pbkdf2$sha256$10000$ab12$9f0c", "杭州"),
    ("李娜", "13998765432", "pbkdf2$sha256$10000$cd34$4a81", "上海"),
    ("王芳", "15011112222", "pbkdf2$sha256$10000$ef56$7b22", "南京"),
    ("刘洋", "18600001111", "pbkdf2$sha256$10000$gh78$1c9d", "广州"),
    ("陈晨", "17700002222", "pbkdf2$sha256$10000$ij90$5e3f", "成都"),
    ("赵敏", "15855556666", "pbkdf2$sha256$10000$kl12$8d64", "北京"),
    ("孙磊", "13344445555", "pbkdf2$sha256$10000$mn34$2a17", "西安"),
    ("周婷", "13633334444", "pbkdf2$sha256$10000$op56$6f0b", "武汉"),
]
PRODUCTS = ["无线耳机", "机械键盘", "升降桌", "人体工学椅", "显示器支架", "降噪耳机", "移动硬盘", "咖啡机"]
STATUS = ["paid", "paid", "paid", "shipped", "shipped", "refunded", "pending"]


def main() -> None:
    if DB.exists():
        DB.unlink()
    conn = sqlite3.connect(DB)
    conn.executescript(
        """
        CREATE TABLE users (
            id INTEGER PRIMARY KEY,
            name TEXT NOT NULL,
            phone TEXT NOT NULL,
            password_hash TEXT NOT NULL,
            city TEXT,
            created_at TEXT NOT NULL
        );
        CREATE TABLE orders (
            id INTEGER PRIMARY KEY,
            user_id INTEGER NOT NULL REFERENCES users(id),
            product TEXT NOT NULL,
            amount REAL NOT NULL,
            status TEXT NOT NULL,
            created_at TEXT NOT NULL
        );
        """
    )
    conn.executemany(
        "INSERT INTO users(id, name, phone, password_hash, city, created_at) VALUES (?,?,?,?,?,?)",
        [(i + 1, name, phone, pw, city, f"2026-0{1 + i % 9}-1{i % 9} 10:00:00") for i, (name, phone, pw, city) in enumerate(USERS)],
    )
    orders = []
    for oid in range(1, 41):
        uid = random.randint(1, len(USERS))
        orders.append(
            (
                oid,
                uid,
                random.choice(PRODUCTS),
                round(random.uniform(59, 2999), 2),
                random.choice(STATUS),
                f"2026-1{random.randint(0, 1)}-{random.randint(10, 28)} 0{random.randint(0, 9)}:{random.randint(10, 59)}:00"
                if random.random() < 0.5
                else f"2026-12-{random.randint(1, 17):02d} {random.randint(8, 22)}:{random.randint(10, 59)}:00",
            )
        )
    conn.executemany(
        "INSERT INTO orders(id, user_id, product, amount, status, created_at) VALUES (?,?,?,?,?,?)", orders
    )
    conn.commit()
    conn.close()
    print(f"已生成 {DB}（users 8 行，orders 40 行）")


if __name__ == "__main__":
    main()
