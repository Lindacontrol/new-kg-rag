"""P4-C: 审核后的抽取候选 → 可校验的知识代内容包（KnowledgeBundle）。

这是文档发布流程里「候选 → bundle」的唯一适配器。它遵守三条硬规则：

1. **只搬运候选里已有的知识**：不补造节点、关系或取值；
2. **fail-closed**：缺字段、取值冲突、引用无法解析、事实状态自相矛盾，
   一律抛 :class:`CandidateBundleError`，由审核人修正候选后重试；
3. **只推导结构边**：由显式外键（``event_id`` / ``asset_id``）决定的
   包含关系（如 ``HAS_OBSERVATION``）可以被推导，因为它是外键的
   直接含义，不是新的领域事实。

节点/关系/文本单元的标识符都由**业务键**的哈希生成，
同一实体跨知识代保持同一个 ``node_id``（``entity_registry`` 的身份锚点依赖这一点）。

本模块不发网络请求、不碰数据库、不发布任何东西。
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass, field
from typing import Any, Iterable, Mapping

from app.domain.knowledge_bundle import (
    ChunkRecord,
    KnowledgeBundle,
    KnowledgeBundleError,
    NodeRecord,
    RelationRecord,
    UNIT_KINDS,
    build_bundle,
    canonical_json,
)
from app.domain.schema_runtime import SchemaRuntime, valid_scalar


class CandidateBundleError(KnowledgeBundleError):
    """候选内容不足以生成一个可发布的知识代。"""


#: 抽取候选里不属于节点属性的控制字段。
CONTROL_KEYS = frozenset(
    {
        "same_event_as",
        "statement_kind",
        "availability_basis",
        "review_status",
        "available_stage",
        "available_step",
        "confidence",
    }
)

#: 观测类节点（带 feature_code）。
OBSERVATION_TYPES = ("Observation", "Environment")

#: 文档种类 → 默认来源种类。
SOURCE_KIND_BY_DOCUMENT_KIND = {
    "report": "internal_case",
    "public_case": "public_case",
    "procedure": "procedure",
    "vendor": "vendor",
}

#: 节点类型 → (外键字段, 外键指向的节点类型, 结构关系类型)。
#: 只在两端都存在时生成边，绝不凭空造节点。
STRUCTURAL_EDGES = {
    "Observation": ("event_id", "Event", "HAS_OBSERVATION"),
    "Environment": ("event_id", "Event", "HAS_ENVIRONMENT"),
    "Defect": ("asset_id", "Asset", "HAS_DEFECT"),
    "TestRecord": ("asset_id", "Asset", "HAS_TEST"),
    "InspectionRecord": ("asset_id", "Asset", "HAS_INSPECTION"),
    "MaintenanceAction": ("asset_id", "Asset", "HAD_MAINTENANCE"),
}

#: 事件自身的 asset_id 指向设备。
EVENT_ASSET_RELATION = "INVOLVES_ASSET"


def _digest(value: Any) -> str:
    return hashlib.sha256(
        canonical_json(value).encode("utf-8")
    ).hexdigest()


def _normalize_unit(unit: str, expected: str) -> str:
    """把单位的常见写法映射到 schema 的写法（只做同义改写，不做换算）。"""

    candidate = unit.strip().replace("℃", "°C").replace("℉", "°F")
    candidate = candidate.replace("°", "deg")
    candidate = candidate.replace(" ", "")
    if candidate.lower() == expected.lower():
        return expected
    return candidate


def _nonempty(value: Any) -> bool:
    return value is not None and value != "" and value != [] and value != {}


def _merge_into(
    target: dict[str, Any],
    item: Mapping[str, Any],
    label: str,
    *,
    skip: Iterable[str] = (),
) -> None:
    """把一条候选的属性并入已有属性，**冲突即失败**（不擅自择一）。"""

    skipped = set(skip)
    for key, value in item.items():
        if key in skipped:
            continue
        if isinstance(target.get(key), list) and isinstance(value, list):
            merged = list(target[key])
            for entry in value:
                if entry not in merged:
                    merged.append(entry)
            target[key] = merged
            continue
        if _nonempty(value) and _nonempty(target.get(key)) and target[key] != value:
            raise CandidateBundleError(
                f"{label} 的字段 {key} 出现冲突取值："
                f"{target[key]!r} 与 {value!r}；请先人工裁定"
            )
        if key not in target or not _nonempty(target.get(key)):
            target[key] = value


class _EventGroups:
    """``same_event_as`` 提示的并查集：同一事件的多条记录归并为一组。"""

    def __init__(self) -> None:
        self._parent: dict[str, str] = {}
        self.properties: dict[str, dict[str, Any]] = {}
        self.aliases: dict[str, list[str]] = {}

    def find(self, event_id: str) -> str:
        self._parent.setdefault(event_id, event_id)
        root = event_id
        while self._parent[root] != root:
            root = self._parent[root]
        while self._parent[event_id] != root:  # 路径压缩
            self._parent[event_id], event_id = root, self._parent[event_id]
        return root

    def add(self, item: Mapping[str, Any]) -> None:
        event_id = item.get("event_id")
        if not isinstance(event_id, str) or not event_id.strip():
            raise CandidateBundleError("事件缺少 event_id")
        event_id = event_id.strip()
        root = self.find(event_id)
        same = item.get("same_event_as")
        if same is not None:
            if not isinstance(same, str) or not same.strip():
                raise CandidateBundleError(
                    f"事件 {event_id} 的 same_event_as 必须是事件标识"
                )
            self._parent[self.find(event_id)] = self.find(str(same).strip())
            root = self.find(event_id)
        _merge_into(
            self.properties.setdefault(root, {"event_id": root}),
            item,
            f"事件 {root}",
            skip=CONTROL_KEYS | {"event_id", "fact_state", "certainty", "alternatives"},
        )
        self.properties[root]["event_id"] = root
        if event_id != root:
            alias_list = self.aliases.setdefault(root, [])
            if event_id not in alias_list:
                alias_list.append(event_id)


@dataclass(frozen=True)
class CandidateBundleBuilder:
    """把审核后的候选转成知识代内容包。

    ``__call__`` 的签名与 :meth:`DocumentWorkflow.publish` 的调用一致：
    ``(candidate, chosen, selected, excluded)``。
    """

    runtime: SchemaRuntime
    schema_version: str | None = None
    default_subdomain: str = "transmission"
    #: 最近一次转换里被跳过的事实（未注册特征等）。frozen 只冻结字段绑定，
    #: 列表内容可以清空重填；发布流程据此把留痕写进任务结果。
    last_unmapped_facts: list[dict[str, Any]] = field(default_factory=list)
    #: 最近一次转换的时间/身份规范化留痕（frozen 字段绑定的列表内容可增删）。
    last_normalize_marks: list[dict[str, Any]] = field(default_factory=list)

    # ------------------------------------------------------------------
    # 入口
    # ------------------------------------------------------------------

    def __call__(
        self,
        candidate: Mapping[str, Any],
        chosen: Iterable[Mapping[str, Any]],
        selected: Iterable[str] = (),
        excluded: Iterable[str] = (),
    ) -> KnowledgeBundle:
        if not isinstance(candidate, Mapping):
            raise CandidateBundleError("候选必须是 JSON 对象")

        source = candidate.get("source") or {}
        if not isinstance(source, Mapping):
            source = {}
        document_kind = str(source.get("document_kind") or "report")
        subdomain = str(source.get("subdomain") or self.default_subdomain)
        document_id = source.get("document_id")
        source_kind = SOURCE_KIND_BY_DOCUMENT_KIND.get(document_kind, "internal_case")
        schema_version = self.schema_version or str(self.runtime.schema.version)

        events = _EventGroups()
        sections = self._sections(candidate)
        for item in sections.get("Event", []):
            events.add(item)

        excluded_roots = {
            events.find(str(value)) for value in excluded if str(value) in events._parent
        }
        chosen_roots: list[str] = []
        for item in chosen:
            if not isinstance(item, Mapping):
                continue
            event_id = item.get("event_id")
            if not isinstance(event_id, str) or not event_id.strip():
                continue
            root = events.find(event_id.strip())
            if root in excluded_roots or root in chosen_roots:
                continue
            chosen_roots.append(root)
        if not chosen_roots:
            raise CandidateBundleError("没有选中任何可发布的事件")

        nodes: dict[tuple[str, str], tuple[dict[str, Any], list[str]]] = {}

        # 事件节点：只发布选中的事件组。
        for root in chosen_roots:
            properties = dict(events.properties[root])
            self._finalize("Event", properties)
            self._add_node(nodes, "Event", properties, events.aliases.get(root, []))

        # 其他节点：按事件归属过滤，事件之外的资产级节点保留。
        for node_type, items in sections.items():
            if node_type == "Event":
                continue
            for item in items:
                properties = dict(item)
                event_ref = properties.get("event_id")
                if isinstance(event_ref, str) and event_ref.strip():
                    root = events.find(event_ref.strip())
                    properties["event_id"] = root
                    if root not in chosen_roots:
                        continue
                if "feature_code" in properties:
                    # 所有带观测特征的节点（Observation / Environment …）都走同一套
                    # 事实状态规范化，避免某个类型绕过语义校验。
                    self._normalize_observation(node_type, properties)
                self._finalize(node_type, properties)
                if node_type not in OBSERVATION_TYPES:
                    properties.pop("event_id", None)
                aliases = properties.pop("aliases", [])
                self._add_node(
                    nodes,
                    node_type,
                    properties,
                    list(aliases) if isinstance(aliases, list) else [],
                )

        node_records = {
            (node_type, business_key): self._node_record(
                node_type, properties, aliases
            )
            for (node_type, business_key), (properties, aliases) in nodes.items()
        }
        index = self._reference_index(node_records)

        relations = self._relations(
            candidate, nodes, node_records, index
        )
        chunks = self._chunks(
            candidate, events, chosen_roots, index, document_id, source_kind
        )

        return build_bundle(
            self.runtime,
            schema_version=schema_version,
            nodes=list(node_records.values()),
            relations=relations,
            chunks=chunks,
            event_ids=sorted(chosen_roots),
            material_backed=(subdomain,),
        )

    # ------------------------------------------------------------------
    # 候选分节
    # ------------------------------------------------------------------

    def _sections(self, candidate: Mapping[str, Any]) -> dict[str, list[dict[str, Any]]]:
        """把候选里的各类数组按节点类型归类；``facts`` 按特征所属类型归位。"""

        node_types = self.runtime.schema.node_types()
        sections: dict[str, list[dict[str, Any]]] = {}
        unmapped: list[dict[str, Any]] = []

        for key, value in candidate.items():
            if key in ("source", "quality_marks", "relations", "chunks", "facts"):
                continue
            if not isinstance(value, list):
                continue
            node_type = self._section_type(key, node_types)
            if node_type is None:
                continue
            sections.setdefault(node_type, []).extend(
                item for item in value if isinstance(item, dict)
            )

        for fact in candidate.get("facts") or []:
            if not isinstance(fact, dict):
                raise CandidateBundleError("facts 的每一项必须是对象")
            predicate = fact.get("predicate")
            if not isinstance(predicate, str) or predicate not in self.runtime.features():
                # 未注册的特征代码：schema 无法校验它的类型与取值。
                # 不丢弃、不猜映射，原样留痕交给审核人处理。
                unmapped.append(
                    {
                        "mark": "unmapped_fact",
                        "predicate": predicate,
                        "value": fact.get("value"),
                        "fact_state": fact.get("fact_state"),
                        "reason": "unregistered_feature",
                    }
                )
                continue
            node_type, properties = self._fact_node(fact)
            if node_type not in OBSERVATION_TYPES:
                # 抽取器偶尔把非观测特征（如 TEST_VERDICT）写进通用 facts：
                # 按其类型分节归位，并在证据里记一笔，而不是静默丢弃。
                properties = dict(properties)
                properties.setdefault("review_status", "relocated_from_facts")
                if fact.get("asset_id") is not None:
                    properties.setdefault("asset_id", fact["asset_id"])
                # 报告里通常没有试验单号：用「所属对象 + 特征 + 取值」为每个缺失的
                # 身份字段生成稳定取值，同一内容跨知识代得到同一个 node_id。
                for field in self._identity_fields(node_type):
                    if properties.get(field):
                        continue
                    seed = [
                        properties.get("asset_id") or properties.get("event_id"),
                        fact.get("predicate"),
                        properties.get("value"),
                        field,
                    ]
                    properties[field] = "auto:" + _digest(seed)[:16]
                properties.setdefault("test_item", properties.get("feature_code"))
            sections.setdefault(node_type, []).append(properties)

        # 未注册特征没有进入知识代（schema 无法校验它们），但也不静默：
        # 发布会把每一条被跳过的原值写进任务结果，审核人可以看到。
        self.last_unmapped_facts[:] = unmapped

        return sections

    @staticmethod
    def _section_type(key: str, node_types: Mapping[str, Any]) -> str | None:
        if key in node_types:
            return key
        singular = key[:-1] if key.endswith("s") else key
        for name in node_types:
            if name.lower() in (key.lower(), singular.lower()):
                return name
        return None

    def _fact_node(self, fact: Mapping[str, Any]) -> tuple[str, dict[str, Any]]:
        predicate = fact.get("predicate")
        if not isinstance(predicate, str) or predicate not in self.runtime.features():
            raise CandidateBundleError(
                f"事实的 predicate {predicate!r} 不是已注册的观测特征；"
                "请改用对应的类型分节或修正候选"
            )
        feature = self.runtime.feature(predicate)
        properties: dict[str, Any] = {
            "event_id": fact.get("event_id"),
            "feature_code": predicate,
            "value": fact.get("value"),
            "unit": fact.get("unit"),
            "qualifiers": fact.get("qualifiers"),
            "alternatives": fact.get("alternatives"),
            "fact_state": fact.get("fact_state"),
            "certainty": fact.get("certainty"),
        }
        for key in ("statement_kind", "availability_basis", "review_status",
                    "available_stage", "available_step"):
            if fact.get(key) is not None:
                properties[key] = fact[key]
        return feature.node_type, properties

    # ------------------------------------------------------------------
    # 节点
    # ------------------------------------------------------------------

    def _normalize_observation(self, node_type: str, properties: dict[str, Any]) -> None:
        """补结构容器、校验事实状态，**不补事实值**。"""

        properties.setdefault("qualifiers", {})
        properties.setdefault("alternatives", [])
        if properties.get("alternatives") is None:
            properties["alternatives"] = []
        if properties.get("qualifiers") is None:
            properties["qualifiers"] = {}

        # FAULT_TIME / RECOVERY_TIME 保真（沿用旧项目口径）：模型给出的偏移
        # 无法与原文逐字核对时，不把钟表时刻冒充确定瞬间——值降为 unknown，
        # 钟表时刻留在 qualifiers.observation_time，事件日期另行保留。
        _fc = properties.get("feature_code")
        if _fc in ("FAULT_TIME", "RECOVERY_TIME") and isinstance(properties.get("value"), str):
            from app.services.documents.normalize import strip_offset_to_wall
            _wall, _marks = strip_offset_to_wall(properties["value"])
            if isinstance(_wall, str) and "T" in _wall:
                if properties.get("qualifiers", {}).get("observation_time") in (None, properties["value"]):
                    properties["qualifiers"]["observation_time"] = _wall
                properties["qualifiers"].setdefault("interval_semantics", "报告记载的钟表时刻，时区未明确")
                properties["value"] = None
                properties["fact_state"] = "unknown"
                properties["certainty"] = "unresolved"
                properties["alternatives"] = []
                for _m in _marks:
                    self.last_normalize_marks.append({"mark": _m["mark"], "feature_code": _fc, **_m})
        if _fc in ("FAULT_TIME", "RECOVERY_TIME") and isinstance(properties.get("qualifiers"), dict):
            from app.services.documents.normalize import strip_offset_to_wall
            for _qk in ("observation_time", "reference_end"):
                _qv = properties["qualifiers"].get(_qk)
                if isinstance(_qv, str) and ("+" in _qv[10:] or _qv.endswith("Z")):
                    _wall, _marks = strip_offset_to_wall(_qv)
                    if isinstance(_wall, str):
                        properties["qualifiers"][_qk] = _wall
                        for _m in _marks:
                            self.last_normalize_marks.append({"mark": _m["mark"], "feature_code": _fc, "qualifier": _qk, **_m})

        if properties.get("unverified_value") is not None and properties.get("value") is None:
            # 规范化阶段留下的词表外原值：保持 unknown 语义。
            properties["fact_state"] = properties.get("fact_state") or "unknown"

        state = properties.get("fact_state")
        value = properties.get("value")
        alternatives = properties.get("alternatives") or []
        label = f"{node_type} {properties.get('feature_code')}"

        if state is None:
            state = "present" if _nonempty(value) else "unknown"
            properties["fact_state"] = state
        if properties.get("certainty") is None:
            properties["certainty"] = (
                "asserted" if state == "present" else "unresolved"
            )

        if state in ("unknown", "conflict", "not_observed") and value is not None:
            raise CandidateBundleError(
                f"{label} 处于 {state} 状态却带确定值；请先人工裁定"
            )
        feature_code = properties.get("feature_code")
        if (
            state == "absent"
            and not value
            and isinstance(feature_code, str)
            and feature_code in self.runtime.features()
            and self.runtime.feature(feature_code).value_type == "boolean"
        ):
            # 阴性事实的规范表达是布尔否定：absent + value=false。
            properties["value"] = False
            value = False
        if (
            state == "present"
            and value is not None
            and isinstance(feature_code, str)
            and feature_code in self.runtime.features()
        ):
            spec = self.runtime.feature(feature_code)
            if spec.value_type in ("string_list", "nullable_string_list") and isinstance(
                value, str
            ):
                # 列表型特征的单个取值是列表的简写，拆成单元素列表。
                properties["value"] = [value]
            value = properties["value"]
            type_ok = value is None or valid_scalar(value, spec.value_type)
            vocabulary_ok = not spec.values or (
                isinstance(value, str) and value in spec.values
            )
            unit = properties.get("unit")
            if spec.unit and isinstance(unit, str) and _normalize_unit(unit, spec.unit) == spec.unit:
                # 同一单位的常见写法（°C → degC）规范化，不改数值。
                properties["unit"] = spec.unit
            elif spec.unit and unit not in (None, spec.unit) and value is not None:
                # 单位对不上就无法核验：降级，而不是猜换算。
                type_ok = False
            if value is not None and not (type_ok and vocabulary_ok):
                # 词表外的取值不被悄悄改写：降级为 unknown，
                # 原值单独留痕，由审核人裁定。
                properties["fact_state"] = "unknown"
                properties["certainty"] = "unresolved"
                properties["alternatives"] = []
                properties["value"] = None
                properties["unverified_value"] = value
            # 规范化可能改写状态：以最新值为准。
            state = properties.get("fact_state")
            value = properties.get("value")
        if state == "conflict":
            unique = {canonical_json(item) for item in alternatives}
            if len(unique) < 2:
                raise CandidateBundleError(
                    f"{label} 标为 conflict，但候选值不足两个且互不相同"
                )
            if properties.get("certainty") != "unresolved":
                raise CandidateBundleError(
                    f"{label} 未裁定前 certainty 必须是 unresolved"
                )
        elif state in ("unknown", "not_observed") and alternatives:
            # 非冲突状态不允许带候选值；未核验的原值只是审核线索，
            # 不进入知识代。
            properties["alternatives"] = []

    def _finalize(self, node_type: str, properties: dict[str, Any]) -> None:
        """补齐必填字段的占位（``None``），并规范化日期字段。

        日期规范化只截取同一天的日期部分（``2024-05-06T09:18:00`` →
        ``2024-05-06``），不改变事实；无法识别的取值原样保留，交由
        schema 校验拒绝。
        """

        spec = self.runtime.schema.node_type(node_type)
        from app.services.documents.normalize import normalize_datetime, normalize_identifier
        marks = self.last_normalize_marks
        for key, expected in spec.fields.items():
            value = properties.get(key)
            if key.endswith("_id") and isinstance(value, str):
                nv = normalize_identifier(value)
                if nv != value:
                    marks.append({"mark": "asset_identity_normalized", "node_type": node_type, "field": key, "from": value, "to": nv})
                    properties[key] = nv
            if expected in ("date", "nullable_date"):
                if isinstance(value, str) and "T" in value:
                    nv, dm = normalize_datetime(value)
                    marks.extend({"mark": m["mark"], "node_type": node_type, "field": key, **m} for m in dm)
                    properties[key] = nv if expected == "nullable_date" and "T" in str(nv) else (str(nv).split("T", 1)[0] if isinstance(nv, str) else nv)
        for key in spec.required_fields:
            properties.setdefault(key, None)

    def _add_node(
        self,
        nodes: dict[tuple[str, str], tuple[dict[str, Any], list[str]]],
        node_type: str,
        properties: dict[str, Any],
        aliases: list[str],
    ) -> None:
        business_key = self._business_key(node_type, properties)
        key = (node_type, business_key)
        if key not in nodes:
            nodes[key] = (dict(properties), list(aliases))
            return
        existing, existing_aliases = nodes[key]
        _merge_into(
            existing,
            properties,
            f"{node_type} {business_key}",
            skip={"fact_state", "certainty"},
        )
        for alias in aliases:
            if alias not in existing_aliases:
                existing_aliases.append(alias)
        if node_type in OBSERVATION_TYPES:
            self._check_merged_observation(existing, business_key)

    def _check_merged_observation(
        self, properties: Mapping[str, Any], business_key: str
    ) -> None:
        state = properties.get("fact_state")
        if state in ("unknown", "conflict", "not_observed") and properties.get(
            "value"
        ) is not None:
            raise CandidateBundleError(
                f"观测 {business_key} 合并后处于 {state} 状态却带确定值；请先人工裁定"
            )

    def _business_key(self, node_type: str, properties: Mapping[str, Any]) -> str:
        """按 schema 的必填标识字段生成业务键（配置驱动，不硬编码类型）。"""

        fields = self._identity_fields(node_type)
        parts: list[str] = []
        for field in fields:
            value = properties.get(field)
            if value is None:
                raise CandidateBundleError(
                    f"{node_type} 缺少身份字段 {field}，无法生成业务键"
                )
            parts.append(f"{field}={value}")
        if not parts:
            parts.append(_digest(dict(properties))[:16])
        return f"{node_type.lower()}:" + "|".join(parts)

    @staticmethod
    def _node_id(node_type: str, business_key: str) -> str:
        digest = hashlib.sha256(
            f"{node_type}|{business_key}".encode("utf-8")
        ).hexdigest()
        return f"n:{node_type.lower()}:{digest[:16]}"

    def _node_record(
        self, node_type: str, properties: dict[str, Any], aliases: list[str]
    ) -> NodeRecord:
        business_key = self._business_key(node_type, properties)
        name = (
            properties.get("name")
            or properties.get("event_id")
            or properties.get("feature_code")
            or business_key
        )
        return NodeRecord(
            node_id=self._node_id(node_type, business_key),
            node_type=node_type,
            business_key=business_key,
            name=str(name),
            aliases=tuple(str(alias) for alias in aliases),
            properties=dict(properties),
        )

    def _reference_index(
        self, records: Mapping[tuple[str, str], NodeRecord]
    ) -> dict[str, str]:
        """把候选里可能出现的引用（event_id / asset_id / node_id …）映射到节点标识。

        先登记 Event 与 Asset，避免同名标识被次要类型抢走。
        """

        index: dict[str, str] = {}
        priority = ("Event", "Asset")
        ordered = sorted(
            records.values(),
            key=lambda record: (
                0 if record.node_type in priority else 1,
                priority.index(record.node_type) if record.node_type in priority else 0,
            ),
        )
        for record in ordered:
            index.setdefault(record.node_id, record.node_id)
            for alias in record.aliases:
                index.setdefault(alias, record.node_id)
        # 第一轮只登记「主身份字段」：它是节点自身的标识，
        # 否则 Event 的 asset_id 会先占住设备的引用。
        for record in ordered:
            for field in self._identity_fields(record.node_type):
                value = record.properties.get(field)
                if isinstance(value, str):
                    index.setdefault(value, record.node_id)
        # 第二轮登记其余外键字段（已登记的引用不被覆盖）。
        for record in ordered:
            for key, value in record.properties.items():
                if not key.endswith("_id") or not isinstance(value, str):
                    continue
                index.setdefault(value, record.node_id)
        return index

    def _identity_fields(self, node_type: str) -> list[str]:
        """节点自身的主身份字段（配置驱动）。

        - Event / Asset / Defect … 用与类型同名或专属的 ``*_id``；
        - 观测类节点按「所属事件 + 特征」区分；
        - 共享的外键（``asset_id`` / ``event_id``）不当作别的类型自身的身份。
        """

        required = self.runtime.schema.node_type(node_type).required_fields
        if node_type in OBSERVATION_TYPES:
            return [field for field in ("event_id", "feature_code") if field in required]
        ids = [field for field in required if field.endswith("_id")]
        own = f"{node_type.lower()}_id"
        if own in ids:
            return [own]
        preferred = [field for field in ids if field not in ("asset_id", "event_id")]
        if preferred:
            return preferred[:1]
        return ids[:1]

    # ------------------------------------------------------------------
    # 关系
    # ------------------------------------------------------------------

    def _relations(
        self,
        candidate: Mapping[str, Any],
        nodes: Mapping[tuple[str, str], tuple[dict[str, Any], list[str]]],
        records: Mapping[tuple[str, str], NodeRecord],
        index: Mapping[str, str],
    ) -> list[RelationRecord]:
        by_id = {record.node_id: record for record in records.values()}
        merged: dict[tuple[str, str, str], RelationRecord] = {}

        def add(relation: RelationRecord) -> None:
            key = (relation.from_id, relation.relation_type, relation.to_id)
            existing = merged.get(key)
            if existing is None:
                merged[key] = relation
                return
            if (
                existing.properties != relation.properties
                or existing.assertion != relation.assertion
            ):
                raise CandidateBundleError(
                    f"关系 {relation.relation_type} {relation.from_id}→{relation.to_id}"
                    " 出现冲突内容；请先人工裁定"
                )

        for item in candidate.get("relations") or []:
            if not isinstance(item, dict):
                raise CandidateBundleError("relations 的每一项必须是对象")
            relation_type = (
                item.get("relation_type") or item.get("type") or item.get("predicate")
            )
            if not isinstance(relation_type, str) or not relation_type:
                raise CandidateBundleError("关系缺少 relation_type")
            from_ref = item.get("from_id") or item.get("from") or item.get("subject")
            to_ref = item.get("to_id") or item.get("to") or item.get("object")
            from_id = index.get(str(from_ref).strip()) if from_ref is not None else None
            to_id = index.get(str(to_ref).strip()) if to_ref is not None else None
            if from_id is None or to_id is None:
                # 悬空引用（模型提到了未抽出的节点）：整条丢弃，不补造节点。
                continue
            target = by_id[to_id]
            source = by_id[from_id]
            if not self._relation_supported(relation_type, source, target):
                # 模型给的关系名不在受控词表里，或两端类型不匹配：
                # 整条丢弃（不擅自映射成别的关系），由审核人在预览里看到。
                continue
            add(
                RelationRecord(
                    relation_id=self._relation_id(relation_type, from_id, to_id),
                    relation_type=relation_type,
                    from_id=from_id,
                    to_id=to_id,
                    properties=dict(item.get("properties") or {}),
                    assertion=self._assertion(item, target, relation_type),
                )
            )

        # 结构边：显式外键的直接含义，不是新的领域事实。
        for (node_type, _), (properties, _) in nodes.items():
            spec = STRUCTURAL_EDGES.get(node_type)
            if spec is None:
                continue
            field, owner_type, relation_type = spec
            owner_ref = properties.get(field)
            if not isinstance(owner_ref, str):
                continue
            owner_id = index.get(owner_ref)
            if owner_id is None:
                continue
            owner = by_id[owner_id]
            if owner.node_type != owner_type:
                continue
            target = self._record_of(records, node_type, properties)
            if target is None:
                continue
            key = (owner_id, relation_type, target.node_id)
            if key in merged:
                continue
            merged[key] = RelationRecord(
                relation_id=self._relation_id(
                    relation_type, owner_id, target.node_id
                ),
                relation_type=relation_type,
                from_id=owner_id,
                to_id=target.node_id,
                properties={},
                assertion=self._assertion({}, target, relation_type),
            )

        for record in records.values():
            if record.node_type != "Event":
                continue
            asset_ref = record.properties.get("asset_id")
            if not isinstance(asset_ref, str):
                continue
            asset_id = index.get(asset_ref)
            if asset_id is None or by_id[asset_id].node_type != "Asset":
                continue
            key = (record.node_id, EVENT_ASSET_RELATION, asset_id)
            if key in merged:
                continue
            merged[key] = RelationRecord(
                relation_id=self._relation_id(
                    EVENT_ASSET_RELATION, record.node_id, asset_id
                ),
                relation_type=EVENT_ASSET_RELATION,
                from_id=record.node_id,
                to_id=asset_id,
                properties={},
                assertion=self._assertion({}, by_id[asset_id], EVENT_ASSET_RELATION),
            )

        return list(merged.values())

    def _relation_supported(
        self, relation_type: str, source: NodeRecord, target: NodeRecord
    ) -> bool:
        """关系类型与两端类型是否都在 schema 里合法（只判断，不抛错）。"""

        from app.domain.schema import SchemaError
        from app.domain.schema_runtime import SchemaViolation

        try:
            self.runtime.validate_relation(
                relation_type,
                source.node_type,
                target.node_type,
                from_asset_class=source.properties.get("asset_class"),
                to_asset_class=target.properties.get("asset_class"),
            )
        except (SchemaError, SchemaViolation):
            return False
        return True

    def _record_of(
        self,
        records: Mapping[tuple[str, str], NodeRecord],
        node_type: str,
        properties: Mapping[str, Any],
    ) -> NodeRecord | None:
        business_key = self._business_key(node_type, properties)
        return records.get((node_type, business_key))

    @staticmethod
    def _relation_id(relation_type: str, from_id: str, to_id: str) -> str:
        digest = hashlib.sha256(
            f"{relation_type}|{from_id}|{to_id}".encode("utf-8")
        ).hexdigest()
        return f"r:{digest[:16]}"

    def _assertion(
        self, item: Mapping[str, Any], target: NodeRecord, relation_type: str = ""
    ) -> dict[str, Any]:
        properties = target.properties
        state = properties.get("fact_state")
        certainty = properties.get("certainty")
        # 阶段推导（旧项目口径，映射到 v2.0 stage_ranges）：资产上下文=S0/step0；
        # 归因边（HAS_CAUSE 等）至少 S2/step30；HISTORICAL_REVIEW 事后倒查至少 S2；
        # 其余观测保守 S1。模型在 item/target 上给了显式值时优先采用（仍受区间校验）。
        explicit_stage = item.get("available_stage") or properties.get("available_stage")
        explicit_step = item.get("available_step", properties.get("available_step"))
        if explicit_stage is None:
            if relation_type in ("HAS_CAUSE", "HAS_TRIGGER", "HAS_MECHANISM", "HAS_FAULT_TYPE"):
                explicit_stage = "S2"
            elif properties.get("feature_code") == "HISTORICAL_REVIEW":
                explicit_stage = "S2"
            elif "feature_code" in properties:
                # 模型若在事实里给了 step 而无 stage，按区间反推
                if type(explicit_step) is int:
                    explicit_stage = next(
                        (s for s, (lo, hi) in sorted(self.runtime.vocab.stage_ranges.items())
                         if lo <= explicit_step <= hi), "S1")
                else:
                    explicit_stage = "S1"
            else:
                explicit_stage = "S0"
        if explicit_step is None and explicit_stage in self.runtime.vocab.stage_ranges:
            lo, _hi = self.runtime.vocab.stage_ranges[explicit_stage]
            explicit_step = lo
        # 候选里的控制字段（review_status 等）可能带内部标记（如 relocated_from_facts），
        # 不是受控词表值——只采用词表内取值，词表外的回退到安全默认值（节点属性留痕不变）。
        _voc = self.runtime.vocab
        def _pick(*vals, allowed, default):
            for v in vals:
                if v in allowed:
                    return v
            return default
        assertion: dict[str, Any] = {
            "statement_kind": _pick(item.get("statement_kind"), properties.get("statement_kind"),
                                     allowed=_voc.statement_kinds,
                                     default=("reported_observation" if "feature_code" in properties else "asset_context")),
            "fact_state": state or "present",
            "certainty": certainty
            or ("asserted" if (state or "present") == "present" else "unresolved"),
            "availability_basis": _pick(item.get("availability_basis"), properties.get("availability_basis"),
                                         allowed=_voc.availability_bases,
                                         default=("asset_background" if explicit_stage == "S0" else "conservative_assignment")),
            "review_status": _pick(item.get("review_status"), properties.get("review_status"),
                                    allowed=_voc.review_statuses,
                                    default="checked_against_extracted_text"),
        }
        if explicit_stage is not None:
            assertion["available_stage"] = explicit_stage
        if type(explicit_step) is int:
            assertion["available_step"] = explicit_step
        return assertion

    # ------------------------------------------------------------------
    # 文本单元
    # ------------------------------------------------------------------

    def _chunks(
        self,
        candidate: Mapping[str, Any],
        events: _EventGroups,
        chosen_roots: list[str],
        index: Mapping[str, str],
        document_id: Any,
        source_kind: str,
    ) -> list[ChunkRecord]:
        raw = candidate.get("chunks")
        if not isinstance(raw, list) or not raw:
            raise CandidateBundleError(
                "候选没有可发布的文本单元（chunks），发布后将无法检索"
            )

        chunks: dict[str, ChunkRecord] = {}
        for item in raw:
            if not isinstance(item, dict):
                raise CandidateBundleError("chunks 的每一项必须是对象")
            content = item.get("content")
            if not isinstance(content, str) or not content.strip():
                raise CandidateBundleError("文本单元的内容为空")

            event_ref = item.get("event_id")
            event_node_id: str | None = None
            if isinstance(event_ref, str) and event_ref.strip():
                root = events.find(event_ref.strip())
                if root not in chosen_roots:
                    continue
                event_node_id = index.get(root)
                if event_node_id is None:
                    raise CandidateBundleError(
                        f"文本单元引用了不存在的事件 {event_ref!r}"
                    )

            kind = item.get("source_kind") or source_kind
            unit_kind = item.get("unit_kind")
            if unit_kind not in UNIT_KINDS:
                # 模型给的 section 类型不是受控的单元种类：按来源回落到默认值。
                unit_kind = "PROCEDURE_CLAUSE" if kind == "procedure" else "CANONICAL"
            dependencies = item.get("dependencies") or []
            if not isinstance(dependencies, list) or not all(
                isinstance(dep, str) for dep in dependencies
            ):
                raise CandidateBundleError("文本单元的 dependencies 必须是字符串数组")

            digest = hashlib.sha256(
                f"{content}|{event_node_id or ''}".encode("utf-8")
            ).hexdigest()
            unit_id = f"u:{digest[:16]}"
            record = ChunkRecord(
                unit_id=unit_id,
                unit_kind=unit_kind,
                content=content,
                event_id=event_node_id,
                document_id=str(document_id) if document_id else None,
                source_kind=kind,
                evidence_level=self.runtime.evidence_level_of(kind),
                subdomain=str(
                    (candidate.get("source") or {}).get("subdomain")
                    or self.default_subdomain
                ),
                dependencies=tuple(
                    index.get(dep, dep) for dep in dependencies
                ),
            )
            existing = chunks.get(unit_id)
            if existing is not None and existing != record:
                raise CandidateBundleError(
                    f"文本单元 {unit_id} 的内容相同但元数据冲突；请先人工裁定"
                )
            chunks[unit_id] = record

        if not chunks:
            raise CandidateBundleError("选中的事件没有任何可发布的文本单元")
        return list(chunks.values())


def build_candidate_bundle(
    runtime: SchemaRuntime,
    candidate: Mapping[str, Any],
    chosen: Iterable[Mapping[str, Any]],
    *,
    selected: Iterable[str] = (),
    excluded: Iterable[str] = (),
    schema_version: str | None = None,
) -> KnowledgeBundle:
    """函数式入口，便于测试与在别处复用。"""

    return CandidateBundleBuilder(
        runtime=runtime, schema_version=schema_version
    )(candidate, chosen, selected, excluded)


__all__ = [
    "CandidateBundleBuilder",
    "CandidateBundleError",
    "build_candidate_bundle",
]
