"""分层图谱 schema v2.0 的加载与查询。

对应需求 BASE-17 / NEW-08：**新增设备类别或运检子域以配置驱动方式接入，不改核心代码**。

本模块只做三件事：
1. 读取 ``data/schema/graph_schema.v2.0.json``；
2. 按层汇总节点类型 / 关系类型，并按覆盖策略判断某层是否**启用**；
3. 给出「新增一个资产类是否合法」等规则校验能力。

启用规则（来自 schema 的 ``coverage_policy``）：
- ``required_layers`` 中的层恒启用；
- ``optional_layers`` 中的层**按材料可得性**启用——由运行参数给出（缺省关闭）。
  零材料子域的扩展层保持为空**不视为缺陷**（BASE-19）。
"""

from __future__ import annotations

from dataclasses import dataclass, field
import json
from pathlib import Path
from typing import Any, Iterable

SCHEMA_FILENAME = "graph_schema.v2.0.json"


class SchemaError(RuntimeError):
    """schema 配置不合法。"""


@dataclass(frozen=True)
class NodeTypeSpec:
    node_type: str
    layer: str
    scope: str
    required_fields: tuple[str, ...]
    fields: dict[str, str]
    catalog: str | None = None


@dataclass(frozen=True)
class RelationTypeSpec:
    relation_type: str
    layer: str
    from_types: tuple[str, ...]
    to_types: tuple[str, ...]


@dataclass
class GraphSchema:
    version: str
    contract_revision: str
    layers: list[dict[str, Any]]
    coverage_policy: dict[str, Any]
    core: dict[str, Any]
    extensions: dict[str, dict[str, Any]]
    asset_class_tree: dict[str, Any]
    raw: dict[str, Any]
    catalogs: dict[str, Any] = field(default_factory=dict)
    _node_types: dict[str, NodeTypeSpec] = field(default_factory=dict)
    _relation_types: dict[str, RelationTypeSpec] = field(default_factory=dict)

    # ---------------- 层 ----------------

    @property
    def layer_ids(self) -> list[str]:
        return [str(layer["layer_id"]) for layer in self.layers]

    @property
    def required_layers(self) -> list[str]:
        return list(self.coverage_policy.get("required_layers", []))

    @property
    def optional_layers(self) -> list[str]:
        return list(self.coverage_policy.get("optional_layers", []))

    def layer_meta(self, layer_id: str) -> dict[str, Any]:
        for layer in self.layers:
            if layer["layer_id"] == layer_id:
                return layer
        raise SchemaError(f"未知层：{layer_id}")

    def enabled_layers(self, material_backed: Iterable[str] = ()) -> list[str]:
        """返回当前启用的层。

        必需层恒启用；可选层仅当出现在 ``material_backed`` 中才启用
        （即该子域确实有已发布材料）。
        """

        backed = set(material_backed)
        enabled = []
        for layer in self.layers:
            layer_id = str(layer["layer_id"])
            if layer_id in self.required_layers:
                enabled.append(layer_id)
            elif layer_id in backed:
                enabled.append(layer_id)
        return enabled

    # ---------------- 类型 ----------------

    def node_types(self, enabled_layers: Iterable[str] | None = None) -> dict[str, NodeTypeSpec]:
        return self._node_types

    def relation_types(self, enabled_layers: Iterable[str] | None = None) -> dict[str, RelationTypeSpec]:
        return self._relation_types

    def node_type(self, node_type: str) -> NodeTypeSpec:
        try:
            return self._node_types[node_type]
        except KeyError:
            raise SchemaError(f"未知节点类型：{node_type}") from None

    def relation_type(self, relation_type: str) -> RelationTypeSpec:
        try:
            return self._relation_types[relation_type]
        except KeyError:
            raise SchemaError(f"未知关系类型：{relation_type}") from None

    # ---------------- 资产类 ----------------

    def asset_class_parent(self, asset_class: str) -> str | None:
        spec = self.asset_class_tree.get(asset_class)
        if spec is None:
            raise SchemaError(f"未知资产类：{asset_class}")
        parent = spec.get("parent")
        return str(parent) if parent else None

    def asset_class_ancestors(self, asset_class: str) -> list[str]:
        chain: list[str] = []
        current: str | None = asset_class
        while current:
            chain.append(current)
            current = self.asset_class_parent(current)
        return chain

    def is_asset_class(self, name: str) -> bool:
        return name in self.asset_class_tree

    def asset_classes_of_layer(self, layer_id: str) -> list[str]:
        if layer_id == "core":
            return [
                name
                for name, spec in self.asset_class_tree.items()
                if spec.get("layer") == "core"
            ]
        extension = self.extensions.get(layer_id)
        if extension is None:
            return []
        return list(extension.get("asset_classes", {}))

    # ---------------- 规则校验 ----------------

    def validate_relation(self, relation_type: str, from_type: str, to_type: str) -> None:
        spec = self.relation_type(relation_type)
        if from_type not in spec.from_types:
            raise SchemaError(f"关系 {relation_type} 不允许来源类型 {from_type}")
        if to_type not in spec.to_types:
            raise SchemaError(f"关系 {relation_type} 不允许目标类型 {to_type}")

    def validate_node_fields(self, node_type: str, properties: dict[str, Any]) -> None:
        spec = self.node_type(node_type)
        missing = [key for key in spec.required_fields if key not in properties]
        if missing:
            raise SchemaError(f"节点 {node_type} 缺少必填字段：{', '.join(missing)}")


def _node_specs(
    layer_id: str, node_types: dict[str, Any]
) -> dict[str, NodeTypeSpec]:
    result: dict[str, NodeTypeSpec] = {}
    for name, spec in node_types.items():
        result[name] = NodeTypeSpec(
            node_type=name,
            layer=layer_id,
            scope=str(spec.get("scope", "")),
            required_fields=tuple(spec.get("required", ())),
            fields=dict(spec.get("fields", {})),
            catalog=str(spec["catalog"]) if spec.get("catalog") else None,
        )
    return result


def _relation_specs(
    layer_id: str, relation_types: dict[str, Any]
) -> dict[str, RelationTypeSpec]:
    result: dict[str, RelationTypeSpec] = {}
    for name, spec in relation_types.items():
        result[name] = RelationTypeSpec(
            relation_type=name,
            layer=layer_id,
            from_types=tuple(spec.get("from", ())),
            to_types=tuple(spec.get("to", ())),
        )
    return result


def load_schema(path: Path) -> GraphSchema:
    """加载并自检 schema 配置。"""

    if not path.is_file():
        raise SchemaError(f"找不到 schema 文件：{path}")
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise SchemaError(f"schema 不是合法 JSON：{exc}") from exc

    for key in ("layers", "core", "extensions", "asset_class_tree", "coverage_policy"):
        if key not in raw:
            raise SchemaError(f"schema 缺少必需段：{key}")

    schema = GraphSchema(
        version=str(raw.get("version", "")),
        contract_revision=str(raw.get("contract_revision", "")),
        layers=list(raw["layers"]),
        coverage_policy=dict(raw["coverage_policy"]),
        core=dict(raw["core"]),
        extensions=dict(raw["extensions"]),
        asset_class_tree=dict(raw["asset_class_tree"]),
        raw=raw,
    )

    node_specs = _node_specs("core", schema.core.get("node_types", {}))
    relation_specs = _relation_specs("core", schema.core.get("relation_types", {}))
    for layer_id, extension in schema.extensions.items():
        node_specs.update(_node_specs(layer_id, extension.get("node_types", {})))
        relation_specs.update(_relation_specs(layer_id, extension.get("relation_types", {})))
    schema._node_types = node_specs
    schema._relation_types = relation_specs

    # 概念目录（primary_cause / trigger_object / mechanism / electrical_type）
    # 与 schema 同目录存放；缺失时目录为空，校验层按“无目录约束”处理，
    # 提示词层则不会注入目录行。
    labels_path = path.parent / "fault_labels.v1.1.json"
    if labels_path.is_file():
        try:
            labels = json.loads(labels_path.read_text(encoding="utf-8"))
        except json.JSONDecodeError as exc:
            raise SchemaError(f"目录文件不合法：{exc}") from exc
        schema.catalogs = {
            key: value
            for key, value in labels.items()
            if isinstance(value, dict)
            and value
            and all(isinstance(k, str) and isinstance(v, str) for k, v in value.items())
        }

    _self_check(schema)
    return schema


def _self_check(schema: GraphSchema) -> None:
    """内部一致性自检：关系两端类型必须存在；资产类父链不得成环。"""

    for spec in schema._relation_types.values():
        for endpoint in (*spec.from_types, *spec.to_types):
            if endpoint not in schema._node_types:
                raise SchemaError(
                    f"关系 {spec.relation_type} 引用了未定义的节点类型 {endpoint}"
                )
    for name in schema.asset_class_tree:
        seen = set()
        current: str | None = name
        while current is not None:
            if current in seen:
                raise SchemaError(f"资产类继承链出现环：{name}")
            seen.add(current)
            current = schema.asset_class_parent(current)


_SCHEMA_CACHE: GraphSchema | None = None


def get_schema(root: Path | None = None) -> GraphSchema:
    """返回进程内缓存的 schema。"""

    global _SCHEMA_CACHE
    if _SCHEMA_CACHE is None:
        if root is None:
            from app.core.config import PROJECT_ROOT

            root = PROJECT_ROOT
        _SCHEMA_CACHE = load_schema(Path(root) / "data" / "schema" / SCHEMA_FILENAME)
    return _SCHEMA_CACHE


def reload_schema(root: Path | None = None) -> GraphSchema:
    global _SCHEMA_CACHE
    _SCHEMA_CACHE = None
    return get_schema(root)
