"""生成 P1 三份结论所需的实测统计（各子域覆盖量、当前覆盖清单）。"""

import json
from collections import Counter, defaultdict
from pathlib import Path

RUNS = Path("runtime/acquisition/runs")
REGISTRY = Path("data/acquisition/report-directories.v1.json")

registry = json.loads(REGISTRY.read_text(encoding="utf-8"))
meta = {entry["source_id"]: entry for entry in registry["directories"]}

# 材料类型 → 运检子域。子域划分依据 FR-COL-01 的材料类型语义。
DOMAIN_BY_MATERIAL = {
    "safety_notice": "事故通报",
    "fault_report_candidate": "故障报告候选",
    "accident_investigation": "事故调查",
    "procedure": "规程文本",
    "background": "背景与统计",
}


def load(run_id: str) -> dict:
    path = RUNS / f"{run_id}.json"
    if not path.is_file():
        return {}
    return json.loads(path.read_text(encoding="utf-8"))


def main() -> None:
    per_source: dict[str, list[dict]] = {}

    for run_id in ("p1-full-discover", "p1-probe-proc", "p1-verify-d4"):
        data = load(run_id)
        for result in data.get("results", []):
            source_id = result["source_id"]
            bucket = per_source.setdefault(source_id, [])
            known = {c["url"] for c in bucket}
            for candidate in result.get("candidates", []):
                if candidate["url"] not in known:
                    known.add(candidate["url"])
                    bucket.append(candidate)

    # 跨来源去重：同一 URL 出现在多个来源时只计一次。
    seen: set[str] = set()
    unique_by_source: Counter[str] = Counter()
    unique_by_domain: Counter[str] = Counter()
    overlapping: dict[str, set[str]] = defaultdict(set)

    for source_id, candidates in sorted(per_source.items()):
        material = meta[source_id]["material_type"]
        domain = DOMAIN_BY_MATERIAL.get(material, "未分类")
        for candidate in candidates:
            url = candidate["url"]
            if url in seen:
                overlapping[url].add(source_id)
                continue
            seen.add(url)
            unique_by_source[source_id] += 1
            unique_by_domain[domain] += 1

    print("=== 各来源唯一候选（跨来源 URL 去重后）")
    for source_id in sorted(unique_by_source):
        material = meta[source_id]["material_type"]
        print(
            f"  {source_id:42} {unique_by_source[source_id]:4}  "
            f"[{DOMAIN_BY_MATERIAL.get(material, '未分类')}]"
        )
    print()
    print("=== 按子域汇总")
    for domain, count in unique_by_domain.most_common():
        print(f"  {domain:14} {count}")
    print()
    print("唯一候选合计:", sum(unique_by_source.values()))
    print("各来源候选相加（含重叠）:", sum(len(v) for v in per_source.values()))
    duplicated = sum(1 for v in overlapping.values() if v)
    print("跨来源重复 URL 数:", duplicated)


if __name__ == "__main__":
    main()
