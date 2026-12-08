"""种子语料基线测试：13 份整理稿的哈希/规范化/页数必须可复现。"""

from __future__ import annotations

import pytest

from app.domain.corpus import (
    CorpusError,
    NORMALIZATION_ID,
    check_seed_documents,
    load_seed_documents,
    normalize_text,
    read_markdown_text,
    seed_baseline_report,
)

EXPECTED_DOC_COUNT = 13


def test_inventory_has_thirteen_seed_documents(project_root):
    documents = load_seed_documents(project_root)
    assert len(documents) == EXPECTED_DOC_COUNT


def test_all_seed_documents_pass(project_root):
    results = check_seed_documents(project_root)
    failed = [item.doc_id for item in results if not item.ok]
    assert failed == [], f"以下种子文档回归失败：{failed}"


def test_baseline_report_shape(project_root):
    report = seed_baseline_report(project_root)
    assert report["normalization"] == NORMALIZATION_ID
    assert report["documents"] == EXPECTED_DOC_COUNT
    assert report["passed"] == EXPECTED_DOC_COUNT
    assert report["failed"] == []


def test_page_numbers_must_be_continuous():
    markdown = (
        "## PDF 第 1 页\n\n```text\nalpha\n```\n\n"
        "## PDF 第 3 页\n\n```text\nbeta\n```\n"
    )
    with pytest.raises(CorpusError):
        normalize_text(markdown)


def test_decorative_footer_is_stripped():
    markdown = "## PDF 第 1 页\n\n```text\n内容\n- 12 -\n结束\n```\n"
    normalized, pages = normalize_text(markdown)
    assert pages == 1
    assert "12" not in normalized
    assert normalized == "内容结束"


def test_normalization_is_whitespace_insensitive():
    markdown_a = "## PDF 第 1 页\n\n```text\n甲 乙\n丙\n```\n"
    markdown_b = "## PDF 第 1 页\n\n```text\n甲乙丙\n```\n"
    assert normalize_text(markdown_a)[0] == normalize_text(markdown_b)[0]


def test_crlf_markdown_is_handled(tmp_path):
    path = tmp_path / "doc.md"
    path.write_bytes("## PDF 第 1 页\r\n\r\n```text\r\n内容\r\n```\r\n".encode("utf-8"))
    assert "\r" not in read_markdown_text(path)
    normalized, pages = normalize_text(read_markdown_text(path))
    assert pages == 1
    assert normalized == "内容"
