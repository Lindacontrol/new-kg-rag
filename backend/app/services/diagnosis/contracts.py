"""四套独立输出契约：故障诊断 / 缺陷诊断 / 检修决策 / 巡视指导。

需求 FR-DG-05、FR-MA-01、FR-MA-02、FR-MA-03：
- 不共用模板；
- 不输出概率化表述、原文引用与来源路径；
- 依据不足时明确说明，不以确定语气填补。
"""
from __future__ import annotations

import re
from typing import Any

from pydantic import BaseModel, Field

DISPOSAL_OPTIONS = ("继续运行", "带电检测", "停电试验", "检修", "更换", "紧急处置")

# 概率化表述与原文引用/来源路径的拦截模式。
_PROBABILITY = re.compile(
    r"\d+(\.\d+)?\s*%|概率|可能性\s*(为|是|高|低|大|小)|置信度|大概率|很可能|极可能|"
    r"probability|confidence\s*(score)?|likelihood",
    re.I,
)
_SOURCE_PATH = re.compile(r"https?://|出处[:：]|来源[:：]|原文[:：]|\b[a-zA-Z]:[:\\]|\.(pdf|docx|json)\b", re.I)
# 替代性指令：系统只给建议，不替专业人员下命令。
_IMPERATIVE = re.compile(r"必须立即|必须马上|立即更换|立即停电|必须更换|强制执行")


class ContractViolation(ValueError):
    pass


class CandidateCause(BaseModel):
    name: str = Field(min_length=1)
    rank: int = Field(ge=1)
    supporting: list[str] = Field(default_factory=list)
    refuting: list[str] = Field(default_factory=list)
    analysis: str = ""


class FaultConclusion(BaseModel):
    """故障诊断（事件性）。"""

    summary: str
    candidates: list[CandidateCause] = Field(default_factory=list)
    conflicts: list[str] = Field(default_factory=list)
    missing_information: list[str] = Field(default_factory=list)
    prevention_advice: list[str] = Field(default_factory=list)
    similar_cases: str = ""
    evidence_level_note: str = ""
    insufficient: bool = False


class DefectConclusion(BaseModel):
    """缺陷诊断（状态性）。"""

    summary: str
    candidate_defect_types: list[CandidateCause] = Field(default_factory=list)
    grade: str | None = None
    grade_basis: list[str] = Field(default_factory=list)
    grade_unavailable_reason: str = ""
    supplementary_tests: list[str] = Field(default_factory=list)
    disposal_advice: list[str] = Field(default_factory=list)
    conflicts: list[str] = Field(default_factory=list)
    missing_information: list[str] = Field(default_factory=list)
    insufficient: bool = False


class MaintenanceConclusion(BaseModel):
    """检修决策辅助：只给建议。"""

    recommended_disposal: str | None = None
    basis: list[str] = Field(default_factory=list)
    supplementary_information: list[str] = Field(default_factory=list)
    insufficient: bool = False
    insufficient_reason: str = ""
    disclaimer: str = "以上为建议，不代替专业决策。"


class InspectionItem(BaseModel):
    item: str
    criterion: str
    abnormal_handling: str = ""


class InspectionGuidance(BaseModel):
    """巡视指导。"""

    device: str
    scenario: str
    items: list[InspectionItem] = Field(default_factory=list)
    parameters: list[dict[str, str]] = Field(default_factory=list)
    standard_available: bool = True
    unavailable_reason: str = ""


CONTRACTS: dict[str, type[BaseModel]] = {
    "FAULT": FaultConclusion,
    "DEFECT": DefectConclusion,
    "MAINTENANCE": MaintenanceConclusion,
    "INSPECTION": InspectionGuidance,
}


def _walk_strings(value: Any):
    if isinstance(value, str):
        yield value
    elif isinstance(value, dict):
        for item in value.values():
            yield from _walk_strings(item)
    elif isinstance(value, (list, tuple)):
        for item in value:
            yield from _walk_strings(item)


def guard_text(value: Any) -> None:
    """拦截概率化表述、来源路径与替代性指令。"""

    for text in _walk_strings(value):
        if _PROBABILITY.search(text):
            raise ContractViolation("不得输出概率化表述")
        if _SOURCE_PATH.search(text):
            raise ContractViolation("不得输出原文引用或来源路径")
        if _IMPERATIVE.search(text):
            raise ContractViolation("不得输出替代性指令，只给建议")


def validate(contract: str, payload: dict[str, Any]) -> dict[str, Any]:
    """按契约校验并返回规范化结果。"""

    if contract not in CONTRACTS:
        raise ContractViolation(f"未知契约：{contract}")
    guard_text(payload)
    model = CONTRACTS[contract].model_validate(payload)
    result = model.model_dump()

    if contract == "MAINTENANCE":
        disposal = result.get("recommended_disposal")
        if disposal is not None and disposal not in DISPOSAL_OPTIONS:
            raise ContractViolation(f"处置方式必须是 {DISPOSAL_OPTIONS} 之一")
        if result.get("insufficient") and disposal is not None:
            raise ContractViolation("依据不足时不得给出处置建议")
    if contract == "DEFECT" and result.get("grade") and not result.get("grade_basis"):
        raise ContractViolation("给出等级必须有依据")
    if contract == "FAULT" and result.get("insufficient") and result.get("candidates"):
        raise ContractViolation("证据不足时不得给出候选原因")
    return result


__all__ = [
    "CONTRACTS",
    "DISPOSAL_OPTIONS",
    "ContractViolation",
    "DefectConclusion",
    "FaultConclusion",
    "InspectionGuidance",
    "MaintenanceConclusion",
    "guard_text",
    "validate",
]
