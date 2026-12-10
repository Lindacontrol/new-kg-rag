"""P9 实验台命令行：快照 → 事件划分 → 泄漏自检 → 对照实验。

用法（在仓库根目录执行）：

    py -3.12 scripts/run_experiments.py
    py -3.12 scripts/run_experiments.py --holdout kb-r05 kb-r06
    py -3.12 scripts/run_experiments.py --output runtime/experiments/p9-latest.json

不带 ``--holdout`` 时，留出事件取自数据集里 ``development_exposed=false``
的事件组；当前数据集全部暴露，因此 unseen 分区为空并给出提示。

退出码：0 表示泄漏自检通过；1 表示存在泄漏或输入不合法。
"""

from __future__ import annotations

import argparse
from datetime import datetime, timezone
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
for extra in (ROOT / "backend",):
    if str(extra) not in sys.path:
        sys.path.insert(0, str(extra))

from app.domain.experiment import (  # noqa: E402
    ExperimentError,
    build_snapshot,
    leak_check,
    run_experiments,
    split_events,
)
from app.domain.qa_baseline import load_dataset  # noqa: E402


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--holdout", nargs="*", default=[],
                        help="留出的未见事件组 ID（覆盖数据集中的暴露标记）")
    parser.add_argument("--seed", type=int, default=0, help="随机种子")
    parser.add_argument("--output", type=Path,
                        default=ROOT / "runtime" / "experiments" / "p9-latest.json",
                        help="执行记录输出路径")
    args = parser.parse_args()

    try:
        snapshot = build_snapshot(ROOT, seed=args.seed,
                                  model={"provider": "none", "note": "离线基线，不调用模型"})
        dataset = load_dataset(ROOT)
        split = split_events(dataset, holdout_groups=args.holdout, snapshot=snapshot)
        leaks = leak_check(dataset, holdout_groups=split["holdout_event_groups"],
                           snapshot_files=snapshot["files"].keys())
        experiments = run_experiments(ROOT, snapshot=snapshot)
    except ExperimentError as exc:
        print(f"实验输入不合法：{exc}", file=sys.stderr)
        return 1

    record = {
        "started_at": datetime.now(timezone.utc).isoformat(),
        "snapshot": snapshot,
        "split": split,
        "leak_check": leaks,
        "experiments": experiments,
        "ok": leaks["ok"],
    }
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(record, ensure_ascii=False, indent=2), encoding="utf-8")

    print(f"快照摘要：{snapshot['snapshot_digest']}")
    print(f"库内问答：{split['partitions']['in_db']['count']} 题；"
          f"未见事件：{split['partitions']['unseen']['count']} 题")
    print(f"泄漏自检：{'通过' if leaks['ok'] else '发现 ' + str(len(leaks['findings'])) + ' 项'}")
    print(f"记录已写入：{args.output}")
    return 0 if leaks["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
