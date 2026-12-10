"""把 P1 实测结论写回来源注册表。

出口判据要求「三份结论产出并**写回来源注册表**」。本脚本把实测数据
（可达性、候选数、下载数、可作独立事件来源数、事件组数）写进
``data/acquisition/report-directories.v1.json`` 的每个来源条目的
``coverage`` 字段，使注册表自身携带「当前覆盖清单」的依据。

**口径说明**（避免重复计数与错配）：

- ``candidates``：该来源在目录发现阶段产出的**唯一候选 URL 数**。
- ``downloaded``：**实际下载到隔离区**的份数，按 URL 归属。
  同一 URL 可能同时出现在多个来源下（如 ``nea-safety-archive`` 与
  ``nea-safety-department`` 挂同一批 ``c_*.htm``）。归属规则是
  **按注册表顺序取第一个声明该 URL 的来源**，因此总���不重复计数；
  被多个来源共享的 URL 数记在 ``shared_candidates``。
- ``eligible_as_event``：筛选后可作**独立事件来源**的份数。
- ``event_groups``：该来源材料能归并出的**事件组数**（按事件键去重）。

用法::

    python scripts/p1_writeback_coverage.py            # 写回
    python scripts/p1_writeback_coverage.py --dry-run  # 只看会写什么
"""

from __future__ import annotations

import argparse
import json
import sys
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
REGISTRY = ROOT / "data" / "acquisition" / "report-directories.v1.json"
RUNS = ROOT / "runtime" / "acquisition" / "runs"
CAPTURE_INDEX = ROOT / "runtime" / "acquisition" / "capture-index.json"

#: 参与统计的采集执行记录。``p1-full-discover`` 是全深度探测，
#: 其余是分来源的补充探测。
DISCOVER_RUNS = ("p1-full-discover", "p1-probe-proc", "p1-verify-d4")


def _load_run(name: str) -> dict[str, Any]:
    """读取执行记录。``name`` 可以带或不带 ``.json`` 后缀。"""

    filename = name if name.endswith(".json") else f"{name}.json"
    path = RUNS / filename
    if not path.is_file():
        return {}
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError:
        return {}


def _load_screening() -> list[dict[str, Any]]:
    """取最后一次筛选执行的结果（后一次覆盖前一次）。"""

    screened: list[dict[str, Any]] = []
    for name in ("p1-screen-01", "p1-screen-02"):
        data = _load_run(name)
        if data.get("screened"):
            screened = data["screened"]
    return screened


def collect() -> dict[str, Any]:
    """汇总实测数据。"""

    candidates: dict[str, set[str]] = {}
    for run_id in DISCOVER_RUNS:
        data = _load_run(run_id)
        for result in data.get("results", []):
            source_id = result["source_id"]
            bucket = candidates.setdefault(source_id, set())
            for candidate in result.get("candidates", []):
                bucket.add(candidate["url"])

    screened = _load_screening()
    eligible_by_source: Counter[str] = Counter()
    groups_by_source: dict[str, set[str]] = defaultdict(set)
    # 已下载材料的**权威归属**：筛选记录带 source_id。
    # 目录发现只产详情页候选，**不含附件**——附件的归属只能从这里拿。
    downloaded_by_source: Counter[str] = Counter()
    for item in screened:
        source_id = item.get("source_id") or ""
        if not source_id:
            continue
        if item.get("eligible_for_event"):
            eligible_by_source[source_id] += 1
        key = item.get("event_key")
        if key:
            groups_by_source[source_id].add(
                json.dumps(key, ensure_ascii=False, sort_keys=True)
            )
        downloaded_by_source[source_id] += 1

    return {
        "candidates": candidates,
        "eligible_by_source": eligible_by_source,
        "groups_by_source": groups_by_source,
        "downloaded_by_source": downloaded_by_source,
        "captured_urls": _captured_urls(),
    }


def _captured_urls() -> set[str]:
    """隔离区实际落盘的文件 URL。"""

    if not CAPTURE_INDEX.is_file():
        return set()
    index = json.loads(CAPTURE_INDEX.read_text(encoding="utf-8"))
    return set(index.get("by_url", {}))


def main() -> int:
    parser = argparse.ArgumentParser(description="把 P1 实测结论写回来源注册表")
    parser.add_argument("--dry-run", action="store_true", help="只打印，不写文件")
    args = parser.parse_args()

    if not REGISTRY.is_file():
        print(f"找不到来源注册表：{REGISTRY}", file=sys.stderr)
        return 1

    registry = json.loads(REGISTRY.read_text(encoding="utf-8"))
    entries = registry.get("directories", [])
    source_order = [entry.get("source_id", "") for entry in entries]

    summary = collect()
    candidates = summary["candidates"]
    captured = summary["captured_urls"]
    declaring: Counter[str] = Counter()
    for urls in candidates.values():
        for url in urls:
            declaring[url] += 1

    coverage: dict[str, dict[str, Any]] = {}
    for source_id in source_order:
        urls = candidates.get(source_id)
        if not urls:
            continue
        coverage[source_id] = {
            "verified_at": "2026-12-08",
            "reachable": True,
            "candidates": len(urls),
            "downloaded": summary["downloaded_by_source"].get(source_id, 0),
            "shared_candidates": sum(1 for url in urls if declaring[url] > 1),
            "eligible_as_event": summary["eligible_by_source"].get(source_id, 0),
            "event_groups": len(summary["groups_by_source"].get(source_id, ())),
        }

    for entry in entries:
        source_id = entry.get("source_id", "")
        if source_id in coverage:
            entry["coverage"] = coverage[source_id]

    registry["coverage_note"] = (
        "coverage 字段是 P1 实测结论的写回结果（2026-12-08），记录该来源的可达性、"
        "候选数、下载数、可作独立事件来源数与事件组数。"
        "candidates 为目录发现阶段的详情页候选数（不含附件）；"
        "downloaded 按筛选记录的 source_id 归属，含附件；"
        "shared_candidates 是被多个来源共享的候选数（同一批 c_*.htm 挂两个栏目）；"
        "event_groups 与 eligible_as_event 的差额即需要拆分归并的汇总通报份数。"
        "清单随材料增减更新，不是覆盖承诺（BASE-19）。"
    )

    print(f"写回 {len(coverage)} 个来源的 coverage 字段")
    for source_id in source_order:
        item = coverage.get(source_id)
        if not item:
            continue
        print(
            f"  {source_id:42} 候选 {item['candidates']:4} "
            f"下载 {item['downloaded']:3} 共享 {item['shared_candidates']:3} "
            f"独立事件源 {item['eligible_as_event']:3} 事件组 {item['event_groups']:3}"
        )

    total_downloaded = sum(item["downloaded"] for item in coverage.values())
    print(f"下载合计：{total_downloaded}（隔离区实际文件 {len(captured)}）")

    if args.dry_run:
        print("dry-run：未写文件")
        return 0

    REGISTRY.write_text(
        json.dumps(registry, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    print(f"已写入 {REGISTRY}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
