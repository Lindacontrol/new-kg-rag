"""P7 图谱浏览与节点维护（管理员）：接真实 MySQL 的集成测试。

没有数据库时整组跳过。每个用例都从一个刚发布并激活的基础代开始：
维护改动本身是“新代 + 三投影 + CAS 切换”，必须走完整流程。

用例结束后把开发库原来的活动代指针放回去。
"""

from __future__ import annotations

import uuid
from pathlib import Path
from types import SimpleNamespace

import pytest
from sqlalchemy import text

from app.domain.knowledge_bundle import ChunkRecord, NodeRecord, RelationRecord, build_bundle
from app.domain.schema import load_schema
from app.domain.schema_runtime import SchemaRuntime
from app.repositories.knowledge import KnowledgeRepository
from app.services.node_admin import NodeAdminError, NodeAdminService
from app.services.projections import FileIndexProjection, InMemoryGraphProjection
from app.services.release_service import ReleaseService

PROJECT_ROOT = Path(__file__).resolve().parents[2]
SCHEMA_FILE = PROJECT_ROOT / "data" / "schema" / "graph_schema.v2.0.json"


@pytest.fixture(scope="module")
def runtime():
    return SchemaRuntime(load_schema(SCHEMA_FILE))


@pytest.fixture(scope="module")
def engine():
    from app.core.config import get_settings
    from app.core.db import build_engine

    try:
        engine = build_engine(get_settings())
        with engine.connect() as connection:
            connection.exec_driver_sql("SELECT 1")
    except Exception as exc:  # pragma: no cover - 环境缺失
        pytest.skip(f"MySQL 不可用，跳过图谱维护用例：{exc}")
    yield engine
    engine.dispose()


@pytest.fixture(autouse=True)
def reset_runtime_pointer(engine):
    from datetime import UTC, datetime

    now = datetime.now(UTC).replace(tzinfo=None)
    with engine.begin() as connection:
        previous = connection.execute(
            text("SELECT active_release_id FROM runtime_state WHERE singleton_id = 1")
        ).scalar_one_or_none()
        connection.execute(text("DELETE FROM runtime_state WHERE singleton_id = 1"))
        connection.execute(
            text("INSERT INTO runtime_state (singleton_id, active_release_id, updated_at)"
                 " VALUES (1, NULL, :now)"),
            {"now": now},
        )
    yield
    with engine.begin() as connection:
        connection.execute(text("DELETE FROM runtime_state WHERE singleton_id = 1"))
        connection.execute(
            text("INSERT INTO runtime_state (singleton_id, active_release_id, updated_at)"
                 " VALUES (1, :active, :now)"),
            {"active": previous, "now": now},
        )


@pytest.fixture()
def actor_id(engine):
    from datetime import UTC, datetime

    now = datetime.now(UTC).replace(tzinfo=None)
    actor = f"user-test-{uuid.uuid4().hex[:12]}"
    with engine.begin() as connection:
        connection.execute(
            text("INSERT INTO users (user_id, username, display_name, password_hash,"
                 " role, enabled, must_reset, created_at, updated_at)"
                 " VALUES (:uid, :uname, '管理员', :phash, 'admin', 1, 0, :now, :now)"),
            {"uid": actor, "uname": actor,
             "phash": "$argon2id$v=19$m=65536,t=3,p=4$c2FsdHNhbHQ$c2FsdHNhbHQ", "now": now},
        )
    return actor


@pytest.fixture()
def document_id(engine, actor_id):
    import hashlib
    from datetime import UTC, datetime

    now = datetime.now(UTC).replace(tzinfo=None)
    doc_id = f"doc-test-{uuid.uuid4().hex[:12]}"
    with engine.begin() as connection:
        connection.execute(
            text("INSERT INTO documents (document_id, filename, storage_key, sha256,"
                 " byte_size, page_count, document_kind, source_kind, subdomain,"
                 " uploaded_by, created_at)"
                 " VALUES (:did, '测试材料', :key, :sha, 1, 1, 'report', 'internal_case',"
                 " 'transmission', :actor, :now)"),
            {"did": doc_id, "key": f"test/{doc_id}",
             "sha": hashlib.sha256(doc_id.encode()).hexdigest(),
             "actor": actor_id, "now": now},
        )
    return doc_id


def _assertion() -> dict:
    return {"statement_kind": "reported_observation", "fact_state": "present",
            "certainty": "asserted", "available_stage": "S1",
            "availability_basis": "recorded_timeline",
            "review_status": "checked_against_extracted_text"}


def _bundle(runtime, document_id):
    event = NodeRecord(node_id="n:E-1", node_type="Event", business_key="event:E-1",
                       name="事件 E-1", aliases=(),
                       properties={"event_id": "E-1", "asset_id": "A-1",
                                   "event_kind": "fault", "event_date": "2024-01-13"})
    asset = NodeRecord(node_id="n:A-1", node_type="Asset", business_key="asset:A-1",
                       name="某某线", aliases=(),
                       properties={"asset_id": "A-1", "asset_class": "Line",
                                   "name": "某某线", "voltage_kv": 110})
    observation = NodeRecord(node_id="n:obs-1", node_type="Observation", business_key="obs:1",
                             name="重合闸结果", aliases=(),
                             properties={"event_id": "E-1", "feature_code": "RECLOSING_RESULT",
                                         "value": "SUCCESS", "unit": None,
                                         "qualifiers": {}, "alternatives": []})
    relations = [
        RelationRecord(relation_id="r:1", relation_type="INVOLVES_ASSET",
                       from_id="n:E-1", to_id="n:A-1", properties={}, assertion=_assertion()),
        RelationRecord(relation_id="r:2", relation_type="HAS_OBSERVATION",
                       from_id="n:E-1", to_id="n:obs-1", properties={}, assertion=_assertion()),
    ]
    chunk = ChunkRecord(unit_id="u:1", unit_kind="CANONICAL", content="某某线重合闸成功。",
                        event_id="n:E-1", document_id=document_id,
                        source_kind="internal_case", evidence_level="internal_case",
                        subdomain="transmission", dependencies=("n:obs-1",))
    return build_bundle(runtime, schema_version="2.0",
                        nodes=[event, asset, observation], relations=relations,
                        chunks=[chunk], event_ids=["E-1"])


@pytest.fixture()
def base_release(engine, runtime, document_id, actor_id):
    """发布并激活一个基础代，返回 (release_id, graph, lexical)。"""

    graph = InMemoryGraphProjection()
    lexical = FileIndexProjection(PROJECT_ROOT / "runtime" / "pytest-tmp" / "p7-lexical")
    service = ReleaseService(engine, runtime, graph=graph, lexical=lexical)
    bundle = _bundle(runtime, document_id)
    release_id = service.build_release(bundle, lease=None, actor_id=actor_id,
                                       idempotency_key=f"k-{uuid.uuid4().hex}")
    service.project_release(release_id, bundle)
    service.activate_release(release_id)
    return release_id, graph, lexical


@pytest.fixture()
def admin(engine, runtime, base_release, actor_id):
    with engine.connect() as connection:
        transaction = connection.begin()
        service = NodeAdminService(
            connection, runtime,
            release_factory=lambda conn: ReleaseService(
                conn.engine, runtime, connection=conn,
                graph=base_release[1], lexical=base_release[2], vector=None),
        )
        yield service, SimpleNamespace(user=SimpleNamespace(
            user_id=actor_id, role="admin", enabled=True))
        transaction.rollback()


def _active(engine) -> str | None:
    with engine.connect() as connection:
        return KnowledgeRepository(connection).active_release_id()


def _active_seen_by(service: NodeAdminService) -> str | None:
    """维护改动在服务自己的连接/事务里生效，未提交时别处连接看不到。"""

    return KnowledgeRepository(service.connection).active_release_id()


def test_overview_and_search_do_not_modify_graph(admin, engine):
    service, actor = admin
    before = _active(engine)
    overview = service.overview(actor)
    assert overview["node_count"] == 3
    assert overview["release_id"] == before
    found = service.search(actor, "某某线")
    assert [n["node_id"] for n in found["nodes"]] == ["n:A-1"]
    # 搜索不产生新代
    assert _active(engine) == before


def test_node_detail_reports_guard_and_dependencies(admin):
    service, actor = admin
    detail = service.node_detail(actor, "n:E-1")
    assert detail["node"]["node_type"] == "Event"
    assert detail["blocking"]["relations"]
    assert detail["neighbors"]["edges"]


def test_view_search_expand_never_writes(admin, engine):
    service, actor = admin
    before = _active(engine)
    service.node_detail(actor, "n:A-1", depth=2)
    service.search(actor, "")
    service.overview(actor)
    assert _active(engine) == before


def test_non_admin_can_view_but_cannot_edit(admin):
    service, _actor = admin
    user = SimpleNamespace(user=SimpleNamespace(user_id="u:x", role="user", enabled=True))
    # 查看是只读能力，普通用户也可用（FR-GRAPH-01）。
    assert service.overview(user)["node_count"] == 3
    detail = service.node_detail(user, "n:A-1")
    assert detail["can_edit"] is False
    assert "blocking" not in detail
    # 维护操作仍只限管理员。
    with pytest.raises(NodeAdminError) as excinfo:
        service.update_node(user, "n:A-1", expected_revision=1, name="改名")
    assert excinfo.value.status_code == 403
    with pytest.raises(NodeAdminError) as excinfo:
        service.deletion_preview(user, "n:obs-1")
    assert excinfo.value.status_code == 403


def test_edit_requires_matching_revision(admin, engine):
    service, actor = admin
    before = _active(engine)
    node = service.node_detail(actor, "n:A-1")["node"]
    with pytest.raises(NodeAdminError) as excinfo:
        service.update_node(actor, "n:A-1", expected_revision=node["entity_revision"] + 9,
                            name="新名称")
    assert excinfo.value.status_code == 409
    assert _active(engine) == before


def test_edit_publishes_new_generation_with_change(admin):
    service, actor = admin
    before = _active_seen_by(service)
    node = service.node_detail(actor, "n:A-1")["node"]
    result = service.update_node(actor, "n:A-1", expected_revision=node["entity_revision"],
                                 aliases=["某某线别名"])
    assert result["release_id"] != before
    assert _active_seen_by(service) == result["release_id"]
    updated = service.node_detail(actor, "n:A-1")["node"]
    assert "某某线别名" in updated["aliases"]


def test_duplicate_business_key_rejected(admin):
    service, actor = admin
    with pytest.raises(NodeAdminError) as excinfo:
        service.create_node(actor, node_type="Asset", business_key="asset:A-1",
                            name="重复资产", properties={"asset_id": "A-9",
                                                       "asset_class": "Line", "name": "重复资产"})
    assert excinfo.value.status_code == 409


def test_create_node_publishes(admin):
    service, actor = admin
    result = service.create_node(
        actor, node_type="Asset", business_key="asset:A-2", name="另一条线",
        properties={"asset_id": "A-2", "asset_class": "Line", "name": "另一条线"})
    assert _active_seen_by(service) == result["release_id"]
    assert service.node_detail(actor, result["node_id"])["node"]["name"] == "另一条线"


def test_relation_type_mismatch_rejected(admin):
    service, actor = admin
    with pytest.raises(Exception):
        service.add_relation(actor, relation_type="HAS_OBSERVATION",
                             from_id="n:A-1", to_id="n:E-1")


def test_deletion_preview_and_delete_writes_tombstone(admin):
    service, actor = admin
    preview = service.deletion_preview(actor, "n:obs-1")
    assert preview["blocked"] is False
    assert preview["removed_with_node"]["relations"] == 1

    node = service.node_detail(actor, "n:obs-1")["node"]
    result = service.delete_node(actor, "n:obs-1", preview_token=preview["token"],
                                 expected_revision=node["entity_revision"])
    assert result["deleted"] is True
    assert _active_seen_by(service) == result["release_id"]

    guard = KnowledgeRepository(service.connection).guard_for(result["release_id"], "n:obs-1")
    assert guard is not None and guard["decision"] == "TOMBSTONE"

    with pytest.raises(NodeAdminError):
        service.node_detail(actor, "n:obs-1")


def test_deleted_node_cannot_be_recreated_directly(admin):
    service, actor = admin
    preview = service.deletion_preview(actor, "n:obs-1")
    node = service.node_detail(actor, "n:obs-1")["node"]
    service.delete_node(actor, "n:obs-1", preview_token=preview["token"],
                        expected_revision=node["entity_revision"])
    with pytest.raises(NodeAdminError) as excinfo:
        service.update_node(actor, "n:obs-1", expected_revision=1, name="恢复")
    assert excinfo.value.status_code == 404


def test_stale_preview_is_rejected(admin):
    service, actor = admin
    preview = service.deletion_preview(actor, "n:obs-1")
    node = service.node_detail(actor, "n:obs-1")["node"]
    with pytest.raises(NodeAdminError) as excinfo:
        service.delete_node(actor, "n:obs-1", preview_token=preview["token"],
                            expected_revision=node["entity_revision"] + 5)
    assert excinfo.value.status_code == 409
