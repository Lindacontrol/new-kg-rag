from types import SimpleNamespace
import json
import pytest

from app.services.documents.extract import DocumentExtractor, ExtractionError, parse_structured_json


def test_structured_json_rejects_prose_and_duplicate_keys():
    with pytest.raises(ExtractionError):
        parse_structured_json('Sure: {"events":[]}')
    with pytest.raises(ExtractionError):
        parse_structured_json('{"events":[],"events":[]}')


def test_extract_marks_uncertainty_and_missing_and_merge_hints():
    class Provider:
        def generate(self, _):
            return {"content": json.dumps({"events":[{"event_id":"e1"},{"event_id":"e2","same_event_as":"e1"}],
              "facts":[{"subject":"x","predicate":"y","fact_state":"conflict","alternatives":["a","b"]},
                       {"subject":"x","predicate":"z","value":None,"fact_state":"unknown"}]})}
    doc = SimpleNamespace(storage_id="s", document_kind="report", subdomain="transmission", sha256="a"*64, cleaned_text="source")
    result = DocumentExtractor(Provider()).extract(doc)
    marks = result.quality_marks
    assert any(m["mark"] == "missing" for m in marks)
    assert any(m["mark"] == "conflict" for m in marks)
    assert any(m["mark"] == "same_event_merge_hint" for m in marks)


def test_unconfigured_provider_fails_closed(monkeypatch):
    from types import SimpleNamespace
    monkeypatch.setattr("app.core.config.get_settings", lambda: SimpleNamespace(llm_configured=False))
    doc = SimpleNamespace(storage_id="s", document_kind="report", subdomain="x", sha256="a"*64, cleaned_text="source")
    with pytest.raises(ExtractionError, match="not configured"):
        DocumentExtractor().extract(doc)
