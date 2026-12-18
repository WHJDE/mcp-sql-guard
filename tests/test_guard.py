import json

import pytest

from sqlguard.config import GuardConfig
from sqlguard.guard import GuardError, GuardedDB


def test_list_tables_hides_sqlite_internals(guarded):
    assert guarded.list_tables() == {"tables": ["orders", "users"], "count": 2}


def test_list_tables_respects_allowlist(make_db):
    db = make_db(allowed_tables=("orders",))
    try:
        assert db.list_tables() == {"tables": ["orders"], "count": 1}
    finally:
        db.close()


def test_select_returns_columns_rows_and_meta(guarded):
    result = guarded.run_query("SELECT id, name, city FROM users ORDER BY id LIMIT 3")
    assert result["columns"] == ["id", "name", "city"]
    assert result["row_count"] == 3
    assert result["truncated"] is False
    assert result["rows"][0] == {"id": 1, "name": "张伟", "city": "杭州"}
    assert result["elapsed_ms"] >= 0


def test_aggregate_and_join_functions_allowed(guarded):
    result = guarded.run_query(
        "SELECT u.city AS city, COUNT(*) AS n, SUM(o.amount) AS total "
        "FROM orders o JOIN users u ON u.id = o.user_id GROUP BY u.city ORDER BY total DESC"
    )
    assert result["row_count"] == 8
    assert result["rows"][0]["n"] >= 1
    assert "total" in result["rows"][0]


def test_count_star_without_touching_sensitive_columns(guarded):
    assert guarded.run_query("SELECT COUNT(*) AS n FROM users")["rows"] == [{"n": 8}]


def test_select_star_is_denied_because_of_sensitive_column(guarded):
    with pytest.raises(GuardError) as exc:
        guarded.run_query("SELECT * FROM users")
    assert exc.value.code == "query_rejected"
    assert "prohibited" in str(exc.value).lower() or "denied" in str(exc.value).lower()


@pytest.mark.parametrize("column", ["phone", "password_hash"])
def test_sensitive_column_direct_select_denied(guarded, column):
    with pytest.raises(GuardError) as exc:
        guarded.run_query(f"SELECT {column} FROM users")
    assert exc.value.code == "query_rejected"


def test_sensitive_column_in_where_also_denied(guarded):
    with pytest.raises(GuardError):
        guarded.run_query("SELECT name FROM users WHERE phone = '13812345678'")


def test_can_keep_querying_after_a_denied_query(guarded):
    with pytest.raises(GuardError):
        guarded.run_query("SELECT password_hash FROM users")
    assert guarded.run_query("SELECT name FROM users WHERE id = 1")["rows"] == [{"name": "张伟"}]


@pytest.mark.parametrize(
    "sql",
    [
        "INSERT INTO users(name) VALUES ('x')",
        "UPDATE users SET name = 'x'",
        "DELETE FROM users",
        "REPLACE INTO users(id, name) VALUES (99, 'x')",
        "DROP TABLE users",
        "CREATE TABLE t(a)",
        "ALTER TABLE users ADD COLUMN x TEXT",
        "ATTACH DATABASE ':memory:' AS m",
        "DETACH DATABASE main",
        "PRAGMA table_info(users)",
        "VACUUM",
        "BEGIN",
    ],
)
def test_non_select_statements_are_rejected(guarded, sql):
    with pytest.raises(GuardError) as exc:
        guarded.run_query(sql)
    assert exc.value.code in {"not_select", "query_rejected"}


def test_with_delete_is_blocked_by_authorizer_even_though_it_starts_with_with(guarded):
    with pytest.raises(GuardError) as exc:
        guarded.run_query("WITH x AS (SELECT 1) DELETE FROM orders")
    assert exc.value.code == "query_rejected"
    assert guarded.run_query("SELECT COUNT(*) AS n FROM orders")["rows"] == [{"n": 25}]


def test_data_is_untouched_after_attempted_writes(guarded, db_path):
    import sqlite3

    with pytest.raises(GuardError):
        guarded.run_query("DELETE FROM orders")
    conn = sqlite3.connect(db_path)
    try:
        assert conn.execute("SELECT COUNT(*) FROM orders").fetchone()[0] == 25
    finally:
        conn.close()


def test_multi_statement_and_trailing_semicolon(guarded):
    assert guarded.run_query("SELECT name FROM users WHERE id = 2;")["rows"] == [{"name": "李娜"}]
    with pytest.raises(GuardError) as exc:
        guarded.run_query("SELECT name FROM users; SELECT name FROM orders")
    assert exc.value.code == "multi_statement"
    with pytest.raises(GuardError) as exc2:
        guarded.run_query("SELECT 1; DROP TABLE users")
    assert exc2.value.code == "multi_statement"


def test_empty_and_comment_only_sql(guarded):
    for sql in ["", "   ", "-- just a comment", "/* block */"]:
        with pytest.raises(GuardError) as exc:
            guarded.run_query(sql)
        assert exc.value.code == "invalid_sql"


def test_comments_are_stripped_before_checks(guarded):
    result = guarded.run_query("/* 查名字 */ SELECT name FROM users WHERE id = 3 -- 只看第三个")
    assert result["rows"] == [{"name": "王芳"}]


def test_sqlite_master_cannot_be_queried_directly(guarded):
    with pytest.raises(GuardError) as exc:
        guarded.run_query("SELECT name FROM sqlite_master")
    assert exc.value.code == "query_rejected"


def test_max_rows_truncates_and_flags(guarded, make_db):
    db = make_db(max_rows=5)
    try:
        result = db.run_query("SELECT id FROM orders ORDER BY id")
        assert result["row_count"] == 5
        assert result["truncated"] is True
        assert [r["id"] for r in result["rows"]] == [1, 2, 3, 4, 5]

        exact = db.run_query("SELECT id FROM orders ORDER BY id LIMIT 5")
        assert exact["row_count"] == 5 and exact["truncated"] is False
    finally:
        db.close()


def test_query_timeout_interrupts_runaway_query(make_db):
    db = make_db(query_timeout=0.02)
    try:
        with pytest.raises(GuardError) as exc:
            db.run_query(
                "WITH RECURSIVE cnt(x) AS (SELECT 1 UNION ALL SELECT x + 1 FROM cnt WHERE x < 50000000) "
                "SELECT COUNT(*) AS n FROM cnt"
            )
        assert exc.value.code == "query_timeout"
        # 被中断后连接仍可用
        assert db.run_query("SELECT 1 AS ok")["rows"] == [{"ok": 1}]
    finally:
        db.close()


def test_recursive_cte_is_allowed_when_fast(guarded):
    result = guarded.run_query(
        "WITH RECURSIVE cnt(x) AS (SELECT 1 UNION ALL SELECT x + 1 FROM cnt WHERE x < 5) SELECT MAX(x) AS m FROM cnt"
    )
    assert result["rows"] == [{"m": 5}]


def test_allowlist_blocks_other_tables_and_describe(make_db):
    db = make_db(allowed_tables=("orders",))
    try:
        assert db.run_query("SELECT COUNT(*) AS n FROM orders")["rows"] == [{"n": 25}]
        with pytest.raises(GuardError) as exc:
            db.run_query("SELECT name FROM users")
        assert exc.value.code == "query_rejected"
        with pytest.raises(GuardError) as exc2:
            db.describe_table("users")
        assert exc2.value.code == "table_not_allowed"
        # CTE 不是真实表，允许白名单模式下使用
        rows = db.run_query(
            "WITH t AS (SELECT status, amount FROM orders) SELECT status, COUNT(*) AS c FROM t GROUP BY status ORDER BY status"
        )["rows"]
        assert sum(r["c"] for r in rows) == 25
    finally:
        db.close()


def test_describe_table_hides_sensitive_columns(guarded):
    info = guarded.describe_table("users")
    assert info["table"] == "users"
    assert [c["name"] for c in info["columns"]] == ["id", "name", "city"]
    assert info["hidden_columns"] == ["phone", "password_hash"]
    pk = [c for c in info["columns"] if c["pk"]]
    assert len(pk) == 1 and pk[0]["name"] == "id"


def test_describe_table_errors(guarded):
    with pytest.raises(GuardError) as exc:
        guarded.describe_table("")
    assert exc.value.code == "invalid_table"
    with pytest.raises(GuardError) as exc2:
        guarded.describe_table("not_a_table")
    assert exc2.value.code == "table_not_found"
    with pytest.raises(GuardError) as exc3:
        guarded.describe_table("sqlite_master")
    assert exc3.value.code == "table_not_allowed"


def test_duplicate_column_names_are_suffixed_and_blobs_described(guarded):
    joined = guarded.run_query(
        "SELECT u.id, o.id FROM users u JOIN orders o ON o.user_id = u.id ORDER BY o.id LIMIT 1"
    )
    assert joined["columns"] == ["id", "id"]
    assert set(joined["rows"][0]) == {"id", "id_2"}
    blob = guarded.run_query("SELECT x'0102' AS b, NULL AS n")
    assert blob["rows"] == [{"b": "<blob 2 bytes>", "n": None}]


def test_rate_limit_counts_every_tool_call(make_db):
    db = make_db(rate_limit_per_min=3)
    try:
        db.list_tables()
        db.run_query("SELECT 1 AS a")
        db.describe_table("users")
        with pytest.raises(GuardError) as exc:
            db.list_tables()
        assert exc.value.code == "rate_limited"
    finally:
        db.close()


def test_audit_log_records_success_and_failure(make_db, tmp_path):
    audit = tmp_path / "audit.jsonl"
    db = make_db(audit_path=str(audit))
    try:
        db.list_tables()
        db.run_query("SELECT name FROM users WHERE id = 1")
        with pytest.raises(GuardError):
            db.run_query("DELETE FROM users")
        with pytest.raises(GuardError):
            db.run_query("SELECT password_hash FROM users")
    finally:
        db.close()

    lines = [json.loads(line) for line in audit.read_text(encoding="utf-8").splitlines()]
    assert len(lines) == 4
    assert lines[0]["tool"] == "list_tables" and lines[0]["ok"] is True and lines[0]["rows"] == 2
    assert lines[1]["ok"] is True and lines[1]["rows"] == 1 and lines[1]["elapsed_ms"] >= 0
    assert lines[2]["ok"] is False and "not_select" in lines[2]["error"]
    assert "query_rejected" in lines[3]["error"]
    assert all("ts" in entry for entry in lines)


def test_missing_database_file_raises_guard_error(tmp_path):
    with pytest.raises(GuardError) as exc:
        GuardedDB(GuardConfig(db_path=str(tmp_path / "nope.db")))
    assert exc.value.code == "db_not_found"
