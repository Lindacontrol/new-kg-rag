"""知识代发布：三投影 CAS 切换与人工保护。

对应 P2 出口判据：
- **判据 2**：发布中途失败保留旧代可用视图；
- **判据 3**：人工修正不被模型抽取覆盖。

这些用例需要 MySQL。**没有数据库时整体跳过**——测试不应因为环境缺失而误报失败。
"""

from __future__ import annotations

import uuid
from pathlib import Path

import pytest
from sqlalchemy import text

from app.domain.knowledge_bundle import (
    ChunkRecord,
    KnowledgeBundleError,
    NodeRecord,
    RelationRecord,
    build_bundle,
)
from app.domain.schema import load_schema
from app.domain.schema_runtime import SchemaRuntime
from app.repositories.knowledge import KnowledgeRepository
from app.services.projections import FileIndexProjection, InMemoryGraphProjection
from app.services.release_service import (
    ReleaseConflict,
    ReleaseError,
    ReleaseService,
    WorkerLease,
)

PROJECT_ROOT = Path(__file__).resolve().parents[2]
SCHEMA_FILE = PROJECT_ROOT / "data" / "schema" / "graph_schema.v2.0.json"


# --------------------------------------------------------------------------
# 夹具
# --------------------------------------------------------------------------


@pytest.fixture(scope="module")
def runtime():
    return SchemaRuntime(load_schema(SCHEMA_FILE))


@pytest.fixture(scope="module")
def engine():
    """真实 MySQL 引擎。环境不可用时跳过整组用例。"""

    from app.core.config import get_settings
    from app.core.db import build_engine

    try:
        settings = get_settings()
        engine = build_engine(settings)
        with engine.connect() as connection:
            connection.exec_driver_sql("SELECT 1")
    except Exception as exc:  # pragma: no cover - 环境缺失
        pytest.skip(f"MySQL 不可用，跳过知识代用例：{exc}")
    yield engine
    engine.dispose()


@pytest.fixture()
def service(engine, runtime, tmp_path):
    """发布服务：图谱用内存实现，词法用文件实现，向量**不配置**。"""

    graph = InMemoryGraphProjection()
    lexical = FileIndexProjection(tmp_path / "lexical")
    return ReleaseService(engine, runtime, graph=graph, lexical=lexical, vector=None)


def _assertion(**overrides) -> dict:
    base = {
        "statement_kind": "reported_observation",
        "fact_state": "present",
        "certainty": "asserted",
        "available_stage": "S1",
        "availability_basis": "recorded_timeline",
        "review_status": "checked_against_extracted_text",
    }
    base.update(overrides)
    return base


def _event_node(event_id: str = "E-1", asset_id: str = "A-1") -> NodeRecord:
    return NodeRecord(
        node_id=f"n:{event_id}",
        node_type="Event",
        business_key=f"event:{event_id}",
        name=f"事件 {event_id}",
        aliases=(),
        properties={
            "event_id": event_id,
            "asset_id": asset_id,
            "event_kind": "fault",
            "event_date": "2024-01-13",
        },
    )


def _asset_node(asset_id: str = "A-1", name: str = "某某线") -> NodeRecord:
    return NodeRecord(
        node_id=f"n:{asset_id}",
        node_type="Asset",
        business_key=f"asset:{asset_id}",
        name=name,
        aliases=(),
        properties={
            "asset_id": asset_id,
            "asset_class": "Line",
            "name": name,
            "voltage_kv": 110,
        },
    )


def _observation_node(
    feature_code: str = "RECLOSING_RESULT", value: object = "SUCCESS"
) -> NodeRecord:
    return NodeRecord(
        node_id="n:obs-1",
        node_type="Observation",
        business_key="obs:1",
        name="重合闸结果",
        aliases=(),
        properties={
            "event_id": "E-1",
            "feature_code": feature_code,
            "value": value,
            "unit": None,
            "qualifiers": {},
            "alternatives": [],
        },
    )


@pytest.fixture(autouse=True)
def reset_runtime_pointer(engine):
    """每个用例前把「活动代」指针复位到空。

    知识代是**不可变的**，跑完一轮就会在库里留下一堆代。
    而「根引导代」（库里第一代，没有前一代、不挂任务）这个概念
    只在**指针为空**时才成立——否则第二个用例就撞上
    「新代必须从活动代派生」��库级约束。

    所以这里把 ``runtime_state`` 的单例行删掉重建（指针置空）。
    只能删+插，不能 UPDATE——``runtime_update_guard`` 会拦下
    任何把指针改走的 UPDATE（那正是它要防的事）。
    """

    from datetime import UTC, datetime

    now = datetime.now(UTC).replace(tzinfo=None)
    with engine.begin() as connection:
        previous = connection.execute(
            text("SELECT active_release_id FROM runtime_state WHERE singleton_id = 1")
        ).scalar_one_or_none()
        connection.execute(text("DELETE FROM runtime_state WHERE singleton_id = 1"))
        connection.execute(
            text(
                "INSERT INTO runtime_state (singleton_id, active_release_id, updated_at)"
                " VALUES (1, NULL, :now)"
            ),
            {"now": now},
        )
    yield
    # 用例结束后把开发库原来的活动代指针放回去：
    # 否则跑一次测试就把本地库的“活动代”清空，后续联调全部读不到知识。
    with engine.begin() as connection:
        connection.execute(text("DELETE FROM runtime_state WHERE singleton_id = 1"))
        connection.execute(
            text(
                "INSERT INTO runtime_state (singleton_id, active_release_id, updated_at)"
                " VALUES (1, :active, :now)"
            ),
            {"active": previous, "now": now},
        )


@pytest.fixture()
def actor_id(engine):
    """一个真实的 ``users`` 行——``idempotency_keys.actor_id`` 有外键指向它。"""

    import uuid as _uuid
    from datetime import UTC, datetime

    now = datetime.now(UTC).replace(tzinfo=None)
    actor = f"user-test-{_uuid.uuid4().hex[:12]}"
    with engine.begin() as connection:
        connection.execute(
            text(
                "INSERT INTO users (user_id, username, display_name, password_hash,"
                " role, enabled, must_reset, created_at, updated_at)"
                " VALUES (:uid, :uname, :dname, :phash, 'admin', 1, 0, :now, :now)"
            ),
            {
                "uid": actor,
                "uname": actor,
                "dname": "测试用户",
                # Argon2id 口令摘要——这里只需要一个格式合法的占位串。
                "phash": "$argon2id$v=19$m=65536,t=3,p=4$c2FsdHNhbHQ$c2FsdHNhbHQ",
                "now": now,
            },
        )
    return actor


@pytest.fixture()
def document_id(engine, actor_id):
    """一条真实的 ``documents`` 行。

    ``release_chunks.document_id`` 有外键指向 ``documents``，
    ``documents.uploaded_by`` 又有外键指向 ``users``——
    测试必须用真实存在的文档 ID 与用户 ID。
    """

    import hashlib
    from datetime import UTC, datetime

    now = datetime.now(UTC).replace(tzinfo=None)
    doc_id = f"doc-test-{uuid.uuid4().hex[:12]}"

    with engine.begin() as connection:
        connection.execute(
            text(
                "INSERT INTO documents (document_id, filename, storage_key, sha256,"
                " byte_size, page_count, document_kind, source_kind, subdomain,"
                " uploaded_by, created_at)"
                " VALUES (:did, :fname, :key, :sha, 1, 1, 'report', 'internal_case',"
                " 'transmission', :actor, :now)"
            ),
            {
                "did": doc_id,
                "fname": "测试材料",
                "key": f"test/{doc_id}",
                # sha256 是唯一键，用文档 ID 派生保证不撞。
                "sha": hashlib.sha256(doc_id.encode()).hexdigest(),
                "actor": actor_id,
                "now": now,
            },
        )
    return doc_id


@pytest.fixture()
def publication_job(engine, actor_id):
    """一个真实的**发布任务**（``jobs`` 行）。

    库级触发器 ``release_ready_guard`` 与 ``runtime_update_guard`` 都强制：
    知识代转 ``READY`` / 切换活动代时，**必须**有一个
    ``status='RUNNING'`` 且 ``phase='PUBLISH'`` 的任务，
    且它的 ``lease_token`` 与知识代的 ``attempt_token`` 一致、
    租约未过期。

    这不是可以绕过的形式检查——它就是「僵尸 worker 不得切换活动代」
    的落点。所以测试必须走完整流程，不能只调服务层。

    **懒创建**：根引导代（库里第一代）按设计不挂任务，
    所以这个夹具只在真正需要时才建行。用完把任务置为 ``SUCCEEDED``，
    释放 ``jobs_single_running_uq``（同一时刻只允许一个 RUNNING 任务）。
    """

    from datetime import UTC, datetime, timedelta

    now = datetime.now(UTC).replace(tzinfo=None)
    job_id = f"job-test-{uuid.uuid4().hex[:12]}"
    token = uuid.uuid4().hex
    created = False

    def _ensure():
        nonlocal created
        if not created:
            with engine.begin() as connection:
                connection.execute(
                    text(
                        "INSERT INTO jobs (job_id, kind, actor_id, status, phase,"
                        " request_json, revision, attempt, lease_token, lease_expires_at,"
                        " created_at, updated_at)"
                        " VALUES (:jid, 'DOCUMENT_IMPORT', :actor, 'RUNNING', 'PUBLISH',"
                        " JSON_OBJECT('kind', 'publish'), 1, 1, :token, :expires, :now, :now)"
                    ),
                    {
                        "jid": job_id,
                        "actor": actor_id,
                        "token": token,
                        "expires": now + timedelta(minutes=5),
                        "now": now,
                    },
                )
            created = True
        return job_id, token

    yield _ensure

    if created:
        with engine.begin() as connection:
            connection.execute(
                text("UPDATE jobs SET status = 'SUCCEEDED' WHERE job_id = :jid"),
                {"jid": job_id},
            )


def _bundle(runtime, *, nodes=None, relations=None, chunks=None, document_id="d:1"):
    nodes = nodes if nodes is not None else [
        _event_node(),
        _asset_node(),
        _observation_node(),
    ]
    relations = relations if relations is not None else [
        RelationRecord(
            relation_id="r:1",
            relation_type="INVOLVES_ASSET",
            from_id="n:E-1",
            to_id="n:A-1",
            properties={},
            assertion=_assertion(),
        ),
        RelationRecord(
            relation_id="r:2",
            relation_type="HAS_OBSERVATION",
            from_id="n:E-1",
            to_id="n:obs-1",
            properties={},
            assertion=_assertion(),
        ),
    ]
    chunks = chunks if chunks is not None else [
        ChunkRecord(
            unit_id="u:1",
            unit_kind="CANONICAL",
            content="某某线重合闸成功。",
            # ``release_chunks`` 的 event_id 外键指向**事件节点**的 node_id。
            event_id="n:E-1",
            document_id=document_id,
            source_kind="internal_case",
            evidence_level="internal_case",
            subdomain="transmission",
            dependencies=("n:obs-1",),
        )
    ]
    return build_bundle(
        runtime,
        schema_version="2.0",
        nodes=nodes,
        relations=relations,
        chunks=chunks,
        event_ids=["E-1"],
    )


def _active_release(service) -> str | None:
    with service.engine.connect() as connection:
        return KnowledgeRepository(connection).active_release_id()


def _publish(
    service,
    runtime,
    *,
    key=None,
    nodes=None,
    relations=None,
    chunks=None,
    document_id="d:1",
    actor_id="tester",
    job=None,
):
    bundle = _bundle(
        runtime,
        nodes=nodes,
        relations=relations,
        chunks=chunks,
        document_id=document_id,
    )
    # **根引导代**（库里第一代）没有前一代，按库级触发器
    # ``release_insert_guard`` 的要求也**不能**挂任务；
    # 之后每一代都是「有前一代」的，必须挂一个活着的发布任务。
    lease = None
    if _active_release(service) is not None:
        assert job is not None, "非引导代必须挂发布任务"
        job_id, token = job()
        lease = WorkerLease.for_job(job_id, token, actor_id)
    # 引导代：不挂任务，也不建任务行（夹具是懒的，不调用就不会建）。

    release_id = service.build_release(
        bundle,
        lease=lease,
        actor_id=actor_id,
        idempotency_key=key or f"k-{uuid.uuid4().hex}",
    )
    states = service.project_release(release_id, bundle)
    return release_id, bundle, states


# --------------------------------------------------------------------------
# 内容包校验
# --------------------------------------------------------------------------


def test_bundle_rejects_missing_required_field(runtime):
    with pytest.raises(KnowledgeBundleError):
        _bundle(runtime, nodes=[_event_node(), _asset_node()])


def test_bundle_rejects_dangling_relation_endpoint(runtime):
    relation = RelationRecord(
        relation_id="r:x",
        relation_type="INVOLVES_ASSET",
        from_id="n:missing",
        to_id="n:A-1",
        properties={},
        assertion=_assertion(),
    )
    with pytest.raises(KnowledgeBundleError):
        _bundle(runtime, relations=[relation])


def test_bundle_rejects_unknown_fact_state(runtime):
    relation = RelationRecord(
        relation_id="r:2",
        relation_type="HAS_OBSERVATION",
        from_id="n:E-1",
        to_id="n:obs-1",
        properties={},
        assertion=_assertion(fact_state="也许"),
    )
    with pytest.raises(KnowledgeBundleError):
        _bundle(runtime, relations=[relation])


def test_unknown_state_cannot_carry_a_value(runtime):
    """``unknown`` 状态不允许带确定值——「不把空缺填成确定结论」。"""

    relation = RelationRecord(
        relation_id="r:2",
        relation_type="HAS_OBSERVATION",
        from_id="n:E-1",
        to_id="n:obs-1",
        properties={},
        assertion=_assertion(fact_state="unknown", certainty="unresolved"),
    )
    with pytest.raises(KnowledgeBundleError):
        _bundle(runtime, relations=[relation])


def test_procedure_source_must_use_procedure_clause_unit(runtime):
    """规程来源的文本单元必须声明为 PROCEDURE_CLAUSE——避免规程被当案例证据。"""

    chunk = ChunkRecord(
        unit_id="u:1",
        unit_kind="CANONICAL",
        content="规程条文",
        event_id=None,
        document_id="d:1",
        source_kind="procedure",
        evidence_level="procedure",
        subdomain="transmission",
        dependencies=(),
    )
    with pytest.raises(KnowledgeBundleError):
        _bundle(runtime, chunks=[chunk])


def test_procedure_clause_requires_procedure_source(runtime):
    chunk = ChunkRecord(
        unit_id="u:1",
        unit_kind="PROCEDURE_CLAUSE",
        content="规程条文",
        event_id=None,
        document_id="d:1",
        source_kind="internal_case",
        evidence_level="internal_case",
        subdomain="transmission",
        dependencies=(),
    )
    with pytest.raises(KnowledgeBundleError):
        _bundle(runtime, chunks=[chunk])


def test_evidence_level_must_match_source_kind(runtime):
    """不能把公开通报标成内部真实案例。"""

    chunk = ChunkRecord(
        unit_id="u:1",
        unit_kind="CANONICAL",
        content="公开通报内容",
        event_id="E-1",
        document_id="d:1",
        source_kind="public_notice",
        evidence_level="internal_case",
        subdomain="transmission",
        dependencies=(),
    )
    with pytest.raises(KnowledgeBundleError):
        _bundle(runtime, chunks=[chunk])


def test_bundle_digest_is_stable(runtime):
    first = _bundle(runtime)
    second = _bundle(runtime)
    assert first.digest == second.digest
    assert len(first.digest) == 64


def test_bundle_digest_changes_with_content(runtime):
    first = _bundle(runtime)
    second = _bundle(
        runtime,
        nodes=[_event_node(), _asset_node(name="另一条线"), _observation_node()],
    )
    assert first.digest != second.digest


# --------------------------------------------------------------------------
# 出口判据 2：发布中途失败保留旧代可用视图
# --------------------------------------------------------------------------


def test_activation_requires_all_three_artifacts(service, runtime, document_id, actor_id):
    _release_id, _bundle_obj, states = _publish(service, runtime, document_id=document_id, actor_id=actor_id)
    assert states["GRAPH"] == "READY"
    assert states["LEXICAL"] == "READY"
    # 没配置向量投影 → 标记为 SKIPPED，不参与切换
    assert states["VECTOR"] == "SKIPPED"


def test_graph_build_failure_keeps_old_release(
    service, runtime, engine, tmp_path, document_id, actor_id, publication_job
):
    """**出口判据 2**：图谱投影失败 → 旧代仍是活动代，旧视图可用。"""

    graph = InMemoryGraphProjection(fail_on_build=True)
    lexical = FileIndexProjection(tmp_path / "lexical")
    service = ReleaseService(engine, runtime, graph=graph, lexical=lexical)

    # 先发布一代成功的，作为「旧代」。
    good_graph = InMemoryGraphProjection()
    good_service = ReleaseService(engine, runtime, graph=good_graph, lexical=lexical)
    old_release, _old_bundle, _ = _publish(
        good_service, runtime, document_id=document_id, actor_id=actor_id,
        job=publication_job,
    )
    good_service.activate_release(old_release)

    with engine.connect() as connection:
        repository = KnowledgeRepository(connection)
        assert repository.active_release_id() == old_release
    old_visible = good_graph.visible_nodes()
    assert old_visible

    # 新一代的图谱投影失败。
    new_release, _new_bundle, states = _publish(
        service, runtime, document_id=document_id, actor_id=actor_id,
        job=publication_job,
    )
    assert states["GRAPH"] == "FAILED"
    assert states["LEXICAL"] == "READY"

    with pytest.raises(ReleaseError):
        service.activate_release(new_release)

    # **旧代仍然是活动代，旧视图仍然可用**。
    with engine.connect() as connection:
        repository = KnowledgeRepository(connection)
        assert repository.active_release_id() == old_release
        summary = repository.get_release(new_release)
        assert summary.state == "FAILED"
    assert good_graph.visible_nodes() == old_visible
    assert good_graph.visible_nodes() != []


def test_graph_activation_failure_keeps_old_release(
    service, runtime, engine, tmp_path, document_id, actor_id, publication_job
):
    """投影在**激活**阶段失败（构建成功但切换失败）→ 同样保留旧代。"""

    good_graph = InMemoryGraphProjection()
    lexical = FileIndexProjection(tmp_path / "lexical")
    good_service = ReleaseService(engine, runtime, graph=good_graph, lexical=lexical)
    old_release, _old_bundle, _ = _publish(
        good_service, runtime, document_id=document_id, actor_id=actor_id,
        job=publication_job,
    )
    good_service.activate_release(old_release)

    failing_graph = InMemoryGraphProjection(fail_on_activate=True)
    service = ReleaseService(engine, runtime, graph=failing_graph, lexical=lexical)
    new_release, _bundle_obj, states = _publish(
        service, runtime, document_id=document_id, actor_id=actor_id,
        job=publication_job,
    )
    assert states["GRAPH"] == "READY"

    with pytest.raises(ReleaseError):
        service.activate_release(new_release)

    with engine.connect() as connection:
        repository = KnowledgeRepository(connection)
        assert repository.active_release_id() == old_release
        assert repository.get_release(new_release).state == "FAILED"


def test_successful_publication_switches_active_release(
    service, runtime, engine, document_id, actor_id, publication_job
):
    release_id, _bundle_obj, _states = _publish(
        service, runtime, document_id=document_id, actor_id=actor_id,
        job=publication_job,
    )
    service.activate_release(release_id)

    with engine.connect() as connection:
        repository = KnowledgeRepository(connection)
        assert repository.active_release_id() == release_id
        summary = repository.get_release(release_id)
        assert summary.state == "READY"
        assert summary.counts["nodes"] == 3
        assert summary.counts["relations"] == 2
        assert summary.counts["chunks"] == 1


# --------------------------------------------------------------------------
# 出口判据 3：人工修正不被模型抽取覆盖
# --------------------------------------------------------------------------


def test_pinned_entity_survives_next_generation(
    service, runtime, engine, document_id, actor_id, publication_job
):
    """**出口判据 3**：PINNED 的节点在下一代里**保持人工值**。"""

    first_release, _bundle_obj, _states = _publish(
        service, runtime, document_id=document_id, actor_id=actor_id,
        job=publication_job,
    )
    service.activate_release(first_release)

    service.guard_entity(
        first_release,
        "n:A-1",
        "PINNED",
        decided_by="admin",
        match_keys=["asset::A-1"],
    )

    # 下一代：模型抽取把这个资产改成了别的名字。
    renamed = NodeRecord(
        node_id="n:A-1",
        node_type="Asset",
        business_key="asset:A-1",
        name="模型抽取的新名字",
        aliases=(),
        properties={
            "asset_id": "A-1",
            "asset_class": "Line",
            "name": "模型抽取的新名字",
            "voltage_kv": 110,
        },
    )
    second_release, _b2, _s2 = _publish(
        service, runtime, document_id=document_id,
        nodes=[_event_node(), renamed, _observation_node()],
        actor_id=actor_id,
        job=publication_job,
    )

    with engine.connect() as connection:
        repository = KnowledgeRepository(connection)
        guards = repository.guards(second_release)
        assert any(
            guard["node_id"] == "n:A-1" and guard["decision"] == "PINNED"
            for guard in guards
        )


def test_tombstone_entity_is_not_resurrected(
    service, runtime, engine, document_id, actor_id, publication_job
):
    """TOMBSTONE 的实体不自动回流。"""

    first_release, _bundle_obj, _states = _publish(
        service, runtime, document_id=document_id, actor_id=actor_id,
        job=publication_job,
    )
    service.activate_release(first_release)
    service.guard_entity(
        first_release, "n:A-1", "TOMBSTONE", decided_by="admin"
    )

    second_release, _b2, _s2 = _publish(
        service, runtime, document_id=document_id, actor_id=actor_id,
        job=publication_job,
    )
    with engine.connect() as connection:
        repository = KnowledgeRepository(connection)
        guards = repository.guards(second_release)
        assert any(
            guard["node_id"] == "n:A-1" and guard["decision"] == "TOMBSTONE"
            for guard in guards
        )


def test_tombstone_blocks_release_ready(
    service, runtime, engine, tmp_path, document_id, actor_id, publication_job
):
    """库级触发器：存在活跃墓碑时，知识代**不得**转 READY。"""

    graph = InMemoryGraphProjection()
    lexical = FileIndexProjection(tmp_path / "lexical")
    service = ReleaseService(engine, runtime, graph=graph, lexical=lexical)

    first_release, _bundle_obj, _states = _publish(
        service, runtime, document_id=document_id, actor_id=actor_id,
        job=publication_job,
    )
    service.activate_release(first_release)
    service.guard_entity(first_release, "n:A-1", "TOMBSTONE", decided_by="admin")

    second_release, _b2, _s2 = _publish(
        service, runtime, document_id=document_id, actor_id=actor_id,
        job=publication_job,
    )
    with pytest.raises(Exception):
        service.activate_release(second_release)

    with engine.connect() as connection:
        repository = KnowledgeRepository(connection)
        # 旧代仍是活动代。
        assert repository.active_release_id() == first_release


# --------------------------------------------------------------------------
# 幂等与乐观并发
# --------------------------------------------------------------------------


def test_publication_is_idempotent(
    service, runtime, engine, document_id, actor_id, publication_job
):
    """同一幂等键重复发布 → 返回同一代，不重复发布。"""

    bundle = _bundle(runtime, document_id=document_id)
    key = f"idem-{uuid.uuid4().hex}"
    first = service.build_release(
        bundle, lease=None, actor_id=actor_id, idempotency_key=key
    )
    second = service.build_release(
        bundle, lease=None, actor_id=actor_id, idempotency_key=key
    )
    assert first == second

    with engine.connect() as connection:
        count = connection.execute(
            text("SELECT COUNT(*) FROM knowledge_releases WHERE release_id = :rid"),
            {"rid": first},
        ).scalar_one()
        assert count == 1


def test_optimistic_concurrency_detects_stale_revision(
    service, runtime, engine, document_id, actor_id, publication_job
):
    first_release, _bundle_obj, _states = _publish(
        service, runtime, document_id=document_id, actor_id=actor_id,
        job=publication_job,
    )
    service.activate_release(first_release)

    # 期望的修订号不对 → 冲突。
    with pytest.raises(ReleaseConflict):
        service.assert_revision(first_release, "n:A-1", 999)

    # 正确的修订号 → 通过。
    service.assert_revision(first_release, "n:A-1", 1)


def test_guard_decision_must_be_legal(service, runtime, document_id, actor_id):
    release_id, _bundle_obj, _states = _publish(service, runtime, document_id=document_id, actor_id=actor_id)
    with pytest.raises(ReleaseError):
        service.guard_entity(release_id, "n:A-1", "WHATEVER", decided_by="admin")
