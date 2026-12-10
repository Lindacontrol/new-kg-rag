"""命令行工具入口。

命令清单：
- ``init-db``    在**专用空库**中建表；库中已存在本项目表即拒绝执行（不删不改）。
- ``check-db``   只读体检：连接、版本、表清单、schema 字典灌入情况。
- ``seed-admin`` 创建一个管理员账号（口令从交互输入或参数读取，不进日志）。
- ``validate-schema`` 校验 ``data/schema/*.json`` 与来源注册表配置。
- ``sync-schema``  把 schema 配置同步进 MySQL 字典表（新增类型即生效）。

设计原则（沿用旧项目「不创建/删除数据库、不覆盖数据」的守卫语义）：
**命令只在明确的操作者授权范围内动作，越界一律拒绝并说明原因。**
"""

from __future__ import annotations

import argparse
import getpass
import json
from pathlib import Path
import sys

from sqlalchemy import text

from app.core.config import PROJECT_ROOT, get_settings
from app.core.db import (
    PROJECT_TABLES,
    build_engine,
    existing_project_tables,
    read_schema_script,
    split_sql_statements,
)
from app.core.security import hash_password
from app.domain.schema import get_schema
from app.domain.schema_runtime import SchemaRuntime
from app.domain.schema_sync import sync_schema_dictionary


def _print(message: str) -> None:
    print(message)


def _fail(message: str) -> int:
    print(f"ERROR: {message}", file=sys.stderr)
    return 1


# --------------------------------------------------------------------------
# init-db
# --------------------------------------------------------------------------


def cmd_init_db(args: argparse.Namespace) -> int:
    settings = get_settings()
    database = args.database or settings.mysql_database

    try:
        engine = build_engine(settings)
    except RuntimeError as exc:
        return _fail(str(exc))

    try:
        present = existing_project_tables(engine, database)
    except Exception as exc:
        return _fail(f"无法检查目标库 {database}：{type(exc).__name__}")

    if present:
        listing = ", ".join(present)
        return _fail(
            f"目标库 {database} 已存在本项目表（{listing}）。"
            "为避免覆盖既有数据，本命令拒绝执行。请改用新的专用库。"
        )

    _print(f"目标库：{database}（现有本项目表：无）")

    script = read_schema_script()
    statements = split_sql_statements(script)
    _print(f"待执行语句：{len(statements)} 条")

    applied = 0
    try:
        with engine.begin() as connection:
            for index, statement in enumerate(statements, start=1):
                try:
                    connection.execute(text(statement))
                except Exception as exc:
                    return _fail(
                        f"第 {index} 条语句执行失败（{type(exc).__name__}）。"
                        "MySQL 的 DDL 不是可整体回滚的事务，请检查已创建的对象后手动处理。"
                    )
                applied += 1
    except Exception as exc:
        return _fail(f"建表过程异常中断（{type(exc).__name__}），已执行 {applied} 条语句。")

    _print(f"建表完成：{applied} 条语句。")

    # 运行时指针的单例行：必须存在，否则「切换活动代」会静默无效。
    try:
        with engine.begin() as connection:
            row = connection.execute(
                text("SELECT COUNT(*) AS c FROM runtime_state WHERE singleton_id = 1")
            ).scalar_one()
            if not row:
                connection.execute(
                    text(
                        "INSERT INTO runtime_state (singleton_id, active_release_id,"
                        " updated_at) VALUES (1, NULL, UTC_TIMESTAMP(6))"
                    )
                )
                _print("已补齐 runtime_state 单例行。")
    except Exception as exc:
        return _fail(f"runtime_state 单例行初始化失败（{type(exc).__name__}）。")

    # schema 字典灌入：节点/关系类型来自配置，不在代码里硬编码。
    try:
        schema = get_schema(PROJECT_ROOT)
        with engine.begin() as connection:
            connection.execute(text("DELETE FROM schema_node_types"))
            connection.execute(text("DELETE FROM schema_relation_types"))
            for spec in schema.node_types().values():
                connection.execute(
                    text(
                        "INSERT INTO schema_node_types (node_type, layer, label, enabled) "
                        "VALUES (:node_type, :layer, :label, 1)"
                    ),
                    {"node_type": spec.node_type, "layer": spec.layer, "label": spec.node_type},
                )
            for spec in schema.relation_types().values():
                connection.execute(
                    text(
                        "INSERT INTO schema_relation_types (relation_type, layer, enabled) "
                        "VALUES (:relation_type, :layer, 1)"
                    ),
                    {"relation_type": spec.relation_type, "layer": spec.layer},
                )
    except Exception as exc:
        return _fail(f"schema 字典灌入失败（{type(exc).__name__}）；表已建好，字典需人工补齐。")

    _print(
        f"schema 字典灌入完成：节点类型 {len(schema.node_types())} 个，"
        f"关系类型 {len(schema.relation_types())} 个。"
    )
    _print("提示：下一步执行 `python -m app.cli seed-admin` 创建第一个管理员账号。")
    return 0


# --------------------------------------------------------------------------
# check-db
# --------------------------------------------------------------------------


def cmd_check_db(args: argparse.Namespace) -> int:
    settings = get_settings()
    try:
        engine = build_engine(settings)
    except RuntimeError as exc:
        return _fail(str(exc))

    report: dict[str, object] = {"database": settings.mysql_database}
    try:
        with engine.connect() as connection:
            version = connection.execute(text("SELECT VERSION() AS v")).scalar_one()
            report["mysql_version"] = version
            report["tables_present"] = existing_project_tables(
                engine, settings.mysql_database
            )
            report["missing_tables"] = [
                name for name in PROJECT_TABLES if name not in report["tables_present"]
            ]
            try:
                counts = connection.execute(
                    text("SELECT COUNT(*) AS c FROM schema_node_types")
                ).scalar_one()
                report["schema_node_types"] = counts
            except Exception:
                report["schema_node_types"] = None
    except Exception as exc:
        return _fail(f"数据库连接失败（{type(exc).__name__}）。")

    _print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0


# --------------------------------------------------------------------------
# seed-admin
# --------------------------------------------------------------------------


def cmd_seed_admin(args: argparse.Namespace) -> int:
    settings = get_settings()
    username = args.username
    password = args.password or getpass.getpass("管理员口令：")
    if len(password) < 12:
        return _fail("管理员口令至少 12 位。")
    if args.display_name is None and not sys.stdin.isatty():
        return _fail("非交互环境请用 --password 与 --display-name 显式提供。")

    try:
        engine = build_engine(settings)
    except RuntimeError as exc:
        return _fail(str(exc))

    import uuid

    user_id = f"user:{uuid.uuid4().hex[:16]}"
    from datetime import datetime, timezone

    now = datetime.now(timezone.utc).replace(tzinfo=None)
    try:
        with engine.begin() as connection:
            existing = connection.execute(
                text("SELECT COUNT(*) AS c FROM users WHERE username = :u"),
                {"u": username},
            ).scalar_one()
            if existing:
                return _fail(f"用户名 {username} 已存在。")
            connection.execute(
                text(
                    "INSERT INTO users "
                    "(user_id, username, password_hash, role, enabled, must_reset, "
                    " display_name, created_at, updated_at) "
                    "VALUES (:user_id, :u, :h, 'admin', 1, :r, :d, :now, :now)"
                ),
                {
                    "user_id": user_id,
                    "u": username,
                    "h": hash_password(password),
                    "r": 1 if args.must_reset else 0,
                    "d": args.display_name or username,
                    "now": now,
                },
            )
    except Exception as exc:
        return _fail(f"创建管理员失败（{type(exc).__name__}）。")

    _print(f"管理员已创建：{username}（user_id={user_id}）。口令未写入任何日志。")
    return 0


# --------------------------------------------------------------------------
# validate-schema
# --------------------------------------------------------------------------


def cmd_validate_schema(args: argparse.Namespace) -> int:
    try:
        schema = get_schema(PROJECT_ROOT)
        runtime = SchemaRuntime(schema)
    except Exception as exc:
        return _fail(f"schema 校验失败：{exc}")

    report = {
        "version": schema.version,
        "contract_revision": schema.contract_revision,
        "layers": schema.layer_ids,
        "required_layers": schema.required_layers,
        "optional_layers": schema.optional_layers,
        "node_types": len(schema.node_types()),
        "relation_types": len(schema.relation_types()),
        "asset_classes": len(schema.asset_class_tree),
        "features": len(runtime.features()),
        "feature_layers": runtime.feature_layers(),
        "enabled_by_default": schema.enabled_layers(),
    }
    if args.material_backed:
        report["material_backed"] = list(args.material_backed)
        report["enabled_with_material"] = runtime.enabled_layers(args.material_backed)
    _print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0


# --------------------------------------------------------------------------
# sync-schema
# --------------------------------------------------------------------------


def cmd_sync_schema(args: argparse.Namespace) -> int:
    """把 schema 配置同步进 MySQL 字典表。

    这是 BASE-17 的**可执行证据**：改 JSON → 跑这条命令 → 新类型进库。
    同步是幂等的；配置里删掉的类型被**停用**而非物理删除。
    """

    settings = get_settings()
    try:
        schema = get_schema(PROJECT_ROOT)
        runtime = SchemaRuntime(schema)
    except Exception as exc:
        return _fail(f"schema 校验失败：{exc}")

    material_backed = list(args.material_backed or [])
    try:
        engine = build_engine(settings)
    except RuntimeError as exc:
        return _fail(str(exc))

    try:
        with engine.begin() as connection:
            report = sync_schema_dictionary(
                connection, runtime, material_backed=material_backed
            )
    except Exception as exc:
        return _fail(f"schema 字典同步失败（{type(exc).__name__}）：{exc}")

    _print(json.dumps(report.as_dict(), ensure_ascii=False, indent=2))
    return 0


# --------------------------------------------------------------------------


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="app.cli", description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)

    init = sub.add_parser("init-db", help="在专用空库中建表（拒绝覆盖已有表）")
    init.add_argument("--database", default=None, help="覆盖配置中的库名")
    init.set_defaults(func=cmd_init_db)

    check = sub.add_parser("check-db", help="只读体检")
    check.set_defaults(func=cmd_check_db)

    seed = sub.add_parser("seed-admin", help="创建管理员账号")
    seed.add_argument("--username", required=True)
    seed.add_argument("--password", default=None)
    seed.add_argument("--display-name", default=None)
    seed.add_argument("--must-reset", action="store_true", help="强制下次登录改口令")
    seed.set_defaults(func=cmd_seed_admin)

    validate = sub.add_parser("validate-schema", help="校验分层图谱 schema 配置")
    validate.add_argument(
        "--material-backed",
        action="append",
        default=[],
        help="声明某子域已有材料（可重复），用于查看该情况下的启用层",
    )
    validate.set_defaults(func=cmd_validate_schema)

    sync = sub.add_parser(
        "sync-schema", help="把 schema 配置同步进 MySQL 字典表（新增类型即生效）"
    )
    sync.add_argument(
        "--material-backed",
        action="append",
        default=[],
        help="声明某子域已有材料（可重复），决定可选层是否启用（BASE-19）",
    )
    sync.set_defaults(func=cmd_sync_schema)

    return parser


def _run_collection(argv: list[str]) -> int:
    """把 ``collection`` 的子命令转交给采集管线自己的 CLI。"""

    from app.domain.collection.cli import main_collection

    return main_collection(argv)


def main(argv: list[str] | None = None) -> int:
    raw = list(sys.argv[1:] if argv is None else argv)
    # 采集管线有自己的一层子命令（discover / crawl / ...），单独派发，
    # 避免与本 CLI 的其余命令混在一棵解析树里。
    if raw and raw[0] == "collection":
        return _run_collection(raw[1:])
    parser = build_parser()
    args = parser.parse_args(raw)
    return int(args.func(args))


if __name__ == "__main__":
    raise SystemExit(main())
