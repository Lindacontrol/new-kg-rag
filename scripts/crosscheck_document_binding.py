"""交叉核对：``target_document_ids`` 的文档绑定是否与旧项目的原件映射一致。

迁移时的核心决定是：把检索目标从「旧知识代单元 ID」改绑为「文档 ID」。
这一步改动了判分依据，**必须独立验证**，不能只靠「迁移脚本自己跑过」。

验证链路（旧项目 → 本项目）：

    旧单元 ID ──(report-source-index.v1.json)──> 原件文件名
             ──(inventory.v1.json 的 pdf_path)──> doc_id
             ──> 与迁移集的 target_document_ids 对比

``report-source-index.v1.json`` 记录了旧知识代单元与原始 PDF 文件的对应关系，
``inventory.v1.json`` 记录了 PDF 文件与 ``doc_id`` 的对应关系。
两者串起来就能把旧单元 ID 还原成本项目的文档 ID，从而独立复核绑定是否正确。

**比较语义是「包含」而非「相等」**：``target_document_ids`` 是
「事件组文档 ∪ 证据集事实所属案例」，所以单元推导出的文档集
**必须是**目标集的子集——少一份就意味着该题答不出来（真缺陷），
多一份则只是范围更宽（不算缺陷，因为事件组本身也带一份）。
两种情况都在报告里分开列出。

**只读，不写入任何东西。**

用法：

    py -3.12 scripts/crosscheck_document_binding.py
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


def load_inventory(root: Path) -> dict[str, str]:
    """返回「PDF 文件名 → doc_id」映射（只取能唯一对上的）。"""

    data = json.loads((root / "data" / "corpus" / "inventory.v1.json").read_text(encoding="utf-8"))
    mapping: dict[str, str] = {}
    ambiguous: set[str] = set()
    for entry in data["documents"]:
        name = Path(entry["pdf_path"]).name
        if name in mapping and mapping[name] != entry["doc_id"]:
            ambiguous.add(name)
            continue
        mapping[name] = entry["doc_id"]
    for name in ambiguous:
        mapping.pop(name, None)
    return mapping


def load_unit_to_files(root: Path) -> dict[str, list[str]]:
    data = json.loads(
        (root / "data" / "corpus" / "report-source-index.v1.json").read_text(encoding="utf-8")
    )
    result: dict[str, list[str]] = {}
    for unit_id, entry in data.get("entries", {}).items():
        names = [source.get("name", "") for source in entry.get("sources", [])]
        result[unit_id] = [name for name in names if name]
    return result


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=ROOT)
    args = parser.parse_args()
    root = args.root

    inventory = load_inventory(root)
    unit_files = load_unit_to_files(root)
    dataset = load_dataset(root)

    checked = 0
    matched = 0
    mismatched: list[dict] = []
    unresolvable: list[str] = []
    wider: list[dict] = []

    for example in dataset["examples"]:
        units = list((example.get("legacy_reference") or {}).get("unit_ids") or [])
        if not units:
            continue
        derived: set[str] = set()
        unresolved = False
        for unit in units:
            names = unit_files.get(unit)
            if not names:
                unresolved = True
                continue
            hit = False
            for name in names:
                doc_id = inventory.get(name)
                if doc_id:
                    derived.add(doc_id)
                    hit = True
            if not hit:
                unresolved = True
        if not derived:
            unresolvable.append(example["query_id"])
            continue

        checked += 1
        targets = set(example["target_document_ids"])
        if derived <= targets:
            # 单元推导的文档都在目标集内：绑定没有漏，判为通过。
            matched += 1
            extra = sorted(targets - derived)
            if extra:
                wider.append(
                    {
                        "query_id": example["query_id"],
                        "extra_documents": extra,
                        "derived": sorted(derived),
                    }
                )
        else:
            # 单元指向的文档不在目标集内：这题永远答不出来——真缺陷。
            mismatched.append(
                {
                    "query_id": example["query_id"],
                    "derived": sorted(derived),
                    "target_document_ids": sorted(targets),
                    "missing_from_target": sorted(derived - targets),
                    "unit_unresolved": unresolved,
                }
            )

    report = {
        "inventory_pdf_names": len(inventory),
        "index_units": len(unit_files),
        "dataset_examples": len(dataset["examples"]),
        "checked": checked,
        "matched": matched,
        "mismatched": len(mismatched),
        "targets_wider_than_units": len(wider),
        "unresolvable": len(unresolvable),
        "ok": not mismatched,
        "mismatch_samples": mismatched[:10],
        "wider_samples": wider[:10],
        "unresolvable_samples": unresolvable[:10],
    }
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0 if report["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
