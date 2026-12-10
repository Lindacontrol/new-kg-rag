"""P8 报告中心与导出。

- 导出渲染与不溯源脱敏是纯函数，不需要数据库；
- 列表筛选/分页与归属可见性接真实 MySQL（连不上时跳过）。
"""

from __future__ import annotations

from datetime import datetime, timezone
from types import SimpleNamespace
import uuid

import pytest

from app.services.reports.export import render_markdown, render_pdf, sanitize


def _report(**overrides) -> dict:
    report = {
        "report_id": "diag:abc123",
        "owner_id": "user:1",
        "mode": "FAULT",
        "title": "某某线跳闸，绝缘子有鸟粪",
        "status": "COMPLETE",
        "input_summary": "110kV 某某线跳闸，现场发现绝缘子有鸟粪痕迹。",
        "created_at": datetime(2026, 12, 10, 2, 0, tzinfo=timezone.utc),
        "model_usage": {"rounds": 5, "tool_calls": 3},
        "output": {
            "release_id": "rel:1",
            "evidence": [{"summary": "鸟害导致的跳闸案例"}],
            "inapplicable_evidence": [{"summary": "变电侧的同类现象"}],
            "steps": [{"step": "retrieve", "summary": "检索到 2 条证据"},
                      {"step": "verify", "summary": "核验通过", "reason": ""}],
            "conclusion": {
                "summary": "候选原因 1 个，按证据支持度排序。",
                "candidates": [{"name": "鸟害", "rank": 1,
                                "supporting": [{"summary": "绝缘子有鸟粪"}],
                                "refuting": []}],
                "conflicts": ["报告 A 说重合闸成功，报告 B 说失败"],
                "missing_information": ["未提供重合闸动作记录"],
                "disposal_advice": ["清扫绝缘子并加装防鸟装置"],
                "evidence_level_note": "依据内部真实案例。",
            },
        },
    }
    report.update(overrides)
    return report


# --------------------------------------------------------------------------
# 导出内容完整性（AT-30）
# --------------------------------------------------------------------------


def test_markdown_contains_full_report_content():
    text = render_markdown(_report())
    for expected in ("故障诊断", "已完成", "某某线跳闸", "结论", "候选与证据",
                     "鸟害", "支持证据 1 条", "冲突", "缺失信息", "处置建议",
                     "执行轨迹摘要", "知识版本", "rel:1"):
        assert expected in text, expected


def test_defect_report_shows_grade_or_reason():
    text = render_markdown(_report(mode="DEFECT", output={
        "conclusion": {"summary": "证据不足", "grade": None,
                       "grade_unavailable_reason": "库内缺少该缺陷的等级判定标准"}}))
    assert "**等级建议**：未给出等级" in text
    assert "库内缺少该缺陷的等级判定标准" in text

    graded = render_markdown(_report(mode="DEFECT", output={
        "conclusion": {"summary": "疑似严重缺陷", "grade": "严重",
                       "grade_basis": ["放电痕迹明显"]}}))
    assert "**等级建议**：严重" in graded
    assert "放电痕迹明显" in graded


def test_markdown_handles_string_json_columns():
    report = _report()
    import json

    report["output"] = json.dumps(report["output"], ensure_ascii=False)
    report["model_usage"] = json.dumps(report["model_usage"])
    assert "鸟害" in render_markdown(report)


# --------------------------------------------------------------------------
# 不溯源：导出不含原文引用与来源路径
# --------------------------------------------------------------------------


@pytest.mark.parametrize("dirty,clean_fragment", [
    ("来源：E:\\kg-rag\\data\\R05.pdf", "E:\\kg-rag"),
    ("见 https://example.com/report/123", "https://"),
    ("原文：某某报告第 3 节", "某某报告第 3 节"),
    ("附件 R05.pdf 记录了过程", "R05.pdf"),
    ("参考 www.example.com", "www.example.com"),
])
def test_sanitize_removes_source_paths_and_quotes(dirty, clean_fragment):
    cleaned = sanitize(dirty)
    assert clean_fragment not in cleaned
    assert "已隐去" in cleaned


def test_markdown_export_redacts_source_paths_everywhere():
    report = _report()
    report["title"] = "见 https://internal.example/R05 的报告"
    report["output"]["conclusion"]["summary"] = "原文：E:\\kg-rag\\R05.pdf 提到鸟害"
    report["output"]["evidence"] = [{"summary": "来源：R05.pdf"}]
    text = render_markdown(report)
    for leaked in ("https://internal.example", "E:\\kg-rag", "R05.pdf", "原文："):
        assert leaked not in text, leaked


# --------------------------------------------------------------------------
# PDF
# --------------------------------------------------------------------------


def test_pdf_is_a_valid_pdf_document():
    data = render_pdf(render_markdown(_report()))
    assert data.startswith(b"%PDF-")
    assert b"%%EOF" in data
    assert len(data) > 1000


def test_pdf_escapes_markup_characters():
    data = render_pdf("# 标题\n\n- a < b & c > d\n")
    assert data.startswith(b"%PDF-")


# --------------------------------------------------------------------------
# 列表、筛选、分页与归属（真实库）
# --------------------------------------------------------------------------


@pytest.fixture()
def report_service(db_engine):
    from app.core.config import get_settings
    from app.services.diagnosis.service import DiagnosisService

    connection = db_engine.connect()
    transaction = connection.begin()
    service = DiagnosisService(connection, get_settings())
    service._connection_for_test = connection
    service._transaction_for_test = transaction
    yield service
    transaction.rollback()
    connection.close()


@pytest.fixture()
def owner_id(db_engine, report_service):
    from sqlalchemy import text

    actor = f"user-rpt-{uuid.uuid4().hex[:10]}"
    now = datetime.now(timezone.utc).replace(tzinfo=None)
    report_service.connection.execute(
        text("INSERT INTO users (user_id, username, display_name, password_hash, role,"
             " enabled, must_reset, created_at, updated_at)"
             " VALUES (:id, :name, '报告用户', :phash, 'user', 1, 0, :now, :now)"),
        {"id": actor, "name": actor,
         "phash": "$argon2id$v=19$m=65536,t=3,p=4$c2FsdHNhbHQ$c2FsdHNhbHQ", "now": now},
    )
    return actor


def _insert(service, owner: str, *, title: str, status: str = "COMPLETE",
            mode: str = "FAULT", summary: str = "某某线跳闸") -> str:
    from sqlalchemy import text

    report_id = f"diag:test-{uuid.uuid4().hex[:12]}"
    now = datetime.now(timezone.utc).replace(tzinfo=None)
    service.connection.execute(
        text("INSERT INTO diagnosis_reports (report_id, owner_id, diagnosis_mode, title,"
             " input_summary, output_json, status, model_usage_json, created_at)"
             " VALUES (:id, :owner, :mode, :title, :summary, '{}', :status, '{}', :now)"),
        {"id": report_id, "owner": owner, "mode": mode, "title": title,
         "summary": summary, "status": status, "now": now},
    )
    return report_id


def _actor(user_id: str, role: str = "user"):
    return SimpleNamespace(user=SimpleNamespace(user_id=user_id, role=role, enabled=True))


def test_list_filters_and_paginates(report_service, owner_id):
    actor = _actor(owner_id)
    inserted: dict[str, str] = {}
    for index in range(5):
        inserted[f"报告 {index}"] = _insert(
            report_service, owner_id, title=f"报告 {index}",
            status="COMPLETE" if index % 2 == 0 else "FAILED", summary=f"对象-{index}")
    page = report_service.list_reports(actor, limit=2, offset=0)
    assert page["total"] == 5
    assert len(page["reports"]) == 2
    second = report_service.list_reports(actor, limit=2, offset=2)
    assert {r["report_id"] for r in page["reports"]}.isdisjoint(
        {r["report_id"] for r in second["reports"]})

    failed = report_service.list_reports(actor, status="FAILED")
    assert failed["total"] == 2
    assert all(r["status"] == "FAILED" for r in failed["reports"])

    matched = report_service.list_reports(actor, object_keyword="对象-3")
    assert [r["report_id"] for r in matched["reports"]] == [inserted["报告 3"]]


def test_list_rejects_unknown_status(report_service, owner_id):
    from app.services.diagnosis.service import DiagnosisError

    with pytest.raises(DiagnosisError) as excinfo:
        report_service.list_reports(_actor(owner_id), status="MAYBE")
    assert excinfo.value.status_code == 400


def test_other_user_cannot_list_or_export(report_service, owner_id):
    from app.services.diagnosis.service import DiagnosisError

    report_id = _insert(report_service, owner_id, title="只有本人可见")
    stranger = _actor(f"user-other-{uuid.uuid4().hex[:8]}")
    listed = report_service.list_reports(stranger)
    assert report_id not in {r["report_id"] for r in listed["reports"]}
    with pytest.raises(DiagnosisError) as excinfo:
        report_service.export_report(stranger, report_id, fmt="md")
    assert excinfo.value.status_code == 404


def test_admin_sees_all_and_exports(report_service, owner_id):
    from sqlalchemy import text

    report_id = _insert(report_service, owner_id, title="管理员可见")
    admin = _actor("admin:anyone", "admin")
    report_service.connection.execute(
        text("INSERT INTO users (user_id, username, display_name, password_hash, role,"
             " enabled, must_reset, created_at, updated_at)"
             " VALUES ('admin:anyone', 'admin-anyone', '管理员', 'x', 'admin', 1, 0, :now, :now)"
             " ON DUPLICATE KEY UPDATE display_name='管理员'"),
        {"now": datetime.now(timezone.utc).replace(tzinfo=None)},
    )
    assert report_id in {r["report_id"] for r in report_service.list_reports(admin)["reports"]}
    media_type, content, filename = report_service.export_report(admin, report_id, fmt="md")
    assert media_type.startswith("text/markdown")
    assert filename.endswith(".md")
    assert "管理员可见".encode() in content
    pdf_type, pdf_content, pdf_name = report_service.export_report(admin, report_id, fmt="pdf")
    assert pdf_type == "application/pdf"
    assert pdf_content.startswith(b"%PDF-")
    assert pdf_name.endswith(".pdf")


def test_export_rejects_unknown_format(report_service, owner_id):
    from app.services.diagnosis.service import DiagnosisError

    report_id = _insert(report_service, owner_id, title="格式")
    with pytest.raises(DiagnosisError) as excinfo:
        report_service.export_report(_actor(owner_id), report_id, fmt="docx")
    assert excinfo.value.status_code == 400
