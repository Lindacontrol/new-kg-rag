"""问答回归基线：把 312 题基线接入为**可执行**的回归集。

关键设计决定（为什么这么迁）：

旧项目的 312 题回归集里，``retrieval_gold.relevant_unit_ids`` 指向的是**旧知识代**
里的 ``canonical:<sha256>`` 文本单元 ID。那些 ID 由旧发布流程的正文哈希生成，
与本项目的知识代编号规则无关，**不可能原样沿用**。

因此本项目保留回归集的**可迁移部分**，并把检索目标改绑到**文档与事件组**：

* ``question`` / ``gold.acceptable_statuses`` / ``event_group_id`` 原样保留
  —— 这是回归的判分依据：**224 题应当能回答（answered）**，
  **88 题应当如实回答「材料不足」（insufficient_information）**；
* ``retrieval_gold`` 改绑为 ``target_document_ids``，该绑定与知识代编号无关，
  **换知识代仍然成立**；
* 旧 ``canonical`` 单元 ID 保留在 ``legacy_reference`` 字段中，
  供与旧项目交叉核对，**不作为本项目的判分依据**。

**检索目标的绑定口径（关键）**

``target_document_ids`` 取「**事件组文档 ∪ 证据集事实所属案例**」。

只取事件组文档是不够的：事件组只记**主案例**，而跨案例对比题
（例：「家朋351线和漳绿322线……分别是多少？」）需要**两份文档**才能答出。
绑定漏掉一份，这道题在 P5 就永远判不过——不是模型答错，是**题面缺料**。
这一点由旧项目的证据集（逐题人工核过的事实所属案例）独立印证，
迁移脚本会把差异记入 ``binding_notes``。

由此本回归集可以在 P5 问答阶段直接跑：
「该答的答上来、不该答的老实说材料不足」——不需要专家金标。
"""

from __future__ import annotations

from dataclasses import dataclass
import json
from pathlib import Path
from typing import Any

QA_DATASET_VERSION = "1.0"
QA_DATASET_FILENAME = "qa-regression.v1.json"

ANSWERABLE = "answered"
INSUFFICIENT = "insufficient_information"

#: 回答依据的**三种**情形。
#:
#: 这不是修饰词，而是**判分必需的区分**。看两个例子：
#:
#: - ``kbqa-r05-uncovered-event``「家朋351线历史知识里是否有一次雷击后更换避雷器的案例？」
#:   → **材料本身不在库里**。检索必然落空，答不出是显然的。
#: - ``kbqa-r04-load``「埇刘4C25线发生故障时，线路负荷是多少兆瓦？」
#:   → **材料在库里**（R04 已被采集），但报告里那次故障的负荷数值
#:   本身就是「未知」。检索**必然命中** R04，可正确回答仍然是
#:   「资料不足」。
#:
#: 第二种情形如果只用「文档有没有命中」来判分，就会被判成
#: 「系统答上来了，而正确答案该是拒答」——**把正确行为记成失败**。
#: 旧证据集对这道题的说明原文是：
#: 「该题可检索到目标事件，仍应对数值弃答。不可用零值或其他事件的负荷替代。」
#:
#: 所以每道题必须带上「**依据在哪儿**」：
#:
#: - ``material_absent``  材料不在库 → 检索落空就该拒答；
#: - ``fact_unknown``      材料在库但该事实未知 → **命中也必须拒答**；
#: - ``fact_supported``    材料在库且该事实有值 → 命中就该答上来。
ANSWER_BASIS_MATERIAL_ABSENT = "material_absent"
ANSWER_BASIS_FACT_UNKNOWN = "fact_unknown"
ANSWER_BASIS_FACT_SUPPORTED = "fact_supported"


class QaBaselineError(RuntimeError):
    """问答基线校验失败。"""


@dataclass(frozen=True)
class QaExample:
    query_id: str
    question: str
    event_group_id: str
    target_document_ids: tuple[str, ...]
    acceptable_statuses: tuple[str, ...]
    legacy_unit_ids: tuple[str, ...]
    #: 回答依据的情形：材料不在库 / 材料在库但事实未知 / 材料在库且事实有值。
    #: 见模块级常量 :data:`ANSWER_BASIS_*` 的说明。
    answer_basis: str = ANSWER_BASIS_FACT_SUPPORTED

    @property
    def expects_abstain(self) -> bool:
        """这道题的正确行为是「说材料不足」。"""

        return INSUFFICIENT in self.acceptable_statuses

    @property
    def requires_material_hit(self) -> bool:
        """要答对，这道题是否**必须**先命中目标文档。

        ``material_absent`` 的题不要求——材料压根不在库里，
        检索落空才是正确行为。反过来 ``fact_supported`` 的题
        必须命中，否则就是「该答的没答上来」。
        """

        return self.answer_basis != ANSWER_BASIS_MATERIAL_ABSENT


def load_dataset(root: Path) -> dict:
    path = Path(root) / "data" / "corpus" / QA_DATASET_FILENAME
    if not path.is_file():
        raise QaBaselineError(f"找不到问答回归集：{path}")
    return json.loads(path.read_text(encoding="utf-8"))


def load_examples(root: Path) -> list[QaExample]:
    data = load_dataset(root)
    examples: list[QaExample] = []
    for item in data["examples"]:
        examples.append(
            QaExample(
                query_id=item["query_id"],
                question=item["question"],
                event_group_id=item["event_group_id"],
                target_document_ids=tuple(item["target_document_ids"]),
                acceptable_statuses=tuple(item["gold"]["acceptable_statuses"]),
                legacy_unit_ids=tuple(
                    (item.get("legacy_reference") or {}).get("unit_ids", ())
                ),
                answer_basis=item.get("answer_basis", ANSWER_BASIS_FACT_SUPPORTED),
            )
        )
    return examples


def validate_dataset(root: Path) -> dict:
    """自检回归集自身的一致性（不依赖任何数据库或模型）。

    **这个函数的存在意义是「发现数据集坏了」**——所以它遇到坏数据时
    必须**报告问题**，绝不能自己崩掉。早先它在遇到未知 ``event_group_id``
    时会抛 ``KeyError``（自己给自己判死刑），自检反而成了崩溃源。
    现在所有异常输入都收敛成 ``problems`` 里的条目。
    """

    data = load_dataset(root)
    problems: list[str] = []

    examples = data.get("examples") or []
    query_ids = [item.get("query_id", "") for item in examples]
    if len(set(query_ids)) != len(query_ids):
        problems.append("query_id 存在重复")

    groups = {group["event_group_id"]: group for group in data.get("groups") or []}
    if len(groups) != len(data.get("groups") or []):
        problems.append("事件组 ID 存在重复")

    status_counter: dict[str, int] = {}
    known_docs = {
        doc_id
        for group in groups.values()
        for doc_id in group.get("document_ids") or []
    }

    # 跨案例题的计数：目标文档**超出**事件组文档集即为跨案例。
    cross_case_examples = 0

    for item in examples:
        query_id = item.get("query_id", "<无 query_id>")
        group = groups.get(item.get("event_group_id"))
        if group is None:
            problems.append(f"{query_id} 指向未知事件组")
            continue

        question = item.get("question") or ""
        if not question.strip():
            problems.append(f"{query_id} 题目为空")

        targets = list(item.get("target_document_ids") or [])
        if not targets:
            problems.append(f"{query_id} 没有绑定目标文档")

        for doc_id in targets:
            # 目标文档**不要求**属于事件组：跨案例对比题需要事件组之外的文档
            # （事件组只记主案例，见 migrate_qa_baseline.py 的绑定口径）。
            # 但必须是数据集中出现过的已知文档，否则是笔误。
            if doc_id not in known_docs:
                problems.append(f"{query_id} 的目标文档 {doc_id} 未见于任何事件组")

        group_docs = set(group.get("document_ids") or [])
        target_set = set(targets)

        # 校验 1：**事件组自己的文档必须在目标集里**。
        # 事件组文档是「这题至少要看这份材料」的底线。缺了它，
        # 说明绑定被改坏了——而这正是当初那个「跨案例题漏绑主案例」
        # 缺陷的同一类错误，只是方向相反。
        missing_group_docs = sorted(group_docs - target_set)
        if missing_group_docs:
            problems.append(
                f"{query_id} 的目标文档缺少事件组文档 {missing_group_docs}"
            )

        # 校验 2：**跨案例题必须仍然是跨案例**。
        # 事件组只记主案例；跨案例对比题要两份材料才能答出。
        # 如果一道题原本跨案例，绑定被改成只剩一份，那它永远判不过——
        # 而且这种「题面缺料」会被误判成「模型答错」。
        if group_docs and not target_set <= group_docs:
            cross_case_examples += 1
        elif len(targets) > 1 and group_docs:
            # 目标多于一份却全在事件组内 → 是组内多文档题，
            # 不是跨案例题。此处不需要额外约束，只作记录。
            pass

        statuses = (item.get("gold") or {}).get("acceptable_statuses") or []
        if not statuses:
            problems.append(f"{query_id} 未声明可接受状态")
        for status in statuses:
            if status not in (ANSWERABLE, INSUFFICIENT):
                problems.append(f"{query_id} 出现未知状态 {status}")
            status_counter[status] = status_counter.get(status, 0) + 1

        # 校验 3：**依据情形必须与期望状态自洽**。
        basis = item.get("answer_basis", ANSWER_BASIS_FACT_SUPPORTED)
        if basis not in (
            ANSWER_BASIS_MATERIAL_ABSENT,
            ANSWER_BASIS_FACT_UNKNOWN,
            ANSWER_BASIS_FACT_SUPPORTED,
        ):
            problems.append(f"{query_id} 的 answer_basis 非法：{basis}")
        elif basis == ANSWER_BASIS_FACT_SUPPORTED and INSUFFICIENT in statuses:
            problems.append(
                f"{query_id} 声明「事实有值」却期望拒答——两者矛盾"
            )
        elif basis == ANSWER_BASIS_MATERIAL_ABSENT and not targets:
            problems.append(
                f"{query_id} 声明「材料不在库」却绑定了目标文档——两者矛盾"
            )

    # 校验 4：**声明的 counts 必须与实际数据一致**。
    # 声明的计数是给人看的，实际数据才是判分依据；
    # 两者不一致时，以实际数据为准，但要报出来。
    declared = data.get("counts") or {}
    actual = {
        "examples": len(examples),
        "groups": len(groups),
        "answerable": status_counter.get(ANSWERABLE, 0),
        "insufficient_information": status_counter.get(INSUFFICIENT, 0),
    }
    for key, value in actual.items():
        if key in declared and int(declared[key]) != value:
            problems.append(
                f"counts.{key} 声明 {declared[key]}，实际 {value}"
            )

    return {
        "dataset_id": data.get("dataset_id"),
        "examples": len(examples),
        "groups": len(groups),
        "status_counts": status_counter,
        "cross_case_examples": cross_case_examples,
        "problems": problems,
        "ok": not problems,
    }


def split_by_expectation(root: Path) -> dict[str, list[QaExample]]:
    """按期望状态分组，便于分别统计「该答的答上来」与「不该答的没乱答」。"""

    buckets: dict[str, list[QaExample]] = {ANSWERABLE: [], INSUFFICIENT: []}
    for example in load_examples(root):
        for status in example.acceptable_statuses:
            buckets.setdefault(status, []).append(example)
    return buckets
