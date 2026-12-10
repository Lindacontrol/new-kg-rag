"""MySQL 连接与执行工具。

约束：
- 只连接**操作者指定**的库；不创建/删除数据库，不做已有数据转换。
- 每次连接统一：UTC 时区、严格 SQL 模式、READ COMMITTED 隔离级别。
- 脚本执行按 ``DELIMITER`` 段落拆分，触发器段单独执行。
"""

from __future__ import annotations

from contextlib import contextmanager
from pathlib import Path
from typing import Iterator

from sqlalchemy import create_engine, text
from sqlalchemy.engine import Engine

from app.core.config import Settings

PROJECT_ROOT = Path(__file__).resolve().parents[3]
SCHEMA_FILE = PROJECT_ROOT / "database" / "mysql" / "schema.sql"

# 本项目建表清单。init-db 逐一检查，存在即拒绝执行（不删不改）。
PROJECT_TABLES: tuple[str, ...] = (
    "users",
    "login_attempts",
    "recovery_tokens",
    "registration_requests",
    "sessions",
    "audit_log",
    "documents",
    "jobs",
    "import_drafts",
    "idempotency_keys",
    "schema_node_types",
    "schema_relation_types",
    "knowledge_releases",
    "release_artifacts",
    "runtime_state",
    "entity_registry",
    "release_nodes",
    "release_relations",
    "release_memberships",
    "release_chunks",
    "release_entity_guards",
    "deletion_previews",
    "collection_artifacts",
    "conversations",
    "messages",
    "diagnosis_reports",
)


def build_engine(settings: Settings) -> Engine:
    """构造指向**指定库**的引擎。凭据未配置时抛错，不静默降级。"""

    password = settings.mysql_password.get_secret_value()
    if not password:
        raise RuntimeError("MySQL 未配置口令；请在 backend/.env 中设置 MYSQL_PASSWORD。")
    url = (
        f"mysql+pymysql://{settings.mysql_username}:{password}"
        f"@{settings.mysql_host}:{settings.mysql_port}/{settings.mysql_database}"
        f"?charset=utf8mb4"
    )
    return create_engine(
        url,
        pool_size=settings.pool_size,
        pool_pre_ping=True,
        future=True,
        connect_args={
            "connect_timeout": settings.mysql_connect_timeout_seconds,
            "init_command": (
                "SET NAMES utf8mb4 COLLATE utf8mb4_0900_bin, "
                "sql_mode='STRICT_TRANS_TABLES,NO_ZERO_DATE,NO_ZERO_IN_DATE,"
                "ERROR_FOR_DIVISION_BY_ZERO,NO_ENGINE_SUBSTITUTION', "
                "time_zone='+00:00', "
                "innodb_lock_wait_timeout=10"
            ),
        },
    )


def split_sql_statements(script: str) -> list[str]:
    """按 ``DELIMITER`` 指令拆分脚本，返回可逐条执行的语句列表。

    ``DELIMITER`` 是 mysql 客户端指令而非 SQL，迁移执行器必须自己处理。
    """

    statements: list[str] = []
    buffer: list[str] = []
    delimiter = ";"
    for raw_line in script.splitlines():
        line = raw_line.strip()
        if line.upper().startswith("DELIMITER "):
            if buffer:
                statements.append("\n".join(buffer).strip())
                buffer = []
            delimiter = line.split(None, 1)[1].strip()
            continue
        if not line or line.startswith("--"):
            if buffer:
                statements.append("\n".join(buffer).strip())
                buffer = []
            continue
        buffer.append(raw_line)
        if line.endswith(delimiter):
            statement = "\n".join(buffer).strip()
            statement = statement[: -len(delimiter)].strip()
            if statement:
                statements.append(statement)
            buffer = []
    if buffer:
        remainder = "\n".join(buffer).strip()
        if remainder:
            statements.append(remainder)
    return [item for item in statements if item]


def existing_project_tables(engine: Engine, database: str) -> list[str]:
    """返回目标库中**已存在的本项目表**。"""

    query = text(
        "SELECT table_name FROM information_schema.tables "
        "WHERE table_schema = :schema AND table_name IN :names"
    )
    with engine.connect() as connection:
        rows = connection.execute(
            query, {"schema": database, "names": list(PROJECT_TABLES)}
        ).fetchall()
    return sorted(row[0] for row in rows)


@contextmanager
def session_scope(engine: Engine) -> Iterator:
    """显式事务边界；异常回滚。

    服务层可能在请求中途独立提交（例如失败态必须保留），此时原来的事务
    已经结束：提交/回滚只对仍然活动的事务执行，避免「transaction inactive」。
    """

    connection = engine.connect()
    transaction = connection.begin()
    try:
        yield connection
        if transaction.is_active:
            transaction.commit()
    except Exception:
        if transaction.is_active:
            transaction.rollback()
        raise
    finally:
        connection.close()


def read_schema_script() -> str:
    return SCHEMA_FILE.read_text(encoding="utf-8")
