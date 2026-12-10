"""审计记录写入；禁止写入口令、令牌与正文。"""
from __future__ import annotations

import json
import re
from typing import Any

from sqlalchemy import text
from sqlalchemy.engine import Connection

_SECRET_KEY = re.compile(r"password|token|secret|api.?key|authorization|cookie|raw.?text|body", re.I)


def sanitize_detail(value: Any) -> Any:
    if isinstance(value, dict):
        return {str(k): "[REDACTED]" if _SECRET_KEY.search(str(k)) else sanitize_detail(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [sanitize_detail(v) for v in value]
    if value is None or isinstance(value, (bool, int, float, str)):
        return value
    return str(value)[:512]


class AuditRepository:
    def __init__(self, connection: Connection):
        self.connection = connection

    def record(self, *, actor_id: str, actor_role: str, action: str,
               object_kind: str, object_id: str = "", outcome: str,
               detail: dict[str, Any] | None = None, occurred_at) -> None:
        self.connection.execute(text(
            "INSERT INTO audit_log (occurred_at, actor_id, actor_role, action, object_kind, object_id, outcome, detail_json) "
            "VALUES (:at, :actor, :role, :action, :kind, :object_id, :outcome, :detail)"
        ), {"at": occurred_at, "actor": actor_id[:64], "role": actor_role,
            "action": action[:64], "kind": object_kind[:32], "object_id": object_id[:128],
            "outcome": outcome, "detail": json.dumps(sanitize_detail(detail or {}), ensure_ascii=False)})

    def list_records(self, *, limit: int = 100) -> list[dict[str, Any]]:
        limit = max(1, min(limit, 500))
        rows = self.connection.execute(text(
            "SELECT occurred_at, actor_id, actor_role, action, object_kind, object_id, outcome, detail_json "
            "FROM audit_log ORDER BY occurred_at DESC, audit_id DESC LIMIT :limit"
        ), {"limit": limit}).mappings().all()
        return [dict(row) for row in rows]


__all__ = ["AuditRepository", "sanitize_detail"]
