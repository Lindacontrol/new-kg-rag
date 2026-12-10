"""P10：验收记录完整性校验。

`验收/验收记录.md` 必须覆盖 AT-01 ~ AT-50 全部 50 条，每条有结论与证据，
结论只能是「通过 / 部分 / 需人工核验 / 未测」。防止记录漏项或格式漂移。
"""

from __future__ import annotations

from pathlib import Path
import re

import pytest

ROOT = Path(__file__).resolve().parents[2]
RECORD = ROOT / "验收" / "验收记录.md"
SPEC = ROOT / "规划" / "系统需求规格说明书.md"

VERDICTS = {"通过", "部分", "需人工核验", "未测"}
ROW = re.compile(r"^\|\s*(AT-\d{2})\s*\|([^|]*)\|([^|]*)\|([^|]*)\|$")


def _rows(text: str) -> dict[str, tuple[str, str, str]]:
    rows: dict[str, tuple[str, str, str]] = {}
    for line in text.splitlines():
        match = ROW.match(line.strip())
        if match:
            rows[match.group(1)] = (match.group(2).strip(), match.group(3).strip(),
                                   match.group(4).strip())
    return rows


@pytest.fixture(scope="module")
def record() -> dict[str, tuple[str, str, str]]:
    assert RECORD.is_file(), f"缺少验收记录：{RECORD}"
    return _rows(RECORD.read_text(encoding="utf-8"))


def _spec_ids() -> set[str]:
    text = SPEC.read_text(encoding="utf-8")
    return set(re.findall(r"^\|\s*(AT-\d{2})\s*\|", text, re.M))


def test_spec_defines_fifty_cases():
    assert len(_spec_ids()) == 50


def test_record_covers_every_case_exactly_once(record):
    assert set(record) == _spec_ids()
    text = RECORD.read_text(encoding="utf-8")
    for case_id in record:
        assert text.count(f"| {case_id} |") == 1, case_id


def test_every_case_has_a_verdict_and_evidence(record):
    for case_id, (requirement, verdict, evidence) in record.items():
        assert verdict in VERDICTS, f"{case_id} 结论不合法：{verdict}"
        assert evidence and evidence != "无", f"{case_id} 缺少证据"
        assert requirement, f"{case_id} 缺少需求编号"


def test_requirement_ids_come_from_the_spec(record):
    text = SPEC.read_text(encoding="utf-8")
    for case_id, (requirement, _, _) in record.items():
        first = re.split(r"[、,，]", requirement)[0].strip()
        assert first in text, f"{case_id} 引用了需求书里不存在的编号：{first}"


def test_manual_verification_cases_are_not_claimed_as_passed(record):
    """需求书点名要人工核验的条目，不能写成「通过」。"""

    manual = {"AT-10", "AT-11", "AT-27", "AT-37", "AT-41", "AT-43", "AT-49"}
    for case_id in manual:
        verdict, evidence = record[case_id][1], record[case_id][2]
        if verdict == "通过":
            # 只有记录了人工演示（含日期与观察结果）才允许写「通过」。
            assert "人工演示" in evidence, case_id
        else:
            assert verdict in {"需人工核验", "部分"}, case_id
