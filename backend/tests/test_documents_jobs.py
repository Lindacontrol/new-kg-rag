"""任务列表游标与处理失败态：不依赖数据库的单元测试。"""

import pytest

from app.services.documents.workflow import DocumentWorkflow, _decode_cursor, _encode_cursor


def test_cursor_round_trip():
    from datetime import datetime

    created = datetime(2026, 12, 11, 8, 30, 1, 123456)
    cursor = _encode_cursor(created, "job:abc")
    assert _decode_cursor(cursor) == (created, "job:abc")
    with pytest.raises(ValueError):
        _decode_cursor("not-a-cursor")


class _MappingsRows(list):
    def mapping(self):
        return self

    def all(self):
        return list(self)


class _ListResult:
    def __init__(self, rows):
        self.rows = rows

    def mappings(self):
        return _MappingsRows(self.rows)


class _ListConnection:
    def __init__(self, rows):
        self.rows = rows

    def execute(self, statement, parameters=None):
        return _ListResult(self.rows)


def test_list_jobs_pages_with_string_timestamps():
    from datetime import datetime

    rows = [{"job_id": f"job:{i}", "document_id": "d", "filename": f"{i}.pdf",
             "status": "WAITING_REVIEW", "phase": "REVIEW", "error_message": None,
             "byte_size": 1024, "page_count": 3,
             "created_at": "2026-12-11 10:00:0%d" % i, "updated_at": None}
            for i in (3, 2, 1)]
    workflow = DocumentWorkflow(_ListConnection(rows))
    page = workflow.list_jobs(_Actor(), limit=2)
    assert [item["job_id"] for item in page["items"]] == ["job:3", "job:2"]
    assert page["items"][0]["status_label"] == "待审核"
    assert page["items"][0]["uploaded_at"].startswith("2026-12-11T10:00:03")
    # 游标取本页最后一条，下一页从它之后继续。
    assert _decode_cursor(page["next_cursor"]) == (datetime(2026, 12, 11, 10, 0, 2), "job:2")
    assert DocumentWorkflow(_ListConnection(rows[:2])).list_jobs(_Actor(), limit=2)["next_cursor"] is None


class _Result:
    def __init__(self, row=None):
        self._row = row

    def first(self):
        return self._row

    def mappings(self):
        return self

    def scalar_one(self):
        return 1

    @property
    def rowcount(self):
        return 1


class _Connection:
    def __init__(self, job_row):
        self.job_row = job_row
        self.statements = []
        self.commits = 0

    def execute(self, statement, parameters=None):
        text = str(statement)
        self.statements.append((text, dict(parameters or {})))
        if "FROM jobs j JOIN documents d" in text:
            return _Result(self.job_row)
        return _Result()

    def commit(self):
        self.commits += 1


class _Actor:
    class user:
        user_id, role, enabled, must_reset = "u:admin", "admin", True, False


class _Extractor:
    def extract(self, _parsed):
        raise RuntimeError("模型服务返回 401：密钥无效")


def test_process_failure_is_persisted_and_reraised():
    row = {"job_id": "job:1", "document_id": "doc:1", "filename": "报告.pdf",
           "status": "QUEUED", "phase": "PARSE", "created_at": None, "updated_at": None}
    connection = _Connection(row)
    workflow = DocumentWorkflow(connection, extractor=_Extractor())
    with pytest.raises(RuntimeError, match="401"):
        workflow.process("job:1", _Actor(), parsed_loader=lambda _job: object())
    updates = [params for text, params in connection.statements if text.startswith("UPDATE jobs")]
    assert updates[-1]["status"] == "FAILED"
    assert updates[-1]["phase"] == "EXTRACT"
    assert "401" in updates[-1]["err"]
    # 失败态必须独立提交，否则请求回滚后状态丢失。
    assert connection.commits == 1


def test_running_rows_always_carry_a_lease():
    # jobs_lease_ck：status='RUNNING' 时租约令牌与过期时间必须同时存在。
    row = {"job_id": "job:1", "document_id": "doc:1", "filename": "报告.pdf",
           "status": "QUEUED", "phase": "PARSE", "created_at": None, "updated_at": None}
    connection = _Connection(row)

    class _Extractor:
        def extract(self, _parsed):
            raise RuntimeError("stop after marking RUNNING")

    workflow = DocumentWorkflow(connection, extractor=_Extractor())
    with pytest.raises(RuntimeError):
        workflow.process("job:1", _Actor(), parsed_loader=lambda _job: object())
    updates = [params for text, params in connection.statements if text.startswith("UPDATE jobs")]
    running = [p for p in updates if p["status"] == "RUNNING"]
    assert running and all(p["token"] and p["expires"] for p in running)
    final = updates[-1]
    assert final["status"] == "FAILED" and final["token"] is None and final["expires"] is None


def test_process_success_moves_job_to_review():
    row = {"job_id": "job:1", "document_id": "doc:1", "filename": "报告.pdf",
           "status": "QUEUED", "phase": "PARSE", "created_at": None, "updated_at": None}
    connection = _Connection(row)

    class _Extractor:
        def extract(self, _parsed):
            from types import SimpleNamespace
            return SimpleNamespace(candidate={"events": [], "facts": [], "quality_marks": []})

    workflow = DocumentWorkflow(connection, extractor=_Extractor())
    result = workflow.process("job:1", _Actor(), parsed_loader=lambda _job: object())
    assert result["revision"] == 1
    updates = [params for text, params in connection.statements if text.startswith("UPDATE jobs")]
    assert updates[-1]["status"] == "WAITING_REVIEW" and updates[-1]["phase"] == "REVIEW"
    drafts = [params for text, params in connection.statements if text.startswith("INSERT INTO import_drafts")]
    assert drafts and drafts[0]["doc"] == "doc:1"
    assert connection.commits == 0
