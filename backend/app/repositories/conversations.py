from __future__ import annotations

import base64
import json
import uuid
from datetime import datetime, timezone
from typing import Any

from sqlalchemy import text


def _json(value: Any) -> str:
    # 附件传给本层时是原始字节：落库前统一转成 base64 文本，
    # 读回时仍是可再次提交的字符串。
    return json.dumps(_encode_bytes(value), ensure_ascii=False,
                      separators=(",", ":"), allow_nan=False)


def _encode_bytes(value: Any) -> Any:
    if isinstance(value, (bytes, bytearray)):
        return base64.b64encode(bytes(value)).decode("ascii")
    if isinstance(value, dict):
        return {key: _encode_bytes(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_encode_bytes(item) for item in value]
    return value


def _loads(value: Any, default: Any) -> Any:
    if value is None:
        return default
    if isinstance(value, (dict, list)):
        return value
    return json.loads(value)


def _now() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


class ConversationRepository:
    """Persistence adapter for the conversation/message tables."""

    def __init__(self, connection):
        self.connection = connection

    def _conversation(self, row):
        if row is None:
            return None
        result = dict(row)
        return result

    def create(self, owner_id: str, title: str = "", intent_class: str = "", active_release_id: str | None = None) -> dict:
        conversation_id = uuid.uuid4().hex
        now = _now()
        self.connection.execute(text("""INSERT INTO conversations
            (conversation_id, owner_id, title, intent_class, active_release_id, created_at, updated_at)
            VALUES (:id, :owner, :title, :intent, :release, :created, :updated)"""),
            {"id": conversation_id, "owner": owner_id, "title": title[:255], "intent": intent_class,
             "release": active_release_id, "created": now, "updated": now})
        return {"conversation_id": conversation_id, "owner_id": owner_id, "title": title[:255],
                "intent_class": intent_class, "active_release_id": active_release_id,
                "created_at": now, "updated_at": now}

    def get(self, conversation_id: str, owner_id: str) -> dict | None:
        row = self.connection.execute(text("SELECT * FROM conversations WHERE conversation_id=:id AND owner_id=:owner"),
                                      {"id": conversation_id, "owner": owner_id}).mappings().first()
        return self._conversation(row)

    def list(self, owner_id: str) -> list[dict]:
        rows = self.connection.execute(text("SELECT * FROM conversations WHERE owner_id=:owner ORDER BY updated_at DESC"),
                                       {"owner": owner_id}).mappings()
        return [self._conversation(r) for r in rows]

    def update(self, conversation_id: str, owner_id: str, **fields) -> dict | None:
        allowed = {k: v for k, v in fields.items() if k in {"title", "intent_class", "summary_text", "summary_turns", "active_release_id"}}
        if not allowed:
            return self.get(conversation_id, owner_id)
        allowed["updated_at"] = _now()
        assignments = ", ".join(f"{k}=:{k}" for k in allowed)
        allowed.update({"id": conversation_id, "owner": owner_id})
        self.connection.execute(text(f"UPDATE conversations SET {assignments} WHERE conversation_id=:id AND owner_id=:owner"), allowed)
        return self.get(conversation_id, owner_id)

    def delete(self, conversation_id: str, owner_id: str) -> bool:
        # The schema intentionally does not rely on ON DELETE CASCADE.
        self.connection.execute(text("DELETE m FROM messages m JOIN conversations c ON c.conversation_id=m.conversation_id WHERE c.conversation_id=:id AND c.owner_id=:owner"),
                                {"id": conversation_id, "owner": owner_id})
        result = self.connection.execute(text("DELETE FROM conversations WHERE conversation_id=:id AND owner_id=:owner"),
                                         {"id": conversation_id, "owner": owner_id})
        return result.rowcount == 1

    def delete_turn(self, conversation_id: str, owner_id: str, turn_index: int) -> None:
        self.connection.execute(text("DELETE m FROM messages m JOIN conversations c ON c.conversation_id=m.conversation_id WHERE m.conversation_id=:id AND m.turn_index=:turn AND c.owner_id=:owner AND m.role='assistant'"),
                                {"id": conversation_id, "turn": turn_index, "owner": owner_id})

    def delete_turn_messages(self, conversation_id: str, owner_id: str, turn_index: int) -> None:
        """删除某一轮的全部消息（编辑重问覆盖写之前用）。"""

        self.connection.execute(
            text("DELETE m FROM messages m JOIN conversations c"
                 " ON c.conversation_id=m.conversation_id"
                 " WHERE m.conversation_id=:id AND m.turn_index=:turn AND c.owner_id=:owner"),
            {"id": conversation_id, "turn": turn_index, "owner": owner_id},
        )

    def messages(self, conversation_id: str, owner_id: str) -> list[dict]:
        rows = self.connection.execute(text("""SELECT m.* FROM messages m JOIN conversations c
            ON c.conversation_id=m.conversation_id WHERE m.conversation_id=:id AND c.owner_id=:owner
            ORDER BY m.turn_index, m.created_at"""), {"id": conversation_id, "owner": owner_id}).mappings()
        return [self._message(r) for r in rows]

    def _message(self, row):
        result = dict(row)
        result["attachments"] = _loads(result.pop("attachments_json", None), [])
        result["evidence"] = _loads(result.pop("evidence_json", None), {})
        return result

    def add_message(self, conversation_id: str, turn_index: int, role: str, content: str,
                    attachments: list | None = None, evidence: dict | None = None, status: str = "COMPLETE") -> dict:
        message_id = uuid.uuid4().hex
        now = _now()
        self.connection.execute(text("""INSERT INTO messages
            (message_id, conversation_id, turn_index, role, content, attachments_json, evidence_json, status, created_at)
            VALUES (:message, :conversation, :turn, :role, :content, :attachments, :evidence, :status, :created)"""),
            {"message": message_id, "conversation": conversation_id, "turn": turn_index, "role": role,
             "content": content, "attachments": _json(attachments or []), "evidence": _json(evidence or {}),
             "status": status, "created": now})
        return {"message_id": message_id, "conversation_id": conversation_id, "turn_index": turn_index,
                "role": role, "content": content, "attachments": attachments or [], "evidence": evidence or {},
                "status": status, "created_at": now}

    def update_message(self, message_id: str, owner_id: str, **fields) -> bool:
        allowed = {k: v for k, v in fields.items() if k in {"content", "status", "evidence"}}
        if "evidence" in allowed:
            allowed["evidence_json"] = _json(allowed.pop("evidence"))
        if not allowed:
            return False
        assignments = ", ".join(f"{k}=:{k}" for k in allowed)
        allowed.update({"id": message_id, "owner": owner_id})
        result = self.connection.execute(text(f"""UPDATE messages m JOIN conversations c ON c.conversation_id=m.conversation_id
            SET {assignments} WHERE m.message_id=:id AND c.owner_id=:owner"""), allowed)
        return result.rowcount == 1
