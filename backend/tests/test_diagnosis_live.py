"""P6：诊断服务接真实 MySQL 的联调（库不可用时跳过）。

覆盖：任务落库与报告查询、创建者/管理员可见性、取消、
检修建议与巡视指导的“依据不足”分支（真实活动代上没有命中时）。

知识范围用注入的假实现替代真实活动代内容，其余（权限、落库、契约）走真实库。
"""

from __future__ import annotations

from datetime import datetime, timezone
from types import SimpleNamespace

import pytest

from app.core.config import get_settings
from app.core.db import session_scope
from app.services.diagnosis.service import DiagnosisError, DiagnosisService
from app.services.diagnosis.tools import EvidenceUnit


class ScopeStub:
    """替代 ReleaseKnowledgeScope：不触库读知识，其余行为一致。"""

    def __init__(self, units=(), release_id="rel:live"):
        self._units = list(units)
        self._release_id = release_id

    @property
    def release_id(self):
        return self._release_id

    def units(self):
        return list(self._units)

    def subjects(self):
        return []

    def search(self, query, limit):
        return self._units[:limit]

    def neighbors(self, node_id, depth):
        return []

    def unit(self, unit_id):
        return next((u for u in self._units if u.unit_id == unit_id), None)


def _actor(user_id, role="user"):
    return SimpleNamespace(user=SimpleNamespace(user_id=user_id, role=role))


@pytest.fixture()
def service_factory(db_engine, monkeypatch):
    settings = get_settings()

    def factory(units=(), release_id="rel:live", provider=None):
        connection = db_engine.connect()
        transaction = connection.begin()
        service = DiagnosisService(connection, settings, provider=provider)
        monkeypatch.setattr(service, "_scope", lambda: ScopeStub(units, release_id))
        service._connection_for_test = connection
        service._transaction_for_test = transaction
        return service

    created = []

    def wrapped(**kwargs):
        service = factory(**kwargs)
        created.append(service)
        return service

    yield wrapped
    for service in created:
        service._transaction_for_test.rollback()
        service._connection_for_test.close()


def _owner_id(db_engine) -> str:
    with session_scope(db_engine) as connection:
        row = connection.execute(
            __import__("sqlalchemy").text("SELECT user_id FROM users ORDER BY user_id LIMIT 1")
        ).scalar()
    return str(row)


def test_task_is_persisted_and_report_is_queryable(service_factory, db_engine):
    owner = _owner_id(db_engine)
    service = service_factory(units=[EvidenceUnit("u:1", "鸟害 跳闸", "transmission", "internal_report", "rel:live")])
    result = service.create_task(_actor(owner), mode="FAULT", query="线路跳闸，绝缘子有鸟粪")
    assert result["status"] == "COMPLETE"
    report = service.get_report(_actor(owner), result["report_id"])
    assert report["mode"] == "FAULT"
    assert report["output"]["tool_trace"]
    task = service.get_task(_actor(owner), result["report_id"])
    assert task["steps"]


def test_other_user_cannot_read_but_admin_can(service_factory, db_engine):
    owner = _owner_id(db_engine)
    service = service_factory(units=[EvidenceUnit("u:1", "跳闸", "transmission", "internal_report", "rel:live")])
    report_id = service.create_task(_actor(owner), mode="FAULT", query="跳闸")["report_id"]
    with pytest.raises(DiagnosisError) as excinfo:
        service.get_report(_actor("user:someone-else"), report_id)
    assert excinfo.value.status_code == 404
    assert service.get_report(_actor("admin:anyone", "admin"), report_id)["report_id"] == report_id


def test_cancel_marks_cancelled(service_factory, db_engine):
    owner = _owner_id(db_engine)
    service = service_factory()
    connection = service._connection_for_test
    report_id = "diag:test-cancel-" + owner[-6:]
    connection.execute(
        __import__("sqlalchemy").text(
            "INSERT INTO diagnosis_reports (report_id, owner_id, diagnosis_mode, title, input_summary,"
            " output_json, status, model_usage_json, created_at)"
            " VALUES (:id, :owner, 'FAULT', 't', 'q', '{}', 'RUNNING', '{}', :now)"
            " ON DUPLICATE KEY UPDATE status='RUNNING'"),
        {"id": report_id, "owner": owner, "now": datetime.now(timezone.utc).replace(tzinfo=None)},
    )
    result = service.cancel_task(_actor(owner), report_id)
    assert result["cancelled"] is True
    assert service.get_task(_actor(owner), report_id)["status"] == "CANCELLED"


def test_maintenance_insufficient_without_evidence(service_factory, db_engine):
    owner = _owner_id(db_engine)
    service = service_factory(units=[])
    advice = service.maintenance_advice(_actor(owner), device_category="断路器", description="机构异响")
    assert advice["insufficient"] is True
    assert advice["recommended_disposal"] is None


def test_inspection_says_missing_standard_instead_of_inventing(service_factory, db_engine):
    owner = _owner_id(db_engine)
    service = service_factory(units=[])
    guidance = service.inspection_guidance(_actor(owner), device_category="未知设备")
    assert guidance["standard_available"] is False
    assert guidance["items"] == []
    assert "缺少" in guidance["unavailable_reason"]


def test_inspection_uses_procedure_evidence_only(service_factory, db_engine):
    owner = _owner_id(db_engine)
    units = [
        EvidenceUnit("u:p", "变压器巡视：油温、油位应正常", "transmission", "procedure", "rel:live"),
        EvidenceUnit("u:c", "某报告提到巡视", "transmission", "internal_report", "rel:live"),
    ]
    service = service_factory(units=units)
    guidance = service.inspection_guidance(_actor(owner), device_category="变压器")
    assert guidance["standard_available"] is True
    assert all("u:c" not in item["criterion"] and "某报告" not in item["criterion"]
               for item in guidance["items"])
