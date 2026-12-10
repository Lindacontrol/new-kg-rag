"""诊断 Agent 的只读工具集（MCP 形态的进程内注册）。

需求 FR-DG-03：只有三类只读能力（已发布知识检索、知识图谱查询、证据核验），
不含任意 Cypher、写接口、Shell、文件或网络工具。参数白名单 + 长度校验；
越界请求拒绝并留下轨迹。

本模块不依赖数据库：知识读取通过注入的 ``KnowledgeScope`` 完成，
这样越权逻辑可以脱离数据库单测。
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Mapping, Protocol

from pydantic import BaseModel, Field, ValidationError, field_validator

MAX_QUERY_CHARS = 2000
MAX_ENTITY_CHARS = 200
MAX_DEPTH = 2
MAX_LIMIT = 50

# 任何参数里出现这些片段都视为“写/执行”意图，直接拒绝。
_FORBIDDEN_FRAGMENTS = (
    "create ", "merge ", "delete ", "set ", "detach", "drop ", "load csv",
    "call ", "apoc.", "db.", "shell", "subprocess", "os.system", "eval(",
    "exec(", "```", "drop table", "insert into", "update ", "delete from",
)


class ToolDenied(RuntimeError):
    """工具调用被拒绝（越权 / 参数非法 / 知识代不匹配）。"""

    def __init__(self, reason: str, *, tool: str, code: str = "tool_denied"):
        super().__init__(reason)
        self.tool = tool
        self.code = code
        self.reason = reason


@dataclass(frozen=True)
class EvidenceUnit:
    unit_id: str
    text: str
    subdomain: str
    evidence_level: str
    release_id: str

    def summary(self) -> dict[str, Any]:
        return {
            "unit_id": self.unit_id,
            "subdomain": self.subdomain,
            "evidence_level": self.evidence_level,
            "text": self.text[:400],
        }


@dataclass(frozen=True)
class GraphSubject:
    node_id: str
    name: str
    node_type: str
    subdomain: str

    def summary(self) -> dict[str, Any]:
        return {"node_id": self.node_id, "name": self.name,
                "node_type": self.node_type, "subdomain": self.subdomain}


class KnowledgeScope(Protocol):
    """工具可见的知识范围：只认当前活动代。"""

    @property
    def release_id(self) -> str | None: ...

    def search(self, query: str, limit: int) -> list[EvidenceUnit]: ...

    def units(self) -> list[EvidenceUnit]: ...

    def subjects(self) -> list[GraphSubject]: ...

    def neighbors(self, node_id: str, depth: int) -> list[GraphSubject]: ...

    def unit(self, unit_id: str) -> EvidenceUnit | None: ...


@dataclass
class ToolTrace:
    """每次工具调用的记录：进界面、进报告。"""

    tool: str
    arguments: dict[str, Any]
    outcome: str  # ok / denied
    code: str = ""
    reason: str = ""
    detail: dict[str, Any] = field(default_factory=dict)

    def as_dict(self) -> dict[str, Any]:
        record = {"tool": self.tool, "arguments": self.arguments, "outcome": self.outcome}
        if self.code:
            record["code"] = self.code
        if self.reason:
            record["reason"] = self.reason
        if self.detail:
            record["detail"] = self.detail
        return record


class SearchKnowledgeArgs(BaseModel):
    query: str = Field(min_length=1, max_length=MAX_QUERY_CHARS)
    limit: int = Field(default=5, ge=1, le=MAX_LIMIT)


class QueryGraphArgs(BaseModel):
    entity: str = Field(min_length=1, max_length=MAX_ENTITY_CHARS)
    depth: int = Field(default=1, ge=1, le=MAX_DEPTH)


class VerifyEvidenceArgs(BaseModel):
    unit_id: str = Field(min_length=1, max_length=128)

    @field_validator("unit_id")
    @classmethod
    def _no_cypher(cls, value: str) -> str:
        if any(fragment in value.lower() for fragment in _FORBIDDEN_FRAGMENTS):
            raise ValueError("unit_id 含非法内容")
        return value


def _guard_text(tool: str, values: Mapping[str, Any]) -> None:
    for key, value in values.items():
        if isinstance(value, str) and any(fragment in value.lower() for fragment in _FORBIDDEN_FRAGMENTS):
            raise ToolDenied(f"参数 {key} 含写操作或代码执行片段", tool=tool, code="forbidden_argument")


class ReadOnlyTools:
    """三类只读工具的进程内实现。

    ``invoke`` 是唯一入口：参数校验 → 范围校验 → 读取 → 记录轨迹。
    被拒的调用也会记录，且不产生任何写入。
    """

    def __init__(self, scope: KnowledgeScope) -> None:
        self.scope = scope
        self.trace: list[ToolTrace] = []
        self.registry = {
            "search_knowledge": (SearchKnowledgeArgs, self._search_knowledge),
            "query_graph": (QueryGraphArgs, self._query_graph),
            "verify_evidence": (VerifyEvidenceArgs, self._verify_evidence),
        }

    # ---------- 入口 ----------

    def names(self) -> list[str]:
        return sorted(self.registry)

    def invoke(self, tool: str, arguments: Mapping[str, Any] | None = None) -> dict[str, Any]:
        arguments = dict(arguments or {})
        if tool not in self.registry:
            self._denied(tool, arguments, "工具不在只读白名单内", code="unknown_tool")
        model, handler = self.registry[tool]
        try:
            _guard_text(tool, arguments)
            parsed = model(**arguments)
        except ToolDenied as exc:
            self._denied(tool, arguments, exc.reason, code=exc.code)
        except ValidationError as exc:
            self._denied(tool, arguments, f"参数不合规：{exc.errors()[0].get('msg', 'invalid')}", code="invalid_arguments")
        if self.scope.release_id is None:
            self._denied(tool, arguments, "当前没有已发布的知识代", code="no_active_release")
        try:
            result = handler(parsed)
        except ToolDenied as exc:
            self._denied(tool, arguments, exc.reason, code=exc.code)
        self.trace.append(ToolTrace(tool, arguments, "ok", detail={"count": _count(result)}))
        return result

    # ---------- 工具 ----------

    def _search_knowledge(self, args: SearchKnowledgeArgs) -> dict[str, Any]:
        units = self.scope.search(args.query, args.limit)
        return {"release_id": self.scope.release_id,
                "results": [unit.summary() for unit in units]}

    def _query_graph(self, args: QueryGraphArgs) -> dict[str, Any]:
        needle = args.entity.strip().lower()
        matches = [s for s in self.scope.subjects() if needle in s.name.lower() or needle == s.node_id.lower()]
        if not matches:
            return {"release_id": self.scope.release_id, "matches": [], "neighbors": []}
        target = matches[0]
        neighbors = self.scope.neighbors(target.node_id, args.depth)
        return {"release_id": self.scope.release_id,
                "matches": [m.summary() for m in matches[:5]],
                "neighbors": [n.summary() for n in neighbors]}

    def _verify_evidence(self, args: VerifyEvidenceArgs) -> dict[str, Any]:
        unit = self.scope.unit(args.unit_id)
        if unit is None:
            raise ToolDenied("证据不在当前知识代内", tool="verify_evidence", code="out_of_scope")
        return {"unit_id": unit.unit_id, "release_id": unit.release_id,
                "evidence_level": unit.evidence_level, "subdomain": unit.subdomain}

    # ---------- 轨迹 ----------

    def _denied(self, tool: str, arguments: Mapping[str, Any], reason: str, *, code: str) -> None:
        self.trace.append(ToolTrace(tool, dict(arguments), "denied", code=code, reason=reason))
        raise ToolDenied(reason, tool=tool, code=code)


def _count(result: Any) -> int:
    if isinstance(result, dict):
        for key in ("results", "neighbors", "matches"):
            if isinstance(result.get(key), list):
                return len(result[key])
        return len(result)
    if isinstance(result, list):
        return len(result)
    return 1


__all__ = [
    "EvidenceUnit",
    "GraphSubject",
    "KnowledgeScope",
    "ReadOnlyTools",
    "ToolDenied",
    "ToolTrace",
]
