"""图谱 schema 配置测试：只校验配置本身，不连接 Neo4j。"""

from __future__ import annotations

from app.domain.schema import get_schema


def test_schema_loads(project_root):
    schema = get_schema(project_root)
    assert schema.version
    assert schema.node_types()
    assert schema.relation_types()


def test_core_and_transmission_layers_are_required(project_root):
    schema = get_schema(project_root)
    assert "core" in schema.required_layers
    assert "transmission" in schema.required_layers


def test_asset_class_ancestors_include_self(project_root):
    schema = get_schema(project_root)
    ancestors = schema.asset_class_ancestors("Line")
    assert "Line" in ancestors
    assert "TransmissionAsset" in ancestors
    assert "Asset" in ancestors
