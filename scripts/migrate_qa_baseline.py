"""把旧项目的 312 题问答基线迁移为本项目的可执行回归集。

用法（在仓库根目录执行）：

    py -3.12 scripts/migrate_qa_baseline.py \
        --source E:/kg-rag/experiments/datasets/knowledge-qa.review.v14.json \
        --output data/corpus/qa-regression.v1.json

迁移口径见 ``backend/app/domain/qa_baseline.py`` 的模块文档。核心是：
题目与期望状态**原样保留**，检索目标从「旧知识代单元 ID」改绑为
「文档 ID + 事件组」，使其与知识代编号无关、换代仍成立。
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


def sha256_file(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def migrate(source: Path) -> dict:
    raw = json.loads(source.read_text(encoding="utf-8"))
    groups = {group["event_group_id"]: group for group in raw["groups"]}

    examples = []
    status_counts: dict[str, int] = {}
    legacy_units: set[str] = set()

    for item in raw["examples"]:
        group = groups.get(item["event_group_id"])
        if group is None:
            raise SystemExit(f"{item['query_id']} 指向未知事件组")
        statuses = list(item["gold"]["acceptable_statuses"])
        for status in statuses:
            status_counts[status] = status_counts.get(status, 0) + 1
        unit_ids = list((item.get("retrieval_gold") or {}).get("relevant_unit_ids", []))
        legacy_units.update(unit_ids)
        examples.append(
            {
                "query_id": item["query_id"],
                "question": item["question"],
                "event_group_id": item["event_group_id"],
                # 检索目标改绑为文档：与知识代编号无关，换代仍成立。
                "target_document_ids": list(group["document_ids"]),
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
            "本集只判定「该答的答上来 / 不该答的如实说材料不足」，"
            "不含专家金标，不构成独立评测集。"
        ),
        "source": {
            "dataset": SOURCE_DATASET,
            "path": str(source),
            "sha256": sha256_file(source),
        },
        "counts": {
            "examples": len(examples),
            "groups": len(groups),
            "answerable": status_counts.get(ANSWERABLE, 0),
            "insufficient_information": status_counts.get(INSUFFICIENT, 0),
            "legacy_unit_ids": len(legacy_units),
        },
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
        "--output", type=Path, default=ROOT / "data" / "corpus" / "qa-regression.v1.json"
    )
    args = parser.parse_args()

    if not args.source.is_file():
        print(f"ERROR: 找不到源数据集 {args.source}", file=sys.stderr)
        return 1
    if args.output.exists():
        print(f"ERROR: 目标已存在，拒绝覆盖：{args.output}", file=sys.stderr)
        return 1

    data = migrate(args.source)
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(
        json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    print(json.dumps(data["counts"], ensure_ascii=False, indent=2))
    print(f"已写出：{args.output}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())