"""P6 诊断 Agent 的单元测试（不依赖数据库）。

覆盖：只读工具的越权拒绝与留痕、证据规则（跨子域隔离 / 等级 / 缺陷等级）、
四套输出契约、预算耗尽、以及 LangGraph 状态机的整体执行。
"""

from __future__ import annotations

import pytest

from app.services.diagnosis.contracts import ContractViolation, validate
from app.services.diagnosis.graph import DiagnosisMachine
from app.services.diagnosis.state import Budget
from app.services.diagnosis.tools import (
    EvidenceUnit,
    GraphSubject,
    ReadOnlyTools,
    ToolDenied,
)


class FakeScope:
    """内存中的活动代知识范围。"""

    def __init__(self, release_id="rel:fake", units=(), subjects=(), neighbors=None):
        self._release_id = release_id
        self._units = list(units)
        self._subjects = list(subjects)
        self._neighbors = neighbors or {}

    @property
    def release_id(self):
        return self._release_id

    def units(self):
        return list(self._units)

    def subjects(self):
        return list(self._subjects)

    def search(self, query, limit):
        from app.services.qa.retrieval import bm25_scores

        scores = bm25_scores(query, [{"text": u.text} for u in self._units])
        order = sorted(range(len(self._units)), key=lambda i: -scores[i])
        return [self._units[i] for i in order if scores[i] > 0][:limit]

    def neighbors(self, node_id, depth):
        by_id = {s.node_id: s for s in self._subjects}
        return [by_id[n] for n in self._neighbors.get(node_id, []) if n in by_id]

    def unit(self, unit_id):
        return next((u for u in self._units if u.unit_id == unit_id), None)


def _unit(unit_id, text, subdomain="transmission", level="internal_report"):
    return EvidenceUnit(unit_id=unit_id, text=text, subdomain=subdomain,
                        evidence_level=level, release_id="rel:fake")


# ---------------------------------------------------------------------------
# 只读工具：越权拒绝并留痕
# ---------------------------------------------------------------------------


def test_unknown_tool_is_denied_and_traced():
    tools = ReadOnlyTools(FakeScope())
    with pytest.raises(ToolDenied) as excinfo:
        tools.invoke("run_shell", {"command": "dir"})
    assert excinfo.value.code == "unknown_tool"
    assert tools.trace[-1].outcome == "denied"
    assert tools.trace[-1].tool == "run_shell"


@pytest.mark.parametrize("query", [
    "MATCH (n) DETACH DELETE n",
    "CREATE (n:Asset)",
    "CALL apoc.export.json.all('out.json')",
])
def test_arbitrary_cypher_is_denied(query):
    tools = ReadOnlyTools(FakeScope())
    with pytest.raises(ToolDenied) as excinfo:
        tools.invoke("search_knowledge", {"query": query})
    assert excinfo.value.code == "forbidden_argument"
    assert tools.trace[-1].outcome == "denied"


def test_argument_length_is_enforced():
    tools = ReadOnlyTools(FakeScope())
    with pytest.raises(ToolDenied) as excinfo:
        tools.invoke("search_knowledge", {"query": "x" * 5000})
    assert excinfo.value.code == "invalid_arguments"


def test_no_active_release_denies_reads():
    tools = ReadOnlyTools(FakeScope(release_id=None))
    with pytest.raises(ToolDenied) as excinfo:
        tools.invoke("search_knowledge", {"query": "跳闸"})
    assert excinfo.value.code == "no_active_release"


def test_verify_evidence_out_of_scope():
    tools = ReadOnlyTools(FakeScope(units=[_unit("u:1", "重合闸成功")]))
    assert tools.invoke("verify_evidence", {"unit_id": "u:1"})["release_id"] == "rel:fake"
    with pytest.raises(ToolDenied) as excinfo:
        tools.invoke("verify_evidence", {"unit_id": "u:missing"})
    assert excinfo.value.code == "out_of_scope"


def test_successful_calls_are_traced():
    tools = ReadOnlyTools(FakeScope(units=[_unit("u:1", "鸟害 跳闸")]))
    tools.invoke("search_knowledge", {"query": "鸟害"})
    assert tools.trace[-1].outcome == "ok"
    assert tools.trace[-1].detail["count"] == 1


# ---------------------------------------------------------------------------
# 输出契约
# ---------------------------------------------------------------------------


def test_fault_contract_rejects_probability():
    with pytest.raises(ContractViolation):
        validate("FAULT", {"summary": "有 80% 可能是雷击", "insufficient": True})


def test_contract_rejects_source_path():
    with pytest.raises(ContractViolation):
        validate("FAULT", {"summary": "来源：E:\\kg-rag\\文档\\a.pdf", "insufficient": True})


def test_maintenance_contract_rejects_imperative():
    with pytest.raises(ContractViolation):
        validate("MAINTENANCE", {"recommended_disposal": "更换", "basis": ["必须立即更换"]})


def test_maintenance_insufficient_must_not_give_disposal():
    with pytest.raises(ContractViolation):
        validate("MAINTENANCE", {"recommended_disposal": "检修", "insufficient": True,
                                 "insufficient_reason": "依据不足"})
    result = validate("MAINTENANCE", {"recommended_disposal": None, "insufficient": True,
                                      "insufficient_reason": "依据不足，无法给出处置建议"})
    assert result["insufficient"] is True


def test_defect_grade_requires_basis():
    with pytest.raises(ContractViolation):
        validate("DEFECT", {"summary": "x", "grade": "严重"})
    result = validate("DEFECT", {"summary": "x", "grade": "严重", "grade_basis": ["规程第 3 条"]})
    assert result["grade"] == "严重"


def test_fault_insufficient_must_not_give_candidates():
    with pytest.raises(ContractViolation):
        validate("FAULT", {"summary": "x", "insufficient": True,
                            "candidates": [{"name": "雷击", "rank": 1}]})


# ---------------------------------------------------------------------------
# 状态机
# ---------------------------------------------------------------------------


def _machine(scope, **kwargs):
    kwargs.setdefault("target_subdomain", "transmission")
    return DiagnosisMachine(ReadOnlyTools(scope), **kwargs)


def test_fault_run_produces_candidates_and_steps():
    scope = FakeScope(units=[_unit("u:1", "鸟害导致跳闸，绝缘子有鸟粪")])
    machine = _machine(scope)
    state = machine.run(mode="FAULT", query="110kV 线路跳闸，绝缘子有鸟粪")
    assert state["conclusion"]["insufficient"] is False
    # 同一片段同时命中“绝缘子”与“鸟粪”两个关键词：只断言候选里有“鸟害”，
    # 不断言排序（排序由支持证据条数决定）。
    names = [candidate["name"] for candidate in state["conclusion"]["candidates"]]
    assert "鸟害" in names
    assert all(candidate["supporting"] for candidate in state["conclusion"]["candidates"])
    names = [step["step"] for step in state["steps"]]
    assert names[0] == "intent" and "retrieve" in names and names[-1] == "conclude"
    assert state["tool_calls"] >= 1


def test_cross_subdomain_evidence_is_inapplicable():
    scope = FakeScope(units=[
        _unit("u:t", "变压器 油温异常 过热", subdomain="transmission"),
        _unit("u:s", "变压器 油温异常 过热", subdomain="substation_primary"),
    ])
    machine = _machine(scope, target_subdomain="substation_primary")
    state = machine.run(mode="DEFECT", query="变压器油温异常")
    inapplicable = state["inapplicable_evidence"]
    assert [item["unit_id"] for item in inapplicable] == ["u:t"]
    assert all(item["unit_id"] != "u:t" for item in state["evidence"])


def test_defect_without_procedure_gives_no_grade():
    scope = FakeScope(units=[_unit("u:1", "变压器油温偏高，冷却器未运行", level="internal_report")])
    machine = _machine(scope)
    state = machine.run(mode="DEFECT", query="变压器油温偏高")
    assert state["grade"] is None
    assert state["conclusion"]["grade"] is None
    assert "等级" in state["conclusion"]["grade_unavailable_reason"]


def test_general_evidence_only_is_labelled_as_mechanistic():
    scope = FakeScope(units=[_unit("u:1", "雷击可能造成绝缘子闪络", level="general")])
    machine = _machine(scope)
    state = machine.run(mode="FAULT", query="雷雨天绝缘子闪络")
    assert "机理层面" in state["conclusion"]["evidence_level_note"]


def test_no_evidence_yields_insufficient():
    scope = FakeScope(units=[])
    machine = _machine(scope)
    state = machine.run(mode="FAULT", query="完全未知的现象")
    assert state["conclusion"]["insufficient"] is True
    assert state["conclusion"]["candidates"] == []


def test_budget_exhaustion_ends_with_reason():
    scope = FakeScope(units=[_unit("u:1", "跳闸 短路")])
    machine = _machine(scope, budget=Budget(max_rounds=2, max_tool_calls=12))
    state = machine.run(mode="FAULT", query="线路跳闸短路")
    assert state["budget_exhausted"] is True
    assert state["budget_reason"]
    assert state["conclusion"]["budget_reason"]


def test_visual_observation_is_separate_input_evidence():
    scope = FakeScope(units=[_unit("u:1", "跳闸")])
    machine = _machine(scope)
    state = machine.run(mode="FAULT", query="跳闸", image_count=1,
                        visual_observation="图片显示绝缘子表面有烧灼痕迹")
    image_items = [e for e in state["evidence"] if e["unit_id"] == "image:observation"]
    assert image_items and image_items[0]["evidence_level"] == "input"
