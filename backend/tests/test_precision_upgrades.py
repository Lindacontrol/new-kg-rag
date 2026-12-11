"""多模态门控、时间/身份规范化、领域包、图谱审计回归。"""
import pytest
from app.services.qa.retrieval import multimodal_scores, retrieve
from app.services.qa.conversation_service import _relevant_hits
from app.services.documents.normalize import normalize_datetime, normalize_identifier
from app.services.documents.extract import DOMAIN_PACKS, DocumentExtractor

def test_multimodal_scores_and_gate():
    assert multimodal_scores([[1.0,0.0]], [[1.0,0.0],[0.0,1.0]]) == [1.0, 0.0]
    hits=[{"unit_id":"a","bm25":0,"embedding":0,"multimodal":0.9,"text":"绝缘子"},
          {"unit_id":"b","bm25":0,"embedding":0,"multimodal":0.05,"text":"变压器"}]
    assert [h["unit_id"] for h in _relevant_hits(hits, has_images=True, query="绝缘子")] == ["a"]

class _MM:
    def embed_images(self, images): return [[1.0,0.0]]
    def embed_texts(self, texts): return [[1.0,0.0] if "绝缘子" in t else [0.0,1.0] for t in texts]

def test_retrieve_multimodal_ranking():
    chunks=[{"unit_id":"b","text":"变压器油温"},{"unit_id":"a","text":"玻璃绝缘子"}]
    out=retrieve("图片是什么", chunks, multimodal=_MM(), images=[b"x"])
    assert out[0]["unit_id"]=="a" and out[0]["multimodal"]==1.0

def test_normalize():
    assert normalize_identifier("１８号塔")=="18号塔"
    assert normalize_identifier("塔#018")=="塔#18"
    v,m=normalize_datetime("2025-03-01T09:30:00+08:00"); assert v.startswith("2025-03-01"), v
    v2,m2=normalize_datetime("2025-03-01T09:30:00"); assert any(x["mark"]=="timezone_unspecified" for x in m2)
    assert normalize_datetime("2025-03-01")[0]=="2025-03-01"

def test_domain_packs_present():
    for k in ("transmission","substation_primary","substation_secondary","distribution"):
        assert k in DOMAIN_PACKS and len(DOMAIN_PACKS[k])>20

def test_graph_audit():
    from app.services.graph_audit import audit_bundle, GraphAuditError
    from app.domain.knowledge_bundle import NodeRecord, RelationRecord, ChunkRecord, KnowledgeBundle
    n=NodeRecord(node_id="n1",node_type="Event",business_key="e1",name="E",aliases=(),properties={})
    rel=RelationRecord(relation_id="r1",relation_type="X",from_id="n1",to_id="missing",properties={},assertion={})
    b=KnowledgeBundle(schema_version="v",nodes=(n,),relations=(rel,),chunks=(),event_ids=("n1",),digest="d")
    with pytest.raises(GraphAuditError):
        audit_bundle(b)
