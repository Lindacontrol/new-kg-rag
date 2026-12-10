"""P10：对外表述口径核对（NFR-14 出口判据）。

系统对外只能声明**实际有材料**的子域，不能声称覆盖电力运检各领域。
本测试扫描对外文档里的越界表述，防止「写论文时顺手写大」。
"""

from __future__ import annotations

from pathlib import Path
import re

import pytest

ROOT = Path(__file__).resolve().parents[2]

PUBLIC_DOCS = (
    ROOT / "README.md",
    ROOT / "规划" / "覆盖清单.md",
    ROOT / "验收" / "演示脚本.md",
    ROOT / "论文" / "实验章节提纲.md",
)

#: 禁止出现的整体性断言（不区分「做到」「已覆盖」等动词变体）。
FORBIDDEN = (
    re.compile(r"覆盖(了)?电力运检各领域"),
    re.compile(r"覆盖(了)?电力全领域"),
    re.compile(r"适用于(所有|全部)(运检|电力)"),
    re.compile(r"(全领域|各领域)覆盖"),
)

#: 出现这些否定/限定上下文时允许（例如「不写覆盖电力运检各领域」）。
ALLOWED_CONTEXT = re.compile(r"不(能|得|应|要|写|声称|宣称|表述)|避免|禁止|而不是")


@pytest.mark.parametrize("path", PUBLIC_DOCS, ids=lambda p: p.name)
def test_no_overbroad_coverage_claim(path):
    if not path.is_file():
        pytest.skip(f"{path.name} 尚未生成")
    for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
        for pattern in FORBIDDEN:
            match = pattern.search(line)
            if match and not ALLOWED_CONTEXT.search(line):
                pytest.fail(f"{path.name}:{number} 出现越界表述：{line.strip()}")


def test_coverage_list_only_declares_material_backed_subdomains():
    path = ROOT / "规划" / "覆盖清单.md"
    text = path.read_text(encoding="utf-8")
    # 没有材料的子域必须标为无材料/不承诺，而不能出现在「有材料」的行里。
    for line in text.splitlines():
        if "变电一次" in line or "配电" in line:
            if line.startswith("|") and "有材料" in line:
                assert "无材料" in line or "不承诺" in line, line
