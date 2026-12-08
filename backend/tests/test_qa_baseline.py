"""问答回归集测试：数据集自洽 + 兜底契约。"""

from __future__ import annotations

import pytest

from app.domain.qa_baseline import (
    ANSWERABLE,
    INSUFFICIENT,
    QaBaselineError,
    load_examples,
    split_by_expectation,
    validate_dataset,
)
from app.domain.qa_regression import (
    NoHitBackend,
    QaExample,
    run_qa_regression,
)

EXPECTED_TOTAL = 312
EXPECTED_ANSWERABLE = 224
EXPECTED_INSUFFICIENT = 88


def test_dataset_is_self_consistent(project_root):
    result = validate_dataset(project_root)
    assert result["problems"] == []
    assert result["ok"] is True
    assert result["examples"] == EXPECTED_TOTAL


def test_status_split_matches_baseline(project_root):
    result = validate_dataset(project_root)
    assert result["status_counts"][ANSWERABLE] == EXPECTED_ANSWERABLE
    assert result["status_counts"][INSUFFICIENT] == EXPECTED_INSUFFICIENT


def test_split_by_expectation(project_root):
    buckets = split_by_expectation(project_root)
    assert len(buckets[ANSWERABLE]) == EXPECTED_ANSWERABLE
    assert len(buckets[INSUFFICIENT]) == EXPECTED_INSUFFICIENT


def test_every_example_binds_to_documents(project_root):
    for example in load_examples(project_root):
        assert example.target_document_ids
        assert example.acceptable_statuses


def test_missing_dataset_raises(tmp_path):
    with pytest.raises(QaBaselineError):
        load_examples(tmp_path)


def test_no_hit_backend_abstains_instead_of_guessing(project_root):
    """无命中必须落到「材料不足」，且不产生「应答未答」。"""

    report = run_qa_regression(project_root, NoHitBackend())
    assert report.total == EXPECTED_TOTAL
    assert report.answer_missed == 0
    assert report.statuses[INSUFFICIENT] == EXPECTED_TOTAL
    # 期望「材料不足」的题判为通过。
    assert report.passed == EXPECTED_INSUFFICIENT
    # 期望「可回答」的题标为待发布后复测，不是失败。
    assert report.abstain_pending == EXPECTED_ANSWERABLE
    assert report.ok is True


def test_hit_backend_answers_when_target_found(project_root):
    class AlwaysHit:
        def hits(self, example: QaExample) -> tuple[str, ...]:
            return example.target_document_ids

    report = run_qa_regression(project_root, AlwaysHit())
    assert report.statuses[ANSWERABLE] == EXPECTED_TOTAL
    # 可回答的题判为通过；本应材料不足的题此时变成「乱答」，属于失败项。
    assert report.passed == EXPECTED_ANSWERABLE
    assert report.answer_missed == EXPECTED_INSUFFICIENT
    assert report.ok is False
