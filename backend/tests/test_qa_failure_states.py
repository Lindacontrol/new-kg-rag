"""AT-12: 模型失败时是失败态，不是结论；失败标记不随事务回滚丢失。"""

import httpx
import pytest

from app.services.qa.conversation_service import ConversationError, ConversationService


class _Actor:
    class user:
        user_id = "u-admin"


class _FakeRepository:
    def __init__(self):
        self.rows = []

    def get(self, conversation_id, owner_id):
        return {"conversation_id": conversation_id, "owner_id": owner_id,
                "active_release_id": "rel:test"}

    def messages(self, conversation_id, owner_id):
        return [dict(row) for row in self.rows]

    def update(self, conversation_id, owner_id, **fields):
        return {}

    def add_message(self, conversation_id, turn_index, role, content,
                    attachments=None, evidence=None, status="COMPLETE"):
        row = {"turn_index": turn_index, "role": role, "content": content, "status": status}
        self.rows.append(row)
        return row


class _FakeConnection:
    def __init__(self):
        self.commits = 0
        self.begins = 0

    def commit(self):
        self.commits += 1

    def begin(self):
        self.begins += 1


class _FailingProvider:
    def __init__(self, exc):
        self.exc = exc
        self.calls = 0

    def generate(self, messages):
        self.calls += 1
        raise self.exc


@pytest.fixture()
def service(monkeypatch):
    repository = _FakeRepository()
    connection = _FakeConnection()
    qa = ConversationService(connection, settings=None, repository=repository)
    monkeypatch.setattr(
        qa, "_chunks",
        lambda release_id: [{"unit_id": "u1", "text": "双晓786线 A相接地", "score": 1.0}],
    )
    return qa, repository, connection


class _StoppableProvider:
    """生成期间用户点了「停止」：返回内容，但该轮必须标记 STOPPED。"""

    def __init__(self, conversation_id):
        self.conversation_id = conversation_id

    def generate(self, messages):
        from app.services.qa.conversation_service import STOP_REGISTRY

        assert STOP_REGISTRY.stop(self.conversation_id) == 1
        return {"content": '{"answer": "已生成一半的内容", "citations": []}'}


def test_stop_preserves_partial_answer_and_marks_turn(service):
    qa, repository, connection = service
    qa.provider = _StoppableProvider("c-1")

    with pytest.raises(ConversationError) as caught:
        qa.ask(_Actor, "c-1", "跳闸原因是什么？")

    assert caught.value.status_code == 499
    assistant = [row for row in repository.rows if row["role"] == "assistant"]
    assert assistant[-1]["status"] == "STOPPED"
    assert assistant[-1]["content"] == "已生成一半的内容"
    # STOPPED 记录独立提交，不被外层事务回滚带走。
    assert connection.commits == 1


@pytest.mark.parametrize(
    "exc",
    [
        httpx.ReadTimeout("timed out"),
        httpx.HTTPStatusError(
            "429", request=httpx.Request("POST", "http://llm"),
            response=httpx.Response(429),
        ),
    ],
)
def test_model_failure_is_recorded_and_not_a_conclusion(service, exc):
    qa, repository, connection = service
    provider = _FailingProvider(exc)
    qa.provider = provider

    with pytest.raises(ConversationError) as caught:
        qa.ask(_Actor, "c-1", "跳闸原因是什么？")

    assert caught.value.status_code == 503
    assert provider.calls == 1
    # 失败标记独立提交，不会被外层事务回滚带走。
    assert connection.commits == 1
    assistant = [row for row in repository.rows if row["role"] == "assistant"]
    assert assistant and assistant[-1]["status"] == "FAILED"
    assert not assistant[-1]["content"]
