"""组装图谱浏览 / 节点维护服务（P7）。

维护改动走完整的「新代 + 三投影 + CAS 切换」，因此这里复用与文档发布
同一套投影工厂。
"""
from __future__ import annotations

from app.services.documents_service import runtime_from_settings
from app.services.live_projections import build_projections
from app.services.graph_cursor import GraphCursor, derive_cursor_secret
from app.services.node_admin import NodeAdminService
from app.services.release_service import ReleaseService

__all__ = ["build_node_admin_service"]


def build_node_admin_service(connection, settings) -> NodeAdminService:
    runtime = runtime_from_settings(settings)

    try:
        projections = build_projections(settings)
    except RuntimeError:
        # 投影未配置：读取可正常工作，写操作会因投影失败被拒绝（不假装成功）。
        projections = {}

    def release_factory(conn) -> ReleaseService:
        return ReleaseService(
            conn.engine,
            runtime,
            connection=conn,
            graph=projections.get("graph"),
            lexical=projections.get("lexical"),
            vector=projections.get("vector"),
        )

    return NodeAdminService(connection, runtime, release_factory=release_factory,
                            cursor=GraphCursor(derive_cursor_secret(settings)))
