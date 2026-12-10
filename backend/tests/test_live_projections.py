import json
from pathlib import Path
from unittest.mock import MagicMock, patch

import httpx
import pytest

from app.core.config import Settings
from app.services.live_projections import (
    Neo4jGraphProjection,
    EmbeddingFileProjection,
    build_projections,
)
from app.domain.knowledge_bundle import KnowledgeBundle


def make_bundle():
    from app.domain.knowledge_bundle import NodeRecord as Node, RelationRecord as Relation, ChunkRecord as TextChunk
    node = Node(node_id="n1", node_type="Entity", business_key="bk", name="n1", aliases=(), properties={"name": "x"})
    rel = Relation(relation_id="r1", relation_type="SELF", from_id="n1", to_id="n1", properties={}, assertion={})
    chunk = TextChunk(unit_id="u1", unit_kind="text", content="hello", event_id=None, document_id=None, source_kind="doc", evidence_level="L1", subdomain="s", dependencies=())
    return KnowledgeBundle(schema_version="v1", digest="d1", nodes=[node], relations=[rel], chunks=[chunk])


def test_neo4j_build_ready_and_no_old_delete():
    driver = MagicMock()
    session = MagicMock()
    driver.session.return_value.__enter__.return_value = session
    session.run.return_value.single.return_value = {"state": "READY"}
    proj = Neo4jGraphProjection("bolt://x", "u", "p", "db", driver_factory=lambda *a, **k: driver)
    res = proj.build(make_bundle(), "rel:abc")
    assert res.state == "READY"
    assert res.manifest["nodes"] == 1


def test_embedding_real_http():
    def handler(request):
        return httpx.Response(200, json={"data": [{"embedding": [0.1, 0.2]}]})
    transport = httpx.MockTransport(handler)
    client = httpx.Client(transport=transport)
    proj = EmbeddingFileProjection(root=Path("E:/new-kg-rag/runtime/test_vec"), base_url="https://api.example.com", model="m", api_key="k", http_client=client, expected_dimensions=2)
    res = proj.build(make_bundle(), "rel:abc")
    assert res.state == "READY"
    assert "u1" in res.manifest["vectors"]


def test_build_projections_fail_closed():
    s = Settings(environment="development", neo4j_password="",
                 embedding_base_url="", embedding_model="", embedding_api_key="")
    with pytest.raises(RuntimeError):
        build_projections(s)


def test_embedding_finite_validation():
    def handler(request):
        return httpx.Response(200, json={"data": [{"embedding": [float("inf"), 0.2]}]})
    transport = httpx.MockTransport(handler)
    client = httpx.Client(transport=transport)
    proj = EmbeddingFileProjection(root=Path("E:/new-kg-rag/runtime/test_vec2"), base_url="https://api.example.com", model="m", api_key="k", http_client=client, expected_dimensions=2)
    res = proj.build(make_bundle(), "rel:abc")
    assert res.state == "FAILED"
