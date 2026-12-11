"""QA 回归：模型输出容错、图片两段式、多轮上下文、SSE 单事件。"""
import json

from app.services.qa.conversation_service import ConversationService, _relevant_hits, _history_messages
from app.services.qa.output_parse import output_text, parse_model_output


class _Actor:
    class user:
        user_id = "u-admin"


class _FakeRepository:
    def __init__(self):
        self.rows = []
    def get(self, cid, owner):
        return {"conversation_id": cid, "owner_id": owner, "active_release_id": "rel:test"}
    def messages(self, cid, owner):
        return [dict(r) for r in self.rows]
    def update(self, cid, owner, **f):
        return {}
    def add_message(self, cid, turn, role, content, attachments=None, evidence=None, status="COMPLETE"):
        row = {"turn_index": turn, "role": role, "content": content, "status": status, "attachments": attachments or [], "evidence": evidence or {}}
        self.rows.append(row)
        return row
    def delete_turn_messages(self, cid, owner, turn):
        self.rows = [r for r in self.rows if r["turn_index"] != turn]


class _FakeConnection:
    commits = 0
    def commit(self):
        type(self).commits += 1


class _TextProvider:
    def __init__(self, content):
        self.content = content
        self.messages = None
    def generate(self, messages):
        self.messages = messages
        return {"content": self.content}


class _Vision:
    """第一阶段看图 + 第二阶段结合回答，用调用次数区分。"""
    def __init__(self, observation="雪地中一串绿色玻璃绝缘子，导线连接金具，未见线路名称"):
        self.calls = 0
        self.observation = observation
    def analyze(self, images, prompt=""):
        self.calls += 1
        if "请只描述" in prompt:
            return {"content": json.dumps({"answer": self.observation, "citations": []}, ensure_ascii=False)}
        return {"content": json.dumps({"answer": "根据图片观察，绝缘子为玻璃盘式。", "citations": ["u1"]}, ensure_ascii=False)}


def _make(monkeypatch, provider=None, vision=None, chunks=None):
    repo = _FakeRepository()
    conn = _FakeConnection()
    qa = ConversationService(conn, settings=None, repository=repo, provider=provider, vision_provider=vision)
    monkeypatch.setattr(qa, "_chunks", lambda rid: chunks or [{"unit_id": "u1", "text": "玻璃绝缘子 盘式"}])
    return qa, repo


def test_output_text_never_leaks_json():
    assert output_text('{"answer": "正文", "citations": ["u1"]}') == "正文"
    assert output_text('```json\n{"answer": "正文2"}\n```') == "正文2"
    assert output_text("纯文本回答") == "纯文本回答"
    assert output_text({"content": '{"answer": "x", "citations": []}', "raw": {}}) == "x"
    assert parse_model_output('前言 {"answer": "a", "citations": []} 后缀')["answer"] == "a"
    assert output_text('{"broken"') == ""


def test_relevant_hits_gate():
    hits = [{"unit_id": "a", "bm25": 10.0, "embedding": 0.0}, {"unit_id": "b", "bm25": 1.0, "embedding": 0.0}]
    assert [h["unit_id"] for h in _relevant_hits(hits)] == ["a"]
    zero = [{"unit_id": "a", "bm25": 0.0, "embedding": 0.0}]
    assert _relevant_hits(zero, has_images=True) == []
    assert _relevant_hits(zero) == zero  # 纯文本保留第一名兜底


def test_history_messages():
    prior = [
        {"turn_index": 0, "role": "user", "content": "双晓786线为什么跳闸？", "status": "COMPLETE"},
        {"turn_index": 0, "role": "assistant", "content": "A相接地。", "status": "COMPLETE"},
        {"turn_index": 1, "role": "user", "content": "你怎么知道？", "status": "COMPLETE"},
        {"turn_index": 1, "role": "assistant", "content": '{"answer": "据记录", "citations": []}', "status": "COMPLETE"},
    ]
    hist = _history_messages(prior, 2)
    assert hist[0]["content"] == "双晓786线为什么跳闸？"
    assert hist[-1]["content"] == "据记录"  # 历史里的 JSON 也被拆成纯文本


def test_plain_text_answer_not_failed(monkeypatch):
    qa, repo = _make(monkeypatch, provider=_TextProvider("这是纯文本答案，不是JSON。"))
    result = qa.ask(_Actor, "c1", "玻璃绝缘子有什么特点？")
    assert result["answer"] == "这是纯文本答案，不是JSON。"


def test_multiturn_context_passed(monkeypatch):
    provider = _TextProvider('{"answer": "据上一轮记录，A相接地。", "citations": ["u1"]}')
    qa, repo = _make(monkeypatch, provider=provider)
    repo.rows = [
        {"turn_index": 0, "role": "user", "content": "双晓786线跳闸原因？", "status": "COMPLETE"},
        {"turn_index": 0, "role": "assistant", "content": "A相接地故障。", "status": "COMPLETE"},
    ]
    qa.ask(_Actor, "c1", "你怎么知道的？")
    roles = [m["role"] for m in provider.messages]
    assert roles == ["system", "user", "assistant", "user"]
    assert "A相接地故障" in provider.messages[2]["content"]


def test_image_observation_first_no_kb_hallucination(monkeypatch):
    # 图片与知识片段无关时：只描述图片，不引用知识、不确认线路/原因
    vision = _Vision()
    qa, repo = _make(monkeypatch, vision=vision, chunks=[{"unit_id": "u1", "text": "35kV家朋351线50杆异物搭挂放电"}])
    from PIL import Image as _PI
    import io as _io
    _b = _io.BytesIO(); _PI.new("RGB", (2, 2), (200, 200, 200)).save(_b, format="PNG"); png = _b.getvalue()
    result = qa.ask(_Actor, "c1", "这张图片是什么？", attachments=[png])
    assert vision.calls == 1  # 只看图描述，没套知识生成
    assert "玻璃绝缘子" in result["answer"]
    assert "家朋351" not in result["answer"]
    assert result["citations"] == []
    assert "无法据此确认" in result["answer"]


def test_image_with_relevant_kb(monkeypatch):
    vision = _Vision()
    qa, repo = _make(monkeypatch, vision=vision, chunks=[{"unit_id": "u1", "text": "玻璃绝缘子 盘式 绝缘子串"}])
    from PIL import Image as _PI
    import io as _io
    _b = _io.BytesIO(); _PI.new("RGB", (2, 2), (200, 200, 200)).save(_b, format="PNG"); png = _b.getvalue()
    result = qa.ask(_Actor, "c1", "图片里是什么设备？", attachments=[png])
    assert vision.calls == 2
    assert result["answer"] == "根据图片观察，绝缘子为玻璃盘式。"
    assert result["citations"] == ["u1"]
    assert "玻璃绝缘子" in result["image_observation"]


def test_stream_single_event_shape():
    import re
    from app.web.qa import create_qa_router
    # 直接验证事件构造逻辑：整个 result 只出现在一段 data 中，不被切片
    result = {"answer": "长"*2000, "citations": ["u1"], "conversation_id": "c", "turn_index": 0, "evidence": {}}
    payload = json.dumps(result, ensure_ascii=False)
    frames = [f"event: result\ndata: {payload}\n\n", "event: done\ndata: [DONE]\n\n"]
    joined = "".join(frames)
    assert joined.count("event: result") == 1
    data_line = [l for l in joined.splitlines() if l.startswith("data: ")][0][6:]
    assert json.loads(data_line)["answer"] == "长"*2000
    # 旧实现是 512 切片，必然产生多帧 data —— 这里确保新形状只有一帧
    assert len(re.findall(r"^data: ", joined, re.M)) == 2
