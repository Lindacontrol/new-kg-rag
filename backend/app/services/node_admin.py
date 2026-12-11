"""P7 图谱节点维护（管理员）：增、改、删、关联维护与人工保护。

对应 FR-NODE-01~06：

- 只操作**活动代**；每次修改是一次新的知识代（不可变代 + 三投影 CAS 切换），
  因此修改后问答检索与图谱查看同时生效，不会出现一半新一半旧。
- 判重按「节点类型 + 业务上下文（business_key）」，不按显示名称。
- 乐观并发：提交时比对 ``entity_revision``，过期请求要求刷新。
- 删除先预览影响；有阻断依赖时禁止删除；删除写 TOMBSTONE，
  已删事实重新出现时进入待发布冲突，不自动恢复。
- 人工保护：PINNED 不被模型抽取覆盖。
"""
from __future__ import annotations

import hashlib
import json
import uuid
from datetime import UTC, datetime, timedelta
from typing import Any, Iterable

from sqlalchemy import text

from app.domain.knowledge_bundle import (
    ChunkRecord,
    KnowledgeBundle,
    KnowledgeBundleError,
    NodeRecord,
    RelationRecord,
    build_bundle,
)
from app.repositories.knowledge import KnowledgeRepository, RepositoryError
from app.services.audit import AuditRepository
from app.services.graph_cursor import CursorError, CursorStaleError, GraphCursor, derive_cursor_secret
from app.services.release_service import ReleaseError, ReleaseService, WorkerLease


class NodeAdminError(RuntimeError):
    def __init__(self, message: str, status_code: int = 400):
        super().__init__(message)
        self.status_code = status_code


def _now() -> datetime:
    return datetime.now(UTC).replace(tzinfo=None)


def _json(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"), allow_nan=False)


def _revision_digest(relations: Iterable[dict[str, Any]]) -> str:
    text_value = "|".join(sorted(f"{r['relation_id']}:{r['from_id']}:{r['to_id']}" for r in relations))
    return hashlib.sha256(text_value.encode("utf-8")).hexdigest()


class NodeAdminService:
    """节点维护服务。

    ``release_factory(connection) -> ReleaseService``：把当前连接接到发布服务上，
    让维护改动与代切换在同一事务边界内完成。
    """

    def __init__(self, connection, runtime, *, release_factory=None,
                 graph=None, lexical=None, vector=None, cursor=None) -> None:
        self.connection = connection
        self.runtime = runtime
        self.knowledge = KnowledgeRepository(connection)
        self._release_factory = release_factory
        self._projections = {"graph": graph, "lexical": lexical, "vector": vector}
        self.cursor = cursor if cursor is not None else GraphCursor(derive_cursor_secret(runtime))

    # ---------- 权限与基础 ----------

    @staticmethod
    def _user(actor) -> Any:
        try:
            user = actor.user
        except AttributeError as exc:
            raise NodeAdminError("未认证", 401) from exc
        if not getattr(user, "enabled", True):
            raise NodeAdminError("账号已停用", 403)
        return user

    @classmethod
    def _admin(cls, actor) -> Any:
        user = cls._user(actor)
        if user.role != "admin":
            raise NodeAdminError("需要管理员权限", 403)
        return user

    def _active(self) -> str:
        release_id = self.knowledge.active_release_id()
        if not release_id:
            raise NodeAdminError("当前没有已发布的知识代", 409)
        state = self.knowledge.get_release(release_id)
        if state is None or state.state != "READY":
            raise NodeAdminError("活动知识代不可用", 409)
        return release_id

    def _release(self) -> ReleaseService:
        if self._release_factory is not None:
            return self._release_factory(self.connection)
        return ReleaseService(
            None, self.runtime, connection=self.connection,
            graph=self._projections["graph"], lexical=self._projections["lexical"],
            vector=self._projections["vector"],
        )

    def _audit(self, user, action: str, object_id: str, outcome: str, detail: dict | None = None) -> None:
        AuditRepository(self.connection).record(
            actor_id=user.user_id, actor_role=user.role, action=action,
            object_kind="graph_node", object_id=object_id, outcome=outcome,
            detail=detail or {}, occurred_at=_now())

    def _guard(self, release_id: str, node_id: str) -> dict[str, Any] | None:
        return self.knowledge.guard_for(release_id, node_id)

    @staticmethod
    def _ensure_not_tombstoned(guard: dict[str, Any] | None, node_id: str) -> None:
        if guard is not None and guard["decision"] == "TOMBSTONE":
            raise NodeAdminError(f"节点 {node_id} 已被人工删除，不能直接修改或恢复；"
                                 "请走待发布冲突处理", 409)

    # ---------- 查询 ----------

    def _page_offset(self, release_id: str, cursor: str | None, parameters: dict, offset: int) -> int:
        if not cursor:
            return int(offset or 0)
        try:
            return self.cursor.decode(cursor, release_id=release_id, parameters=parameters)
        except CursorStaleError as exc:
            raise NodeAdminError(str(exc), 409) from exc
        except CursorError as exc:
            raise NodeAdminError(str(exc), 400) from exc

    def _next_cursor(self, release_id: str, parameters: dict, next_offset: int, has_more: bool) -> str | None:
        if not has_more:
            return None
        return self.cursor.encode(release_id=release_id, offset=next_offset, parameters=parameters)

    def overview(self, actor, *, limit: int = 200, offset: int = 0, cursor: str | None = None) -> dict[str, Any]:
        self._user(actor)
        release_id = self._active()
        limit = max(1, min(int(limit or 200), 1000))
        parameters = {"op": "overview", "limit": limit}
        page_offset = self._page_offset(release_id, cursor, parameters, offset)
        result = self.knowledge.overview(release_id, limit=limit, offset=page_offset)
        next_offset = page_offset + len(result.get("nodes") or [])
        result["next_cursor"] = self._next_cursor(release_id, parameters, next_offset, bool(result.get("truncated")))
        return result

    def subgraph(self, actor, node_id: str, *, depth: int = 1, limit: int = 100) -> dict[str, Any]:
        self._user(actor)
        if self.knowledge.get_node(self._active(), node_id) is None:
            raise NodeAdminActionNotFound(node_id)
        return self.knowledge.subgraph(self._active(), node_id, depth=depth, limit=limit)

    def graph_meta(self, actor) -> dict[str, Any]:
        self._user(actor)
        return self.knowledge.graph_meta(self._active())

    def search(self, actor, query: str = "", *, node_type: str | None = None,
               limit: int = 50, offset: int = 0, cursor: str | None = None) -> dict[str, Any]:
        self._user(actor)
        release_id = self._active()
        limit = max(1, min(int(limit or 50), 500))
        parameters = {"op": "search", "q": hashlib.sha256((query or "").strip().casefold().encode("utf-8")).hexdigest(),
                      "type": node_type, "limit": limit}
        page_offset = self._page_offset(release_id, cursor, parameters, offset)
        # 多取 1 条判断是否还有下一页，避免“恰好满页”误报 truncated。
        fetched = self.knowledge.search_nodes(release_id, query, node_type=node_type,
                                              limit=limit + 1, offset=page_offset)
        has_more = len(fetched) > limit
        nodes = fetched[:limit]
        # 搜索结果一并返回结果节点之间的边，否则画布只有孤点（旧项目搜索即带边）。
        ids = {n["node_id"] for n in nodes}
        edges: list[dict[str, Any]] = []
        for node in nodes:
            for rel in self.knowledge.relations_of(release_id, node["node_id"]):
                if rel["from_id"] in ids and rel["to_id"] in ids:
                    edges.append(rel)
        seen: set[str] = set()
        uniq_edges = []
        for e in edges:
            if e["relation_id"] not in seen:
                seen.add(e["relation_id"])
                uniq_edges.append(e)
        next_offset = page_offset + len(nodes)
        return {"release_id": release_id, "nodes": nodes, "edges": uniq_edges,
                "truncated": has_more,
                "next_cursor": self._next_cursor(release_id, parameters, next_offset, has_more),
                "offset": page_offset}

    def node_detail(self, actor, node_id: str, *, depth: int = 1) -> dict[str, Any]:
        user = self._user(actor)
        release_id = self._active()
        node = self.knowledge.get_node(release_id, node_id)
        if node is None:
            raise NodeAdminActionNotFound(node_id)
        detail: dict[str, Any] = {
            "release_id": release_id, "node": node,
            "neighbors": self.knowledge.neighbors(release_id, node_id, depth=depth),
        }
        if user.role == "admin":
            # 保护标记与删除依赖只对维护者有意义。
            detail["guard"] = self._guard(release_id, node_id)
            detail["blocking"] = self.knowledge.blocking_dependencies(release_id, node_id)
            detail["can_edit"] = True
        else:
            detail["can_edit"] = False
        return detail

    # ---------- 修改 ----------

    def _publish_change(self, user, release_id: str, bundle: KnowledgeBundle,
                        idempotency_key: str) -> tuple[str, str]:
        """把改动发布为一个新代并切换；失败时旧代保持可用。"""

        job_id = "job:" + uuid.uuid4().hex
        token = uuid.uuid4().hex
        now = _now()
        self.connection.execute(text(
            "INSERT INTO jobs (job_id, kind, document_id, actor_id, status, phase,"
            " request_json, revision, attempt, lease_token, lease_expires_at, created_at, updated_at,"
            " base_release_id)"
            " VALUES (:job, :kind, NULL, :actor, 'RUNNING', 'PUBLISH', :req, 1, 1, :token,"
            " :expires, :now, :now, :base)"),
            {"job": job_id, "kind": self._job_kind, "actor": user.user_id,
             "req": _json({"idempotency_key": idempotency_key, "node": self._job_object}),
             "token": token, "expires": now + timedelta(minutes=5), "now": now,
             "base": release_id})
        lease = WorkerLease.for_job(job_id, token, user.user_id)
        service = self._release()
        try:
            new_release = service.build_release(
                bundle, lease=lease, actor_id=user.user_id,
                idempotency_key=idempotency_key, note=self._job_note)
            states = service.project_release(new_release, bundle)
            failed = [kind for kind, state in states.items() if state == "FAILED"]
            if failed:
                raise NodeAdminError(f"投影失败（{', '.join(failed)}），旧代保持可用", 500)
            service.activate_release(new_release)
        except ReleaseError as exc:
            self.connection.execute(
                text("UPDATE jobs SET status='FAILED', error_message=:msg, updated_at=:now"
                     " WHERE job_id=:job"), {"msg": str(exc)[:500], "now": _now(), "job": job_id})
            raise NodeAdminError(str(exc), 409) from exc
        self.connection.execute(
            text("UPDATE jobs SET status='SUCCEEDED', target_release_id=:target,"
                 " updated_at=:now WHERE job_id=:job"),
            {"target": new_release, "now": _now(), "job": job_id})
        return new_release, job_id

    _job_kind = "NODE_EDIT"
    _job_note = ""
    _job_object: dict[str, Any] = {}

    def _read_all(self, release_id: str) -> tuple[list[NodeRecord], list[RelationRecord], list[ChunkRecord]]:
        return (self.knowledge.read_nodes(release_id),
                self.knowledge.read_relations(release_id),
                self.knowledge.read_chunks(release_id))

    def _bundle(self, release_id: str, *, nodes=None, relations=None, chunks=None,
                event_ids: Iterable[str] = ()) -> KnowledgeBundle:
        base_nodes, base_relations, base_chunks = self._read_all(release_id)
        return build_bundle(
            self.runtime,
            schema_version=self.knowledge.get_release(release_id).schema_version,
            nodes=base_nodes if nodes is None else nodes,
            relations=base_relations if relations is None else relations,
            chunks=base_chunks if chunks is None else chunks,
            event_ids=list(event_ids),
            base_release_id=release_id,
        )

    def _event_ids(self, release_id: str) -> list[str]:
        rows = self.connection.execute(
            text("SELECT DISTINCT event_id FROM release_memberships WHERE release_id = :rid"),
            {"rid": release_id},
        ).scalars()
        return [str(item) for item in rows]

    # 新增 --------------------------------------------------------------

    def create_node(self, actor, *, node_type: str, business_key: str, name: str,
                    properties: dict[str, Any], aliases: list[str] | None = None,
                    idempotency_key: str | None = None) -> dict[str, Any]:
        user = self._admin(actor)
        release_id = self._active()
        name = (name or "").strip()
        business_key = (business_key or "").strip()
        if not name or not business_key:
            raise NodeAdminError("名称与业务键不能为空")
        self.runtime.validate_node(node_type, properties)
        if node_type == "Observation":
            self.runtime.validate_observation(node_type, properties)
        existing = self.knowledge.search_nodes(release_id, business_key, node_type=node_type)
        if any(item["business_key"] == business_key for item in existing):
            raise NodeAdminError("同一类型下已存在相同业务键的节点（按上下文判重）", 409)

        node_id = "n:" + uuid.uuid4().hex
        node = NodeRecord(node_id=node_id, node_type=node_type, business_key=business_key,
                          name=name, aliases=tuple(aliases or []), properties=dict(properties))
        nodes = self.knowledge.read_nodes(release_id) + [node]
        bundle = self._bundle(release_id, nodes=nodes, event_ids=self._event_ids(release_id))
        self._job_kind = "NODE_CREATE"
        self._job_note = f"新增节点 {node_id}"
        self._job_object = {"node_id": node_id, "node_type": node_type}
        new_release, _job_id = self._publish_change(
            user, release_id, bundle, idempotency_key or uuid.uuid4().hex)
        self._audit(user, "node.create", node_id, "ALLOWED",
                    {"release_id": new_release, "node_type": node_type})
        return {"node_id": node_id, "release_id": new_release}

    # 编辑 --------------------------------------------------------------

    def update_node(self, actor, node_id: str, *, expected_revision: int,
                    name: str | None = None, aliases: list[str] | None = None,
                    properties: dict[str, Any] | None = None,
                    idempotency_key: str | None = None) -> dict[str, Any]:
        user = self._admin(actor)
        release_id = self._active()
        node = self.knowledge.get_node(release_id, node_id)
        if node is None:
            raise NodeAdminActionNotFound(node_id)
        self._ensure_not_tombstoned(self._guard(release_id, node_id), node_id)
        if int(node["entity_revision"]) != int(expected_revision):
            raise NodeAdminError("节点已被修改，请刷新后重试", 409)
        merged_properties = dict(node["properties"])
        if properties is not None:
            merged_properties.update(properties)
            self.runtime.validate_node(node["node_type"], merged_properties)
        merged_aliases = tuple(node["aliases"] if aliases is None else aliases)
        updated = NodeRecord(
            node_id=node_id, node_type=node["node_type"],
            business_key=node["business_key"],
            name=(name or node["name"]).strip(), aliases=merged_aliases,
            properties=merged_properties,
        )
        nodes = [updated if item.node_id == node_id else item
                 for item in self.knowledge.read_nodes(release_id)]
        bundle = self._bundle(release_id, nodes=nodes, event_ids=self._event_ids(release_id))
        self._job_kind = "NODE_EDIT"
        self._job_note = f"编辑节点 {node_id}"
        self._job_object = {"node_id": node_id}
        new_release, _job_id = self._publish_change(
            user, release_id, bundle, idempotency_key or uuid.uuid4().hex)
        self._audit(user, "node.edit", node_id, "ALLOWED", {"release_id": new_release})
        return {"node_id": node_id, "release_id": new_release}

    # 删除 --------------------------------------------------------------

    def deletion_preview(self, actor, node_id: str) -> dict[str, Any]:
        user = self._admin(actor)
        release_id = self._active()
        node = self.knowledge.get_node(release_id, node_id)
        if node is None:
            raise NodeAdminActionNotFound(node_id)
        self._ensure_not_tombstoned(self._guard(release_id, node_id), node_id)
        blocking = self.knowledge.blocking_dependencies(release_id, node_id)
        relations = self.knowledge.relations_of(release_id, node_id)
        digest = _revision_digest(relations)
        token = uuid.uuid4().hex
        token_digest = hashlib.sha256(token.encode()).hexdigest()
        blocked = len(blocking["blocking"])
        self.connection.execute(text(
            "INSERT INTO deletion_previews (token_digest, actor_id, node_id, release_id,"
            " entity_revision, dependency_digest, blocked_count, expires_at)"
            " VALUES (:digest, :actor, :node, :release, :rev, :dep, :blocked, :expires)"),
            {"digest": token_digest, "actor": user.user_id, "node": node_id,
             "release": release_id, "rev": int(node["entity_revision"]),
             "dep": digest, "blocked": blocked,
             "expires": _now() + timedelta(minutes=10)})
        return {"token": token, "node": {"node_id": node_id, "name": node["name"],
                                         "node_type": node["node_type"],
                                         "entity_revision": int(node["entity_revision"])},
                "affected_relations": len(relations),
                "removed_with_node": {"relations": len(blocking["relations"]),
                                      "memberships": len(blocking["memberships"]),
                                      "units": len(blocking["units"])},
                "blocking": blocking["blocking"], "blocked": blocked > 0,
                "message": ("存在阻断依赖，请先修复后再删除" if blocked else "可以删除")}

    def delete_node(self, actor, node_id: str, *, preview_token: str,
                    expected_revision: int,
                    idempotency_key: str | None = None) -> dict[str, Any]:
        user = self._admin(actor)
        release_id = self._active()
        node = self.knowledge.get_node(release_id, node_id)
        if node is None:
            raise NodeAdminActionNotFound(node_id)
        self._ensure_not_tombstoned(self._guard(release_id, node_id), node_id)
        if int(node["entity_revision"]) != int(expected_revision):
            raise NodeAdminError("节点已被修改，请刷新后重试", 409)
        token_digest = hashlib.sha256(preview_token.encode()).hexdigest()
        preview = self.connection.execute(text(
            "SELECT node_id, release_id, entity_revision, dependency_digest, blocked_count,"
            " expires_at, consumed_by_job_id FROM deletion_previews"
            " WHERE token_digest = :digest AND actor_id = :actor FOR UPDATE"),
            {"digest": token_digest, "actor": user.user_id}).mappings().first()
        if preview is None:
            raise NodeAdminError("删除预览无效或已过期，请重新预览", 409)
        if preview["consumed_by_job_id"] is not None:
            raise NodeAdminError("该删除预览已被使用", 409)
        if preview["expires_at"] <= _now():
            raise NodeAdminError("删除预览已过期，请重新预览", 409)
        if (preview["node_id"] != node_id or preview["release_id"] != release_id
                or int(preview["entity_revision"]) != int(expected_revision)):
            raise NodeAdminError("预览与实际状态不一致，请重新预览", 409)
        relations = self.knowledge.relations_of(release_id, node_id)
        if _revision_digest(relations) != preview["dependency_digest"]:
            raise NodeAdminError("关联关系在预览后发生变化，请重新预览", 409)
        if int(preview["blocked_count"]) > 0:
            raise NodeAdminError("存在阻断依赖，禁止删除；请先修复", 409)

        # 新代 = 当前代去掉该节点及其关联边/归属/检索单元。
        nodes = [n for n in self.knowledge.read_nodes(release_id) if n.node_id != node_id]
        relation_ids = {r["relation_id"] for r in relations}
        relations_records = [r for r in self.knowledge.read_relations(release_id)
                             if r.relation_id not in relation_ids]
        chunks = [c for c in self.knowledge.read_chunks(release_id)
                  if c.event_id != node_id and node_id not in c.dependencies]
        event_ids = [event for event in self._event_ids(release_id) if event != node_id]

        # TOMBSTONE 在构建前写入旧代：build_release 会把旧代的保护标记
        # 原样继承到新代（PINNED/TOMBSTONE 不因换代丢失），
        # 而 release_ready_guard 会拦住“墓碑节点仍是活动节点”的发布。
        self.knowledge.put_guard(
            release_id, node_id, "TOMBSTONE",
            [node["business_key"], node["name"]], user.user_id, _now())
        try:
            bundle = self._bundle(release_id, nodes=nodes, relations=relations_records,
                                  chunks=chunks, event_ids=event_ids)
            self._job_kind = "NODE_DELETE"
            self._job_note = f"删除节点 {node_id}"
            self._job_object = {"node_id": node_id, "preview_digest": token_digest}
            new_release, job_id = self._publish_change(
                user, release_id, bundle, idempotency_key or uuid.uuid4().hex)
        except Exception:
            # 发布失败：撤销墓碑，避免旧代被留在“已删除”状态。
            self.connection.execute(
                text("DELETE FROM release_entity_guards"
                     " WHERE release_id = :rid AND node_id = :nid"),
                {"rid": release_id, "nid": node_id})
            raise
        # 预览一次性使用：记下消费它的任务（外键要求任务行已存在）。
        self.connection.execute(
            text("UPDATE deletion_previews SET consumed_by_job_id = :job"
                 " WHERE token_digest = :digest"),
            {"job": job_id, "digest": token_digest})
        self._audit(user, "node.delete", node_id, "ALLOWED",
                    {"release_id": new_release, "preview_digest": token_digest})
        return {"node_id": node_id, "release_id": new_release, "deleted": True}

    # 关联维护 ----------------------------------------------------------

    def add_relation(self, actor, *, relation_type: str, from_id: str, to_id: str,
                     properties: dict[str, Any] | None = None,
                     idempotency_key: str | None = None) -> dict[str, Any]:
        user = self._admin(actor)
        release_id = self._active()
        source = self.knowledge.get_node(release_id, from_id)
        target = self.knowledge.get_node(release_id, to_id)
        if source is None or target is None:
            raise NodeAdminError("关系两端必须都存在", 404)
        for node in (source, target):
            self._ensure_not_tombstoned(self._guard(release_id, node["node_id"]), node["node_id"])
        self.runtime.validate_relation(
            relation_type, source["node_type"], target["node_type"],
            from_asset_class=source["properties"].get("asset_class"),
            to_asset_class=target["properties"].get("asset_class"))
        for relation in self.knowledge.relations_of(release_id, from_id):
            if (relation["relation_type"] == relation_type and relation["to_id"] == to_id):
                raise NodeAdminError("同样的关系已存在", 409)
        relation_id = "r:" + uuid.uuid4().hex
        relation = RelationRecord(
            relation_id=relation_id, relation_type=relation_type,
            from_id=from_id, to_id=to_id, properties=dict(properties or {}),
            assertion={"statement_kind": "manual_assertion", "fact_state": "present",
                       "certainty": "asserted", "available_stage": "S1",
                       "availability_basis": "manual_maintenance",
                       "review_status": "manually_reviewed"})
        self.runtime.validate_assertion(relation.assertion)
        relations = self.knowledge.read_relations(release_id) + [relation]
        bundle = self._bundle(release_id, relations=relations, event_ids=self._event_ids(release_id))
        self._job_kind = "NODE_EDIT"
        self._job_note = f"新增关系 {relation_id}"
        self._job_object = {"relation_id": relation_id}
        new_release, _job_id = self._publish_change(
            user, release_id, bundle, idempotency_key or uuid.uuid4().hex)
        self._audit(user, "relation.create", relation_id, "ALLOWED", {"release_id": new_release})
        return {"relation_id": relation_id, "release_id": new_release}

    def remove_relation(self, actor, relation_id: str,
                        idempotency_key: str | None = None) -> dict[str, Any]:
        user = self._admin(actor)
        release_id = self._active()
        relations = self.knowledge.read_relations(release_id)
        if not any(r.relation_id == relation_id for r in relations):
            raise NodeAdminError("关系不存在", 404)
        remaining = [r for r in relations if r.relation_id != relation_id]
        bundle = self._bundle(release_id, relations=remaining, event_ids=self._event_ids(release_id))
        self._job_kind = "NODE_EDIT"
        self._job_note = f"移除关系 {relation_id}"
        self._job_object = {"relation_id": relation_id}
        new_release, _job_id = self._publish_change(
            user, release_id, bundle, idempotency_key or uuid.uuid4().hex)
        self._audit(user, "relation.delete", relation_id, "ALLOWED", {"release_id": new_release})
        return {"relation_id": relation_id, "release_id": new_release}

    # 人工保护 ----------------------------------------------------------

    def pin(self, actor, node_id: str, *, match_keys: list[str] | None = None) -> dict[str, Any]:
        user = self._admin(actor)
        release_id = self._active()
        node = self.knowledge.get_node(release_id, node_id)
        if node is None:
            raise NodeAdminActionNotFound(node_id)
        self.knowledge.put_guard(release_id, node_id, "PINNED",
                                 match_keys or [node["business_key"], node["name"]],
                                 user.user_id, _now())
        self._audit(user, "node.pin", node_id, "ALLOWED", {"release_id": release_id})
        return {"node_id": node_id, "decision": "PINNED", "release_id": release_id}

    def pending_conflicts(self, actor, *, limit: int = 100) -> list[dict[str, Any]]:
        """已删事实重新出现：待发布冲突（不自动恢复）。"""

        self._admin(actor)
        release_id = self._active()
        guards = self.knowledge.guards(release_id)
        # 已删除的节点不在活动代里；冲突是“被删的事实又以新节点身份出现”，
        # 按墓碑记录的匹配键（业务键/名称）识别，且新节点本身没有墓碑。
        live_tombstones = {g["node_id"] for g in guards if g["decision"] == "TOMBSTONE"}
        keys = {key for g in guards if g["decision"] == "TOMBSTONE"
                for key in g["match_keys"]}
        if not keys:
            return []
        keys = sorted(keys)
        placeholders = ", ".join(f":key{i}" for i in range(len(keys)))
        params: dict[str, Any] = {"rid": release_id, "limit": limit}
        params.update({f"key{i}": value for i, value in enumerate(keys)})
        rows = self.connection.execute(
            text("SELECT node_id, node_type, business_key, name FROM release_nodes"
                 f" WHERE release_id = :rid AND (business_key IN ({placeholders})"
                 f" OR name IN ({placeholders})) LIMIT :limit"),
            params).mappings().all()
        return [{"node_id": r["node_id"], "node_type": r["node_type"],
                 "business_key": r["business_key"], "name": r["name"],
                 "reason": "已人工删除的节点重新出现，需人工裁定"}
                for r in rows if r["node_id"] not in live_tombstones]


class NodeAdminActionNotFound(NodeAdminError):
    def __init__(self, node_id: str):
        super().__init__(f"节点不存在：{node_id}", 404)


__all__ = ["NodeAdminError", "NodeAdminService"]
