"""Structured document extraction with explicit uncertainty and provider failures."""
from __future__ import annotations

import json
import re
from dataclasses import dataclass
from typing import Any, Callable


class ExtractionError(ValueError):
    pass


def _strict_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ExtractionError(f"duplicate JSON key: {key}")
        result[key] = value
    return result


def parse_structured_json(value: Any) -> dict:
    """Accept a JSON object or a provider response containing one; reject loose prose."""
    if isinstance(value, dict):
        if "content" in value and len(value) <= 2 and isinstance(value["content"], str):
            value = value["content"]
        else:
            return value
    if not isinstance(value, str):
        raise ExtractionError("provider must return a JSON object")
    text = value.strip()
    if text.startswith("```"):
        text = re.sub(r"^```(?:json)?\s*|\s*```$", "", text, flags=re.I)
    try:
        parsed = json.loads(text, object_pairs_hook=_strict_object,
                            parse_constant=lambda x: (_ for _ in ()).throw(ExtractionError(f"invalid number: {x}")))
    except (json.JSONDecodeError, TypeError) as exc:
        raise ExtractionError("provider response is not valid structured JSON") from exc
    if not isinstance(parsed, dict):
        raise ExtractionError("provider response must be a JSON object")
    return parsed


def _quality(candidate: dict) -> list[dict]:
    marks = []
    for i, item in enumerate(candidate.get("facts", [])):
        if not isinstance(item, dict):
            marks.append({"index": i, "mark": "unknown", "reason": "fact must be an object"})
            continue
        absent = [key for key in ("subject", "predicate", "value") if key not in item or item[key] is None or item[key] == ""]
        if absent:
            marks.append({"index": i, "mark": "missing", "fields": absent})
        state = item.get("fact_state")
        if state not in {"present", "absent", "unknown", "conflict", "not_observed"}:
            marks.append({"index": i, "mark": "unknown", "reason": "invalid fact_state"})
        if state == "conflict" or isinstance(item.get("alternatives"), list) and len(set(map(str, item["alternatives"]))) > 1:
            marks.append({"index": i, "mark": "conflict", "alternatives": item.get("alternatives", [])})
    events = candidate.get("events", [])
    for i, event in enumerate(events):
        if isinstance(event, dict) and event.get("same_event_as"):
            marks.append({"index": i, "mark": "same_event_merge_hint", "same_event_as": event["same_event_as"]})
    return marks


@dataclass(frozen=True)
class ExtractionResult:
    candidate: dict
    quality_marks: tuple[dict, ...]


BASE_PROMPT = (
    "Extract only facts supported by this source. Return one JSON object with keys "
    "events, assets, facts, relations, chunks. Preserve missing values as null, label uncertain "
    "facts unknown/conflict and include alternatives. Never infer absent facts.\n"
    "Use exactly these field names: events use event_id, asset_id, event_kind, event_date; "
    "assets use asset_id, asset_class, name; facts use event_id, predicate, value, unit, "
    "fact_state (one of present/absent/unknown/conflict/not_observed), certainty "
    "(asserted/tentative/unresolved), alternatives; relations use relation_type, from, to; "
    "chunks use event_id, content, unit_kind. Values must come from the allowed vocabularies "
    "below; if a value is not in them, use null and mark the fact unknown.\n"
    "facts.predicate must be one of the registered feature_code values; when a fact does not "
    "map to one, omit it rather than inventing a predicate. A fact whose feature_code belongs "
    "to a non-observation node type (for example TestRecord or Defect) must not go into facts; "
    "put it into the array named after that node type instead, with the same field names.\n"
)


DOMAIN_PACKS = {
    "transmission": (
        "领域包[输电]: 每份报告只抽取一个主故障事件与一条主线路;前期故障/其他回路/历史比较只作背景不得挂到主事件。"
        "跳闸时间、保护动作、重合闸结果、故障相别/测距须逐项核对原文;同一句并列多部件同现象时每个对象各建观测节点并保留相别与部件名。"
        "杆塔号、导线型号、地线、绝缘子串、金具须按原文,缺失填 null 不得推断。关系端点须与节点属性引用一致,事件/杆塔/设备指向所属线路的关系不得遗漏。"
    ),
    "substation_primary": (
        "领域包[变电一次]: 区分一次设备(变压器/断路器/隔离开关/互感器/避雷器)与二次回路;试验值须保留单位与判据出处,未给判据不得下结论。"
        "缺陷部位、相别、油位/温升/局放等数值不得换算或补全;操作票与保护定值变更须区分已执行与拟执行。"
    ),
    "substation_secondary": (
        "领域包[变电二次]: 区分保护装置、回路与信号;动作时序、定值、压板状态须按原文时刻排序,不得把后台告警当保护动作结论。"
        "录波文件编号、通道与采样时刻须原样保留;无录波时不得编造故障电流/电压波形。"
    ),
    "distribution": (
        "领域包[配电]: 台区、分支线、配变容量与负荷须区分额定与实际;停电范围以开关/熔断器分段为界,不得把全线停电扩大到台区。"
        "用户侧故障与电网侧故障须分开归因,无证据时标 unknown。"
    ),
}


class DocumentExtractor:
    def __init__(self, provider=None, schema_hint: str = "", subdomain: str = ""):
        self.provider = provider
        self.schema_hint = schema_hint
        self.subdomain = subdomain

    def extract(self, parsed_document) -> ExtractionResult:
        if self.provider is None:
            from app.core.config import get_settings
            from app.services.qa.providers import TextProvider
            if not get_settings().llm_configured:
                raise ExtractionError("text extraction provider is not configured")
            self.provider = TextProvider()
        subdomain = self.subdomain or getattr(parsed_document, "subdomain", "") or ""
        pack = DOMAIN_PACKS.get(str(subdomain).strip())
        prompt = BASE_PROMPT + (self.schema_hint + "\n" if self.schema_hint else "") + ((pack + "\n") if pack else "") + "\n" + parsed_document.cleaned_text
        messages = [{"role": "user", "content": prompt}]
        # 抽取用确定性参数（旧项目口径）：低温 + JSON 对象模式，避免自由发挥与散文输出。
        _gen = {"temperature": 0.1, "max_tokens": 16000, "response_format": {"type": "json_object"}}
        if hasattr(self.provider, "generate"):
            try:
                raw = self.provider.generate(messages, **_gen)
            except TypeError:
                raw = self.provider.generate(messages)
        else:
            raw = self.provider(prompt)
        candidate = parse_structured_json(raw)
        for key in ("events", "assets", "facts", "relations", "chunks"):
            candidate.setdefault(key, [])
            if not isinstance(candidate[key], list):
                # 模型偶尔把数组写成对象/字符串：带着具体错误重试一次；
                # 仍不合规则失败（不猜测、不强转）。
                problem = f"{key} must be an array (got {type(candidate[key]).__name__})"
                messages.append({"role": "assistant", "content": json.dumps(candidate, ensure_ascii=False)[:6000]})
                messages.append({"role": "user", "content": f"上一条输出不合规：{problem}。请重新输出完整 JSON 对象，五个数组字段必须是数组。"})
                if hasattr(self.provider, "generate"):
                    try:
                        raw = self.provider.generate(messages, **_gen)
                    except TypeError:
                        raw = self.provider.generate(messages)
                else:
                    raw = self.provider(prompt)
                candidate = parse_structured_json(raw)
                for again in ("events", "assets", "facts", "relations", "chunks"):
                    candidate.setdefault(again, [])
                    if not isinstance(candidate[again], list):
                        raise ExtractionError(f"{again} must be an array (after retry)")
        candidate["quality_marks"] = _quality(candidate)
        candidate["source"] = {"storage_id": parsed_document.storage_id,
                                "document_kind": parsed_document.document_kind,
                                "subdomain": parsed_document.subdomain,
                                "sha256": parsed_document.sha256}
        return ExtractionResult(candidate, tuple(candidate["quality_marks"]))


__all__ = ["DocumentExtractor", "ExtractionError", "ExtractionResult", "parse_structured_json"]
