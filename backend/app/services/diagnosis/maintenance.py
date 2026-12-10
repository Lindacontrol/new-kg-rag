"""独立意图识别与运检能力入口（FR-MA-03）。

诊断、检修决策与巡视指导各自有独立的意图与输出契约，
只共用知识库与证据等级规则，不共用输出模板。
"""
from __future__ import annotations

Intents = ("fault_diagnosis", "defect_diagnosis", "maintenance_advice", "inspection_guidance")

_KEYWORDS = {
    "inspection_guidance": ("巡视", "巡检", "检查项目", "判别标准"),
    "maintenance_advice": ("检修", "处置", "更换", "停电试验", "带电检测"),
    "defect_diagnosis": ("缺陷", "异常", "试验值", "介质损耗", "局放", "发热"),
    "fault_diagnosis": ("故障", "跳闸", "短路", "接地", "闪络", "重合闸"),
}


def classify_operation_intent(query: str) -> str:
    """四类运检意图；按关键词优先级判定，默认故障诊断。"""

    text = (query or "").lower()
    for intent in ("inspection_guidance", "maintenance_advice", "defect_diagnosis", "fault_diagnosis"):
        if any(word in text for word in _KEYWORDS[intent]):
            return intent
    return "fault_diagnosis"


__all__ = ["classify_operation_intent"]
