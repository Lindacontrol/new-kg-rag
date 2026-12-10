"""知识代内容包（KnowledgeBundle）：**构建、校验、指纹**。

对应 FR-DOC-02 / FR-DOC-03 / FR-DOC-04 与需求 8.3：

- 抽取结果组装成节点/关系/文本单元三类内容；
- 校验必填字段、类型组合、断言词表、**事实状态语义**；
- 算出 ``bundle_digest``——知识代的不可变指纹。

**本模块不碰数据库、不发网络请求、不发布任何东西。**
它只把「一份候选知识」变成「一个可校验、可指纹化、尚未发布的内容包」。

事实状态语义（沿用旧项目 ``knowledge.py`` 的口径，**只移植口径不抄实现**）：

| ``fact_state`` | 约束 |
|---|---|
| ``present`` | 必须有确定值 |
| ``absent`` | 必须是布尔否定（``value is False``），不能是「没测到」 |
| ``unknown`` | 必须无值，且 ``certainty`` 为 ``unresolved`` |
| ``conflict`` | 至少两个候选值且互不相同，``certainty`` 为 ``unresolved`` |
| ``not_observed`` | 必须无值——「本轮未观察到」不等于「不存在」 |

这套语义是「不把空缺填成确定结论」（FR-DOC-02）的技术落点。
"""

from __future__ import annotations

from dataclasses import dataclass, field
import hashlib
import json
import math
import re
from typing import Any, Iterable

from app.domain.schema_runtime import SchemaRuntime, SchemaViolation, valid_scalar

#: 节点/关系标识符：1~128 字符 ASCII 标识，不得含空白与控制字符。
IDENTIFIER = re.compile(r"[A-Za-z0-9][A-Za-z0-9:._-]{0,127}\Z", re.ASCII)

#: 知识代之间不得出现的业务字段名（需求：内部映射不进知识库）。
FORBIDDEN_BUSINESS_KEYS = (
    "report_original_category",
    "primary_cause",
    "trigger_objects",
    "mechanisms",
    "electrical_types",
    "cause_certainty",
    "mechanism_certainty",
    "case_id",
    "split_label",
    "fold_label",
)

#: 文本单元的种类。规程条款走独立通道（FR-QA-10 / AT-48）。
UNIT_KINDS = ("ORIGINAL", "CANONICAL", "PROCEDURE_CLAUSE", "SUMMARY")


class KnowledgeBundleError(ValueError):
    """内容包不满足 schema 约束，不能发布。"""


# --------------------------------------------------------------------------
# 严格 JSON
# --------------------------------------------------------------------------


def _reject_constant(value: str) -> Any:
    raise KnowledgeBundleError(f"数值必须有限，不能使用 {value}")


def _unique_object(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise KnowledgeBundleError(f"JSON 字段重复：{key}")
        result[key] = value
    return result


def canonical_json(value: Any) -> str:
    """规范化 JSON：键排序、无多余空白、拒绝 NaN/Infinity、拒绝代理项。"""

    try:
        return json.dumps(
            value,
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
            allow_nan=False,
        )
    except (TypeError, ValueError) as exc:
        raise KnowledgeBundleError(f"不是可序列化的 JSON：{exc}") from exc


def _check_json_tree(value: Any, *, depth: int = 0) -> None:
    if depth > 64:
        raise KnowledgeBundleError("JSON 嵌套过深")
    if isinstance(value, dict):
        for key, child in value.items():
            if not isinstance(key, str):
                raise KnowledgeBundleError("JSON 对象字段名必须是字符串")
            if key.casefold() in FORBIDDEN_BUSINESS_KEYS:
                raise KnowledgeBundleError(f"禁止的业务字段：{key}")
            _check_json_tree(child, depth=depth + 1)
    elif isinstance(value, list):
        for child in value:
            _check_json_tree(child, depth=depth + 1)
    elif isinstance(value, str):
        if any(0xD800 <= ord(char) <= 0xDFFF for char in value):
            raise KnowledgeBundleError("JSON 字符串包含非法 Unicode 代理项")
    elif isinstance(value, float):
        if not math.isfinite(value):
            raise KnowledgeBundleError("数值必须有限")


# --------------------------------------------------------------------------
# 内容包
# --------------------------------------------------------------------------


@dataclass(frozen=True)
class NodeRecord:
    """一个待发布节点。"""

    node_id: str
    node_type: str
    business_key: str
    name: str
    aliases: tuple[str, ...]
    properties: dict[str, Any]

    def as_dict(self) -> dict[str, Any]:
        return {
            "node_id": self.node_id,
            "node_type": self.node_type,
            "business_key": self.business_key,
            "name": self.name,
            "aliases": list(self.aliases),
            "properties": self.properties,
        }


@dataclass(frozen=True)
class RelationRecord:
    """一个待发布关系。"""

    relation_id: str
    relation_type: str
    from_id: str
    to_id: str
    properties: dict[str, Any]
    assertion: dict[str, Any]

    def as_dict(self) -> dict[str, Any]:
        return {
            "relation_id": self.relation_id,
            "relation_type": self.relation_type,
            "from_id": self.from_id,
            "to_id": self.to_id,
            "properties": self.properties,
            "assertion": self.assertion,
        }


@dataclass(frozen=True)
class ChunkRecord:
    """一个检索文本单元。"""

    unit_id: str
    unit_kind: str
    content: str
    event_id: str | None
    document_id: str | None
    source_kind: str
    evidence_level: str
    subdomain: str
    dependencies: tuple[str, ...]

    def as_dict(self) -> dict[str, Any]:
        return {
            "unit_id": self.unit_id,
            "unit_kind": self.unit_kind,
            "content": self.content,
            "event_id": self.event_id,
            "document_id": self.document_id,
            "source_kind": self.source_kind,
            "evidence_level": self.evidence_level,
            "subdomain": self.subdomain,
            "dependencies": list(self.dependencies),
        }


@dataclass(frozen=True)
class KnowledgeBundle:
    """一个知识代的内容包。**尚未发布**。"""

    schema_version: str
    nodes: tuple[NodeRecord, ...]
    relations: tuple[RelationRecord, ...]
    chunks: tuple[ChunkRecord, ...]
    event_ids: tuple[str, ...] = ()
    base_release_id: str | None = None
    digest: str = ""

    def counts(self) -> dict[str, int]:
        return {
            "nodes": len(self.nodes),
            "relations": len(self.relations),
            "chunks": len(self.chunks),
            "events": len(self.event_ids),
        }

    def as_dict(self) -> dict[str, Any]:
        return {
            "schema_version": self.schema_version,
            "base_release_id": self.base_release_id,
            "event_ids": list(self.event_ids),
            "counts": self.counts(),
            "nodes": [node.as_dict() for node in self.nodes],
            "relations": [rel.as_dict() for rel in self.relations],
            "chunks": [chunk.as_dict() for chunk in self.chunks],
            "digest": self.digest,
        }

    def payload(self) -> str:
        """参与指纹计算的内容（**不含** digest 自身与 base_release_id）。"""

        return canonical_json(
            {
                "schema_version": self.schema_version,
                "event_ids": sorted(self.event_ids),
                "nodes": sorted(
                    (node.as_dict() for node in self.nodes),
                    key=lambda item: item["node_id"],
                ),
                "relations": sorted(
                    (rel.as_dict() for rel in self.relations),
                    key=lambda item: item["relation_id"],
                ),
                "chunks": sorted(
                    (chunk.as_dict() for chunk in self.chunks),
                    key=lambda item: item["unit_id"],
                ),
            }
        )


# --------------------------------------------------------------------------
# 校验
# --------------------------------------------------------------------------


def _require(condition: bool, message: str) -> None:
    if not condition:
        raise KnowledgeBundleError(message)


def _identifier(value: Any, label: str) -> None:
    _require(
        isinstance(value, str) and IDENTIFIER.fullmatch(value) is not None,
        f"{label} 必须是 1 至 128 字符的 ASCII 标识，不得包含空白或控制字符",
    )


def _validate_feature_semantics(
    node: NodeRecord, assertion: dict[str, Any], runtime: SchemaRuntime
) -> None:
    """事实状态与观测值的**语义**约束。

    这是「不把空缺填成确定结论」的核心：``unknown`` / ``conflict`` /
    ``not_observed`` 三种状态下**不允许有确定值**。
    """

    properties = node.properties
    feature_code = properties.get("feature_code")
    if not isinstance(feature_code, str):
        return
    spec = runtime.feature(feature_code)
    state = assertion.get("fact_state")
    value = properties.get("value")
    alternatives = properties.get("alternatives")

    _require(
        isinstance(alternatives, list),
        f"观测 {node.node_id} 的 alternatives 必须是数组",
    )

    if state in ("unknown", "conflict", "not_observed"):
        _require(
            value is None,
            f"观测 {node.node_id} 处于 {state} 状态，不能带确定值",
        )
    else:
        _require(
            valid_scalar(value, spec.value_type),
            f"观测 {node.node_id} 的取值不满足类型 {spec.value_type}",
        )

    if state == "conflict":
        _require(
            len(alternatives) >= 2,
            f"观测 {node.node_id} 的冲突状态需要至少两个候选值",
        )
        _require(
            len({canonical_json(item) for item in alternatives}) == len(alternatives),
            f"观测 {node.node_id} 的冲突候选值重复",
        )
        _require(
            assertion.get("certainty") == "unresolved",
            f"观测 {node.node_id} 未裁定前 certainty 必须是 unresolved",
        )
        for candidate in alternatives:
            _require(
                valid_scalar(candidate, spec.value_type),
                f"观测 {node.node_id} 的冲突候选值类型错误",
            )
    else:
        _require(
            not alternatives,
            f"观测 {node.node_id} 不是冲突状态，不应带冲突候选",
        )

    if state == "unknown":
        _require(
            assertion.get("certainty") == "unresolved",
            f"观测 {node.node_id} 是未知值，不能标为已确定",
        )

    if state == "absent":
        _require(
            spec.value_type == "boolean" and value is False,
            f"观测 {node.node_id} 的阴性事实必须明确表达为布尔否定",
        )
    if state == "present" and spec.value_type == "boolean":
        _require(
            value is True,
            f"观测 {node.node_id} 的布尔阴性应使用 absent 状态",
        )

    if spec.values and isinstance(value, str):
        _require(value in spec.values, f"观测 {node.node_id} 的枚举取值不合法")


def _validate_node(
    node: NodeRecord, runtime: SchemaRuntime, enabled_layers: set[str]
) -> None:
    _identifier(node.node_id, "节点标识")
    _identifier(node.node_type, "节点类型")
    _require(bool(node.name.strip()), f"节点 {node.node_id} 的名称为空")
    _require(
        isinstance(node.business_key, str) and bool(node.business_key.strip()),
        f"节点 {node.node_id} 的业务键为空",
    )
    _require(
        isinstance(node.aliases, tuple)
        and all(isinstance(alias, str) for alias in node.aliases),
        f"节点 {node.node_id} 的别名必须是字符串数组",
    )
    _check_json_tree(node.properties)

    spec = runtime.schema.node_type(node.node_type)
    _require(
        spec.layer in enabled_layers,
        f"节点 {node.node_id} 的类型 {node.node_type} 属于未启用的层 {spec.layer}",
    )

    try:
        if node.node_type in ("Observation", "Environment"):
            runtime.validate_observation(node.node_type, node.properties)
        else:
            runtime.validate_node(node.node_type, node.properties)
    except SchemaViolation as exc:
        raise KnowledgeBundleError(f"节点 {node.node_id} 校验失败：{exc}") from exc

    qualifiers = node.properties.get("qualifiers")
    if isinstance(qualifiers, dict):
        allowed = set(runtime.vocab.qualifier_keys)
        unknown = set(qualifiers) - allowed
        _require(
            not unknown,
            f"节点 {node.node_id} 含未知观测限定字段：{', '.join(sorted(unknown))}",
        )
        _require(
            all(
                value is None or isinstance(value, str)
                for value in qualifiers.values()
            ),
            f"节点 {node.node_id} 的观测限定字段类型错误",
        )


def _validate_relation(
    relation: RelationRecord,
    runtime: SchemaRuntime,
    node_by_id: dict[str, NodeRecord],
    enabled_layers: set[str],
) -> None:
    _identifier(relation.relation_id, "关系标识")
    _identifier(relation.relation_type, "关系类型")
    _check_json_tree(relation.properties)
    _check_json_tree(relation.assertion)

    from_node = node_by_id.get(relation.from_id)
    to_node = node_by_id.get(relation.to_id)
    _require(
        from_node is not None,
        f"关系 {relation.relation_id} 的来源节点 {relation.from_id} 不存在",
    )
    _require(
        to_node is not None,
        f"关系 {relation.relation_id} 的目标节点 {relation.to_id} 不存在",
    )

    spec = runtime.schema.relation_type(relation.relation_type)
    _require(
        spec.layer in enabled_layers,
        f"关系 {relation.relation_id} 的类型属于未启用的层 {spec.layer}",
    )

    try:
        runtime.validate_relation(
            relation.relation_type,
            from_node.node_type,
            to_node.node_type,
            from_asset_class=_asset_class(from_node),
            to_asset_class=_asset_class(to_node),
        )
    except SchemaViolation as exc:
        raise KnowledgeBundleError(
            f"关系 {relation.relation_id} 校验失败：{exc}"
        ) from exc

    try:
        runtime.validate_assertion(relation.assertion)
    except SchemaViolation as exc:
        raise KnowledgeBundleError(
            f"关系 {relation.relation_id} 的断言校验失败：{exc}"
        ) from exc

    _validate_feature_semantics(to_node, relation.assertion, runtime)


def _asset_class(node: NodeRecord) -> str | None:
    value = node.properties.get("asset_class")
    return value if isinstance(value, str) else None


def _validate_chunk(chunk: ChunkRecord, runtime: SchemaRuntime) -> None:
    _identifier(chunk.unit_id, "文本单元标识")
    _require(
        chunk.unit_kind in UNIT_KINDS,
        f"文本单元 {chunk.unit_id} 的 kind 不合法：{chunk.unit_kind}",
    )
    _require(bool(chunk.content.strip()), f"文本单元 {chunk.unit_id} 的内容为空")

    # 来源种类与证据等级的合法取值**来自配置**（``source_kinds``），
    # 因此新增一类证据只改 JSON，不改代码。
    vocab = runtime.vocab
    source_kinds = vocab.source_kinds
    _require(
        chunk.source_kind in source_kinds,
        f"文本单元 {chunk.unit_id} 的来源种类不合法：{chunk.source_kind}",
    )
    expected = source_kinds[chunk.source_kind]
    _require(
        chunk.evidence_level == expected,
        f"文本单元 {chunk.unit_id} 的证据等级与来源种类不符："
        f"{chunk.source_kind} 应对应 {expected}",
    )
    _require(
        chunk.unit_kind != "PROCEDURE_CLAUSE" or chunk.source_kind == "procedure",
        f"规程条款单元 {chunk.unit_id} 的来源种类必须是 procedure",
    )
    _require(
        chunk.unit_kind == "PROCEDURE_CLAUSE" or chunk.source_kind != "procedure",
        f"规程来源的单元 {chunk.unit_id} 必须声明为 PROCEDURE_CLAUSE，"
        "避免规程被当案例证据检索",
    )
    _require(
        all(isinstance(dep, str) for dep in chunk.dependencies),
        f"文本单元 {chunk.unit_id} 的依赖必须是字符串数组",
    )


# --------------------------------------------------------------------------
# 构建
# --------------------------------------------------------------------------


def build_bundle(
    runtime: SchemaRuntime,
    *,
    schema_version: str,
    nodes: Iterable[NodeRecord],
    relations: Iterable[RelationRecord],
    chunks: Iterable[ChunkRecord],
    event_ids: Iterable[str] = (),
    base_release_id: str | None = None,
    material_backed: Iterable[str] = (),
) -> KnowledgeBundle:
    """组装并校验一个知识代内容包。

    校验失败抛 :class:`KnowledgeBundleError`——**不产出半成品**。
    """

    node_list = list(nodes)
    relation_list = list(relations)
    chunk_list = list(chunks)
    event_list = sorted({str(item) for item in event_ids})

    enabled_layers = set(runtime.enabled_layers(material_backed))

    seen_nodes: set[str] = set()
    for node in node_list:
        _require(
            node.node_id not in seen_nodes,
            f"节点标识重复：{node.node_id}",
        )
        seen_nodes.add(node.node_id)

    seen_relations: set[str] = set()
    for relation in relation_list:
        _require(
            relation.relation_id not in seen_relations,
            f"关系标识重复：{relation.relation_id}",
        )
        seen_relations.add(relation.relation_id)

    seen_chunks: set[str] = set()
    for chunk in chunk_list:
        _require(
            chunk.unit_id not in seen_chunks,
            f"文本单元标识重复：{chunk.unit_id}",
        )
        seen_chunks.add(chunk.unit_id)

    node_by_id = {node.node_id: node for node in node_list}

    for node in node_list:
        _validate_node(node, runtime, enabled_layers)
    for relation in relation_list:
        _validate_relation(relation, runtime, node_by_id, enabled_layers)
    for chunk in chunk_list:
        _validate_chunk(chunk, runtime)

    # 业务键唯一（同一代内，同类型同业务键只能有一条）。
    business: dict[tuple[str, str], str] = {}
    for node in node_list:
        key = (node.node_type, node.business_key)
        if key in business:
            raise KnowledgeBundleError(
                f"业务键重复：{node.node_type} / {node.business_key}"
                f"（{business[key]} 与 {node.node_id}）"
            )
        business[key] = node.node_id

    # 关系唯一（同 from + type + to 只能有一条）。
    edge: dict[tuple[str, str, str], str] = {}
    for relation in relation_list:
        key = (relation.from_id, relation.relation_type, relation.to_id)
        if key in edge:
            raise KnowledgeBundleError(
                f"关系重复：{relation.from_id} -[{relation.relation_type}]-> "
                f"{relation.to_id}"
            )
        edge[key] = relation.relation_id

    bundle = KnowledgeBundle(
        schema_version=schema_version,
        nodes=tuple(node_list),
        relations=tuple(relation_list),
        chunks=tuple(chunk_list),
        event_ids=tuple(event_list),
        base_release_id=base_release_id,
    )
    digest = hashlib.sha256(bundle.payload().encode("utf-8")).hexdigest()
    return KnowledgeBundle(
        schema_version=bundle.schema_version,
        nodes=bundle.nodes,
        relations=bundle.relations,
        chunks=bundle.chunks,
        event_ids=bundle.event_ids,
        base_release_id=bundle.base_release_id,
        digest=digest,
    )
