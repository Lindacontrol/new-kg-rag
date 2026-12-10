from __future__ import annotations

import json
import threading
from typing import Any

from app.repositories.conversations import ConversationRepository
from app.repositories.knowledge import KnowledgeRepository
from app.services.qa.contract import validate_output
from app.services.qa.images import validate_images
from app.services.qa.intent import classify_intent
from app.services.qa.providers import TextProvider
from app.services.qa.retrieval import retrieve


class ConversationError(RuntimeError):
    def __init__(self, message: str, status_code: int = 400):
        super().__init__(message)
        self.status_code = status_code


def _answer_text(content) -> str | None:
    """从模型输出里取出可保留的回答文本；取不到就返回 None。"""

    if isinstance(content, str):
        try:
            parsed = json.loads(content)
        except ValueError:
            return content
        if isinstance(parsed, dict):
            answer = parsed.get("answer")
            return answer if isinstance(answer, str) else None
        return None
    if isinstance(content, dict):
        answer = content.get("answer")
        return answer if isinstance(answer, str) else None
    return None


class _StopRegistry:
    """进行中的生成 → 取消标志。

    进程内登记：同一会话被停止时，正在等待模型的请求检查到标志后
    放弃结果并把该轮标记为 STOPPED，而不是继续写入一条「完整」回答。
    """

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._flags: dict[str, list[threading.Event]] = {}

    def register(self, conversation_id: str) -> threading.Event:
        event = threading.Event()
        with self._lock:
            self._flags.setdefault(conversation_id, []).append(event)
        return event

    def release(self, conversation_id: str, event: threading.Event) -> None:
        with self._lock:
            events = self._flags.get(conversation_id, [])
            if event in events:
                events.remove(event)
            if not events:
                self._flags.pop(conversation_id, None)

    def stop(self, conversation_id: str) -> int:
        with self._lock:
            events = self._flags.pop(conversation_id, [])
        for event in events:
            event.set()
        return len(events)


#: 进程级登记表：/stop 与正在生成的请求看到同一个对象。
STOP_REGISTRY = _StopRegistry()


class ConversationService:
    def __init__(self, connection, settings=None, repository=None, provider=None, embedder=None, vision_provider=None):
        self.connection = connection
        self.settings = settings
        self.repository = repository or ConversationRepository(connection)
        self.provider = provider
        self.embedder = embedder
        self.vision_provider = vision_provider

    def _provider(self):
        if self.provider is not None:
            return self.provider
        if self.settings is None:
            raise ConversationError("问答生成服务未配置", 503)
        key = getattr(self.settings, "llm_api_key", None)
        if key is None or (key.get_secret_value() if hasattr(key, "get_secret_value") else key) == "":
            raise ConversationError("问答生成服务未配置", 503)
        try:
            return TextProvider(settings=self.settings)
        except Exception as exc:
            raise ConversationError("问答生成服务未配置", 503) from exc

    def _owner(self, actor):
        try:
            return actor.user.user_id
        except AttributeError as exc:
            raise ConversationError("未认证", 401) from exc

    def _owned(self, conversation_id, owner):
        conversation = self.repository.get(conversation_id, owner)
        if conversation is None:
            raise ConversationError("会话不存在", 404)
        return conversation

    def create(self, actor, title=""):
        owner = self._owner(actor)
        active = KnowledgeRepository(self.connection).active_release_id()
        return self.repository.create(owner, title, active_release_id=active)

    def list(self, actor):
        return self.repository.list(self._owner(actor))

    def get(self, actor, conversation_id):
        owner = self._owner(actor)
        conversation = self._owned(conversation_id, owner)
        conversation["messages"] = self.repository.messages(conversation_id, owner)
        return conversation

    def update(self, actor, conversation_id, title):
        owner = self._owner(actor)
        self._owned(conversation_id, owner)
        return self.repository.update(conversation_id, owner, title=title)

    def delete(self, actor, conversation_id):
        owner = self._owner(actor)
        self._owned(conversation_id, owner)
        self.repository.delete(conversation_id, owner)

    def _chunks(self, release_id):
        if not release_id:
            return []
        knowledge = KnowledgeRepository(self.connection)
        # A stale conversation must not expose a non-active release.
        if knowledge.active_release_id() != release_id:
            raise ConversationError("会话知识版本已失效", 409)
        release = knowledge.get_release(release_id)
        if release is None or str(release.state).upper() != "READY":
            return []
        return [{"id": c.unit_id, "text": c.content, "unit_id": c.unit_id,
                 "event_id": c.event_id, "document_id": c.document_id,
                 "source_kind": c.source_kind, "evidence_level": c.evidence_level}
                for c in knowledge.read_chunks(release_id)]

    def _generate(self, query, intent, hits, attachments):
        provider = self._provider()
        context = [{"unit_id": h.get("unit_id", h.get("id")), "text": h.get("text", "")} for h in hits[:8]]
        messages = [{"role": "system", "content": "仅依据提供的知识片段回答。输出 JSON 对象，包含 answer 字符串与 citations 数组；引用只能是提供的 unit_id。"},
                    {"role": "user", "content": json.dumps({"question": query, "intent": intent, "evidence": context}, ensure_ascii=False)}]
        if attachments:
            if self.vision_provider is None:
                raise ConversationError("图像问答服务未配置", 503)
            allowed_ids = "、".join(x["unit_id"] for x in context) or "无"
            prompt = (
                query
                + "\n仅依据图片与知识片段回答。输出 JSON 对象：answer 字符串，"
                + f"citations 数组（只能引用这些 unit_id：{allowed_ids}）。"
            )
            return self.vision_provider.analyze(attachments, prompt)
        return provider.generate(messages)

    def _record_failure(self, conversation_id, turn):
        """把失败标记独立提交：不随外层事务回滚一起丢失。"""

        self.repository.add_message(conversation_id, turn, "assistant", "", evidence={}, status="FAILED")
        self.connection.commit()

    def _ask(self, actor, conversation_id, query, attachments=None, replace_turn=None):
        owner = self._owner(actor)
        conversation = self._owned(conversation_id, owner)
        attachments = attachments or []
        prior = self.repository.messages(conversation_id, owner)
        turn = replace_turn if replace_turn is not None else (max((int(m["turn_index"]) for m in prior), default=-1) + 1)
        if attachments:
            try:
                attachments = validate_images(attachments, self.settings)
            except Exception as exc:
                # 被拒的请求也要留下输入：用户消息与附件原样入库，便于重试。
                self.repository.add_message(conversation_id, turn, "user", query,
                                            attachments=attachments, status="FAILED")
                # 请求以 4xx 结束，但这条记录是有意保留的：独立提交，
                # 不让外层事务的异常回滚把它一起丢掉。
                self.connection.commit()
                raise ConversationError(f"图片附件无效：{exc}") from exc
        intent = classify_intent(query, bool(attachments))
        chunks = self._chunks(conversation.get("active_release_id"))
        hits = retrieve(query, chunks, intent=intent, embedder=self.embedder) if chunks else []
        hits = [h for h in hits if float(h.get("score", 0)) > 0]
        # Never invoke a language/vision model without evidence.
        self.repository.add_message(conversation_id, turn, "user", query, attachments=attachments, status="COMPLETE")
        self.repository.update(conversation_id, owner, intent_class=intent)
        if not hits:
            response = {"answer": "在已发布的知识资料中未找到相关内容。", "citations": [], "intent": intent}
        else:
            context = [{"unit_id": h.get("unit_id", h.get("id")), "text": h.get("text", "")} for h in hits[:8]]
            try:
                stop_event = STOP_REGISTRY.register(conversation_id)
            except Exception:  # pragma: no cover - 登记失败不应阻塞回答
                stop_event = threading.Event()
            try:
                generated = self._generate(query, intent, hits, attachments)
            except Exception as exc:
                # 模型超时、限流、网络错误或输出不合规：不把错误当结论。
                # 已写入的输入与失败标记独立提交，不随异常回滚丢失。
                STOP_REGISTRY.release(conversation_id, stop_event)
                self._record_failure(conversation_id, turn)
                if isinstance(exc, ConversationError):
                    raise
                raise ConversationError(f"模型服务暂时不可用：{exc}", 503) from exc
            content = generated.get("content") if isinstance(generated, dict) else generated
            stopped = stop_event.is_set()
            STOP_REGISTRY.release(conversation_id, stop_event)
            if stopped:
                # 用户已停止：保留已生成的文本并标记，不当作完整回答。
                self.repository.add_message(conversation_id, turn, "assistant",
                                            _answer_text(content) or "",
                                            evidence={}, status="STOPPED")
                self.connection.commit()
                raise ConversationError("生成已停止", 499)
            try:
                parsed = json.loads(content) if isinstance(content, str) else content
                if not isinstance(parsed, dict):
                    raise ValueError("输出必须是 JSON 对象")
                response = validate_output(parsed)
                if not isinstance(response.get("answer"), str) or not response["answer"].strip():
                    raise ValueError("缺少 answer")
                allowed = {x["unit_id"] for x in context}
                citations = response.get("citations", [])
                if not isinstance(citations, list) or any(c not in allowed for c in citations):
                    raise ValueError("引用不在检索证据中")
                response["intent"] = intent
            except Exception as exc:
                self._record_failure(conversation_id, turn)
                raise ConversationError(f"模型输出不符合回答格式：{exc}", 502) from exc
        evidence = {"release_id": conversation.get("active_release_id"), "unit_ids": [h.get("unit_id", h.get("id")) for h in hits[:8]]}
        self.repository.add_message(conversation_id, turn, "assistant", response["answer"], evidence=evidence, status="COMPLETE")
        return {**response, "conversation_id": conversation_id, "turn_index": turn, "evidence": evidence}

    def ask(self, actor, conversation_id, query, attachments=None):
        return self._ask(actor, conversation_id, query, attachments)

    def regenerate(self, actor, conversation_id, turn_index):
        owner = self._owner(actor)
        self._owned(conversation_id, owner)
        messages = [m for m in self.repository.messages(conversation_id, owner) if int(m["turn_index"]) == turn_index and m["role"] == "user"]
        if not messages:
            raise ConversationError("用户问题不存在", 404)
        query = messages[-1]["content"]
        # 整轮重写：用户与助手两条消息都要先删，否则撞唯一约束。
        self.repository.delete_turn_messages(conversation_id, owner, turn_index)
        return self._ask(actor, conversation_id, query, messages[-1].get("attachments", []), replace_turn=turn_index)

    def edit_reask(self, actor, conversation_id, turn_index, query, attachments=None):
        owner = self._owner(actor)
        self._owned(conversation_id, owner)
        if not any(int(m["turn_index"]) == turn_index and m["role"] == "user" for m in self.repository.messages(conversation_id, owner)):
            raise ConversationError("用户问题不存在", 404)
        # 轮次有唯一约束 (conversation, turn, role)：覆盖写入前先清空该轮。
        self.repository.delete_turn_messages(conversation_id, owner, turn_index)
        return self._ask(actor, conversation_id, query, attachments, replace_turn=turn_index)
