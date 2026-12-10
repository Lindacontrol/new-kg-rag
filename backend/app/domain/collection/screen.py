"""候选筛选与事件归并。

对应 FR-COL-06。**这是最容易做错的一环**，旧项目在这上面栽过：
把「一份通报含多个独立事件」当成一个事件，指标就虚高了。

筛选口径

材料类型（五类）

``independent_report``
    独立技术报告——完整描述一次事件，可作为独立事件来源。
``attached_report``
    裁定/决定内附的报告——本身是独立报告，但归属某个裁定流程。
``notice_summary``
    通报摘要——含事件要点，但通常不足以支撑独立事件。
``background``
    背景资料（年报、复盘、统计）——**不能**当作事件来源。
``reprint_or_version``
    转载或同一事件的不同报告版本——归并到既有事件，不新增。

事件归并

以「**发生日期 + 线路身份 + 事故过程**」三者归并同一事件的不同版本、附件与转载。
**汇总通报可能包含多个独立事件，必须拆分**——这是硬要求，不能含糊。

本模块**不做**的事：不判断专业正确性、不调用模型、不写图谱、不写评测集。
筛选结果只是**人工准入依据**。
"""

from __future__ import annotations

from dataclasses import dataclass, field
import re

MATERIAL_CLASSES = (
    "independent_report",
    "attached_report",
    "notice_summary",
    "background",
    "reprint_or_version",
)

# 材料类型 → 所属分类。注册表里的 material_type 落到哪一类。
MATERIAL_TYPE_TO_CLASS = {
    "fault_report_candidate": "independent_report",
    "accident_investigation": "attached_report",
    "safety_notice": "notice_summary",
    "procedure": "background",
    "background": "background",
    "vendor_bulletin": "background",
    "series_material": "notice_summary",
    # 转载/版本材料：归并到既有事件，不新增事件。
    # 原先这个键**不存在**，于是 ``classify_material`` 把它落到
    # ``background``，「应归并而非新增」的规则成了死条款。
    "reprint_or_version": "reprint_or_version",
}

# 「这份材料能不能作为独立事件来源」
ELIGIBLE_FOR_EVENT = {"independent_report", "attached_report"}

DATE_PATTERN = re.compile(r"(20\d{2})\s*[-/年.]\s*(\d{1,2})\s*[-/月.]\s*(\d{1,2})")
LINE_HINT = re.compile(r"[0-9]{2,3}\s*kV[^\s，,。；;]{0,12}线")
PROCESS_HINT = re.compile(
    r"跳闸|故障|停运|倒杆|倒塔|覆冰|雷击|外力破坏|鸟害|污闪|舞动|短路|闪络|重合闸",
)

#: 事故过程的**归并词**。
#:
#: 原始正则匹配到的是「跳闸」「故障」「重合闸」这样**并列的词**，
#: 而同一场事故在不同报告里的措辞不一样：
#: 「…跳闸，重合闸成功」与「…故障跳闸」讲的是同一件事，
#: 前者取到 ``跳闸|重合闸``，后者取到 ``故障|跳闸``——
#: 归并键不同，同一个事件被**拆成两组**，事件数就虚高了。
#:
#: 所以归并时要先把过程词**归一化**：把描述性同义词收敛到同一个词，
#: 再排序去重，得到一个与措辞无关的规范形式。
PROCESS_CANONICAL: dict[str, str] = {
    "跳闸": "跳闸",
    "故障": "跳闸",
    "重合闸": "重合闸",
    "停运": "停运",
    "倒杆": "倒杆",
    "倒塔": "倒杆",
    "覆冰": "覆冰",
    "雷击": "雷击",
    "外力破坏": "外力破坏",
    "鸟害": "鸟害",
    "污闪": "污闪",
    "舞动": "舞动",
    "短路": "短路",
    "闪络": "闪络",
}

#: **结果性**过程词：它们描述的是事件的**后果或处置结果**，
#: 不是事件本身的类型。
#:
#: 「跳闸，重合闸成功」与「跳闸，重合闸未成功」讲的是**同一场跳闸**，
#: 差别在处置结果，不在事件。所以只要材料里有**事件类型词**，
#: 结果性词就不参与归并键——否则同一场事件会因为处置结果的措辞
#: 不同而被拆成两组，事件数虚高。
#:
#: 只有当材料里**只有**结果性词时（没有事件类型词），才用它兜底。
PROCESS_OUTCOME_TERMS = frozenset({"重合闸", "停运"})


@dataclass
class EventKey:
    """事件归并键。三个维度都参与，避免把不同事件误并成一个。

    **维度缺失时不可合并**（见 :meth:`merge_key`）：三个维度里少了一个，
    这份材料就**不足以自证是哪一场事件**——把它并进任何一组都是猜。
    """

    event_date: str
    line_identity: str
    process: str

    def as_dict(self) -> dict:
        return {
            "event_date": self.event_date,
            "line_identity": self.line_identity,
            "process": self.process,
        }

    @property
    def is_complete(self) -> bool:
        """三个维度是否齐全。"""

        return bool(self.event_date and self.line_identity and self.process)

    def merge_key(self) -> str:
        """归并键。

        **缺维度就不给归并键**，返回空串——调用方据此把材料放进
        「待人工确认」队列，而不是硬凑一个键。

        缺维度时硬凑会发生两类错误：
        - 「2026年4月20日 电网一次跳闸」与「2026年4月20日 电网二次跳闸」
          取不到线路身份，日期与过程词又相近，会被**并成同一个事件**；
        - 反过来，同一场事故的两种写法（「跳闸，重合闸成功」与
          「故障跳闸」）在过程维度上取到不同的词序与集合，
          会被**拆成两个事件**——事件数虚高，正是这模块最要防的事。

        所以：**维度齐全才合并，缺一个就交人工**。
        """

        if not self.is_complete:
            return ""
        return "|".join([self.event_date, self.line_identity, self.process])


@dataclass
class ScreenedCandidate:
    """一条筛选结论。"""

    url: str
    source_id: str
    material_class: str
    event_key: EventKey | None
    event_key_source: str = "none"
    eligible_for_event: bool = False
    contains_multiple_events: bool = False
    notes: list[str] = field(default_factory=list)

    def as_dict(self) -> dict:
        return {
            "url": self.url,
            "source_id": self.source_id,
            "material_class": self.material_class,
            "event_key": self.event_key.as_dict() if self.event_key else None,
            "event_key_source": self.event_key_source,
            "eligible_for_event": self.eligible_for_event,
            "contains_multiple_events": self.contains_multiple_events,
            "notes": self.notes,
        }


def classify_material(material_type: str) -> str:
    return MATERIAL_TYPE_TO_CLASS.get(material_type, "background")


def _normalize_date(match: re.Match) -> str | None:
    """把一个日期匹配解析成 ``YYYY-MM-DD``；不合法则返回 ``None``。

    「2026年4月20日」与「2026-04-20」在这里收敛成同一个字符串。
    """

    year, month, day = match.groups()
    try:
        month_int = int(month)
        day_int = int(day)
    except ValueError:
        return None
    if not 1 <= month_int <= 12 or not 1 <= day_int <= 31:
        return None
    return f"{year}-{month_int:02d}-{day_int:02d}"


def extract_event_date(text: str) -> str | None:
    """从正文里取发生日期。取不到就返回 ``None``——**不猜**。"""

    match = DATE_PATTERN.search(text or "")
    if not match:
        return None
    return _normalize_date(match)


def extract_line_identity(text: str) -> str:
    """取线路身份。取不到留空字符串——空键会降低归并精度但不产生错误合并。"""

    match = LINE_HINT.search(text or "")
    if not match:
        return ""
    return re.sub(r"\s+", "", match.group(0))


def extract_process(text: str) -> str:
    """取事故过程关键词，作为归并的一个维度。

    **归一化到规范形式**：先把措辞不同的同义词收敛（故障→跳闸、
    倒塔→倒杆），再排序去重。

    **结果性词不参与归并**：只要材料里有**事件类型词**
    （跳闸、覆冰、雷击……），「重合闸」「停运」这类**处置结果**
    就不进归并键——「跳闸，重合闸成功」与「跳闸，重合闸未成功」
    是同一场跳闸，处置结果不同不该拆成两个事件。
    只有材料里**只有**结果性词时，才拿它兜底。
    """

    found: set[str] = set()
    for match in PROCESS_HINT.finditer(text or ""):
        found.add(PROCESS_CANONICAL.get(match.group(0), match.group(0)))

    primary = found - PROCESS_OUTCOME_TERMS
    if primary:
        found = primary
    # 排序保证「同一组词的不同排列」得到同一个键。
    return "|".join(sorted(found)[:3])


def detect_multiple_events(text: str) -> bool:
    """判断一份材料是否**含多个独立事件**。

    判据：出现多个**不同日期**，且各自伴随故障类描述。
    这只是**提示**，最终拆分要人工确认——但宁可疑，不可漏。

    **日期按解析后的值比较**，不是按原文串比较：同一份文档里
    「2026年4月20日」与「2026-04-20」是**同一天**，
    按原文串比较会数成两个日期，于是一份讲单场事故的材料
    被判成「可能含多个事件」，白白多进人工拆分队列。
    """

    dates = {
        normalized
        for normalized in (
            _normalize_date(match) for match in DATE_PATTERN.finditer(text or "")
        )
        if normalized
    }
    fault_count = len(PROCESS_HINT.findall(text or ""))
    return len(dates) >= 2 and fault_count >= 2


def screen_candidate(
    url: str,
    source_id: str,
    material_type: str,
    text: str,
) -> ScreenedCandidate:
    """对一份已下载材料做筛选。"""

    material_class = classify_material(material_type)
    notes: list[str] = []

    event_date = extract_event_date(text)
    line_identity = extract_line_identity(text)
    process = extract_process(text)

    if event_date:
        event_key_source = "text"
    else:
        event_key_source = "none"
        notes.append("未能从正文提取发生日期；归并需人工确认")

    key = None
    if event_date or line_identity or process:
        key = EventKey(
            event_date=event_date or "",
            line_identity=line_identity,
            process=process,
        )
        if not key.is_complete:
            missing = [
                name
                for name, value in (
                    ("发生日期", key.event_date),
                    ("线路身份", key.line_identity),
                    ("事故过程", key.process),
                )
                if not value
            ]
            notes.append(
                f"归并维度不全（缺{'、'.join(missing)}），不做自动归并，须人工确认归属"
            )

    multiple = detect_multiple_events(text)
    if multiple:
        notes.append("正文出现多个日期与多处故障描述，可能含多个独立事件，须人工拆分")

    eligible = material_class in ELIGIBLE_FOR_EVENT
    if not eligible and material_class == "background":
        notes.append("背景资料不可作为独立事件来源")
    if material_class == "reprint_or_version":
        notes.append("转载或版本材料应归并到既有事件，不新增事件")

    return ScreenedCandidate(
        url=url,
        source_id=source_id,
        material_class=material_class,
        event_key=key,
        event_key_source=event_key_source,
        eligible_for_event=eligible,
        contains_multiple_events=multiple,
        notes=notes,
    )


def group_by_event(screened: list[ScreenedCandidate]) -> dict[str, list[ScreenedCandidate]]:
    """按归并键把候选分组。同一组 = 同一事件的不同版本/转载/附件。

    **维度不全的材料不参与自动归并**——它们各自单独成组，
    键前缀是 ``incomplete::``，表示「待人工确认归属」。
    这比硬凑一个键安全：宁可不并，不可错并。
    """

    groups: dict[str, list[ScreenedCandidate]] = {}
    for item in screened:
        if item.event_key is None:
            key = f"unresolved::{item.url}"
        else:
            merge_key = item.event_key.merge_key()
            if not merge_key:
                # 维度不全 → **不做自动归并**。
                # 关键是要**逐条分开**：两份都缺线路身份的材料
                # （哪怕日期与过程词都一样）可能是两场不同的事件，
                # 把它们放进同一组就是「错并」。
                # 所以这里带上 URL，保证一条一份。
                key = f"incomplete::{item.event_key.event_date or '-'}|" \
                      f"{_incomplete_signature(item)}|{item.url}"
            else:
                key = merge_key
        groups.setdefault(key, []).append(item)
    return groups


def _incomplete_signature(item: ScreenedCandidate) -> str:
    """维度不全时的一个可读标记，说明缺了什么。"""

    assert item.event_key is not None
    missing = [
        name
        for name, value in (
            ("event_date", item.event_key.event_date),
            ("line_identity", item.event_key.line_identity),
            ("process", item.event_key.process),
        )
        if not value
    ]
    return "|".join(missing) or "unknown"
