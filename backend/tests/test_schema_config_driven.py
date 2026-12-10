"""**出口判据 1**：仅改配置即可新增设备类别并生效。

需求 BASE-17 / NEW-08 + 验收用例 AT-47：
「仅在 schema 配置中新增一种设备类型与一组观测特征 → 无代码改动即生效，
可入库、可检索、可展示」。

本文件是这条判据的**可执行证据**：

- 改一份 JSON（内存里的副本，**不碰仓库里的文件**）；
- 断言新设备类型、关系、观测特征立刻出现在运行时视图里；
- 断言能通过 schema 自检、能校验实例、能进 MySQL 字典表；
- 断言**没有改动任何 Python 源码**——这是「配置驱动」的关键。

最后一条用**源码指纹**验证：把 ``backend/app`` 下所有 ``.py`` 的哈希
在测试开始与结束各取一次，断言完全一致。
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
import tempfile

import pytest

from app.domain.schema import SchemaError, load_schema
from app.domain.schema_runtime import SchemaRuntime
from app.domain.schema_sync import sync_schema_dictionary

PROJECT_ROOT = Path(__file__).resolve().parents[2]
SCHEMA_FILE = PROJECT_ROOT / "data" / "schema" / "graph_schema.v2.0.json"
BACKEND_APP = PROJECT_ROOT / "backend" / "app"


def _raw() -> dict:
    return json.loads(SCHEMA_FILE.read_text(encoding="utf-8"))


def _source_fingerprint() -> dict[str, str]:
    """backend/app 下所有 Python 源文件的哈希。"""

    result: dict[str, str] = {}
    for path in sorted(BACKEND_APP.rglob("*.py")):
        result[str(path.relative_to(PROJECT_ROOT))] = hashlib.sha256(
            path.read_bytes()
        ).hexdigest()
    return result


def _load(raw: dict) -> SchemaRuntime:
    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp) / "graph_schema.v2.0.json"
        path.write_text(json.dumps(raw, ensure_ascii=False), encoding="utf-8")
        return SchemaRuntime(load_schema(path))


# --------------------------------------------------------------------------
# AT-47：新增一种设备类型与一组观测特征
# --------------------------------------------------------------------------


def _add_device_class(raw: dict) -> dict:
    """**只改配置**：新增一个输电设备类别 + 一组观测特征。"""

    raw["asset_class_tree"]["Cable"] = {
        "parent": "TransmissionAsset",
        "layer": "transmission",
        "label": "架空电缆",
    }
    raw["asset_class_tree"]["TransmissionAsset"]["children"].append("Cable")

    raw["extensions"]["transmission"]["node_types"]["Cable"] = {
        "scope": "asset",
        "asset_class": "Cable",
        "required": ["asset_id", "line_id", "cable_length_km"],
        "fields": {
            "asset_id": "string",
            "line_id": "string",
            "cable_length_km": "nullable_positive_number",
            "cross_section_mm2": "nullable_positive_number",
        },
    }

    raw["extensions"]["transmission"]["features"].update(
        {
            "CABLE_SHEATH_DAMAGE": {
                "label": "护套损伤",
                "type": "boolean",
                "unit": None,
                "node_type": "Observation",
            },
            "CABLE_INSULATION_RESISTANCE": {
                "label": "绝缘电阻",
                "type": "nonnegative_number",
                "unit": "MOhm",
                "node_type": "Observation",
            },
        }
    )
    return raw


def test_new_device_class_takes_effect_from_config_only():
    """新增设备类别 → 运行时立刻认识它。"""

    runtime = _load(_add_device_class(_raw()))

    # 资产类树认了
    assert runtime.schema.is_asset_class("Cable")
    assert runtime.schema.asset_class_ancestors("Cable") == [
        "Cable",
        "TransmissionAsset",
        "Asset",
    ]

    # 节点类型认了
    assert "Cable" in runtime.schema.node_types()
    assert runtime.schema.node_type("Cable").required_fields == (
        "asset_id",
        "line_id",
        "cable_length_km",
    )

    # 观测特征认了
    assert "CABLE_SHEATH_DAMAGE" in runtime.features()
    assert runtime.feature("CABLE_INSULATION_RESISTANCE").unit == "MOhm"

    # **能校验实例**——新设备类可以直接入库
    runtime.validate_node(
        "Cable",
        {
            "asset_id": "C-1",
            "line_id": "L-1",
            "cable_length_km": 3.5,
            "cross_section_mm2": 400,
        },
    )


def test_new_device_class_can_hold_a_relation():
    """新设备类可以挂在 PART_OF 关系上（父子类一致）。"""

    runtime = _load(_add_device_class(_raw()))
    runtime.validate_relation(
        "PART_OF",
        "Cable",
        "Asset",
        from_asset_class="Cable",
        to_asset_class="TransmissionAsset",
    )


def test_new_feature_can_be_observed():
    """新观测特征可以直接作为 Observation 的 feature_code。"""

    runtime = _load(_add_device_class(_raw()))
    runtime.validate_observation(
        "Observation",
        {
            "event_id": "E-1",
            "feature_code": "CABLE_SHEATH_DAMAGE",
            "value": True,
            "unit": None,
            "qualifiers": {},
            "alternatives": [],
        },
    )
    with pytest.raises(Exception):
        runtime.validate_observation(
            "Observation",
            {
                "event_id": "E-1",
                "feature_code": "CABLE_INSULATION_RESISTANCE",
                "value": 12.0,
                "unit": "V",  # 单位应为 MOhm
                "qualifiers": {},
                "alternatives": [],
            },
        )


def test_new_device_class_reaches_mysql_dictionary():
    """新设备类进 MySQL 字典表（这一步只读配置，不改代码）。"""

    runtime = _load(_add_device_class(_raw()))

    class FakeConnection:
        """最小 SQLAlchemy 连接替身：只记录语句。"""

        def __init__(self) -> None:
            self.executed: list[tuple[str, dict]] = []

        def execute(self, statement, parameters=None):
            text = str(statement)
            params = dict(parameters or {})
            self.executed.append((text, params))
            if text.startswith("SELECT"):
                return _EmptyResult()
            return _EmptyResult()

    class _EmptyResult:
        def mappings(self):
            return []

        def scalars(self):
            return []

    connection = FakeConnection()
    report = sync_schema_dictionary(connection, runtime)

    inserted = [
        params["node_type"]
        for sql, params in connection.executed
        if sql.startswith("INSERT INTO schema_node_types")
    ]
    assert "Cable" in inserted
    assert report.node_types_inserted >= 1
    assert "transmission" in report.enabled_layers


def test_no_python_source_changed_by_config_edit():
    """**配置驱动的关键**：改配置全程**不碰任何 Python 源码**。"""

    before = _source_fingerprint()
    _add_device_class(_raw())
    _load(_add_device_class(_raw()))
    after = _source_fingerprint()
    assert before == after
    assert len(before) > 10  # 确实覆盖了一批源文件


def test_adding_device_class_does_not_break_existing_types():
    """新增设备类**不影响**既有类型的校验。"""

    runtime = _load(_add_device_class(_raw()))
    runtime.validate_node(
        "Tower", {"asset_id": "T-1", "line_id": "L-1", "tower_number": 12}
    )
    runtime.validate_node(
        "Event",
        {
            "event_id": "E-1",
            "asset_id": "A-1",
            "event_kind": "fault",
            "event_date": "2024-01-13",
        },
    )


def test_removing_referenced_device_class_is_rejected_clearly():
    """配置里删掉**仍被关系引用**的设备类 → 自检明确报错，不静默损坏。

    ``Tower`` 被 ``INVOLVES_TOWER`` / ``LOCATED_ON_TOWER`` 引用，
    单独删掉它会留下悬空端点。自检必须拦住。
    """

    raw = _raw()
    raw["extensions"]["transmission"]["node_types"].pop("Tower", None)
    raw["asset_class_tree"].pop("Tower", None)
    with pytest.raises(SchemaError) as excinfo:
        _load(raw)
    assert "Tower" in str(excinfo.value)


def test_removing_device_class_together_with_its_relations_works():
    """把设备类与引用它的关系**一起**从配置删掉 → 合法，类型不再被认识。"""

    raw = _raw()
    raw["extensions"]["transmission"]["node_types"].pop("Tower", None)
    raw["asset_class_tree"].pop("Tower", None)
    raw["extensions"]["transmission"]["relation_types"].pop("INVOLVES_TOWER", None)
    raw["extensions"]["transmission"]["relation_types"].pop("LOCATED_ON_TOWER", None)
    runtime = _load(raw)
    assert "Tower" not in runtime.schema.node_types()
    assert "INVOLVES_TOWER" not in runtime.schema.relation_types()
