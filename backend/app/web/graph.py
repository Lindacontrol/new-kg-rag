"""图谱浏览与节点维护 API（P7）。

- 只读接口（概览/搜索/节点详情/邻居）：登录用户可用，只读活动代，不改图谱。
- 维护接口（增改删/关联/保护）：仅管理员，经 CSRF 校验。
"""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field

from app.services.node_admin import NodeAdminError, NodeAdminService


class NodeCreateBody(BaseModel):
    node_type: str = Field(min_length=1, max_length=48)
    business_key: str = Field(min_length=1, max_length=512)
    name: str = Field(min_length=1, max_length=512)
    properties: dict[str, Any] = Field(default_factory=dict)
    aliases: list[str] = Field(default_factory=list, max_length=32)
    idempotency_key: str | None = Field(default=None, max_length=128)


class NodeUpdateBody(BaseModel):
    expected_revision: int = Field(ge=1)
    name: str | None = Field(default=None, min_length=1, max_length=512)
    aliases: list[str] | None = Field(default=None, max_length=32)
    properties: dict[str, Any] | None = None
    idempotency_key: str | None = Field(default=None, max_length=128)


class NodeDeleteBody(BaseModel):
    preview_token: str = Field(min_length=1, max_length=128)
    expected_revision: int = Field(ge=1)
    idempotency_key: str | None = Field(default=None, max_length=128)


class RelationCreateBody(BaseModel):
    relation_type: str = Field(min_length=1, max_length=48)
    from_id: str = Field(min_length=1, max_length=64)
    to_id: str = Field(min_length=1, max_length=64)
    properties: dict[str, Any] = Field(default_factory=dict)
    idempotency_key: str | None = Field(default=None, max_length=128)


class PinBody(BaseModel):
    match_keys: list[str] | None = Field(default=None, max_length=16)


def _http(exc: NodeAdminError) -> HTTPException:
    return HTTPException(exc.status_code, detail={"code": "node_admin_error", "message": str(exc)})


def create_graph_router(get_connection, current_user, require_csrf, *, runtime_factory) -> APIRouter:
    """``runtime_factory(connection) -> NodeAdminService``。"""

    router = APIRouter(prefix="/graph", tags=["graph"])

    def service(connection) -> NodeAdminService:
        return runtime_factory(connection)

    # ---------- 只读 ----------

    @router.get("/overview")
    def overview(limit: int = 200, offset: int = 0, cursor: str | None = None,
                 actor=Depends(current_user), connection=Depends(get_connection)):
        try:
            return service(connection).overview(actor, limit=limit, offset=offset, cursor=cursor)
        except NodeAdminError as exc:
            raise _http(exc) from exc

    @router.get("/search")
    def search(q: str = "", node_type: str | None = None, limit: int = 50, offset: int = 0,
               cursor: str | None = None,
               actor=Depends(current_user), connection=Depends(get_connection)):
        try:
            return service(connection).search(actor, q, node_type=node_type,
                                              limit=limit, offset=offset, cursor=cursor)
        except NodeAdminError as exc:
            raise _http(exc) from exc

    @router.get("/node/{node_id}")
    def node_detail(node_id: str, depth: int = 1, actor=Depends(current_user),
                    connection=Depends(get_connection)):
        try:
            return service(connection).node_detail(actor, node_id, depth=depth)
        except NodeAdminError as exc:
            raise _http(exc) from exc

    @router.get("/meta")
    def graph_meta(actor=Depends(current_user), connection=Depends(get_connection)):
        try:
            return service(connection).graph_meta(actor)
        except NodeAdminError as exc:
            raise _http(exc) from exc

    @router.get("/subgraph/{node_id}")
    def subgraph(node_id: str, depth: int = 1, limit: int = 100, actor=Depends(current_user), connection=Depends(get_connection)):
        try:
            return service(connection).subgraph(actor, node_id, depth=depth, limit=limit)
        except NodeAdminError as exc:
            raise _http(exc) from exc

    @router.get("/node/{node_id}/neighbors")
    def neighbors(node_id: str, depth: int = 1, actor=Depends(current_user),
                  connection=Depends(get_connection)):
        try:
            detail = service(connection).node_detail(actor, node_id, depth=depth)
            return detail["neighbors"]
        except NodeAdminError as exc:
            raise _http(exc) from exc

    # ---------- 维护 ----------

    @router.post("/nodes", dependencies=[Depends(require_csrf)])
    def create_node(body: NodeCreateBody, actor=Depends(current_user),
                    connection=Depends(get_connection)):
        try:
            return service(connection).create_node(
                actor, node_type=body.node_type, business_key=body.business_key,
                name=body.name, properties=body.properties, aliases=body.aliases,
                idempotency_key=body.idempotency_key)
        except NodeAdminError as exc:
            raise _http(exc) from exc

    @router.put("/nodes/{node_id}", dependencies=[Depends(require_csrf)])
    def update_node(node_id: str, body: NodeUpdateBody, actor=Depends(current_user),
                    connection=Depends(get_connection)):
        try:
            return service(connection).update_node(
                actor, node_id, expected_revision=body.expected_revision, name=body.name,
                aliases=body.aliases, properties=body.properties,
                idempotency_key=body.idempotency_key)
        except NodeAdminError as exc:
            raise _http(exc) from exc

    @router.get("/nodes/{node_id}/deletion-preview")
    def deletion_preview(node_id: str, actor=Depends(current_user),
                         connection=Depends(get_connection)):
        try:
            return service(connection).deletion_preview(actor, node_id)
        except NodeAdminError as exc:
            raise _http(exc) from exc

    @router.delete("/nodes/{node_id}", dependencies=[Depends(require_csrf)])
    def delete_node(node_id: str, body: NodeDeleteBody, actor=Depends(current_user),
                    connection=Depends(get_connection)):
        try:
            return service(connection).delete_node(
                actor, node_id, preview_token=body.preview_token,
                expected_revision=body.expected_revision,
                idempotency_key=body.idempotency_key)
        except NodeAdminError as exc:
            raise _http(exc) from exc

    @router.post("/relations", dependencies=[Depends(require_csrf)])
    def add_relation(body: RelationCreateBody, actor=Depends(current_user),
                     connection=Depends(get_connection)):
        try:
            return service(connection).add_relation(
                actor, relation_type=body.relation_type, from_id=body.from_id,
                to_id=body.to_id, properties=body.properties,
                idempotency_key=body.idempotency_key)
        except NodeAdminError as exc:
            raise _http(exc) from exc

    @router.delete("/relations/{relation_id}", dependencies=[Depends(require_csrf)])
    def remove_relation(relation_id: str, actor=Depends(current_user),
                        connection=Depends(get_connection)):
        try:
            return service(connection).remove_relation(actor, relation_id)
        except NodeAdminError as exc:
            raise _http(exc) from exc

    @router.post("/nodes/{node_id}/pin", dependencies=[Depends(require_csrf)])
    def pin_node(node_id: str, body: PinBody, actor=Depends(current_user),
                 connection=Depends(get_connection)):
        try:
            return service(connection).pin(actor, node_id, match_keys=body.match_keys)
        except NodeAdminError as exc:
            raise _http(exc) from exc

    @router.get("/conflicts")
    def pending_conflicts(limit: int = 100, actor=Depends(current_user),
                          connection=Depends(get_connection)):
        try:
            return {"conflicts": service(connection).pending_conflicts(actor, limit=limit)}
        except NodeAdminError as exc:
            raise _http(exc) from exc

    return router


__all__ = ["create_graph_router"]
