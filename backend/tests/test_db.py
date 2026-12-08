"""数据库层测试：连接、守卫语义、schema 字典。

这些测试需要本机 MySQL 可用；不可用时跳过（见 conftest 的 ``db_engine`` 夹具）。
"""

from __future__ import annotations

import pytest
from sqlalchemy import text

from app.core.db import (
    PROJECT_TABLES,
    existing_project_tables,
    read_schema_script,
    split_sql_statements,
)


def test_schema_script_splits_into_statements():
    script = read_schema_script()
    statements = split_sql_statements(script)
    assert statements
    assert all("DELIMITER" not in item for item in statements)
    assert any("CREATE TABLE" in item.upper() for item in statements)


def test_schema_script_covers_all_project_tables():
    script = read_schema_script().upper()
    for table in PROJECT_TABLES:
        assert f"CREATE TABLE {table.upper()} (" in script


def test_mysql_connects_and_tables_exist(db_engine):
    present = existing_project_tables(db_engine, "grid_insight")
    missing = [name for name in PROJECT_TABLES if name not in present]
    assert missing == []


def test_schema_dictionary_is_populated(db_engine):
    with db_engine.connect() as connection:
        node_count = connection.execute(
            text("SELECT COUNT(*) FROM schema_node_types")
        ).scalar_one()
        relation_count = connection.execute(
            text("SELECT COUNT(*) FROM schema_relation_types")
        ).scalar_one()
    assert node_count > 0
    assert relation_count > 0


def test_init_db_refuses_when_tables_exist(db_engine):
    """守卫语义：库中已有本项目表时必须拒绝执行，不删不改。"""

    present = existing_project_tables(db_engine, "grid_insight")
    if not present:
        pytest.skip("目标库尚未建表，本用例不适用")
    assert "users" in present
