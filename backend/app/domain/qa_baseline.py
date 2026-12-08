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
            )
        )
    return examples


def validate_dataset(root: Path) -> dict:
    """自检回归集自身的一致性（不依赖任何数据库或模型）。"""

    data = load_dataset(root)
    problems: list[str] = []

    examples = data["examples"]
    query_ids = [item["query_id"] for item in examples]
    if len(set(query_ids)) != len(query_ids):
        problems.append("query_id 存在重复")

    groups = {group["event_group_id"]: group for group in data["groups"]}
    if len(groups) != len(data["groups"]):
        problems.append("事件组 ID 存在重复")

    status_counter: dict[str, int] = {}
    known_docs = {
        doc_id
        for group in data["groups"]
        for doc_id in group["document_ids"]
    }
    for item in examples:
        group = groups.get(item["event_group_id"])
        if group is None:
            problems.append(f"{item['query_id']} 指向未知事件组")
            continue
        if not item["question"].strip():
            problems.append(f"{item['query_id']} 题目为空")
        if not item["target_document_ids"]:
            problems.append(f"{item['query_id']} 没有绑定目标文档")
        for doc_id in item["target_document_ids"]:
            # 目标文档**不要求**属于事件组：跨案例对比题需要事件组之外的文档
            # （事件组只记主案例，见 migrate_qa_baseline.py 的绑定口径）。
            # 但必须是数据集中出现过的已知文档，否则是笔误。
            if doc_id not in known_docs:
                problems.append(f"{item['query_id']} 的目标文档 {doc_id} 未见于任何事件组")
        statuses = item["gold"]["acceptable_statuses"]
        if not statuses:
            problems.append(f"{item['query_id']} 未声明可接受状态")
        for status in statuses:
            if status not in (ANSWERABLE, INSUFFICIENT):
                problems.append(f"{item['query_id']} 出现未知状态 {status}")
            status_counter[status] = status_counter.get(status, 0) + 1

    return {
        "dataset_id": data.get("dataset_id"),
        "examples": len(examples),
        "groups": len(groups),
        "status_counts": status_counter,
        "cross_case_examples": sum(
            1
            for item in examples
            if not set(item["target_document_ids"]) <= set(groups[item["event_group_id"]]["document_ids"])
        ),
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
