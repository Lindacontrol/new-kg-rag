"""P10 论文数据：从实验记录与验收记录生成 Markdown 表格。

只生成**提纲与数据**，不写论文正文。输入：

- ``runtime/experiments/*.json``（由 ``scripts/run_experiments.py`` 产出）
- ``验收/验收记录.md``
- ``runtime/coverage/coverage-latest.json``（由 ``scripts/coverage_list.py`` 产出）

输出到 ``论文/数据/``。同一输入重复运行得到相同表格。
"""

from __future__ import annotations

import argparse
from collections import Counter
import json
from pathlib import Path
import re

ROOT = Path(__file__).resolve().parents[1]
EXPERIMENTS = ROOT / "runtime" / "experiments"
ACCEPTANCE = ROOT / "验收" / "验收记录.md"
COVERAGE = ROOT / "runtime" / "coverage" / "coverage-latest.json"
OUTPUT = ROOT / "论文" / "数据"

ROW = re.compile(r"^\|\s*(AT-\d{2})\s*\|([^|]*)\|([^|]*)\|([^|]*)\|$")


def load_records() -> dict[str, dict]:
    records: dict[str, dict] = {}
    if EXPERIMENTS.is_dir():
        for path in sorted(EXPERIMENTS.glob("*.json")):
            try:
                records[path.stem] = json.loads(path.read_text(encoding="utf-8"))
            except ValueError:
                continue
    return records


def experiment_table(records: dict[str, dict]) -> str:
    lines = ["# 实验记录汇总", "",
             "> 由 `scripts/paper_tables.py` 从 `runtime/experiments/*.json` 生成。", ""]
    if not records:
        lines.append("（还没有实验记录；先运行 `scripts/run_experiments.py`。）")
        return "\n".join(lines) + "\n"
    lines += ["| 记录 | 快照摘要（前 12 位） | 库内问答 | 未见事件 | 泄漏自检 | 分母 |",
              "| --- | --- | --- | --- | --- | --- |"]
    for name, record in records.items():
        digest = str((record.get("snapshot") or {}).get("snapshot_digest") or "")[:12]
        split = record.get("split") or {}
        partitions = split.get("partitions") or {}
        in_db = (partitions.get("in_db") or {}).get("count", "—")
        unseen = (partitions.get("unseen") or {}).get("count", "—")
        leak = "通过" if (record.get("leak_check") or {}).get("ok") else "未通过"
        denominator = (record.get("experiments") or {}).get("denominator", "—")
        lines.append(f"| {name} | `{digest}` | {in_db} | {unseen} | {leak} | {denominator} |")
    digests = {str((r.get("snapshot") or {}).get("snapshot_digest")) for r in records.values()}
    lines += ["", f"快照摘要是否一致：**{'是' if len(digests) == 1 else '否'}**"
                  "（一致说明同一快照可重跑，NFR-08）。"]
    return "\n".join(lines) + "\n"


def acceptance_table() -> str:
    lines = ["# 验收统计", "",
             "> 由 `scripts/paper_tables.py` 从 `验收/验收记录.md` 生成。", ""]
    if not ACCEPTANCE.is_file():
        return "\n".join(lines + ["（缺少验收记录。）"]) + "\n"
    rows = [m for line in ACCEPTANCE.read_text(encoding="utf-8").splitlines()
            if (m := ROW.match(line.strip()))]
    counter = Counter(m.group(3).strip() for m in rows)
    lines += ["| 结论 | 条数 |", "| --- | --- |"]
    for verdict in ("通过", "部分", "需人工核验", "未测"):
        if counter.get(verdict):
            lines.append(f"| {verdict} | {counter[verdict]} |")
    lines.append(f"| 合计 | {len(rows)} |")
    lines += ["", "需人工核验的条目：" + "、".join(
        m.group(1) for m in rows if m.group(3).strip() == "需人工核验") + "。"]
    return "\n".join(lines) + "\n"


def coverage_table() -> str:
    lines = ["# 覆盖清单", "",
             "> 由 `scripts/paper_tables.py` 从 `runtime/coverage/coverage-latest.json` 生成。"
             "权威来源是库中实际材料；没有材料的子域不列（NFR-14）。", ""]
    if not COVERAGE.is_file():
        return "\n".join(lines + ["（还没有覆盖数据；先运行 `scripts/coverage_list.py`。）"]) + "\n"
    data = json.loads(COVERAGE.read_text(encoding="utf-8"))
    lines.append(f"- 活动知识代：`{data.get('active_release_id') or '（无）'}`")
    if data.get("unlabeled_nodes"):
        lines.append(f"- 无子域标注的节点：{data['unlabeled_nodes']}（未计入任何子域）")
    lines += ["", "| 运检子域 | 知识单元 | 图谱节点 |", "| --- | --- | --- |"]
    for entry in data.get("subdomains") or []:
        lines.append(f"| {entry['subdomain']} | {entry['chunks']} | {entry['nodes']} |")
    if not data.get("subdomains"):
        lines.append("| （当前没有已发布材料） | 0 | 0 |")
    return "\n".join(lines) + "\n"


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, default=OUTPUT)
    args = parser.parse_args()
    args.output.mkdir(parents=True, exist_ok=True)

    tables = {
        "实验记录汇总.md": experiment_table(load_records()),
        "验收统计.md": acceptance_table(),
        "覆盖清单.md": coverage_table(),
    }
    for name, content in tables.items():
        (args.output / name).write_text(content, encoding="utf-8")
        print(f"wrote {args.output / name}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
