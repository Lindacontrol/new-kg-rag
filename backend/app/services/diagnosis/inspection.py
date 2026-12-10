"""巡视指导的入口辅助：只接受白名单场景，默认例行巡视。"""

from __future__ import annotations

SCENARIOS = ("例行巡视", "特殊巡视", "季节性巡视")


def normalize_scenario(scenario: str | None) -> str:
    value = (scenario or "").strip()
    return value if value in SCENARIOS else "例行巡视"


__all__ = ["SCENARIOS", "normalize_scenario"]
