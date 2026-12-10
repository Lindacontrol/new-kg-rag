"""分层 schema v2.0 的运行时测试。

对应 BASE-17 / NEW-08：**新增设备类别以配置驱动方式接入，不改核心代码**。
"""

from __future__ import annotations

import copy
import json
from pathlib import Path

import pytest

from app.domain.schema import SchemaError, load_schema
from app.domain.schema_runtime import SchemaRuntime, SchemaViolation, valid_scalar

PROJECT_ROOT = Path(__file__).resolve().parents[2]
SCHEMA_FILE = PROJECT_ROOT / "data" / "schema" / "graph_schema.v2.0.json"


@pytest.fixture()
def schema():
    return load_schema(SCHEMA_FILE)


@pytest.fixture()
def runtime(schema):
    return SchemaRuntime(schema)


def _raw() -> dict:
    return json.loads(SCHEMA_FILE.read_text(encoding="utf-8"))


def _runtime_with(raw: dict) -> SchemaRuntime:
    return SchemaRuntime(load_schema_from_dict(raw))


def load_schema_from_dict(raw: dict):
    """从内存字典加载 schema（不落盘）。"""

    import tempfile

    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp) / "graph_schema.v2.0.json"
        path.write_text(json.dumps(raw, ensure_ascii=False), encoding="utf-8")
        return load_schema(path)


# --------------------------------------------------------------------------
# 加载与自检
# --------------------------------------------------------------------------


def test_schema_loads_with_expected_shape(schema):
    assert schema.version == "2.0"
    assert schema.required_layers == ["core", "transmission"]
    assert set(schema.optional_layers) == {
        "substation_primary",
        "substation_secondary",
        "distribution",
    }


def test_self_check_rejects_dangling_relation_endpoint():
    raw = _raw()
    raw["core"]["relation_types"]["HAS_OBSERVATION"]["to"] = ["NoSuchType"]
    with pytest.raises(SchemaError):
        _runtime_with(raw)


def test_self_check_rejects_asset_class_cycle():
    raw = _raw()
    raw["asset_class_tree"]["Line"]["parent"] = "Tower"
    raw["asset_class_tree"]["Tower"]["parent"] = "Line"
    with pytest.raises(SchemaError):
        _runtime_with(raw)


def test_duplicate_feature_code_is_rejected():
    raw = _raw()
    raw["extensions"]["transmission"]["features"]["TEST_ITEM"] = dict(
        raw["core"]["features"]["TEST_ITEM"]
    )
    with pytest.raises(SchemaError):
        _runtime_with(raw)


# --------------------------------------------------------------------------
# P2-T3 字段类型校验
# --------------------------------------------------------------------------


def test_validate_node_requires_mandatory_fields(runtime):
    with pytest.raises(SchemaViolation) as excinfo:
        runtime.validate_node("Tower", {"asset_id": "T-1"})
    assert "tower_number" in str(excinfo.value)


def test_validate_node_checks_field_types(runtime):
    # tower_number 声明为 positive_integer
    with pytest.raises(SchemaViolation):
        runtime.validate_node(
            "Tower", {"asset_id": "T-1", "line_id": "L-1", "tower_number": "十二"}
        )
    runtime.validate_node(
        "Tower", {"asset_id": "T-1", "line_id": "L-1", "tower_number": 12}
    )


def test_validate_node_checks_vocabulary_fields(runtime):
    # event_kind 是词表型字段
    with pytest.raises(SchemaViolation):
        runtime.validate_node(
            "Event",
            {
                "event_id": "E-1",
                "asset_id": "A-1",
                "event_kind": "爆炸",
                "event_date": "2024-01-13",
            },
        )


def test_validate_node_rejects_unknown_asset_class(runtime):
    with pytest.raises(SchemaViolation):
        runtime.validate_node(
            "Asset",
            {"asset_id": "A-1", "asset_class": "NotAClass", "name": "x"},
        )


def test_nullable_fields_accept_none(runtime):
    runtime.validate_node(
        "Asset",
        {"asset_id": "A-1", "asset_class": "Line", "name": "某某线", "voltage_kv": None},
    )


@pytest.mark.parametrize(
    ("value", "expected", "ok"),
    [
        ("abc", "string", True),
        ("  ", "string", False),
        (None, "nullable_string", True),
        (5, "positive_number", True),
        (0, "positive_number", False),
        (-1, "nonnegative_number", False),
        (0, "nonnegative_number", True),
        (3, "nonnegative_integer", True),
        (True, "boolean", True),
        (1, "boolean", False),
        (["a"], "string_list", True),
        ([], "string_list", False),
        ([1.0, 2.0], "number_pair", True),
        ([2.0, 1.0], "number_pair", False),
        ("2024-01-13", "date", True),
        ("2024-1-13", "date", False),
        (None, "nullable_date", True),
        ({"a": 1}, "object", True),
        ([1, 2], "list", True),
    ],
)
def test_valid_scalar(value, expected, ok):
    assert valid_scalar(value, expected) is ok


# --------------------------------------------------------------------------
# P2-T2 资产父子类继承
# --------------------------------------------------------------------------


def test_part_of_requires_ancestor_relation(runtime):
    runtime.validate_relation(
        "PART_OF",
        "Tower",
        "Asset",
        from_asset_class="Tower",
        to_asset_class="TransmissionAsset",
    )
    with pytest.raises(SchemaViolation):
        runtime.validate_relation(
            "PART_OF",
            "Tower",
            "Asset",
            from_asset_class="Tower",
            to_asset_class="Station",
        )


def test_asset_class_ancestors_cover_full_chain(schema):
    assert schema.asset_class_ancestors("Tower") == [
        "Tower",
        "TransmissionAsset",
        "Asset",
    ]
    assert schema.asset_class_ancestors("Asset") == ["Asset"]


def test_relation_endpoints_reject_wrong_scope(runtime):
    # INVOLVES_ASSET 的来源必须是 Event，不是 Tower
    with pytest.raises(SchemaViolation):
        runtime.validate_relation("INVOLVES_ASSET", "Tower", "Asset")


# --------------------------------------------------------------------------
# P2-T4 特征注册表
# --------------------------------------------------------------------------


def test_feature_registry_spans_layers(runtime):
    features = runtime.features()
    assert len(features) >= 50
    assert "TEST_ITEM" in features
    assert "RECLOSING_RESULT" in features
    assert "FAULT_TIME" in features
    # 特征所在层与 schema 层一致
    assert runtime.feature("FAULT_TIME").layer == "transmission"
    assert runtime.feature("TEST_ITEM").layer == "core"


def test_observation_validates_feature_code_and_value(runtime):
    runtime.validate_observation(
        "Observation",
        {
            "event_id": "E-1",
            "feature_code": "RECLOSING_RESULT",
            "value": "SUCCESS",
            "unit": None,
            "qualifiers": {},
            "alternatives": [],
        },
    )
    with pytest.raises(SchemaViolation):
        runtime.validate_observation(
            "Observation",
            {
                "event_id": "E-1",
                "feature_code": "NO_SUCH_FEATURE",
                "value": 1,
                "unit": None,
                "qualifiers": {},
                "alternatives": [],
            },
        )


def test_observation_rejects_value_outside_declared_set(runtime):
    with pytest.raises(SchemaViolation):
        runtime.validate_observation(
            "Observation",
            {
                "event_id": "E-1",
                "feature_code": "RECLOSING_RESULT",
                "value": "MAYBE",
                "unit": None,
                "qualifiers": {},
                "alternatives": [],
            },
        )


def test_observation_rejects_wrong_unit(runtime):
    with pytest.raises(SchemaViolation):
        runtime.validate_observation(
            "Observation",
            {
                "event_id": "E-1",
                "feature_code": "DISTANCE_ESTIMATE",
                "value": 12.5,
                "unit": "米",  # 应为 km
                "qualifiers": {},
                "alternatives": [],
            },
        )


# --------------------------------------------------------------------------
# P2-T5 断言词表
# --------------------------------------------------------------------------


def test_assertion_vocabulary_is_enforced(runtime):
    runtime.validate_assertion(
        {
            "statement_kind": "reported_observation",
            "fact_state": "present",
            "certainty": "asserted",
            "available_stage": "S1",
            "availability_basis": "recorded_timeline",
            "review_status": "checked_against_extracted_text",
        }
    )
    with pytest.raises(SchemaViolation):
        runtime.validate_assertion({"fact_state": "也许"})
    with pytest.raises(SchemaViolation):
        runtime.validate_assertion({"available_stage": "S9"})


def test_assertion_vocabularies_come_from_config(runtime):
    vocab = runtime.vocab
    assert "reported_observation" in vocab.statement_kinds
    assert "not_observed" in vocab.fact_states
    assert vocab.stage_ranges["S0"] == (0, 9)
    assert set(vocab.evidence_levels) == {"1", "2", "3", "4", "5"}


# --------------------------------------------------------------------------
# P2-T1 启用层判定（BASE-19）
# --------------------------------------------------------------------------


def test_optional_layers_disabled_without_material(runtime):
    enabled = runtime.enabled_layers()
    assert enabled == ["core", "transmission"]


def test_optional_layer_enabled_when_material_present(runtime):
    enabled = runtime.enabled_layers(["substation_primary"])
    assert "substation_primary" in enabled
    assert "distribution" not in enabled


def test_enabled_node_types_follow_layers(runtime):
    default = runtime.enabled_node_types()
    assert "Tower" in default
    assert "Transformer" not in default
    with_material = runtime.enabled_node_types(["substation_primary"])
    assert "Transformer" in with_material
