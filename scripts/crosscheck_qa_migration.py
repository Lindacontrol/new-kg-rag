"""交叉核对：迁移后的 312 题回归集与旧项目是否搬对了。

迁移时把 ``retrieval_gold.relevant_unit_ids`` 原样搬进了 ``legacy_reference``，
这一层信息**不参与本项目判分**，但可以用来验证「迁移没有搬错题」。

对照源有三级，**以证据集为准**：

1. **证据集**（``knowledge-qa.review.evidence.v3.json``）：
   旧项目逐题人工核过的 ``references[].facts[].case_id``，权威性最高。
   核对两件事：
   - ``target_document_ids`` 是否**覆盖**证据集记录的案例（不能漏——漏了就答不出）；
   - ``legacy_reference.unit_ids`` 的单元是否都能在证据集 ``case_units`` 里找到。
2. **源数据集**（``knowledge-qa.review.v14.json``）：
   312 题的权威来源。核对迁移集保留的旧单元 ID 与
   ``retrieval_gold.relevant_unit_ids`` 是否**完全一致**——这是「没搬错题」的判据。
3. **检索金标缓存**（``answerability-cache-*/answerability-regression.json``）：
   旧项目的检索命中记录，只有 237 题（是 312 题的子集）。用来交叉印证，
   **缺失的题不算迁移错误**。

**只读旧项目，不写入任何东西。**

用法：

    py -3.12 scripts/crosscheck_qa_migration.py --old-root E:/kg-rag
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT / "backend") not in sys.path:
    sys.path.insert(0, str(ROOT / "backend"))

from app.domain.qa_baseline import load_dataset  # noqa: E402

SOURCE_DATASET = "experiments/datasets/knowledge-qa.review.v14.json"
EVIDENCE_DATASET = "experiments/datasets/knowledge-qa.review.evidence.v3.json"
CACHE_RELATIVE = "runtime/answerability-cache-2026-11-22/answerability-regression.json"


def load_source(path: Path) -> dict[str, list[str]]:
    data = json.loads(path.read_text(encoding="utf-8"))
    result: dict[str, list[str]] = {}
    for item in data.get("examples", []):
        query_id = item.get("query_id")
        if not query_id:
            continue
        units = list((item.get("retrieval_gold") or {}).get("relevant_unit_ids") or [])
        result[query_id] = units
    return result


def load_cache(path: Path) -> dict[str, list[str]]:
    data = json.loads(path.read_text(encoding="utf-8"))
    result: dict[str, list[str]] = {}
    for item in data.get("queries", []):
        query_id = item.get("query_id")
        if not query_id:
            continue
        units = [
            unit
            for unit in (item.get("reference_relevant_units") or item.get("raw_candidate_units") or [])
            if unit
        ]
        result[query_id] = units
    return result


def load_evidence(path: Path) -> tuple[dict[str, set[str]], dict[str, str]]:
    """返回 (query_id → 事实所属案例, unit_id → 案例)。"""

    data = json.loads(path.read_text(encoding="utf-8"))
    bindings: dict[str, set[str]] = {}
    for query_id, reference in data.get("references", {}).items():
        case_ids = {
            fact["case_id"]
            for fact in reference.get("facts", [])
            if isinstance(fact, dict) and fact.get("case_id")
        }
        if case_ids:
            bindings[query_id] = case_ids
    unit_to_case = {
        info["unit_id"]: case_id
        for case_id, info in data.get("case_units", {}).items()
        if info.get("unit_id")
    }
    return bindings, unit_to_case


def compare_units(
    dataset: dict, reference: dict[str, list[str]], label: str
) -> dict:
    checked = 0
    matched = 0
    mismatched: list[dict] = []
    missing: list[str] = []

    for example in dataset["examples"]:
        query_id = example["query_id"]
        units = list((example.get("legacy_reference") or {}).get("unit_ids") or [])
        if not units:
            continue
        if query_id not in reference:
            missing.append(query_id)
            continue
        checked += 1
        if sorted(units) == sorted(reference[query_id]):
            matched += 1
        else:
            mismatched.append(
                {
                    "query_id": query_id,
                    "migrated": sorted(units),
                    label: sorted(reference[query_id]),
                }
            )

    return {
        "reference": label,
        "reference_size": len(reference),
        "checked": checked,
        "matched": matched,
        "mismatched": len(mismatched),
        "not_in_reference": len(missing),
        "ok": not mismatched,
        "mismatch_samples": mismatched[:10],
    }


def compare_coverage(
    dataset: dict, bindings: dict[str, set[str]], unit_to_case: dict[str, str]
) -> dict:
    """核对 ``target_document_ids`` 是否覆盖证据集记录的全部案例。"""

    checked = 0
    covered = 0
    missing: list[dict] = []
    extra: list[dict] = []

    for example in dataset["examples"]:
        query_id = example["query_id"]
        cases = bindings.get(query_id)
        if not cases:
            continue
        checked += 1
        targets = set(example["target_document_ids"])
        if cases <= targets:
            covered += 1
            extra_documents = sorted(targets - cases)
            if extra_documents:
                extra.append(
                    {
                        "query_id": query_id,
                        "extra_documents": extra_documents,
                        "evidence_cases": sorted(cases),
                    }
                )
        else:
            missing.append(
                {
                    "query_id": query_id,
                    "missing_documents": sorted(cases - targets),
                    "target_document_ids": sorted(targets),
                    "evidence_cases": sorted(cases),
                }
            )

    # 旧单元 ID 是否都能对应到案例（能对应则说明 unit 与 case 关系自洽）
    unmapped_units = sorted(
        {
            unit
            for example in dataset["examples"]
            for unit in (example.get("legacy_reference") or {}).get("unit_ids", [])
            if unit not in unit_to_case
        }
    )

    return {
        "reference": "evidence_case_coverage",
        "checked": checked,
        "covered": covered,
        "missing_count": len(missing),
        "ok": not missing,
        "missing_samples": missing[:10],
        "extra_samples": extra[:10],
        "legacy_units_without_case_mapping": len(unmapped_units),
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--old-root", type=Path, default=Path("E:/kg-rag"))
    args = parser.parse_args()

    source_path = args.old_root / SOURCE_DATASET
    evidence_path = args.old_root / EVIDENCE_DATASET
    cache_path = args.old_root / CACHE_RELATIVE

    if not source_path.is_file():
        print(f"ERROR: 找不到旧项目的源数据集：{source_path}", file=sys.stderr)
        return 1

    dataset = load_dataset(ROOT)
    reports = [compare_units(dataset, load_source(source_path), "source_dataset")]

    if evidence_path.is_file():
        bindings, unit_to_case = load_evidence(evidence_path)
        reports.append(compare_coverage(dataset, bindings, unit_to_case))
    else:
        print(f"WARNING: 找不到证据集 {evidence_path}，跳过覆盖度核对", file=sys.stderr)

    if cache_path.is_file():
        reports.append(compare_units(dataset, load_cache(cache_path), "old_cache"))
    else:
        reports.append(
            {"reference": "old_cache", "ok": True, "skipped": f"未找到 {cache_path}"}
        )

    ok = all(item["ok"] for item in reports)
    print(
        json.dumps(
            {
                "dataset_examples": len(dataset["examples"]),
                "comparisons": reports,
                "ok": ok,
            },
            ensure_ascii=False,
            indent=2,
        )
    )
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
