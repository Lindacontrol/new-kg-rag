from __future__ import annotations

import asyncio
import base64
import json
from typing import Any

from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field, field_validator

from app.services.qa.conversation_service import ConversationError, ConversationService


class ConversationBody(BaseModel):
    title: str = Field(default="", max_length=255)


class AskBody(BaseModel):
    query: str = Field(min_length=1, max_length=12000)
    attachments: list[str] = Field(default_factory=list, max_length=4)

    @field_validator("query")
    @classmethod
    def _not_blank(cls, value: str) -> str:
        # 纯空白（空格/换行/制表符）不是问题：与空字符串同样拒绝。
        if not value.strip():
            raise ValueError("query must not be blank")
        return value


class EditAskBody(AskBody):
    pass


def _http(exc: ConversationError) -> HTTPException:
    return HTTPException(exc.status_code, detail={"code": "conversation_error", "message": str(exc)})


def _bytes(attachments: list[str]) -> list[bytes]:
    try:
        return [base64.b64decode(item, validate=True) for item in attachments]
    except Exception as exc:
        raise HTTPException(400, detail={"code": "invalid_attachment", "message": "图片附件必须是 base64"}) from exc


def create_qa_router(get_connection, current_user, require_csrf, settings, *,
                     repository_factory=None, provider=None, embedder=None, vision_provider=None, multimodal=None):
    router = APIRouter(prefix="/qa", tags=["qa"])

    def service(connection):
        repository = repository_factory(connection) if repository_factory else None
        return ConversationService(connection, settings=settings, repository=repository,
                                   provider=provider, embedder=embedder, vision_provider=vision_provider, multimodal=multimodal)

    @router.post("/conversations")
    def create(body: ConversationBody, actor=Depends(require_csrf), connection=Depends(get_connection)):
        try:
            return service(connection).create(actor, body.title)
        except ConversationError as exc:
            raise _http(exc) from exc

    @router.get("/conversations")
    def list_conversations(actor=Depends(current_user), connection=Depends(get_connection)):
        try:
            return service(connection).list(actor)
        except ConversationError as exc:
            raise _http(exc) from exc

    @router.get("/conversations/{conversation_id}")
    def get(conversation_id: str, actor=Depends(current_user), connection=Depends(get_connection)):
        try:
            return service(connection).get(actor, conversation_id)
        except ConversationError as exc:
            raise _http(exc) from exc

    @router.patch("/conversations/{conversation_id}")
    def update(conversation_id: str, body: ConversationBody, actor=Depends(require_csrf), connection=Depends(get_connection)):
        try:
            return service(connection).update(actor, conversation_id, body.title)
        except ConversationError as exc:
            raise _http(exc) from exc

    @router.delete("/conversations/{conversation_id}")
    def delete(conversation_id: str, actor=Depends(require_csrf), connection=Depends(get_connection)):
        try:
            service(connection).delete(actor, conversation_id)
            return {"ok": True}
        except ConversationError as exc:
            raise _http(exc) from exc

    def _ask(actor, connection, conversation_id, body):
        return service(connection).ask(actor, conversation_id, body.query, _bytes(body.attachments))

    @router.post("/conversations/{conversation_id}/ask")
    def ask(conversation_id: str, body: AskBody, actor=Depends(require_csrf), connection=Depends(get_connection)):
        try:
            result = _ask(actor, connection, conversation_id, body)
            # The service validates the complete model response before this body is returned.
            return result
        except ConversationError as exc:
            raise _http(exc) from exc

    @router.post("/conversations/{conversation_id}/ask/stream")
    def ask_stream(conversation_id: str, body: AskBody, actor=Depends(require_csrf), connection=Depends(get_connection)):
        try:
            result = _ask(actor, connection, conversation_id, body)
        except ConversationError as exc:
            raise _http(exc) from exc

        def events():
            # 单个完整 JSON 事件：不得把序列化结果切片当增量文本发送，
            # 否则前端逐片拼接会把 {"answer":...} 原文渲染给用户。
            yield f"event: result\ndata: {json.dumps(result, ensure_ascii=False)}\n\n"
            yield "event: done\ndata: [DONE]\n\n"
        return StreamingResponse(events(), media_type="text/event-stream")

    @router.post("/conversations/{conversation_id}/stop")
    def stop(conversation_id: str, actor=Depends(require_csrf), connection=Depends(get_connection)):
        try:
            owner = service(connection)._owner(actor)
            service(connection)._owned(conversation_id, owner)
            from app.services.qa.conversation_service import STOP_REGISTRY

            stopped = STOP_REGISTRY.stop(conversation_id)
            return {"ok": True, "status": "STOPPED", "stopped_turns": stopped}
        except ConversationError as exc:
            raise _http(exc) from exc

    @router.post("/conversations/{conversation_id}/regenerate/{turn_index}")
    def regenerate(conversation_id: str, turn_index: int, actor=Depends(require_csrf), connection=Depends(get_connection)):
        try:
            return service(connection).regenerate(actor, conversation_id, turn_index)
        except ConversationError as exc:
            raise _http(exc) from exc

    @router.post("/conversations/{conversation_id}/edit-reask/{turn_index}")
    def edit_reask(conversation_id: str, turn_index: int, body: EditAskBody,
                   actor=Depends(require_csrf), connection=Depends(get_connection)):
        try:
            return service(connection).edit_reask(actor, conversation_id, turn_index, body.query, _bytes(body.attachments))
        except ConversationError as exc:
            raise _http(exc) from exc

    return router


__all__ = ["create_qa_router"]
