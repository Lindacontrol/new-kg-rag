"""知识代仓储层：读写 ``release_*`` 表。

对应 FR-DOC-04 与需求 8.4：

- 知识代是**不可变**的——已就绪的代不再修改；
- 写入只发生在 ``BUILDING`` 状态的代上；
- JSON 列**严格编解码**（拒绝 NaN、重复键、非法代理项）；
- 所有写入都在**显式事务**里，调用方决定提交时机。

本层**不发布、不切代**——那是 :mod:`app.services.release_service` 的事。
"""

from __future__ import annotations

from dataclasses import dataclass
import json
import math
from typing import Any, Iterable, Sequence

from sqlalchemy import text
from sqlalchemy.engine import Connection

from app.domain.knowledge_bundle import (
    ChunkRecord,
    KnowledgeBundle,
    KnowledgeBundleError,
    NodeRecord,
    RelationRecord,
)


class RepositoryError(RuntimeError):
    """仓储层读写失败。"""


# --------------------------------------------------------------------------
# 严格 JSON
# --------------------------------------------------------------------------


def _reject_constant(value: str) -> Any:
    raise RepositoryError(f"数值必须有限，不能使用 {value}")


def _unique_object(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise RepositoryError(f"JSON 字段重复：{key}")
        result[key] = value
    return result


def dumps(value: Any) -> str:
    """严格 JSON 编码。"""

    try:
        return json.dumps(
            value,
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
            allow_nan=False,
        )
    except (TypeError, ValueError) as exc:
        raise RepositoryError(f"不是可序列化的 JSON：{exc}") from exc


def loads(value: Any, default: Any = None) -> Any:
    """严格 JSON 解码。数据库返回的 str / bytes 都接受。"""

    if value is None:
        return default
    if isinstance(value, (dict, list)):
        return value
    if isinstance(value, bytes):
        value = value.decode("utf-8")
    if not isinstance(value, str):
        raise RepositoryError(f"不是合法的 JSON 文本：{type(value).__name__}")
    try:
        return json.loads(
            value,
            object_pairs_hook=_unique_object,
            parse_constant=_reject_constant,
        )
    except (json.JSONDecodeError, RepositoryError) as exc:
        raise RepositoryError(f"JSON 解析失败：{exc}") from exc


# --------------------------------------------------------------------------
# 仓储
# --------------------------------------------------------------------------


@dataclass(frozen=True)
class ReleaseSummary:
    """一个知识代的概要。"""

    release_id: str
    state: str
    base_release_id: str | None
    schema_version: str
    counts: dict[str, int]

    def as_dict(self) -> dict[str, Any]:
        return {
            "release_id": self.release_id,
            "state": self.state,
            "base_release_id": self.base_release_id,
            "schema_version": self.schema_version,
            "counts": self.counts,
        }


class KnowledgeRepository:
    """知识代仓储。"""

    def __init__(self, connection: Connection) -> None:
        self.connection = connection

    # ---------- 知识代 ----------

    def create_release(
        self,
        release_id: str,
        *,
        base_release_id: str | None,
        job_id: str | None,
        attempt_token: str,
        schema_version: str,
        created_at,
        note: str = "",
    ) -> None:
        """创建一个 ``BUILDING`` 状态的知识代。

        库级触发器 ``release_insert_guard`` 会强制：新代必须从 ``BUILDING``
        开始，且 ``base_release_id`` 必须等于当前活动代。
        """

        self.connection.execute(
            text(
                "INSERT INTO knowledge_releases ("
                "  release_id, base_release_id, job_id, attempt_token, state,"
                "  schema_version, note, created_at"
                ") VALUES (:release_id, :base_release_id, :job_id, :attempt_token,"
                "  'BUILDING', :schema_version, :note, :created_at)"
            ),
            {
                "release_id": release_id,
                "base_release_id": base_release_id,
                "job_id": job_id,
                "attempt_token": attempt_token,
                "schema_version": schema_version,
                "note": note[:512],
                "created_at": created_at,
            },
        )

    def get_release(self, release_id: str) -> ReleaseSummary | None:
        row = self.connection.execute(
            text(
                "SELECT release_id, state, base_release_id, schema_version"
                " FROM knowledge_releases WHERE release_id = :rid"
            ),
            {"rid": release_id},
        ).mappings().first()
        if row is None:
            return None
        return ReleaseSummary(
            release_id=str(row["release_id"]),
            state=str(row["state"]),
            base_release_id=row["base_release_id"],
            schema_version=str(row["schema_version"]),
            counts=self.counts(release_id),
        )

    def counts(self, release_id: str) -> dict[str, int]:
        def scalar(sql: str) -> int:
            return int(
                self.connection.execute(text(sql), {"rid": release_id}).scalar_one()
            )

        return {
            "nodes": scalar(
                "SELECT COUNT(*) FROM release_nodes WHERE release_id = :rid"
            ),
            "relations": scalar(
                "SELECT COUNT(*) FROM release_relations WHERE release_id = :rid"
            ),
            "chunks": scalar(
                "SELECT COUNT(*) FROM release_chunks WHERE release_id = :rid"
            ),
            "memberships": scalar(
                "SELECT COUNT(*) FROM release_memberships WHERE release_id = :rid"
            ),
        }

    def set_release_state(self, release_id: str, state: str) -> None:
        """改知识代状态。

        库级触发器负责校验状态机：只能从 ``BUILDING`` 切走；
        转 ``READY`` 要求三个投影都 ``READY``、租约有效、无活跃墓碑。
        """

        self.connection.execute(
            text(
                "UPDATE knowledge_releases SET state = :state WHERE release_id = :rid"
            ),
            {"rid": release_id, "state": state},
        )

    def set_release_ready(self, release_id: str, ready_at) -> None:
        self.connection.execute(
            text(
                "UPDATE knowledge_releases SET state = 'READY', ready_at = :ready"
                " WHERE release_id = :rid"
            ),
            {"rid": release_id, "ready": ready_at},
        )

    def active_release_id(self) -> str | None:
        value = self.connection.execute(
            text("SELECT active_release_id FROM runtime_state WHERE singleton_id = 1")
        ).scalar_one_or_none()
        return str(value) if value else None

    def set_active_release(self, release_id: str, updated_at) -> None:
        """切换当前活动知识代。

        库级触发器 ``runtime_update_guard`` 强制：只能切到**直接后继**
        （``base_release_id`` 等于当前活动代），且必须持有效租约。

        **必须真的改到行**：``runtime_state`` 是单例表，若那一行不存在，
        UPDATE 会匹配 0 行而**不报任何错**——激活看起来成功了，
        实际活动代根本没换。这里显式检查受影响行数。
        """

        result = self.connection.execute(
            text(
                "UPDATE runtime_state SET active_release_id = :rid, updated_at = :ts"
                " WHERE singleton_id = 1"
            ),
            {"rid": release_id, "ts": updated_at},
        )
        if result.rowcount != 1:
            raise RepositoryError(
                "runtime_state 单例行缺失或未更新，活动代切换未生效。"
                "请执行 init-db 或手动补齐该行。"
            )

    # ---------- 产物 ----------

    def put_artifact(
        self,
        release_id: str,
        artifact_kind: str,
        state: str,
        manifest: dict[str, Any],
    ) -> None:
        self.connection.execute(
            text(
                "INSERT INTO release_artifacts ("
                "  release_id, artifact_kind, state, manifest_json"
                ") VALUES (:rid, :kind, :state, :manifest)"
                " ON DUPLICATE KEY UPDATE state = VALUES(state),"
                "  manifest_json = VALUES(manifest_json)"
            ),
            {
                "rid": release_id,
                "kind": artifact_kind,
                "state": state,
                "manifest": dumps(manifest),
            },
        )

    def artifact_states(self, release_id: str) -> dict[str, str]:
        rows = self.connection.execute(
            text(
                "SELECT artifact_kind, state FROM release_artifacts"
                " WHERE release_id = :rid"
            ),
            {"rid": release_id},
        ).mappings()
        return {str(row["artifact_kind"]): str(row["state"]) for row in rows}

    # ---------- 实体登记 ----------

    def register_entities(
        self, release_id: str, nodes: Iterable[NodeRecord], created_at
    ) -> None:
        """登记新实体。

        ``entity_registry`` 是**实体身份锚点**：库级触发器
        ``registry_update_guard`` / ``registry_delete_guard`` 禁止**修改与删除**。
        因此这里只做「不存在则插入」——**绝不 UPDATE**。

        ``node_id`` 在同一代内是稳定的（同一实体跨代用同一个 node_id），
        所以重试发布时已登记的实体不会重复插入。
        """

        for node in nodes:
            existing = self.connection.execute(
                text(
                    "SELECT node_id FROM entity_registry WHERE node_id = :nid"
                ),
                {"nid": node.node_id},
            ).scalar_one_or_none()
            if existing is not None:
                continue
            self.connection.execute(
                text(
                    "INSERT INTO entity_registry (node_id, entity_key, node_type, created_at)"
                    " VALUES (:node_id, :entity_key, :node_type, :created_at)"
                ),
                {
                    "node_id": node.node_id,
                    "entity_key": f"{node.node_type}::{node.business_key}",
                    "node_type": node.node_type,
                    "created_at": created_at,
                },
            )

    # ---------- 内容写入 ----------

    def write_nodes(self, release_id: str, nodes: Iterable[NodeRecord], created_at) -> None:
        for node in nodes:
            self.connection.execute(
                text(
                    "INSERT INTO release_nodes ("
                    "  release_id, node_id, node_type, business_key, name,"
                    "  aliases_json, properties_json, entity_revision, created_at"
                    ") VALUES (:rid, :node_id, :node_type, :business_key, :name,"
                    "  :aliases, :properties, 1, :created_at)"
                ),
                {
                    "rid": release_id,
                    "node_id": node.node_id,
                    "node_type": node.node_type,
                    "business_key": node.business_key,
                    "name": node.name,
                    "aliases": dumps(list(node.aliases)),
                    "properties": dumps(node.properties),
                    "created_at": created_at,
                },
            )

    def write_relations(
        self, release_id: str, relations: Iterable[RelationRecord], created_at
    ) -> None:
        for relation in relations:
            self.connection.execute(
                text(
                    "INSERT INTO release_relations ("
                    "  release_id, relation_id, relation_type, from_id, to_id,"
                    "  properties_json, assertion_json"
                    ") VALUES (:rid, :relation_id, :relation_type, :from_id, :to_id,"
                    "  :properties, :assertion)"
                ),
                {
                    "rid": release_id,
                    "relation_id": relation.relation_id,
                    "relation_type": relation.relation_type,
                    "from_id": relation.from_id,
                    "to_id": relation.to_id,
                    "properties": dumps(relation.properties),
                    "assertion": dumps(relation.assertion),
                    "created_at": created_at,
                },
            )

    def write_chunks(self, release_id: str, chunks: Iterable[ChunkRecord]) -> None:
        for chunk in chunks:
            self.connection.execute(
                text(
                    "INSERT INTO release_chunks ("
                    "  release_id, unit_id, unit_kind, event_id, document_id,"
                    "  source_kind, evidence_level, subdomain, content, dependencies_json"
                    ") VALUES (:rid, :unit_id, :kind, :event_id, :document_id,"
                    "  :source_kind, :evidence_level, :subdomain, :content, :dependencies)"
                ),
                {
                    "rid": release_id,
                    "unit_id": chunk.unit_id,
                    "kind": chunk.unit_kind,
                    "event_id": chunk.event_id,
                    "document_id": chunk.document_id,
                    "source_kind": chunk.source_kind,
                    "evidence_level": chunk.evidence_level,
                    "subdomain": chunk.subdomain,
                    "content": chunk.content,
                    "dependencies": dumps(list(chunk.dependencies)),
                },
            )

    def write_memberships(
        self, release_id: str, memberships: Iterable[tuple[str, str]]
    ) -> None:
        """写入「事件 → 节点」归属。

        归属关系是**事件视图**的来源：一个节点可能属于多个事件
        （如同一台设备的多起事件共用它）。
        """

        for event_id, node_id in memberships:
            self.connection.execute(
                text(
                    "INSERT INTO release_memberships (release_id, event_id, node_id)"
                    " VALUES (:rid, :event_id, :node_id)"
                ),
                {"rid": release_id, "event_id": event_id, "node_id": node_id},
            )

    # ---------- 图谱浏览与维护（P7） ----------

    def search_nodes(
        self, release_id: str, query: str = "", *, node_type: str | None = None,
        limit: int = 50, offset: int = 0,
    ) -> list[dict[str, Any]]:
        """按名称/别名/业务键检索节点（管理员维护与图谱搜索共用）。"""

        like = f"%{query.strip()}%"
        rows = self.connection.execute(
            text(
                "SELECT node_id, node_type, business_key, name, aliases_json,"
                " properties_json, entity_revision FROM release_nodes"
                " WHERE release_id = :rid"
                " AND (:query = '' OR name LIKE :like OR business_key LIKE :like"
                "      OR JSON_SEARCH(aliases_json, 'one', :like) IS NOT NULL)"
                " AND (:ntype IS NULL OR node_type = :ntype)"
                " ORDER BY node_type, name, node_id LIMIT :limit OFFSET :offset"
            ),
            {"rid": release_id, "query": query.strip(), "like": like,
             "ntype": node_type, "limit": int(limit), "offset": int(offset)},
        ).mappings()
        return [
            {"node_id": str(row["node_id"]), "node_type": str(row["node_type"]),
             "business_key": str(row["business_key"]), "name": str(row["name"]),
             "aliases": loads(row["aliases_json"], []),
             "properties": loads(row["properties_json"], {}),
             "entity_revision": int(row["entity_revision"])}
            for row in rows
        ]

    def get_node(self, release_id: str, node_id: str) -> dict[str, Any] | None:
        rows = self.search_nodes_by_id(release_id, node_id)
        return rows[0] if rows else None

    def search_nodes_by_id(self, release_id: str, node_id: str) -> list[dict[str, Any]]:
        row = self.connection.execute(
            text(
                "SELECT node_id, node_type, business_key, name, aliases_json,"
                " properties_json, entity_revision FROM release_nodes"
                " WHERE release_id = :rid AND node_id = :nid"
            ),
            {"rid": release_id, "nid": node_id},
        ).mappings().first()
        if row is None:
            return []
        return [{"node_id": str(row["node_id"]), "node_type": str(row["node_type"]),
                 "business_key": str(row["business_key"]), "name": str(row["name"]),
                 "aliases": loads(row["aliases_json"], []),
                 "properties": loads(row["properties_json"], {}),
                 "entity_revision": int(row["entity_revision"])}]

    def relations_of(self, release_id: str, node_id: str) -> list[dict[str, Any]]:
        rows = self.connection.execute(
            text(
                "SELECT relation_id, relation_type, from_id, to_id, properties_json, assertion_json"
                " FROM release_relations WHERE release_id = :rid"
                " AND (from_id = :nid OR to_id = :nid) ORDER BY relation_type, relation_id"
            ),
            {"rid": release_id, "nid": node_id},
        ).mappings()
        return [{"relation_id": str(r["relation_id"]), "relation_type": str(r["relation_type"]),
                 "from_id": str(r["from_id"]), "to_id": str(r["to_id"]),
                 "properties": loads(r["properties_json"], {}),
                 "assertion": loads(r["assertion_json"], {})} for r in rows]

    def neighbors(self, release_id: str, node_id: str, *, depth: int = 1,
                  limit: int = 100) -> dict[str, Any]:
        """广度扩展邻接节点；超上限时如实报告截断。"""

        seen_nodes = {node_id}
        edges: dict[str, dict[str, Any]] = {}
        frontier = [node_id]
        depth = max(1, min(int(depth), 3))
        for _ in range(depth):
            next_frontier: list[str] = []
            for current in frontier:
                for relation in self.relations_of(release_id, current):
                    edges.setdefault(relation["relation_id"], relation)
                    other = (relation["to_id"] if relation["from_id"] == current
                             else relation["from_id"])
                    if other not in seen_nodes:
                        seen_nodes.add(other)
                        next_frontier.append(other)
            frontier = next_frontier
        truncated = len(seen_nodes) - 1 > limit
        ids = [item for item in seen_nodes if item != node_id][:limit]
        nodes: list[dict[str, Any]] = []
        for item in ids:
            node = self.get_node(release_id, item)
            if node is not None:
                nodes.append(node)
        edge_list = [e for e in edges.values()
                     if e["from_id"] in seen_nodes and e["to_id"] in seen_nodes]
        return {"nodes": nodes, "edges": edge_list,
                "truncated": truncated, "total_nodes": len(seen_nodes) - 1}

    def overview(self, release_id: str, *, limit: int = 200, offset: int = 0) -> dict[str, Any]:
        """图谱概览：按类型计数 + 抽样节点（带上限与截断提示）。

        offset 用于超大图增量分页加载：调用方按页累积节点后合并渲染，
        edges 只取本页节点集合内的边，避免一次拉全图。
        """

        counts = self.connection.execute(
            text("SELECT node_type, COUNT(*) AS n FROM release_nodes"
                 " WHERE release_id = :rid GROUP BY node_type ORDER BY node_type"),
            {"rid": release_id},
        ).mappings().all()
        relation_counts = self.connection.execute(
            text("SELECT relation_type, COUNT(*) AS n FROM release_relations"
                 " WHERE release_id = :rid GROUP BY relation_type ORDER BY relation_type"),
            {"rid": release_id},
        ).mappings().all()
        nodes = self.search_nodes(release_id, "", limit=limit, offset=offset)
        node_ids = {n["node_id"] for n in nodes}
        edges: list[dict[str, Any]] = []
        seen_edges: set[str] = set()
        for node in nodes:
            for rel in self.relations_of(release_id, node["node_id"]):
                if rel["from_id"] in node_ids and rel["to_id"] in node_ids and rel["relation_id"] not in seen_edges:
                    seen_edges.add(rel["relation_id"])
                    edges.append(rel)
        total = sum(int(row["n"]) for row in counts)
        return {
            "release_id": release_id,
            "node_count": total,
            "relation_count": sum(int(row["n"]) for row in relation_counts),
            "node_types": {str(row["node_type"]): int(row["n"]) for row in counts},
            "relation_types": {str(row["relation_type"]): int(row["n"]) for row in relation_counts},
            "nodes": nodes,
            "edges": edges,
            "truncated": (offset + len(nodes)) < total,
            "offset": offset,
        }

    def subgraph(self, release_id: str, node_id: str, *, depth: int = 1, limit: int = 100) -> dict[str, Any]:
        """以节点为中心展开子图（节点 + depth 内邻居 + 其间边）。"""
        depth = max(1, min(int(depth), 3))
        center = self.get_node(release_id, node_id)
        if center is None:
            return {"nodes": [], "edges": [], "center": node_id, "truncated": False, "total_nodes": 0}
        nb = self.neighbors(release_id, node_id, depth=depth, limit=limit)
        nodes = [center] + [n for n in nb["nodes"] if n["node_id"] != node_id]
        return {"nodes": nodes, "edges": nb["edges"], "center": node_id,
                "truncated": nb["truncated"], "total_nodes": nb["total_nodes"]}

    def graph_meta(self, release_id: str) -> dict[str, Any]:
        ov = self.overview(release_id, limit=1)
        return {"release_id": release_id, "node_count": ov["node_count"],
                "relation_count": ov["relation_count"],
                "node_types": ov["node_types"], "relation_types": ov["relation_types"]}

    def update_node(
        self, release_id: str, node_id: str, *, expected_revision: int,
        name: str | None = None, aliases: Sequence[str] | None = None,
        properties: dict[str, Any] | None = None,
    ) -> int:
        """乐观并发更新节点；返回新修订号。

        node_id 与 node_type 不可修改（FR-NODE-03）。
        """

        sets = ["entity_revision = entity_revision + 1"]
        params: dict[str, Any] = {"rid": release_id, "nid": node_id,
                                 "rev": int(expected_revision)}
        if name is not None:
            sets.append("name = :name")
            params["name"] = name
        if aliases is not None:
            sets.append("aliases_json = :aliases")
            params["aliases"] = dumps(list(aliases))
        if properties is not None:
            sets.append("properties_json = :properties")
            params["properties"] = dumps(properties)
        result = self.connection.execute(
            text(f"UPDATE release_nodes SET {', '.join(sets)}"
                 " WHERE release_id = :rid AND node_id = :nid AND entity_revision = :rev"),
            params,
        )
        if result.rowcount != 1:
            raise RepositoryError("节点已变化，请刷新后重试")
        return expected_revision + 1

    def insert_node(self, release_id: str, node: NodeRecord, created_at) -> None:
        """在已发布代里插入一个人工新增的节点。

        实体身份锚点（``entity_registry``）同样登记：身份一旦登记不可修改。
        """

        existing = self.connection.execute(
            text("SELECT node_id FROM entity_registry WHERE node_id = :nid"),
            {"nid": node.node_id},
        ).scalar_one_or_none()
        if existing is not None:
            raise RepositoryError(f"实体身份已存在：{node.node_id}")
        self.connection.execute(
            text("INSERT INTO entity_registry (node_id, entity_key, node_type, created_at)"
                 " VALUES (:nid, :key, :type, :at)"),
            {"nid": node.node_id, "key": f"{node.node_type}::{node.business_key}",
             "type": node.node_type, "at": created_at},
        )
        self.write_nodes(release_id, [node], created_at)

    def insert_relation(self, release_id: str, relation: RelationRecord) -> None:
        self.write_relations(release_id, [relation], None)

    def delete_relation(self, release_id: str, relation_id: str) -> None:
        result = self.connection.execute(
            text("DELETE FROM release_relations WHERE release_id = :rid AND relation_id = :rel"),
            {"rid": release_id, "rel": relation_id},
        )
        if result.rowcount != 1:
            raise RepositoryError(f"关系不存在：{relation_id}")

    #: 可能引用其他节点的业务属性（FR-NODE-04）。
    REFERENCE_KEYS = ("line_id", "event_id", "tower_id", "asset_id", "station_id")
    #: 各类型自身的身份属性：这些值是“我是谁”，不是“我指向谁”。
    IDENTITY_KEYS = {"Event": ("event_id",), "Asset": ("asset_id",),
                     "Tower": ("tower_id",), "Station": ("station_id",)}

    def blocking_dependencies(self, release_id: str, node_id: str) -> dict[str, list[str]]:
        """删除前的依赖分类。

        - ``blocking``：其他节点的业务属性仍引用该节点（line_id / event_id /
          tower_id 等），删除会留下悬空业务引用 → 禁止删除（FR-NODE-04）；
        - ``removed_with_node``：随节点一并删除的关联边、事件归属与检索单元
          （需求要求删除后相关检索条目失效，它们不阻断删除）。
        """

        node = self.get_node(release_id, node_id)
        if node is None:
            return {"blocking": [], "relations": [], "memberships": [], "units": []}
        values = {node_id, node["business_key"], node["name"]}
        for key in self.IDENTITY_KEYS.get(node["node_type"], ()):
            value = node["properties"].get(key)
            if value:
                values.add(str(value))
        nodes = self.read_nodes(release_id)
        blocking: list[str] = []
        for other in nodes:
            if other.node_id == node_id:
                continue
            for key in self.REFERENCE_KEYS:
                value = other.properties.get(key)
                if value is not None and str(value) in values:
                    blocking.append(f"{other.node_id}({key}={value})")
                    break
        relations = self.relations_of(release_id, node_id)
        memberships = self.connection.execute(
            text("SELECT event_id, node_id FROM release_memberships"
                 " WHERE release_id = :rid AND (event_id = :nid OR node_id = :nid)"),
            {"rid": release_id, "nid": node_id},
        ).mappings().all()
        units = self.connection.execute(
            text("SELECT unit_id FROM release_chunks WHERE release_id = :rid"
                 " AND (event_id = :nid"
                 "      OR JSON_CONTAINS(dependencies_json, JSON_QUOTE(:nid)))"),
            {"rid": release_id, "nid": node_id},
        ).scalars().all()
        return {
            "blocking": blocking,
            "relations": [r["relation_id"] for r in relations],
            "memberships": [f"{m['event_id']}->{m['node_id']}" for m in memberships],
            "units": [str(u) for u in units],
        }

    def delete_node(self, release_id: str, node_id: str, *, expected_revision: int) -> int:
        """删除节点本身及其关联边；不因连通关系扩大删除范围。"""

        # 先锁住并核对修订号，再删关联：修订不符时不能留下删了一半的状态。
        actual = self.connection.execute(
            text("SELECT entity_revision FROM release_nodes"
                 " WHERE release_id = :rid AND node_id = :nid FOR UPDATE"),
            {"rid": release_id, "nid": node_id},
        ).scalar_one_or_none()
        if actual is None or int(actual) != int(expected_revision):
            raise RepositoryError("节点已变化，请刷新后重试")
        # 删除顺序受外键约束：关系 → 归属 → 检索单元 → 节点本身。
        removed = self.connection.execute(
            text("DELETE FROM release_relations WHERE release_id = :rid"
                 " AND (from_id = :nid OR to_id = :nid)"),
            {"rid": release_id, "nid": node_id},
        ).rowcount
        self.connection.execute(
            text("DELETE FROM release_memberships WHERE release_id = :rid"
                 " AND (event_id = :nid OR node_id = :nid)"),
            {"rid": release_id, "nid": node_id},
        )
        self.connection.execute(
            text("DELETE FROM release_chunks WHERE release_id = :rid"
                 " AND (event_id = :nid"
                 "      OR JSON_CONTAINS(dependencies_json, JSON_QUOTE(:nid)))"),
            {"rid": release_id, "nid": node_id},
        )
        self.connection.execute(
            text("DELETE FROM release_nodes WHERE release_id = :rid AND node_id = :nid"),
            {"rid": release_id, "nid": node_id},
        )
        return int(removed or 0)

    # ---------- 人工保护 ----------

    def put_guard(
        self,
        release_id: str,
        node_id: str,
        decision: str,
        match_keys: Sequence[str],
        decided_by: str,
        decided_at,
    ) -> None:
        """写入人工保护标记。

        ``PINNED`` = 人工锁定，**不被模型抽取覆盖**；
        ``TOMBSTONE`` = 已删除标记，事实**不自动回流**。
        """

        self.connection.execute(
            text(
                "INSERT INTO release_entity_guards ("
                "  release_id, node_id, decision, match_keys_json, decided_by, decided_at"
                ") VALUES (:rid, :node_id, :decision, :keys, :by, :at)"
                " ON DUPLICATE KEY UPDATE decision = VALUES(decision),"
                "  match_keys_json = VALUES(match_keys_json),"
                "  decided_by = VALUES(decided_by), decided_at = VALUES(decided_at)"
            ),
            {
                "rid": release_id,
                "node_id": node_id,
                "decision": decision,
                "keys": dumps(list(match_keys)),
                "by": decided_by,
                "at": decided_at,
            },
        )

    def guards(self, release_id: str) -> list[dict[str, Any]]:
        rows = self.connection.execute(
            text(
                "SELECT node_id, decision, match_keys_json, decided_by, decided_at"
                " FROM release_entity_guards WHERE release_id = :rid ORDER BY node_id"
            ),
            {"rid": release_id},
        ).mappings()
        return [
            {
                "node_id": str(row["node_id"]),
                "decision": str(row["decision"]),
                "match_keys": loads(row["match_keys_json"], []),
                "decided_by": str(row["decided_by"]),
            }
            for row in rows
        ]

    def guard_for(self, release_id: str, node_id: str) -> dict[str, Any] | None:
        for guard in self.guards(release_id):
            if guard["node_id"] == node_id:
                return guard
        return None

    # ---------- 读取 ----------

    def read_nodes(self, release_id: str) -> list[NodeRecord]:
        rows = self.connection.execute(
            text(
                "SELECT node_id, node_type, business_key, name, aliases_json,"
                " properties_json, entity_revision FROM release_nodes"
                " WHERE release_id = :rid ORDER BY node_id"
            ),
            {"rid": release_id},
        ).mappings()
        return [
            NodeRecord(
                node_id=str(row["node_id"]),
                node_type=str(row["node_type"]),
                business_key=str(row["business_key"]),
                name=str(row["name"]),
                aliases=tuple(loads(row["aliases_json"], [])),
                properties=loads(row["properties_json"], {}),
            )
            for row in rows
        ]

    def read_relations(self, release_id: str) -> list[RelationRecord]:
        rows = self.connection.execute(
            text(
                "SELECT relation_id, relation_type, from_id, to_id, properties_json,"
                " assertion_json FROM release_relations"
                " WHERE release_id = :rid ORDER BY relation_id"
            ),
            {"rid": release_id},
        ).mappings()
        return [
            RelationRecord(
                relation_id=str(row["relation_id"]),
                relation_type=str(row["relation_type"]),
                from_id=str(row["from_id"]),
                to_id=str(row["to_id"]),
                properties=loads(row["properties_json"], {}),
                assertion=loads(row["assertion_json"], {}),
            )
            for row in rows
        ]

    def read_chunks(self, release_id: str) -> list[ChunkRecord]:
        rows = self.connection.execute(
            text(
                "SELECT unit_id, unit_kind, event_id, document_id, source_kind,"
                " evidence_level, subdomain, content, dependencies_json"
                " FROM release_chunks WHERE release_id = :rid ORDER BY unit_id"
            ),
            {"rid": release_id},
        ).mappings()
        return [
            ChunkRecord(
                unit_id=str(row["unit_id"]),
                unit_kind=str(row["unit_kind"]),
                event_id=row["event_id"],
                document_id=row["document_id"],
                source_kind=str(row["source_kind"]),
                evidence_level=str(row["evidence_level"]),
                subdomain=str(row["subdomain"]),
                content=str(row["content"]),
                dependencies=tuple(loads(row["dependencies_json"], [])),
            )
            for row in rows
        ]

    def entity_revision(self, release_id: str, node_id: str) -> int | None:
        value = self.connection.execute(
            text(
                "SELECT entity_revision FROM release_nodes"
                " WHERE release_id = :rid AND node_id = :nid"
            ),
            {"rid": release_id, "nid": node_id},
        ).scalar_one_or_none()
        return int(value) if value is not None else None

    def read_bundle(self, release_id: str, runtime) -> KnowledgeBundle:
        """读回一个知识代的内容包。

        用于**幂等比对**——重试发布时，确认新旧内容包指纹一致，
        避免重复发布。
        """

        from app.domain.knowledge_bundle import build_bundle

        summary = self.get_release(release_id)
        if summary is None:
            raise RepositoryError(f"知识代不存在：{release_id}")
        event_rows = self.connection.execute(
            text(
                "SELECT DISTINCT event_id FROM release_memberships"
                " WHERE release_id = :rid ORDER BY event_id"
            ),
            {"rid": release_id},
        ).scalars()
        return build_bundle(
            runtime,
            schema_version=summary.schema_version,
            nodes=self.read_nodes(release_id),
            relations=self.read_relations(release_id),
            chunks=self.read_chunks(release_id),
            event_ids=[str(item) for item in event_rows],
            base_release_id=summary.base_release_id,
        )
