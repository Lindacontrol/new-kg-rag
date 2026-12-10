"""执行 MySQL 迁移脚本。

用法::

    python scripts/apply_migrations.py                 # 应用全部未应用的迁移
    python scripts/apply_migrations.py --list          # 只列出
    python scripts/apply_migrations.py --dry-run       # 只打印要执行的语句

迁移记录写入 ``schema_migrations`` 表（不存在则建），保证**幂等**：
已记录的迁移不会重复执行。
"""

from __future__ import annotations

import argparse
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))

from sqlalchemy import text  # noqa: E402

from app.core.config import get_settings  # noqa: E402
from app.core.db import build_engine  # noqa: E402

MIGRATIONS_DIR = ROOT / "database" / "mysql" / "migrations"


def _split_statements(sql: str) -> list[str]:
    """按分号切分，忽略注释行。

    触发器定义里含有分号，必须按 ``DELIMITER`` 指令处理：
    ``DELIMITER xx`` 之后的分号不再切分，直到遇到下一个 ``DELIMITER``。
    """

    statements: list[str] = []
    buffer: list[str] = []
    delimiter = ";"

    for raw_line in sql.splitlines():
        stripped = raw_line.strip()

        # ``DELIMITER`` 指令本身不产生语句，只切换切分符。
        if stripped.upper().startswith("DELIMITER "):
            if buffer:
                statements.append("\n".join(buffer))
                buffer = []
            delimiter = stripped.split(None, 1)[1].strip()
            continue

        if not stripped or stripped.startswith("--"):
            continue

        buffer.append(raw_line)

        # 当前行末尾有切分符 → 语句结束。
        if stripped.endswith(delimiter):
            body = "\n".join(buffer)
            body = body[: -len(delimiter)].strip()
            if body:
                statements.append(body)
            buffer = []

    if buffer:
        statements.append("\n".join(buffer).strip())
    return statements


def ensure_migration_table(connection) -> None:
    connection.execute(
        text(
            "CREATE TABLE IF NOT EXISTS schema_migrations ("
            "  migration_id VARCHAR(128) CHARACTER SET ascii COLLATE ascii_bin PRIMARY KEY,"
            "  applied_at DATETIME(6) NOT NULL"
            ") ENGINE=InnoDB ROW_FORMAT=DYNAMIC "
            "DEFAULT CHARACTER SET utf8mb4 COLLATE utf8mb4_0900_bin"
        )
    )


def applied_migrations(connection) -> set[str]:
    ensure_migration_table(connection)
    rows = connection.execute(
        text("SELECT migration_id FROM schema_migrations")
    ).scalars()
    return {str(row) for row in rows}


def main() -> int:
    parser = argparse.ArgumentParser(description="执行 MySQL 迁移脚本")
    parser.add_argument("--list", action="store_true", help="只列出迁移文件")
    parser.add_argument("--dry-run", action="store_true", help="只打印要执行的语句")
    args = parser.parse_args()

    if not MIGRATIONS_DIR.is_dir():
        print(f"没有迁移目录：{MIGRATIONS_DIR}", file=sys.stderr)
        return 1

    files = sorted(MIGRATIONS_DIR.glob("*.sql"))
    if args.list:
        for path in files:
            print(path.name)
        return 0

    if not files:
        print("没有待应用的迁移。")
        return 0

    settings = get_settings()
    engine = build_engine(settings)

    with engine.begin() as connection:
        done = applied_migrations(connection)
        for path in files:
            migration_id = path.stem
            if migration_id in done:
                print(f"跳过（已应用）：{migration_id}")
                continue
            statements = _split_statements(path.read_text(encoding="utf-8"))
            print(f"应用：{migration_id}（{len(statements)} 条语句）")
            for index, statement in enumerate(statements, start=1):
                print(f"    [{index}] {statement.splitlines()[0][:90]}")
                if args.dry_run:
                    continue
                try:
                    connection.execute(text(statement))
                except Exception as exc:
                    print(
                        f"    失败：{type(exc).__name__}: {exc}",
                        file=sys.stderr,
                    )
                    return 1
            if not args.dry_run:
                connection.execute(
                    text(
                        "INSERT INTO schema_migrations (migration_id, applied_at) "
                        "VALUES (:id, UTC_TIMESTAMP(6))"
                    ),
                    {"id": migration_id},
                )

    if args.dry_run:
        print("dry-run：未执行任何语句。")
    else:
        print("迁移完成。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
