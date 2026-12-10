"""候选 → 知识代 bundle 适配器：只搬运候选知识、冲突即失败、结构边由外键推导。"""

from __future__ import annotations

from pathlib import Path

import pytest

from app.domain.schema import load_schema
from app.domain.schema_runtime import SchemaRuntime
from app.services.documents.bundle import (
    CandidateBundleBuilder,
    CandidateBundleError,
)

PROJECT_ROOT = Path(__file__).resolve().parents[2]
SCHEMA_FILE = PROJECT_ROOT / "data" / "schema" / "graph_schema.v2.0.json"


@pytest.fixture(scope="module")
def runtime():
    return SchemaRuntime(load_schema(SCHEMA_FILE))


@pytest.fixture()
def builder(runtime):
    return CandidateBundleBuilder(runtime=runtime)


def _candidate(**overrides):
    candidate = {
        "source": {
            "document_kind": "report",
            "subdomain": "transmission",
            "document_id": "d:1",
        },
        "events": [
            {
                "event_id": "E-1",
                "asset_id": "A-1",
                "event_kind": "fault",
                "event_date": "2024-01-13",
            }
        ],
        "assets": [
            {
                "asset_id": "A-1",
                "asset_class": "Line",
                "name": "某某线",
                "voltage_kv": 110,
            }
        ],
        "facts": [
            {
                "event_id": "E-1",
                "predicate": "RECLOSING_RESULT",
                "value": "SUCCESS",
                "unit": None,
                "fact_state": "present",
            }
        ],
        "chunks": [
            {"event_id": "E-1", "content": "某某线重合闸成功。", "unit_kind": "CANONICAL"}
        ],
    }
    candidate.update(overrides)
    return candidate


def _chosen(candidate):
    return candidate["events"]


def test_builds_valid_bundle_with_structural_edges(builder):
    candidate = _candidate()
    bundle = builder(candidate, _chosen(candidate))
    types = {node.node_type for node in bundle.nodes}
    assert {"Event", "Asset", "Observation"} <= types
    relations = {rel.relation_type for rel in bundle.relations}
    assert "INVOLVES_ASSET" in relations
    assert "HAS_OBSERVATION" in relations
    assert bundle.digest and bundle.event_ids == ("E-1",)
    chunk = bundle.chunks[0]
    event_node = next(n for n in bundle.nodes if n.node_type == "Event")
    assert chunk.event_id == event_node.node_id


def test_node_ids_are_stable_across_runs(builder):
    first = builder(_candidate(), _candidate()["events"])
    second = builder(_candidate(), _candidate()["events"])
    assert [n.node_id for n in first.nodes] == [n.node_id for n in second.nodes]


def test_unregistered_fact_is_skipped_and_recorded(builder):
    """未注册的特征代码不阻塞发布，但会留痕，而不是静默丢弃。"""

    candidate = _candidate(
        facts=[
            {"event_id": "E-1", "predicate": "RECLOSING_RESULT", "value": "SUCCESS",
             "unit": None, "fact_state": "present", "certainty": "asserted"},
            {"event_id": "E-1", "predicate": "MAXIMUM_FAULT_CURRENT", "value": 12.5,
             "unit": "kA", "fact_state": "present", "certainty": "asserted"},
        ]
    )
    bundle = builder(candidate, _chosen(candidate))
    assert not any(
        node.properties.get("feature_code") == "MAXIMUM_FAULT_CURRENT"
        for node in bundle.nodes
    )
    assert builder.last_unmapped_facts == [
        {
            "mark": "unmapped_fact",
            "predicate": "MAXIMUM_FAULT_CURRENT",
            "value": 12.5,
            "fact_state": "present",
            "reason": "unregistered_feature",
        }
    ]


def test_absent_boolean_observation_gets_explicit_false(builder):
    """absent 的布尔观测补成 value=false：阴性事实必须是明确的布尔否定。"""

    candidate = _candidate(
        facts=[
            {"event_id": "E-1", "predicate": "RECLOSING_RESULT", "value": "SUCCESS",
             "unit": None, "fact_state": "present", "certainty": "asserted"},
            {"event_id": "E-1", "predicate": "FOREIGN_OBJECT_PRESENT", "value": None,
             "unit": None, "fact_state": "absent", "certainty": "asserted"},
        ]
    )
    bundle = builder(candidate, _chosen(candidate))
    observation = next(
        node for node in bundle.nodes
        if node.properties.get("feature_code") == "FOREIGN_OBJECT_PRESENT"
    )
    assert observation.properties["fact_state"] == "absent"
    assert observation.properties["value"] is False


def test_non_observation_fact_is_relocated_to_its_section(builder):
    """抽取器把 TEST_VERDICT 写进通用 facts 时，归位到 TestRecord 分节而不是阻塞发布。"""

    candidate = _candidate(
        facts=[
            {"event_id": "E-1", "predicate": "RECLOSING_RESULT", "value": "SUCCESS",
             "unit": None, "fact_state": "present", "certainty": "asserted"},
            {"event_id": "E-1", "asset_id": "A-1", "predicate": "TEST_VERDICT",
             "value": "attention", "unit": None, "fact_state": "present",
             "certainty": "asserted"},
        ]
    )
    bundle = builder(candidate, _chosen(candidate))
    test_records = [node for node in bundle.nodes if node.node_type == "TestRecord"]
    assert len(test_records) == 1
    assert test_records[0].properties.get("feature_code") == "TEST_VERDICT"
    assert test_records[0].properties.get("review_status") == "relocated_from_facts"
    assert "HAS_TEST" in {rel.relation_type for rel in bundle.relations}


def test_unresolved_relation_reference_is_dropped(builder):
    """悬空引用整条丢弃：不补造节点，也不阻塞其余内容的发布。"""

    candidate = _candidate(
        relations=[
            {"relation_type": "HAS_CAUSE", "from": "E-1", "to": "does-not-exist"}
        ]
    )
    bundle = builder(candidate, _chosen(candidate))
    assert all(
        relation.to_id != "does-not-exist" and relation.from_id != "does-not-exist"
        for relation in bundle.relations
    )


def test_conflicting_duplicate_event_values_fail_closed(builder):
    candidate = _candidate(
        events=[
            {"event_id": "E-1", "asset_id": "A-1", "event_kind": "fault",
             "event_date": "2024-01-13"},
            {"event_id": "E-2", "same_event_as": "E-1", "event_kind": "defect"},
        ]
    )
    with pytest.raises(CandidateBundleError, match="冲突"):
        builder(candidate, candidate["events"])


def test_same_event_merge_keeps_first_value(builder):
    candidate = _candidate(
        events=[
            {"event_id": "E-1", "asset_id": "A-1", "event_kind": "fault",
             "event_date": "2024-01-13"},
            {"event_id": "E-2", "same_event_as": "E-1"},
        ]
    )
    bundle = builder(candidate, candidate["events"])
    events = [n for n in bundle.nodes if n.node_type == "Event"]
    assert len(events) == 1
    assert "E-2" in events[0].aliases


def test_unknown_state_with_value_fails_closed(builder):
    candidate = _candidate(
        facts=[
            {"event_id": "E-1", "predicate": "RECLOSING_RESULT", "value": "SUCCESS",
             "fact_state": "unknown", "certainty": "unresolved"}
        ]
    )
    with pytest.raises(CandidateBundleError, match="unknown"):
        builder(candidate, _chosen(candidate))


def test_missing_chunks_fails_closed(builder):
    candidate = _candidate(chunks=[])
    with pytest.raises(CandidateBundleError, match="文本单元"):
        builder(candidate, _chosen(candidate))


def test_excluded_events_are_not_published(builder):
    candidate = _candidate(
        events=[
            {"event_id": "E-1", "asset_id": "A-1", "event_kind": "fault",
             "event_date": "2024-01-13"},
            {"event_id": "E-9", "asset_id": "A-1", "event_kind": "defect",
             "event_date": "2024-02-01"},
        ],
        chunks=[
            {"event_id": "E-1", "content": "一。", "unit_kind": "CANONICAL"},
            {"event_id": "E-9", "content": "九。", "unit_kind": "CANONICAL"},
        ],
    )
    bundle = builder(candidate, candidate["events"], excluded=["E-9"])
    assert bundle.event_ids == ("E-1",)
    assert len(bundle.chunks) == 1
    assert bundle.chunks[0].content == "一。"


def test_invalid_asset_class_fails_schema_validation(builder):
    candidate = _candidate(
        assets=[{"asset_id": "A-1", "asset_class": "Spaceship", "name": "x"}]
    )
    with pytest.raises(Exception):
        builder(candidate, _chosen(candidate))
