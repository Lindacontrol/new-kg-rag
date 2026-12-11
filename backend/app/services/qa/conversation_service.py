from __future__ import annotations

import json
import threading
from typing import Any

from app.repositories.conversations import ConversationRepository
from app.repositories.knowledge import KnowledgeRepository
from app.services.qa.contract import validate_output
from app.services.qa.images import validate_images
from app.services.qa.intent import classify_intent
from app.services.qa.output_parse import output_text, parse_model_output
from app.services.qa.providers import TextProvider
from app.services.qa.retrieval import retrieve


class ConversationError(RuntimeError):
    def __init__(self, message: str, status_code: int = 400):
        super().__init__(message)
        self.status_code = status_code


def _answer_text(content) -> str | None:
    """从模型输出里取出可保留的回答文本；取不到就返回 None。"""
    text = output_text(content)
    return text if text else None


def _history_messages(prior, before_turn, limit_pairs=3):
    """取本轮之前最近几轮对话作为多轮上下文（只取 user 文本与 assistant 纯文本）。"""
    rows = [m for m in prior if int(m.get("turn_index", 0)) < before_turn]
    rows.sort(key=lambda m: (int(m.get("turn_index", 0)), str(m.get("created_at") or "")))
    turns: dict[int, list[dict]] = {}
    for row in rows:
        if row.get("status") in ("FAILED", "STOPPED"):
            continue
        turns.setdefault(int(row["turn_index"]), []).append(row)
    history = []
    for turn in sorted(turns)[-limit_pairs:]:
        for row in turns[turn]:
            content = _answer_text(row.get("content")) or ""
            if content.strip():
                history.append({"role": row.get("role") or "user", "content": content[:1500]})
    return history


def _relevant_hits(hits, *, has_embedder=False, has_images=False, query="", multimodal_threshold=0.35):
    """相关性门控：RRF 分数恒大于 0，不能据此判断相关。

    保留多模态同空间余弦 >= 阈值的片段（图片场景最可靠），或向量余弦 >=0.35，
    或 BM25 相对命中（>= 最高分 50%）且与查询有 >=2 个不同词元重叠的片段。
    单字偶然重叠（如"线"）不算相关。
    无相关片段时：图文返回空（只描述图片，不硬套无关知识）；
    纯文本保留 RRF 第一名兜底，避免短查询零重叠时整轮误判无知识。
    """
    import re

    def _tokens(text):
        return set(re.findall(r"[A-Za-z0-9_]+|[\u4e00-\u9fff]", str(text or "").lower()))

    qtokens = _tokens(query)
    threshold = float(multimodal_threshold if multimodal_threshold is not None else 0.35)
    scored = [(float(h.get("bm25") or 0), float(h.get("embedding") or 0), float(h.get("multimodal") or 0), h) for h in hits]
    max_bm25 = max((b for b, _, _, _ in scored), default=0.0)

    def _is_relevant(bm25, emb, mm, hit):
        if mm >= threshold:
            return True
        if has_embedder and emb >= 0.35:
            return True
        if not (bm25 > 0 and (max_bm25 == 0 or bm25 >= 0.5 * max_bm25)):
            return False
        if not qtokens:
            return True
        overlap = qtokens & _tokens(hit.get("text", ""))
        return len(overlap) >= 2

    out = [h for bm25, emb, mm, h in scored if _is_relevant(bm25, emb, mm, h)]
    if out:
        return out
    if has_images:
        return []
    return hits[:1]


_FOLLOWUP_HINTS = ("它", "这", "那", "上面", "刚才", "前面", "之前", "为什么", "怎么知道", "依据", "出处", "哪来的")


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
    def __init__(self, connection, settings=None, repository=None, provider=None, embedder=None, vision_provider=None, multimodal=None):
        self.connection = connection
        self.settings = settings
        self.repository = repository or ConversationRepository(connection)
        self.provider = provider
        self.embedder = embedder
        self.vision_provider = vision_provider
        self.multimodal = multimodal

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

    def _generate(self, query, intent, hits, attachments, history=None, image_observation=""):
        context = [{"unit_id": h.get("unit_id", h.get("id")), "text": h.get("text", "")} for h in hits[:8]]
        if attachments:
            if self.vision_provider is None:
                raise ConversationError("图像问答服务未配置", 503)
            allowed_ids = "、".join(x["unit_id"] for x in context) or "无"
            prompt = (
                f"用户问题：{query}\n"
                f"图片可见内容（视觉观察）：{image_observation}\n"
                "要求：先说图片中实际看到什么，再结合知识片段回答。"
                "看不到的线路名称、杆塔号、天气、时间、故障原因不得编造，"
                "不确定的明确说无法从图片确认。\n"
                "仅依据上述图片观察与给定的已检索知识片段回答；"
                f"若片段与图片内容无关，不要引用。输出 JSON 对象：answer 字符串，citations 数组（只能引用：{allowed_ids}）。\n"
                f"知识片段：{json.dumps(context, ensure_ascii=False)}"
            )
            return self.vision_provider.analyze(attachments, prompt)
        provider = self._provider()
        messages = [{"role": "system", "content": "仅依据提供的知识片段回答；片段不足时明确说未找到。输出 JSON 对象，包含 answer 字符串与 citations 数组；引用只能是提供的 unit_id。"}]
        messages.extend(history or [])
        messages.append({"role": "user", "content": json.dumps({"question": query, "intent": intent, "evidence": context}, ensure_ascii=False)})
        return provider.generate(messages)

    def _observe_image(self, attachments, query):
        """第一阶段：只描述图片实际可见内容，不套用任何知识库结论。"""
        if self.vision_provider is None:
            raise ConversationError("图像问答服务未配置", 503)
        prompt = (
            f"用户问题：{query}\n"
            "请只描述这张图片中实际可见的对象、状态与细节（例如设备部件、可见痕迹、环境），"
            "不要推断图片外信息：不得编造线路名称、杆塔编号、电压等级、天气、时间、故障原因或处置结论；"
            "看不清或没有的内容明确说未显示。用简洁中文逐项列出可见事实。"
        )
        result = self.vision_provider.analyze(attachments, prompt)
        content = result.get("content") if isinstance(result, dict) else result
        return output_text(content).strip()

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
        history = _history_messages(prior, turn)
        # 记录用户消息（先存，后面各降级路径都以本轮输入为准）。
        self.repository.add_message(conversation_id, turn, "user", query, attachments=attachments, status="COMPLETE")
        self.repository.update(conversation_id, owner, intent_class=intent)

        image_observation = ""
        if attachments:
            # 图文两段：先看图 → 按“问题+可见事实”检索 → 门控 → 结合回答。
            # 图片本身就是证据，不再要求“先有文本命中才能看图”。
            try:
                image_observation = self._observe_image(attachments, query)
            except ConversationError as exc:
                self._record_failure(conversation_id, turn)
                raise
            except Exception as exc:
                self._record_failure(conversation_id, turn)
                raise ConversationError(f"图片理解暂时不可用：{exc}", 503) from exc
            search_query = f"{query}\n{image_observation}".strip()
        else:
            search_query = query
            # 追问型问题（“你怎么知道…？”）无独立名词时，检索词补上上一轮问答主题。
            if history and not any(word in query for word in ("线路", "杆塔", "设备", "变压器", "断路器")):
                topic = next((m["content"] for m in reversed(history) if m["role"] == "user"), "")
                if topic:
                    search_query = f"{topic}\n{query}"

        hits = retrieve(search_query, chunks, intent=intent, embedder=self.embedder,
                        multimodal=self.multimodal, images=attachments or None) if chunks else []
        _mm_threshold = getattr(self.settings, "multimodal_similarity_threshold", 0.35) if self.settings is not None else 0.35
        hits = _relevant_hits(hits, has_embedder=self.embedder is not None, has_images=bool(attachments), query=search_query, multimodal_threshold=_mm_threshold)

        if attachments and not hits:
            # 只有图片可见事实，没有相关知识：据实描述图片，不硬套无关知识、不编造。
            desc = image_observation or "图片内容无法确认。"
            response = {
                "answer": f"从图片中可以看到：{desc}\n未在已发布知识资料中找到与图片内容明确相关的内容，因此无法据此确认具体的线路、原因或处置结论。",
                "citations": [], "intent": intent, "image_observation": image_observation,
            }
        elif not attachments and not hits:
            response = {"answer": "在已发布的知识资料中未找到相关内容。", "citations": [], "intent": intent}
        else:
            context = [{"unit_id": h.get("unit_id", h.get("id")), "text": h.get("text", "")} for h in hits[:8]]
            try:
                stop_event = STOP_REGISTRY.register(conversation_id)
            except Exception:  # pragma: no cover - 登记失败不应阻塞回答
                stop_event = threading.Event()
            try:
                generated = self._generate(query, intent, hits, attachments, history=history, image_observation=image_observation)
            except Exception as exc:
                STOP_REGISTRY.release(conversation_id, stop_event)
                self._record_failure(conversation_id, turn)
                if isinstance(exc, ConversationError):
                    raise
                raise ConversationError(f"模型服务暂时不可用：{exc}", 503) from exc
            content = generated.get("content") if isinstance(generated, dict) else generated
            stopped = stop_event.is_set()
            STOP_REGISTRY.release(conversation_id, stop_event)
            if stopped:
                self.repository.add_message(conversation_id, turn, "assistant",
                                            _answer_text(content) or "",
                                            evidence={}, status="STOPPED")
                self.connection.commit()
                raise ConversationError("生成已停止", 499)
            try:
                try:
                    parsed = parse_model_output(content)
                except Exception:
                    # 纯文本（或带前缀的纯文本）直接取纯文本答案，不把 JSON 原文当正文。
                    plain = output_text(content)
                    if not plain.strip():
                        raise
                    parsed = {"answer": plain.strip(), "citations": []}
                response = validate_output(parsed)
                if not isinstance(response.get("answer"), str) or not response["answer"].strip():
                    raise ValueError("缺少 answer")
                allowed = {x["unit_id"] for x in context}
                citations = response.get("citations", [])
                if citations is None:
                    citations = []
                if not isinstance(citations, list) or any(c not in allowed for c in citations):
                    # 引用越界：丢弃越界引用而不是整轮失败（答案本身可能正确）。
                    citations = [c for c in citations if c in allowed] if isinstance(citations, list) else []
                response["citations"] = citations
                response["intent"] = intent
                if image_observation:
                    response["image_observation"] = image_observation
            except Exception as exc:
                self._record_failure(conversation_id, turn)
                raise ConversationError(f"模型输出不符合回答格式：{exc}", 502) from exc
        evidence = {"release_id": conversation.get("active_release_id"),
                    "unit_ids": [h.get("unit_id", h.get("id")) for h in hits[:8]],
                    "image_observation": image_observation}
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
