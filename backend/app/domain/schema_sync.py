"""把 schema 配置同步进 MySQL 字典表。

需求 BASE-17 / NEW-08：**新增设备类别以配置驱动方式接入，不改核心代码**。

``schema_node_types`` / ``schema_relation_types`` 两张字典表的存在意义就是
「类型来自配置，不在代码里硬编码」。本模块负责把
``data/schema/graph_schema.v2.0.json`` 的内容同步进这两张表：

- 新增的节点/关系类型 → **插入**；
- 配置里已删除的类型 → **停用**（``enabled = 0``），**不物理删除**——
  历史知识代里可能还引用着它，物理删除会破坏旧代可读性；
- 启用的层随**实际有材料的子域**变化（BASE-19），
  可选层无材料时其类型标记为停用，**不视为缺陷**。

同步是**幂等**的：同样的配置跑两次结果相同。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Iterable

from sqlalchemy import text

from app.domain.schema_runtime import SchemaRuntime


@dataclass(frozen=True)
class SyncReport:
    """同步结果。"""

    node_types_inserted: int
    node_types_disabled: int
    relation_types_inserted: int
    relation_types_disabled: int
    enabled_layers: tuple[str, ...]

    def as_dict(self) -> dict[str, Any]:
        return {
            "node_types_inserted": self.node_types_inserted,
            "node_types_disabled": self.node_types_disabled,
            "relation_types_inserted": self.relation_types_inserted,
            "relation_types_disabled": self.relation_types_disabled,
            "enabled_layers": list(self.enabled_layers),
        }


def _existing(connection, table: str, key: str) -> dict[str, int]:
    rows = connection.execute(
        text(f"SELECT {key}, enabled FROM {table}")
    ).mappings()
    return {str(row[key]): int(row["enabled"]) for row in rows}


def sync_schema_dictionary(
    connection,
    runtime: SchemaRuntime,
    *,
    material_backed: Iterable[str] = (),
) -> SyncReport:
    """同步节点/关系类型字典。

    ``connection`` 必须是**已开启事务**的 SQLAlchemy 连接。
    """

    enabled_layers = set(runtime.enabled_layers(material_backed))

    node_specs = runtime.schema.node_types()
    relation_specs = runtime.schema.relation_types()

    existing_nodes = _existing(connection, "schema_node_types", "node_type")
    existing_relations = _existing(connection, "schema_relation_types", "relation_type")

    nodes_inserted = 0
    nodes_disabled = 0
    for name, spec in node_specs.items():
        should_enable = spec.layer in enabled_layers
        label = _node_label(runtime, name)
        if name not in existing_nodes:
            connection.execute(
                text(
                    "INSERT INTO schema_node_types (node_type, layer, label, enabled) "
                    "VALUES (:node_type, :layer, :label, :enabled)"
                ),
                {
                    "node_type": name,
                    "layer": spec.layer,
                    "label": label,
                    "enabled": 1 if should_enable else 0,
                },
            )
            nodes_inserted += 1
        else:
            # 已存在：更新标签与启用状态。
            connection.execute(
                text(
                    "UPDATE schema_node_types SET layer = :layer, label = :label, "
                    "enabled = :enabled WHERE node_type = :node_type"
                ),
                {
                    "node_type": name,
                    "layer": spec.layer,
                    "label": label,
                    "enabled": 1 if should_enable else 0,
                },
            )
            if existing_nodes[name] == 1 and not should_enable:
                nodes_disabled += 1

    relations_inserted = 0
    relations_disabled = 0
    for name, spec in relation_specs.items():
        should_enable = spec.layer in enabled_layers
        if name not in existing_relations:
            connection.execute(
                text(
                    "INSERT INTO schema_relation_types (relation_type, layer, enabled) "
                    "VALUES (:relation_type, :layer, :enabled)"
                ),
                {
                    "relation_type": name,
                    "layer": spec.layer,
                    "enabled": 1 if should_enable else 0,
                },
            )
            relations_inserted += 1
        else:
            connection.execute(
                text(
                    "UPDATE schema_relation_types SET layer = :layer, enabled = :enabled "
                    "WHERE relation_type = :relation_type"
                ),
                {
                    "relation_type": name,
                    "layer": spec.layer,
                    "enabled": 1 if should_enable else 0,
                },
            )
            if existing_relations[name] == 1 and not should_enable:
                relations_disabled += 1

    return SyncReport(
        node_types_inserted=nodes_inserted,
        node_types_disabled=nodes_disabled,
        relation_types_inserted=relations_inserted,
        relation_types_disabled=relations_disabled,
        enabled_layers=tuple(runtime.enabled_layers(material_backed)),
    )


def _node_label(runtime: SchemaRuntime, node_type: str) -> str:
    """节点类型的中文标签。

    优先用资产类树里的 ``label``（配置里有），否则退回类型名本身。
    **不在代码里硬编码领域名称**——标签同样来自配置。
    """

    tree = runtime.schema.asset_class_tree
    entry = tree.get(node_type)
    if isinstance(entry, dict):
        label = entry.get("label")
        if isinstance(label, str) and label.strip():
            return label[:48]
    return node_type[:48]
