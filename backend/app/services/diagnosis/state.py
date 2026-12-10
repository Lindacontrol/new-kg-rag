"""诊断状态机的状态与预算。

LangGraph 的每个节点读写同一份 ``DiagnosisState``；
轮次与工具次数的上限来自配置（agent_max_rounds / agent_max_tool_calls），
超限以「证据不足」结束并写明原因，不静默截断。
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Literal, TypedDict

DiagnosisMode = Literal["FAULT", "DEFECT"]
StepName = Literal[
    "intent",
    "retrieve",
    "hypothesize",
    "verify",
    "conflict",
    "grade",
    "conclude",
    "persist",
]


@dataclass(frozen=True)
class Budget:
    max_rounds: int = 8
    max_tool_calls: int = 12

    def __post_init__(self) -> None:
        if self.max_rounds < 1 or self.max_tool_calls < 1:
            raise ValueError("预算上限必须为正数")


@dataclass
class Evidence:
    unit_id: str
    text: str
    subdomain: str
    evidence_level: str
    applicable: bool = True
    note: str = ""

    def as_dict(self) -> dict[str, Any]:
        record = {"unit_id": self.unit_id, "subdomain": self.subdomain,
                  "evidence_level": self.evidence_level, "applicable": self.applicable,
                  "text": self.text[:400]}
        if self.note:
            record["note"] = self.note
        return record


@dataclass
class Hypothesis:
    name: str
    supporting: list[str] = field(default_factory=list)
    refuting: list[str] = field(default_factory=list)

    def as_dict(self) -> dict[str, Any]:
        return {"name": self.name, "supporting": list(self.supporting),
                "refuting": list(self.refuting)}


class DiagnosisState(TypedDict, total=False):
    """LangGraph 的状态（只放可合并的普通值）。"""

    mode: DiagnosisMode
    query: str
    device_hint: str
    image_count: int
    visual_observation: str
    visual_conflict: str
    steps: list[dict[str, Any]]
    evidence: list[dict[str, Any]]
    inapplicable_evidence: list[dict[str, Any]]
    hypotheses: list[dict[str, Any]]
    conflicts: list[str]
    missing: list[str]
    grade: str | None
    conclusion: dict[str, Any]
    rounds: int
    tool_calls: int
    budget_exhausted: bool
    budget_reason: str
    error: str
    cancelled: bool
