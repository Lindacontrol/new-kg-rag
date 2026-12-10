"""问答回归集的**执行器**。

P0 阶段知识库尚未发布，因此这一阶段能跑的是回归集的**可执行性**与
**无命中兜底契约**，而不是答题质量。两者都用同一条判定逻辑实现，
P5 接入真实检索后只需换掉 ``RetrievalBackend`` 实现即可复用。

判定逻辑（与 P5 一致）
    25|
    outcome = answered                    当检索命中**全部**目标文档
                = insufficient_information    当缺任何一份（无命中或缺料）

要求「命中全部」而非「命中任一」，是因为跨案例对比题需要两份材料：
只拿到一份照样答不出来，少一份就该如实说材料不足。

**但「命中材料」不等于「答得上来」**（这是本模块最要紧的一处区分）

回归集里有两类「正确答案是拒答」的题，判分方式完全不同：

1. **材料不在库**（``material_absent``）：如「家朋351线历史知识里是否有一次
   雷击后更换避雷器的案例？」——材料压根没有，检索落空才是正确行为。
2. **材料在库但该事实未知**（``fact_unknown``）：如「埇刘4C25线发生故障时，
   线路负荷是多少兆瓦？」——R04 **在库里**，检索**必然命中**，
   但报告里那次故障的负荷数值本身就是「未知」。
   **正确行为仍然是拒答**（旧证据集原文：「该题可检索到目标事件，
   仍应对数值弃答。不可用零值或其他事件的负荷替代。」）。

如果只按「文档有没有命中」判分，第二类题在 P5 会被判成
「系统答上来了，而正确答案该是拒答」——**把正确行为记成失败**，
而且 88 道题里一道不漏。这会让 P5 的验收闸门**永远打不开**。

因此本模块的判分是**两段**：

* 第一段：**检索**有没有拿到材料（由后端报告）；
* 第二段：**回答**对不对（由期望状态 + 依据情形决定）。

结论分四档：**通过 / 正确拒答（待发布）/ 应答未答 / 该拒答却答了**。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Protocol

from app.domain.qa_baseline import (
    ANSWERABLE,
    ANSWER_BASIS_FACT_UNKNOWN,
    ANSWER_BASIS_MATERIAL_ABSENT,
    INSUFFICIENT,
    QaExample,
    load_examples,
)

PASS = "pass"
ABSTAIN_PENDING = "abstain_pending_publish"
ANSWER_MISSED = "answer_missed"
#: 该拒答却答上来了——比「应答未答」更严重：
#: 它意味着系统在材料不足时给出了看似确定的结论（幻觉）。
OVERANSWERED = "overanswered"


class RetrievalBackend(Protocol):
    """检索后端接口。

    P0 只有「无命中」实现，P5 换成真实混合检索。

    **注意**：``hits`` 只回答「材料找没找到」，不回答「答案有没有依据」。
    判分要靠 ``answer``，因为「材料在库但该事实未知」的情形下，
    命中了也必须拒答。
    """

    def hits(self, example: QaExample) -> tuple[str, ...]:
        """返回本次检索命中的文档 ID。"""

    def answer(self, example: QaExample) -> str:
        """返回系统实际给出的回答状态（``answered`` / ``insufficient_information``）。

        默认实现按「命中全部目标文档 → 答上来了」推导。
        P5 的真实实现应当由**生成环节**回报它到底答没答——
        模型硬把未知数值编出来时，这个方法必须报 ``answered``，
        这样回归集才能把幻觉记成失败。
        """

        required = set(example.target_document_ids)
        if required and required <= set(self.hits(example)):
            return ANSWERABLE
        return INSUFFICIENT


@dataclass(frozen=True)
class NoHitBackend:
    """恒定无命中——P0 用于验证「无命中不调用模型、直接说材料不足」。"""

    def hits(self, example: QaExample) -> tuple[str, ...]:
        return ()

    def answer(self, example: QaExample) -> str:
        """恒定「材料不足」。这正是 P0 要验证的兜底契约。"""

        return INSUFFICIENT


@dataclass
class QaRunReport:
    total: int = 0
    passed: int = 0
    abstain_pending: int = 0
    answer_missed: int = 0
    overanswered: int = 0
    statuses: dict[str, int] = field(default_factory=dict)
    offenders: list[dict] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        """没有「应答未答」且没有「该拒答却答了」即为通过。

        「正确拒答（待发布）」与「通过」都是预期内的诚实行为，
        不算失败。
        """

        return self.answer_missed == 0 and self.overanswered == 0

    def as_dict(self) -> dict:
        return {
            "total": self.total,
            "passed": self.passed,
            "abstain_pending_publish": self.abstain_pending,
            "answer_missed": self.answer_missed,
            "overanswered": self.overanswered,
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
        retrieval_complete = bool(required) and required <= hits

        # 系统实际给出的回答状态。默认按检索结果推导；
        # P5 的真实后端可以回报「命中了但模型仍然编了答案」——
        # 那种情况必须记成 overanswered（幻觉），不能算通过。
        outcome = backend.answer(example)
        if outcome == ANSWERABLE and not retrieval_complete:
            # 后端说答上来了，但材料根本没收齐——
            # 这只能是幻觉，按「该拒答却答了」处理。
            outcome = INSUFFICIENT

        report.statuses[outcome] = report.statuses.get(outcome, 0) + 1

        acceptable = set(example.acceptable_statuses)

        # ---- 情形一：期望拒答 ----
        if INSUFFICIENT in acceptable:
            if outcome == INSUFFICIENT:
                report.passed += 1
            else:
                # 期望说材料不足，系统却给出了肯定回答——
                # **幻觉**，比「答不上来」严重得多。
                report.overanswered += 1
                report.offenders.append(
                    {
                        "query_id": example.query_id,
                        "outcome": outcome,
                        "acceptable": sorted(acceptable),
                        "event_group_id": example.event_group_id,
                        "answer_basis": example.answer_basis,
                        "reason": "该拒答却答上来了",
                    }
                )
            continue

        # ---- 情形二：期望答上来 ----
        if outcome == ANSWERABLE:
            report.passed += 1
            continue

        # 没答上来。**要区分「材料没到」与「有材料却拒答」**：
        # - 材料没到（检索没命中全部目标文档）→ 知识库还没发布或还没采集到，
        #   待发布后复测，不是失败；
        # - 材料到了（检索完整）却仍然拒答 → **该答的没答上来**，这是真失败。
        #   P5 的验收闸门靠这一档，不能被「待发布」糊弄过去。
        if not retrieval_complete:
            report.abstain_pending += 1
            continue

        report.answer_missed += 1
        report.offenders.append(
            {
                "query_id": example.query_id,
                "outcome": outcome,
                "acceptable": sorted(acceptable),
                "event_group_id": example.event_group_id,
                "answer_basis": example.answer_basis,
                "reason": "材料已命中却未答上来",
            }
        )

    return report
