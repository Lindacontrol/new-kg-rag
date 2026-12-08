"""把旧项目的 312 题问答基线迁移为本项目的可执行回归集。

用法（在仓库根目录执行）：

    py -3.12 scripts/migrate_qa_baseline.py \
        --source E:/kg-rag/experiments/datasets/knowledge-qa.review.v14.json \
        --evidence E:/kg-rag/experiments/datasets/knowledge-qa.review.evidence.v3.json \
        --output data/corpus/qa-regression.v1.json

迁移口径见 ``backend/app/domain/qa_baseline.py`` 的模块文档。核心是：
题目与期望状态**原样保留**，检索目标从「旧知识代单元 ID」改绑为
「文档 ID + 事件组」，使其与知识代编号无关、换代仍成立。

**检索目标的绑定口径（重要）**

判分依据是「该答的答上来」。因此 ``target_document_ids`` 必须覆盖**回答该题
所需的全部文档**，而不是只记主案例。跨案例对比题（例：「家朋351线和漳绿322线
……分别是多少？」）需要两份文档才能答出，绑定漏掉一份就等于该题永远判不过。

绑定来源按可信度依次取：

1. **证据集的 ``references[].facts[].case_id``**（首选）：旧项目逐题人工核过的
   事实所属案例，权威性最高；
2. **事件组的 ``document_ids``**：事件组只覆盖主案例，跨案例题会漏；
3. **旧单元 ID → 文档**（``report-source-index`` + ``inventory``）：可解析时用
   它校验前两者是否一致。

三者不一致时以 (1) 为准，并把差异记入 ``binding_notes`` 供人工复核。
"""

from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT / "backend") not in sys.path:
    sys.path.insert(0, str(ROOT / "backend"))

from app.domain.qa_baseline import (  # noqa: E402
    ANSWERABLE,
    INSUFFICIENT,
    QA_DATASET_VERSION,
)

# 事件组 → 文档映射直接取自旧数据集的 groups 段，不另行推断。
SOURCE_DATASET = "knowledge-qa.review.v14"
EVIDENCE_DATASET = "knowledge-qa.review.evidence.v3"


def sha256_file(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def load_evidence_bindings(evidence_path: Path) -> dict[str, set[str]]:
    """从证据集取出逐题的权威文档绑定。

    证据集的 ``references[].facts[].case_id`` 是旧项目人工核对过的
    「该题答案由哪些案例支撑」，权威性高于事件组（事件组只记主案例）。
    """

    if not evidence_path.is_file():
        return {}
    data = json.loads(evidence_path.read_text(encoding="utf-8"))
    bindings: dict[str, set[str]] = {}
    for query_id, reference in data.get("references", {}).items():
        case_ids = {
            fact["case_id"]
            for fact in reference.get("facts", [])
            if isinstance(fact, dict) and fact.get("case_id")
        }
        if case_ids:
            bindings[query_id] = case_ids
    return bindings


def migrate(source: Path, evidence_path: Path | None = None) -> dict:
    raw = json.loads(source.read_text(encoding="utf-8"))
    groups = {group["event_group_id"]: group for group in raw["groups"]}
    evidence = load_evidence_bindings(evidence_path) if evidence_path else {}

    examples = []
    status_counts: dict[str, int] = {}
    legacy_units: set[str] = set()
    binding_notes: list[dict] = []

    for item in raw["examples"]:
        group = groups.get(item["event_group_id"])
        if group is None:
            raise SystemExit(f"{item['query_id']} 指向未知事件组")
        statuses = list(item["gold"]["acceptable_statuses"])
        for status in statuses:
            status_counts[status] = status_counts.get(status, 0) + 1
        unit_ids = list((item.get("retrieval_gold") or {}).get("relevant_unit_ids", []))
        legacy_units.update(unit_ids)

        group_docs = list(group["document_ids"])
        evidence_docs = sorted(evidence.get(item["query_id"], set()))
        # 检索目标 = 事件组文档 ∪ 证据集文档：跨案例对比题需要两份文档才能答出。
        target_docs = sorted(set(group_docs) | set(evidence_docs))
        if evidence_docs and sorted(set(group_docs)) != evidence_docs:
            binding_notes.append(
                {
                    "query_id": item["query_id"],
                    "event_group_id": item["event_group_id"],
                    "group_document_ids": sorted(group_docs),
                    "evidence_document_ids": evidence_docs,
                    "resolved_target_document_ids": target_docs,
                }
            )

        examples.append(
            {
                "query_id": item["query_id"],
                "question": item["question"],
                "event_group_id": item["event_group_id"],
                # 检索目标改绑为文档：与知识代编号无关，换代仍成立。
                "target_document_ids": target_docs,
                "gold": {
                    "acceptable_statuses": statuses,
                    "primary_cause": item["gold"].get("primary_cause", "UNKNOWN"),
                    "cause_certainty": item["gold"].get("cause_certainty", "unresolved"),
                },
                # 旧单元 ID 仅供交叉核对，不作为本项目判分依据。
                "legacy_reference": {
                    "dataset": SOURCE_DATASET,
                    "unit_ids": unit_ids,
                },
            }
        )

    return {
        "version": QA_DATASET_VERSION,
        "dataset_id": "qa-regression-v1",
        "task": "knowledge_qa",
        "usage": "regression",
        "note": (
            "题目与期望状态继承旧项目 312 题基线；检索目标由旧知识代单元 ID "
            "改绑为文档 ID，因此与知识代编号无关。"
            "target_document_ids 取「事件组文档 ∪ 证据集事实所属案例」，"
            "覆盖跨案例对比题所需的全部文档。"
            "本集只判定「该答的答上来 / 不该答的如实说材料不足」，"
            "不含专家金标，不构成独立评测集。"
        ),
        "source": {
            "dataset": SOURCE_DATASET,
            "path": str(source),
            "sha256": sha256_file(source),
        },
        "evidence_source": (
            {
                "dataset": EVIDENCE_DATASET,
                "path": str(evidence_path),
                "sha256": sha256_file(evidence_path),
            }
            if evidence_path and evidence_path.is_file()
            else None
        ),
        "counts": {
            "examples": len(examples),
            "groups": len(groups),
            "answerable": status_counts.get(ANSWERABLE, 0),
            "insufficient_information": status_counts.get(INSUFFICIENT, 0),
            "legacy_unit_ids": len(legacy_units),
            "binding_notes": len(binding_notes),
        },
        "binding_notes": binding_notes,
        "groups": [
            {
                "event_group_id": group["event_group_id"],
                "document_ids": list(group["document_ids"]),
                "duplicate_group_ids": list(group.get("duplicate_group_ids", [])),
                "role": group.get("role", "kb"),
                "development_exposed": bool(group.get("development_exposed", False)),
            }
            for group in raw["groups"]
        ],
        "examples": examples,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", type=Path, required=True)
    parser.add_argument(
        "--evidence",
        type=Path,
        default=Path("E:/kg-rag/experiments/datasets/knowledge-qa.review.evidence.v3.json"),
        help="证据集：逐题人工核过的事实所属案例，用于补全跨案例对比题的检索目标",
    )
    parser.add_argument(
        "--output", type=Path, default=ROOT / "data" / "corpus" / "qa-regression.v1.json"
    )
    parser.add_argument(
        "--force", action="store_true", help="允许覆盖已存在的目标文件（默认拒绝）"
    )
    args = parser.parse_args()

    if not args.source.is_file():
        print(f"ERROR: 找不到源数据集 {args.source}", file=sys.stderr)
        return 1
    if args.output.exists() and not args.force:
        print(f"ERROR: 目标已存在，拒绝覆盖：{args.output}（如需重建请加 --force）", file=sys.stderr)
        return 1

    data = migrate(args.source, args.evidence)
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(
        json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    print(json.dumps(data["counts"], ensure_ascii=False, indent=2))
    if data["binding_notes"]:
        print(f"检索目标绑定与事件组不一致的题目：{len(data['binding_notes'])} 道（已按证据集补全）")
        for note in data["binding_notes"]:
            print(
                f"  - {note['query_id']}: 事件组 {note['group_document_ids']} "
                f"→ 目标 {note['resolved_target_document_ids']}"
            )
    print(f"已写出：{args.output}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())