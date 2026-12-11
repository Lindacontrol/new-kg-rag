"""分层图谱 schema v2.0 的**运行时**能力。

对应需求 BASE-17 / NEW-08：**新增设备类别或运检子域以配置驱动方式接入，
不修改核心代码**。

本模块在 :mod:`app.domain.schema`（加载器）之上补齐四件事：

1. **字段类型校验** —— ``schema.json`` 里 ``fields`` 声明了每个字段的类型，
   加载器只查「必填字段在不在」，**不查类型对不对**。入库前必须查。
2. **特征注册表** —— 把 ``core.features`` 与各扩展层 ``features`` 汇总成
   ``feature_code -> 定义`` 的查询表，供抽取与检索使用。
3. **断言词表** —— ``statement_kinds`` / ``fact_states`` / ``certainty_codes`` /
   ``availability_bases`` / ``review_statuses`` / ``stage_ranges`` 的受控词表。
4. **资产层级一致性** —— ``PART_OF`` 的两端必须是父子类关系。

**这些校验全部由配置驱动**：新增设备类别、观测特征、词表项都只改
``data/schema/graph_schema.v2.0.json``，本模块的代码不需要动。

字段类型分两类：

- **标量类型**（``string`` / ``nonnegative_number`` / ``boolean`` …）——
  按 Python 值本身判定。
- **词表类型**（``event_kind`` / ``asset_class`` / ``source_kind`` /
  ``nullable_defect_level`` …）—— 取值必须在配置的受控词表里。
  词表本身也在配置里，新增词项同样不改代码。
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date
import math
from typing import Any, Callable, Iterable

from app.domain.schema import GraphSchema, SchemaError


class SchemaViolation(ValueError):
    """数据不符合 schema 配置。"""


# --------------------------------------------------------------------------
# 标量类型
# --------------------------------------------------------------------------

_SCALAR_TYPES = {
    "string",
    "nullable_string",
    "number",
    "nullable_number",
    "positive_number",
    "nullable_positive_number",
    "nonnegative_number",
    "nullable_nonnegative_number",
    "positive_integer",
    "nullable_positive_integer",
    "nonnegative_integer",
    "nullable_nonnegative_integer",
    "boolean",
    "string_list",
    "nullable_string_list",
    "number_pair",
    "object",
    "list",
    "json",
    "nullable_json",
    "date",
    "nullable_date",
}


def _is_number(value: Any) -> bool:
    return type(value) in (int, float) and (
        not isinstance(value, float) or math.isfinite(value)
    )


def _is_iso_date(value: Any) -> bool:
    if not isinstance(value, str):
        return False
    try:
        return date.fromisoformat(value).isoformat() == value
    except ValueError:
        return False


def valid_scalar(value: Any, expected: str) -> bool:
    """判断 ``value`` 是否满足标量类型 ``expected``。

    ``expected == "json"`` 表示「整棵树已通过严格 JSON 检查」，
    这里不做二次深检（调用方负责）。
    """

    if expected == "string":
        return isinstance(value, str) and bool(value.strip())
    if expected == "nullable_string":
        return value is None or isinstance(value, str)
    if expected == "number":
        return _is_number(value)
    if expected == "nullable_number":
        return value is None or _is_number(value)
    if expected == "positive_number":
        return _is_number(value) and value > 0
    if expected == "nullable_positive_number":
        return value is None or (_is_number(value) and value > 0)
    if expected == "nonnegative_number":
        return _is_number(value) and value >= 0
    if expected == "nullable_nonnegative_number":
        return value is None or (_is_number(value) and value >= 0)
    if expected == "positive_integer":
        return type(value) is int and value > 0
    if expected == "nullable_positive_integer":
        return value is None or (type(value) is int and value > 0)
    if expected == "nonnegative_integer":
        return type(value) is int and value >= 0
    if expected == "nullable_nonnegative_integer":
        return value is None or (type(value) is int and value >= 0)
    if expected == "boolean":
        return type(value) is bool
    if expected == "string_list":
        return (
            isinstance(value, list)
            and bool(value)
            and all(isinstance(item, str) and bool(item.strip()) for item in value)
        )
    if expected == "nullable_string_list":
        return value is None or (
            isinstance(value, list)
            and all(isinstance(item, str) for item in value)
        )
    if expected == "number_pair":
        return (
            isinstance(value, list)
            and len(value) == 2
            and all(_is_number(item) for item in value)
            and value[0] <= value[1]
        )
    if expected == "object":
        return isinstance(value, dict)
    if expected == "list":
        return isinstance(value, list)
    if expected == "json":
        return True
    if expected == "nullable_json":
        return True
    if expected == "date":
        return _is_iso_date(value)
    if expected == "nullable_date":
        return value is None or _is_iso_date(value)
    raise SchemaViolation(f"未知标量类型：{expected}")


def _is_nullable(type_name: str) -> bool:
    return type_name.startswith("nullable_")


# --------------------------------------------------------------------------
# 特征注册表
# --------------------------------------------------------------------------


@dataclass(frozen=True)
class FeatureSpec:
    """一个观测特征的注册信息。"""

    feature_code: str
    label: str
    value_type: str
    unit: str | None
    node_type: str
    layer: str
    values: tuple[str, ...] = ()
    items: tuple[str, ...] = ()

    def as_dict(self) -> dict[str, Any]:
        return {
            "feature_code": self.feature_code,
            "label": self.label,
            "value_type": self.value_type,
            "unit": self.unit,
            "node_type": self.node_type,
            "layer": self.layer,
            "values": list(self.values),
            "items": list(self.items),
        }


# --------------------------------------------------------------------------
# 断言词表
# --------------------------------------------------------------------------


@dataclass(frozen=True)
class AssertionVocabularies:
    """断言语义的受控词表。"""

    statement_kinds: tuple[str, ...]
    fact_states: tuple[str, ...]
    certainty_codes: tuple[str, ...]
    availability_bases: tuple[str, ...]
    review_statuses: tuple[str, ...]
    stage_ranges: dict[str, tuple[int, int]]
    event_kinds: tuple[str, ...]
    source_kinds: dict[str, str]
    evidence_levels: dict[str, str]
    source_kind_levels: dict[str, int]
    defect_levels: tuple[str, ...]
    test_verdicts: tuple[str, ...]
    inspection_scenarios: tuple[str, ...]
    maintenance_action_types: tuple[str, ...]
    action_states: tuple[str, ...]
    qualifier_keys: tuple[str, ...]
    diagnostic_input_relations: tuple[str, ...]
    diagnostic_input_kinds: tuple[str, ...]
    diagnostic_input_states: tuple[str, ...]


#: 断言字段名 → 词表属性名。用于逐字段校验一条 assertion。
ASSERTION_FIELDS = (
    ("statement_kind", "statement_kinds"),
    ("fact_state", "fact_states"),
    ("certainty", "certainty_codes"),
    ("availability_basis", "availability_bases"),
    ("review_status", "review_statuses"),
)


# --------------------------------------------------------------------------
# 运行时门面
# --------------------------------------------------------------------------


class SchemaRuntime:
    """schema v2.0 的运行时视图。

    把加载器给出的**结构**与配置里的**词表**合成一个可查询的对象。
    本类**不含任何硬编码的领域枚举**——全部从配置读，
    因此新增设备类别只需要改 JSON。
    """

    def __init__(self, schema: GraphSchema) -> None:
        self.schema = schema
        self._features: dict[str, FeatureSpec] = {}
        self._build_features()
        self._vocab = self._build_vocabularies()
        self._vocab_types = self._build_vocab_types()

    # ---------- 特征 ----------

    def _feature_sources(self) -> Iterable[tuple[str, dict[str, Any]]]:
        yield "core", dict(self.schema.core.get("features", {}))
        for layer_id, extension in self.schema.extensions.items():
            yield layer_id, dict(extension.get("features", {}))

    def _build_features(self) -> None:
        for layer_id, features in self._feature_sources():
            for code, spec in features.items():
                if code in self._features:
                    raise SchemaError(f"特征代码重复定义：{code}")
                value_type = str(spec.get("type", "json"))
                if value_type not in _SCALAR_TYPES:
                    raise SchemaError(f"特征 {code} 声明了未知类型：{value_type}")
                self._features[code] = FeatureSpec(
                    feature_code=code,
                    label=str(spec.get("label", code)),
                    value_type=value_type,
                    unit=spec.get("unit"),
                    node_type=str(spec.get("node_type", "")),
                    layer=layer_id,
                    values=tuple(str(v) for v in spec.get("values", ())),
                    items=tuple(str(v) for v in spec.get("items", ())),
                )

    def feature(self, feature_code: str) -> FeatureSpec:
        try:
            return self._features[feature_code]
        except KeyError:
            raise SchemaError(f"未知特征代码：{feature_code}") from None

    def features(self) -> dict[str, FeatureSpec]:
        return dict(self._features)

    def features_of_layer(self, layer_id: str) -> dict[str, FeatureSpec]:
        return {
            code: spec for code, spec in self._features.items() if spec.layer == layer_id
        }

    def feature_layers(self) -> list[str]:
        seen: list[str] = []
        for spec in self._features.values():
            if spec.layer not in seen:
                seen.append(spec.layer)
        return seen

    # ---------- 词表 ----------

    def _build_vocabularies(self) -> AssertionVocabularies:
        raw = self.schema.raw

        def tup(key: str) -> tuple[str, ...]:
            return tuple(str(item) for item in raw.get(key, []))

        def stage_ranges() -> dict[str, tuple[int, int]]:
            result: dict[str, tuple[int, int]] = {}
            for stage, span in raw.get("stage_ranges", {}).items():
                if (
                    not isinstance(span, list)
                    or len(span) != 2
                    or not all(type(v) is int for v in span)
                    or span[0] > span[1]
                ):
                    raise SchemaError(f"信息阶段区间不合法：{stage}")
                result[str(stage)] = (int(span[0]), int(span[1]))
            return result

        def mapping(key: str) -> dict[str, str]:
            return {str(k): str(v) for k, v in raw.get(key, {}).items()}

        # ``source_kinds`` 的取值形如
        # ``{"internal_case": {"label": ..., "evidence_level": 1}}``——
        # ``evidence_level`` 是**等级编号**（1~5）。
        # 库里的 ``release_chunks.evidence_level`` 存的是**等级名**
        # （与 source_kind 一一对应），因此这里建立两个方向的映射：
        #   source_kind -> 等级名 / 等级编号
        #   等级编号 -> 等级名
        source_kinds: dict[str, str] = {}
        level_number: dict[str, int] = {}
        raw_source_kinds = raw.get("source_kinds", {})
        if isinstance(raw_source_kinds, dict):
            for name, spec in raw_source_kinds.items():
                if not isinstance(spec, dict):
                    continue
                level = spec.get("evidence_level")
                if level is None:
                    continue
                source_kinds[str(name)] = str(name)
                level_number[str(name)] = int(level)

        return AssertionVocabularies(
            statement_kinds=tup("statement_kinds"),
            fact_states=tup("fact_states"),
            certainty_codes=tup("certainty_codes"),
            availability_bases=tup("availability_bases"),
            review_statuses=tup("review_statuses"),
            stage_ranges=stage_ranges(),
            event_kinds=tup("event_kinds"),
            source_kinds=source_kinds,
            evidence_levels=mapping("evidence_levels"),
            source_kind_levels=level_number,
            defect_levels=tup("defect_levels"),
            test_verdicts=tup("test_verdicts"),
            inspection_scenarios=tup("inspection_scenarios"),
            maintenance_action_types=tup("maintenance_action_types"),
            action_states=tup("action_states"),
            qualifier_keys=tup("qualifier_keys"),
            diagnostic_input_relations=tup("diagnostic_input_relations"),
            diagnostic_input_kinds=tup("diagnostic_input_kinds"),
            diagnostic_input_states=tup("diagnostic_input_states"),
        )

    @property
    def vocab(self) -> AssertionVocabularies:
        return self._vocab

    def evidence_level_of(self, source_kind: str) -> str:
        """来源种类对应的证据等级名。

        库里的 ``release_chunks.evidence_level`` 存的是这个名字。
        """

        vocab = self._vocab
        if source_kind not in vocab.source_kinds:
            raise SchemaError(f"未知来源种类：{source_kind}")
        return vocab.source_kinds[source_kind]

    def evidence_level_number(self, source_kind: str) -> int:
        """来源种类对应的证据等级**编号**（1 最高，5 最低）。"""

        vocab = self._vocab
        if source_kind not in vocab.source_kind_levels:
            raise SchemaError(f"未知来源种类：{source_kind}")
        return vocab.source_kind_levels[source_kind]

    def _build_vocab_types(self) -> dict[str, Callable[[Any], bool]]:
        """构造「词表型字段类型」的判定器。

        这些类型名由配置里的词表支撑，**新增词项不改代码**。
        """

        vocab = self._vocab

        def in_set(values: Iterable[str]) -> Callable[[Any], bool]:
            allowed = frozenset(values)
            return lambda value: isinstance(value, str) and value in allowed

        return {
            "event_kind": in_set(vocab.event_kinds),
            "source_kind": in_set(vocab.source_kinds),
            "evidence_level": lambda value: isinstance(value, str)
            and value in set(vocab.source_kinds.values()),
            "asset_class": lambda value: isinstance(value, str)
            and value in self.schema.asset_class_tree,
            "feature_code": lambda value: isinstance(value, str)
            and value in self._features,
            "defect_level": in_set(vocab.defect_levels),
            "nullable_defect_level": lambda value: value is None
            or (isinstance(value, str) and value in vocab.defect_levels),
            "test_verdict": in_set(vocab.test_verdicts),
            "nullable_test_verdict": lambda value: value is None
            or (isinstance(value, str) and value in vocab.test_verdicts),
            "inspection_scenario": in_set(vocab.inspection_scenarios),
            "nullable_inspection_scenario": lambda value: value is None
            or (isinstance(value, str) and value in vocab.inspection_scenarios),
            "maintenance_action_type": in_set(vocab.maintenance_action_types),
            "nullable_maintenance_action_type": lambda value: value is None
            or (isinstance(value, str) and value in vocab.maintenance_action_types),
            "action_state": in_set(vocab.action_states),
            "stage": lambda value: isinstance(value, str)
            and value in vocab.stage_ranges,
        }

    # ---------- 校验 ----------

    def valid_field_value(self, value: Any, expected: str) -> bool:
        """按字段类型判定取值是否合法（标量类型与词表类型都支持）。"""

        checker = self._vocab_types.get(expected)
        if checker is not None:
            return checker(value)
        if expected in _SCALAR_TYPES:
            return valid_scalar(value, expected)
        raise SchemaViolation(f"未知字段类型：{expected}")

    def validate_node(self, node_type: str, properties: dict[str, Any]) -> None:
        """校验一个节点的属性：**必填齐备 + 类型正确 + 枚举合法**。"""

        spec = self.schema.node_type(node_type)
        missing = [key for key in spec.required_fields if key not in properties]
        if missing:
            raise SchemaViolation(
                f"节点 {node_type} 缺少必填字段：{', '.join(sorted(missing))}"
            )
        for key, expected in spec.fields.items():
            if key not in properties:
                continue
            value = properties[key]
            if not self.valid_field_value(value, expected):
                raise SchemaViolation(
                    f"节点 {node_type} 的字段 {key} 不满足类型 {expected}"
                )
        # 概念目录节点（Cause/TriggerObject/Mechanism/FaultType）：code 必须出自目录。
        catalog = getattr(spec, "catalog", None)
        if catalog:
            table = self.schema.catalogs.get(catalog) if self.schema else None
            if table:
                code = properties.get("code")
                if code is not None and code not in table:
                    raise SchemaViolation(
                        f"节点 {node_type} 的代码 {code!r} 不在目录 {catalog} 内"
                    )
                # name 若填写，必须与目录中文名逐字一致，不得自造名称。
                name = properties.get("name")
                if name is not None and code in table and name != table[code]:
                    raise SchemaViolation(
                        f"节点 {node_type} 的名称 {name!r} 与目录代码 {code!r} "
                        f"对应名称 {table[code]!r} 不一致"
                    )

    def validate_relation(
        self,
        relation_type: str,
        from_type: str,
        to_type: str,
        *,
        from_asset_class: str | None = None,
        to_asset_class: str | None = None,
    ) -> None:
        """校验关系的类型组合；``PART_OF`` 额外校验父子类一致性。

        **端点解析**：关系声明里的端点可能写成具体节点类型（``Event``），
        也可能写成**泛型端点**（``Asset``）——后者表示「任意资产域节点」。
        因此校验时要把具体节点类型映射回它所属的资产域再比对。
        """

        spec = self.schema.relation_type(relation_type)
        if from_type not in spec.from_types and not self._is_generic_endpoint(
            spec.from_types, from_type
        ):
            raise SchemaViolation(
                f"关系 {relation_type} 不允许来源类型 {from_type}"
            )
        if to_type not in spec.to_types and not self._is_generic_endpoint(
            spec.to_types, to_type
        ):
            raise SchemaViolation(
                f"关系 {relation_type} 不允许目标类型 {to_type}"
            )
        if relation_type != "PART_OF":
            return
        if from_asset_class is None or to_asset_class is None:
            return
        # 父类必须是子类的祖先（``asset_class_ancestors`` 含自身）。
        ancestors = self.schema.asset_class_ancestors(from_asset_class)
        if to_asset_class not in ancestors:
            raise SchemaViolation(
                f"PART_OF 的父子类不一致：{from_asset_class} 的父类必须是其祖先，"
                f"实际为 {to_asset_class}"
            )

    def _is_generic_endpoint(self, endpoints: tuple[str, ...], node_type: str) -> bool:
        """判断具体节点类型是否匹配某个**泛型端点**。

        泛型端点目前只有 ``Asset``——它表示「任意 ``scope == asset`` 的节点」。
        """

        if "Asset" not in endpoints:
            return False
        try:
            spec = self.schema.node_type(node_type)
        except SchemaError:
            return False
        return spec.scope == "asset"

    def validate_assertion(self, assertion: dict[str, Any]) -> None:
        """校验一条关系断言的受控词表字段。"""

        vocab = self._vocab
        for key, vocab_name in ASSERTION_FIELDS:
            if key not in assertion:
                continue
            allowed = getattr(vocab, vocab_name)
            value = assertion[key]
            if not isinstance(value, str) or value not in allowed:
                raise SchemaViolation(f"断言字段 {key} 取值 {value!r} 不合法")
        stage = assertion.get("available_stage")
        if stage is not None:
            if not isinstance(stage, str) or stage not in vocab.stage_ranges:
                raise SchemaViolation(f"断言字段 available_stage 取值 {stage!r} 不合法")
        step = assertion.get("available_step")
        if step is not None:
            if type(step) is not int or step < 0:
                raise SchemaViolation(f"断言字段 available_step 取值 {step!r} 不合法")
            if stage is not None:
                lo, hi = vocab.stage_ranges[stage]
                if not lo <= step <= hi:
                    raise SchemaViolation(
                        f"断言字段 available_step 取值 {step!r} 不在阶段 {stage} 区间 [{lo},{hi}] 内"
                    )

    def validate_observation(
        self, node_type: str, properties: dict[str, Any]
    ) -> None:
        """校验观测/环境节点：``feature_code`` 必须在注册表里，取值须合法。"""

        self.validate_node(node_type, properties)
        feature_code = properties.get("feature_code")
        if feature_code is None:
            return
        spec = self.feature(feature_code)
        value = properties.get("value")
        if value is not None and not valid_scalar(value, spec.value_type):
            raise SchemaViolation(
                f"观测特征 {feature_code} 的取值不满足类型 {spec.value_type}"
            )
        if spec.values and isinstance(value, str) and value not in spec.values:
            raise SchemaViolation(
                f"观测特征 {feature_code} 取值 {value!r} 不在允许集合内"
            )
        unit = properties.get("unit")
        if unit is not None and spec.unit is not None and unit != spec.unit:
            raise SchemaViolation(
                f"观测特征 {feature_code} 的单位应为 {spec.unit}，实际为 {unit}"
            )

    # ---------- 启用层 ----------

    def enabled_layers(self, material_backed: Iterable[str] = ()) -> list[str]:
        """当前启用的层。

        必需层恒启用；可选层**仅当**该子域确有已发布材料时启用
        （BASE-19：覆盖清单随材料增减，不预设）。
        """

        return self.schema.enabled_layers(material_backed)

    def enabled_node_types(
        self, material_backed: Iterable[str] = ()
    ) -> dict[str, Any]:
        enabled = set(self.enabled_layers(material_backed))
        return {
            name: spec
            for name, spec in self.schema.node_types().items()
            if spec.layer in enabled
        }

    def enabled_relation_types(
        self, material_backed: Iterable[str] = ()
    ) -> dict[str, Any]:
        enabled = set(self.enabled_layers(material_backed))
        return {
            name: spec
            for name, spec in self.schema.relation_types().items()
            if spec.layer in enabled
        }

    def enabled_features(
        self, material_backed: Iterable[str] = ()
    ) -> dict[str, FeatureSpec]:
        enabled = set(self.enabled_layers(material_backed))
        return {
            code: spec for code, spec in self._features.items() if spec.layer in enabled
        }
