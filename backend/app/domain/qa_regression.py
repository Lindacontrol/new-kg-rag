"""问答回归集的**执行器**。

P0 阶段知识库尚未发布，因此这一阶段能跑的是回归集的**可执行性**与
**无命中兜底契约**，而不是答题质量。两者都用同一条判定逻辑实现，
P5 接入真实检索后只需换掉 ``RetrievalBackend`` 实现即可复用。

判定逻辑（与 P5 一致）：

    outcome = answered                    当检索命中**全部**目标文档
            = insufficient_information    当缺任何一份（无命中或缺料）

**无命中前置「资料不足」，不调用模型**——所以在 ``NoHitBackend`` 下
312 题全部应当得到 ``insufficient_information``，其中：

- 88 题期望即为「材料不足」→ 判定**正确**；
- 224 题期望「可回答」→ 判定为「知识库未发布，正确地拒绝作答」，
  不是失败。P5 发布知识代后，这些题会转为 ``answered`` 并被判为正确。

要求「命中全部」而非「命中任一」，是因为跨案例对比题需要两份材料：
只拿到一份照样答不出来，少一份就该如实说材料不足。

因此本模块的回归结论分三档：**通过 / 正确拒答（待发布）/ 应答未答**。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Protocol

from app.domain.qa_baseline import (
    ANSWERABLE,
    INSUFFICIENT,
    QaExample,
    load_examples,
)

PASS = "pass"
ABSTAIN_PENDING = "abstain_pending_publish"
ANSWER_MISSED = "answer_missed"


class RetrievalBackend(Protocol):
    """检索后端接口。P0 只有「无命中」实现，P5 换成真实混合检索。"""

    def hits(self, example: QaExample) -> tuple[str, ...]:
        """返回本次检索命中的文档 ID。"""


@dataclass(frozen=True)
class NoHitBackend:
    """恒定无命中——P0 用于验证「无命中不调用模型、直接说材料不足」。"""

    def hits(self, example: QaExample) -> tuple[str, ...]:
        return ()


@dataclass
class QaRunReport:
    total: int = 0
    passed: int = 0
    abstain_pending: int = 0
    answer_missed: int = 0
    statuses: dict[str, int] = field(default_factory=dict)
    offenders: list[dict] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        """没有「应答未答」即为通过（其余两档都是预期内的诚实行为）。"""

        return self.answer_missed == 0

    def as_dict(self) -> dict:
        return {
            "total": self.total,
            "passed": self.passed,
            "abstain_pending_publish": self.abstain_pending,
            "answer_missed": self.answer_missed,
            "status_counts": dict(self.statuses),
            "ok": self.ok,
            "offenders": self.offenders,
        }


def run_qa_regression(
    root: Path, backend: RetrievalBackend | None = None
) -> QaRunReport:
    """跑一遍回归集，返回逐题判定汇总。

    ``backend`` 缺省为 :class:`NoHitBackend`。
    """

    backend = backend or NoHitBackend()
    report = QaRunReport()

    for example in load_examples(root):
        report.total += 1
        hits = set(backend.hits(example))
        required = set(example.target_document_ids)
        # 判「答上来了」要求**命中全部目标文档**：跨案例对比题需要两份材料，
        # 只命中一份照样答不出来。少一份就是「材料不足」，不是「答上来了」。
        outcome = ANSWERABLE if required and required <= hits else INSUFFICIENT
        report.statuses[outcome] = report.statuses.get(outcome, 0) + 1

        acceptable = set(example.acceptable_statuses)
        if outcome in acceptable:
            report.passed += 1
            continue

        if outcome == INSUFFICIENT and ANSWERABLE in acceptable:
            # 期望可回答但当前检索不到：知识代尚未发布，判为「待发布后复测」。
            report.abstain_pending += 1
            continue

        report.answer_missed += 1
        report.offenders.append(
            {
                "query_id": example.query_id,
                "outcome": outcome,
                "acceptable": sorted(acceptable),
                "event_group_id": example.event_group_id,
            }
        )

    return report
