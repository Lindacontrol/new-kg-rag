"""确定性规范化：时间与资产身份（不猜事实、冲突留痕）。

- normalize_datetime: 带时区 ISO → Asia/Shanghai 本地钟表时间；无时区保留原钟表时间
  并标注「时区未明确」；日期保持 YYYY-MM-DD；无法解析原样返回并标 unparsed。
- normalize_asset_id: 全角→半角、去空白、统一连字符、# 前缀杆塔号规范；不合并不同实体。
"""
from __future__ import annotations
import re, unicodedata
from datetime import datetime, timezone
from datetime import timedelta
try:
    from zoneinfo import ZoneInfo
    SHANGHAI = ZoneInfo("Asia/Shanghai")
except Exception:  # Windows 无 tzdata 时回退固定 +08（中国标准时无夏令时）
    from datetime import timezone as _tz
    SHANGHAI = _tz(timedelta(hours=8))

def normalize_identifier(value):
    if not isinstance(value, str):
        return value
    s = unicodedata.normalize("NFKC", value).strip()
    s = re.sub(r"\s+", "", s)
    s = s.replace("－", "-").replace("—", "-").replace("–", "-")
    s = re.sub(r"#+0*(\d+)$", r"#\1", s)  # #018 -> #18 (塔号前导零)
    s = re.sub(r"0+(\d+)号塔", r"\1号塔", s)
    return s

def strip_offset_to_wall(value):
    """把带偏移的 ISO 时刻剥为钟表时刻（不猜时区），无法解析时原样返回。"""
    if not isinstance(value, str):
        return value, []
    text = value.strip()
    iso = text.replace("Z", "+00:00")
    try:
        dt = datetime.fromisoformat(iso)
    except ValueError:
        return value, [{"mark": "unparsed_datetime", "value": text}]
    if dt.tzinfo is None:
        return dt.strftime("%Y-%m-%dT%H:%M:%S"), [{"mark": "timezone_unspecified", "value": text}]
    return dt.replace(tzinfo=None).strftime("%Y-%m-%dT%H:%M:%S"), [{"mark": "offset_stripped_unverified", "value": text}]


def normalize_datetime(value):
    """return (normalized_str_or_original, marks:list)"""
    if not isinstance(value, str) or not value.strip():
        return value, []
    text = value.strip()
    # pure date
    if re.fullmatch(r"\d{4}-\d{2}-\d{2}", text):
        return text, []
    iso = text.replace("Z", "+00:00")
    try:
        dt = datetime.fromisoformat(iso)
    except ValueError:
        # try common patterns
        for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M", "%Y/%m/%d %H:%M:%S", "%Y/%m/%d"):
            try:
                dt = datetime.strptime(text, fmt); break
            except ValueError:
                continue
        else:
            return text, [{"mark": "unparsed_datetime", "value": text}]
        return dt.strftime("%Y-%m-%d"), [{"mark": "datetime_date_only", "value": text}]
    if dt.tzinfo is None:
        return dt.strftime("%Y-%m-%dT%H:%M:%S"), [{"mark": "timezone_unspecified", "value": text}]
    local = dt.astimezone(SHANGHAI)
    return local.strftime("%Y-%m-%dT%H:%M:%S"), []
