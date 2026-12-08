"""P0 基线统一执行器。

一次性跑完 P0 阶段的三个基线并**留下执行记录**（JSON），作为阶段出口判据的证据：

1. **种子抽取回归**：13 份内部报告的整理稿哈希 / 规范化哈希 / 页数 / 字符数；
2. **问答回归**：312 题基线的可执行性 + 无命中兜底契约；
3. **采集配置校验**：来源注册表与种子清单的静态一致性。

用法（在仓库根目录执行）：

    py -3.12 scripts/run_baselines.py
    py -3.12 scripts/run_baselines.py --output runtime/baselines/p0-2026-12-08.json

退出码：0 表示全部通过；1 表示存在失败项。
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

from app.domain.acquisition_config import validate_acquisition_config  # noqa: E402
from app.domain.corpus import (  # noqa: E402
    NORMALIZATION_ID,
    seed_baseline_report,
)
from app.domain.qa_baseline import validate_dataset  # noqa: E402
from app.domain.qa_regression import run_qa_regression  # noqa: E402


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--output",
        type=Path,
        default=ROOT / "runtime" / "baselines" / "p0-latest.json",
        help="执行记录输出路径",
    )
    args = parser.parse_args()

    started = datetime.now(timezone.utc)
    record: dict[str, object] = {
        "started_at": started.isoformat(),
        "project_root": str(ROOT),
    }

    # 1) 种子抽取回归
    corpus = seed_baseline_report(ROOT)
    record["seed_extraction"] = {
        "normalization": NORMALIZATION_ID,
        "documents": corpus["documents"],
        "pages": corpus["pages"],
        "passed": corpus["passed"],
        "failed": corpus["failed"],
        "ok": not corpus["failed"],
    }

    # 2) 问答回归
    dataset = validate_dataset(ROOT)
    run = run_qa_regression(ROOT)
    record["qa_regression"] = {
        "dataset": dataset,
        "run": run.as_dict(),
        "ok": dataset["ok"] and run.ok,
    }

    # 3) 采集配置校验
    acquisition = validate_acquisition_config(ROOT)
    record["acquisition_config"] = acquisition.as_dict()

    record["ok"] = all(
        bool(record[key]["ok"]) for key in ("seed_extraction", "qa_regression", "acquisition_config")
    )
    record["finished_at"] = datetime.now(timezone.utc).isoformat()

    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(
        json.dumps(record, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )

    # 控制台摘要
    print(f"种子抽取回归：{corpus['passed']}/{corpus['documents']} 通过"
          f"（规范化 {NORMALIZATION_ID}）")
    print(
        f"问答回归：{dataset['examples']} 题 | 通过 {run.passed} | "
        f"待发布后复测 {run.abstain_pending} | 应答未答 {run.answer_missed}"
    )
    print(
        f"采集配置：{acquisition.directories} 个来源 / {acquisition.seeds} 个种子，"
        f"问题 {len(acquisition.problems)} 条"
    )
    print(f"总体：{'PASS' if record['ok'] else 'FAIL'}")
    print(f"执行记录：{args.output}")

    return 0 if record["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
