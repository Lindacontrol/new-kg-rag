"""问答回归集测试：数据集自洽 + 兜底契约 + 拒答契约。"""

from __future__ import annotations

import json

import pytest

from app.domain.qa_baseline import (
    ANSWERABLE,
    ANSWER_BASIS_FACT_SUPPORTED,
    ANSWER_BASIS_FACT_UNKNOWN,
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
    assert report.overanswered == 0
    assert report.statuses[INSUFFICIENT] == EXPECTED_TOTAL
    # 期望「材料不足」的题判为通过。
    assert report.passed == EXPECTED_INSUFFICIENT
    # 期望「可回答」的题标为待发布后复测，不是失败。
    assert report.abstain_pending == EXPECTED_ANSWERABLE
    assert report.ok is True


class CorrectBackend:
    """模拟 P5 的**正确**行为：事实有值就答，事实未知就拒答。"""

    def hits(self, example: QaExample) -> tuple[str, ...]:
        return example.target_document_ids

    def answer(self, example: QaExample) -> str:
        if example.answer_basis == ANSWER_BASIS_FACT_SUPPORTED:
            return ANSWERABLE
        return INSUFFICIENT


def test_correct_backend_passes_the_whole_set(project_root):
    """**P5 的验收闸门必须够得着**。

    正确实现应当 312 题全过、``ok is True``。早先的判分把
    「材料在库但事实未知」的 88 道题算成「乱答」，
    于是**任何**实现都过不了这一关——闸门形同虚设。
    """

    report = run_qa_regression(project_root, CorrectBackend())
    assert report.total == EXPECTED_TOTAL
    assert report.passed == EXPECTED_TOTAL
    assert report.answer_missed == 0
    assert report.overanswered == 0
    assert report.ok is True


class OveransweringBackend:
    """模拟「检索命中就答」的常见错误实现——命中了就把不知道的也编出来。"""

    def hits(self, example: QaExample) -> tuple[str, ...]:
        return example.target_document_ids

    def answer(self, example: QaExample) -> str:
        required = set(example.target_document_ids)
        if required and required <= set(self.hits(example)):
            return ANSWERABLE
        return INSUFFICIENT


def test_overanswering_is_reported_as_failure(project_root):
    """「该拒答却答上来」必须单独记为失败（幻觉），不能混进「待发布」。"""

    report = run_qa_regression(project_root, OveransweringBackend())
    assert report.overanswered == EXPECTED_INSUFFICIENT
    assert report.answer_missed == 0
    assert report.ok is False
    assert len(report.offenders) == EXPECTED_INSUFFICIENT
    assert all(item["reason"] == "该拒答却答上来了" for item in report.offenders)


def test_fact_unknown_questions_have_material_in_the_library(project_root):
    """「材料在库但事实未知」这批题，目标文档必须**确实存在**于事件组。

    这是 F4 的要害：这些题的材料会被检索命中，
    所以判分必须看**依据情形**，不能只看命中与否。
    """

    examples = load_examples(project_root)
    fact_unknown = [
        example
        for example in examples
        if example.answer_basis == ANSWER_BASIS_FACT_UNKNOWN
    ]
    assert len(fact_unknown) == EXPECTED_INSUFFICIENT
    for example in fact_unknown:
        assert INSUFFICIENT in example.acceptable_statuses
        assert example.target_document_ids


def test_cross_case_questions_bind_multiple_documents(project_root):
    """跨案例对比题必须绑定到**全部**所需文档，不能只记主案例。"""

    result = validate_dataset(project_root)
    assert result["cross_case_examples"] > 0, "本回归集应包含跨案例对比题"

    cross = [
        example
        for example in load_examples(project_root)
        if len(example.target_document_ids) > 1
    ]
    assert cross, "跨案例对比题应有多个目标文档"
    for example in cross:
        assert len(set(example.target_document_ids)) == len(example.target_document_ids)


def test_partial_hit_is_not_answerable(project_root):
    """只命中目标文档的一部分 → 判为「材料不足」，不能算答上来。"""

    examples = {example.query_id: example for example in load_examples(project_root)}
    cross = next(
        example for example in examples.values() if len(example.target_document_ids) > 1
    )

    class PartialHit:
        """除了那道跨案例题，其余都答得对（依据情形感知）。"""

        def hits(self, example: QaExample) -> tuple[str, ...]:
            if example.query_id != cross.query_id:
                return example.target_document_ids
            # 只给第一份材料——跨案例对比题此时答不出来。
            return example.target_document_ids[:1]

        def answer(self, example: QaExample) -> str:
            required = set(example.target_document_ids)
            if example.answer_basis != ANSWER_BASIS_FACT_SUPPORTED:
                # 事实未知 → 拒答，哪怕材料齐了。
                return INSUFFICIENT
            if required and required <= set(self.hits(example)):
                return ANSWERABLE
            return INSUFFICIENT

    report = run_qa_regression(project_root, PartialHit())
    # 223 = 224 道可回答的题里减去那道缺一份材料的跨案例题。
    assert report.statuses[ANSWERABLE] == EXPECTED_ANSWERABLE - 1
    # 89 = 88 道「事实未知必须拒答」+ 1 道缺材料的跨案例题。
    assert report.statuses[INSUFFICIENT] == EXPECTED_INSUFFICIENT + 1
    # 拒答都是正确的，不算失败。
    assert report.overanswered == 0
    assert report.answer_missed == 0
    # 那道跨案例题材料没到齐 → 标为「待发布后复测」，不是失败。
    assert report.abstain_pending == 1
    assert report.ok is True


def test_validate_dataset_reports_problems_instead_of_crashing(tmp_path):
    """**自检遇到坏数据必须报问题，不能自己崩掉。**

    早先 ``validate_dataset`` 遇到未知 ``event_group_id`` 会抛
    ``KeyError``——那个自检存在的意义就是「发现数据集坏了」，
    结果它自己先崩了。坏数据必须变成 ``problems`` 里的一条。
    """

    broken = {
        "dataset_id": "broken",
        "counts": {"examples": 1, "groups": 1},
        "groups": [{"event_group_id": "g1", "document_ids": ["R01"]}],
        "examples": [
            {
                "query_id": "q1",
                "question": "问题？",
                "event_group_id": "NO-SUCH-GROUP",
                "target_document_ids": ["R01"],
                "answer_basis": ANSWER_BASIS_FACT_SUPPORTED,
                "gold": {"acceptable_statuses": ["answered"]},
            }
        ],
    }
    (tmp_path / "data" / "corpus").mkdir(parents=True)
    (tmp_path / "data" / "corpus" / "qa-regression.v1.json").write_text(
        json.dumps(broken, ensure_ascii=False), encoding="utf-8"
    )

    result = validate_dataset(tmp_path)
    assert result["ok"] is False
    assert any("未知事件组" in problem for problem in result["problems"])


def test_validate_dataset_detects_missing_group_document(tmp_path):
    """跨案例题若被改成只剩一份材料，必须被自检发现。"""

    broken = {
        "dataset_id": "broken",
        "counts": {"examples": 1, "groups": 1},
        "groups": [
            {"event_group_id": "g1", "document_ids": ["R01", "R02"]},
        ],
        "examples": [
            {
                "query_id": "q1",
                "question": "问题？",
                "event_group_id": "g1",
                # 漏掉了事件组自己的 R01。
                "target_document_ids": ["R02"],
                "answer_basis": ANSWER_BASIS_FACT_SUPPORTED,
                "gold": {"acceptable_statuses": ["answered"]},
            }
        ],
    }
    (tmp_path / "data" / "corpus").mkdir(parents=True)
    (tmp_path / "data" / "corpus" / "qa-regression.v1.json").write_text(
        json.dumps(broken, ensure_ascii=False), encoding="utf-8"
    )

    result = validate_dataset(tmp_path)
    assert result["ok"] is False
    assert any("缺少事件组文档" in problem for problem in result["problems"])


def test_validate_dataset_detects_count_mismatch(tmp_path):
    """声明的 counts 与实际数据不符，必须报出来。"""

    broken = {
        "dataset_id": "broken",
        "counts": {"examples": 999, "groups": 1, "answerable": 1},
        "groups": [{"event_group_id": "g1", "document_ids": ["R01"]}],
        "examples": [
            {
                "query_id": "q1",
                "question": "问题？",
                "event_group_id": "g1",
                "target_document_ids": ["R01"],
                "answer_basis": ANSWER_BASIS_FACT_SUPPORTED,
                "gold": {"acceptable_statuses": ["answered"]},
            }
        ],
    }
    (tmp_path / "data" / "corpus").mkdir(parents=True)
    (tmp_path / "data" / "corpus" / "qa-regression.v1.json").write_text(
        json.dumps(broken, ensure_ascii=False), encoding="utf-8"
    )

    result = validate_dataset(tmp_path)
    assert result["ok"] is False
    assert any("counts.examples" in problem for problem in result["problems"])
