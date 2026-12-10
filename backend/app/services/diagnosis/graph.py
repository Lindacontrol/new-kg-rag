"""LangGraph 诊断状态机（FR-DG-02）。

节点：意图解析 → 证据检索 → 形成假设 → 逐假设核验（循环）→ 冲突与不足检测
      → [缺陷模式] 等级评估 → 结论生成。

每一步都写进 ``steps``，供界面与报告读取；轮次与工具次数受预算限制，
超限以「证据不足」结束并写明原因。
"""
from __future__ import annotations

import json
import re
from typing import Any, Callable

from langgraph.graph import END, StateGraph

from app.services.diagnosis.state import Budget, DiagnosisState
from app.services.diagnosis.tools import ReadOnlyTools, ToolDenied

# 设备/现象关键词 → 假设名称（无模型时的确定性回退）。
_CAUSE_KEYWORDS = {
    "绝缘闪络": ("闪络", "放电", "击穿", "绝缘子"),
    "异物短路": ("异物", "漂浮物", "风筝", "塑料布", "短路"),
    "鸟害": ("鸟", "鸟粪", "鸟巢"),
    "外力破坏": ("外力", "施工", "机械", "吊车", "挖掘", "破坏"),
    "雷击": ("雷", "落雷", "雷击"),
    "覆冰舞动": ("覆冰", "舞动", "冰"),
    "设备老化": ("老化", "劣化", "锈蚀", "裂纹"),
}
_CONFLICT_WORDS = ("排除", "未见", "没有发现", "不成立", "无异常")


def _ask_json(provider: Any, prompt: str) -> dict[str, Any] | None:
    """让模型输出 JSON；不合规就返回 None 走确定性回退。"""

    if provider is None:
        return None
    try:
        raw = provider.generate([{"role": "user", "content": prompt}])
    except Exception:
        return None
    content = raw.get("content") if isinstance(raw, dict) else raw
    if not isinstance(content, str):
        return None
    text = content.strip()
    if text.startswith("```"):
        text = re.sub(r"^```(?:json)?\s*|\s*```$", "", text, flags=re.I)
    try:
        parsed = json.loads(text)
    except (json.JSONDecodeError, TypeError):
        return None
    return parsed if isinstance(parsed, dict) else None


def _guess_device(query: str) -> str:
    for word in ("线路", "变压器", "断路器", "隔离开关", "电缆", "母线", "互感器", "避雷器"):
        if word in query:
            return word
    return ""


def _heuristic_hypotheses(texts: list[str]) -> list[str]:
    joined = "\n".join(texts)
    names = [name for name, words in _CAUSE_KEYWORDS.items() if any(w in joined for w in words)]
    return names[:4]


class DiagnosisMachine:
    """把工具、模型与预算装配成一张可执行的图。"""

    def __init__(
        self,
        tools: ReadOnlyTools,
        *,
        provider: Any = None,
        budget: Budget | None = None,
        target_subdomain: str = "transmission",
        subdomain_of: Callable[[str], str] | None = None,
    ) -> None:
        self.tools = tools
        self.provider = provider
        self.budget = budget or Budget()
        self.target_subdomain = target_subdomain
        self.subdomain_of = subdomain_of or (lambda _: target_subdomain)
        self._graph = self._build()

    # ---------- 入口 ----------

    def run(self, *, mode: str, query: str, image_count: int = 0,
            visual_observation: str = "", visual_conflict: str = "") -> DiagnosisState:
        initial: DiagnosisState = {
            "mode": mode,  # type: ignore[typeddict-item]
            "query": query,
            "image_count": image_count,
            "visual_observation": visual_observation,
            "visual_conflict": visual_conflict,
            "steps": [],
            "evidence": [],
            "inapplicable_evidence": [],
            "hypotheses": [],
            "conflicts": [],
            "missing": [],
            "grade": None,
            "conclusion": {},
            "rounds": 0,
            "tool_calls": 0,
            "budget_exhausted": False,
            "budget_reason": "",
            "error": "",
            "cancelled": False,
        }
        return self._graph.invoke(initial)

    # ---------- 图 ----------

    def _build(self):
        graph = StateGraph(DiagnosisState)
        graph.add_node("intent", self._intent)
        graph.add_node("retrieve", self._retrieve)
        graph.add_node("hypothesize", self._hypothesize)
        graph.add_node("verify", self._verify)
        graph.add_node("conflict", self._conflict)
        graph.add_node("grade", self._grade)
        graph.add_node("conclude", self._conclude)

        graph.set_entry_point("intent")
        graph.add_edge("intent", "retrieve")
        graph.add_edge("retrieve", "hypothesize")
        graph.add_edge("hypothesize", "verify")
        graph.add_conditional_edges("verify", self._after_verify,
                                    {"verify": "verify", "conflict": "conflict"})
        graph.add_conditional_edges("conflict", self._after_conflict,
                                    {"grade": "grade", "conclude": "conclude"})
        graph.add_edge("grade", "conclude")
        graph.add_edge("conclude", END)
        return graph.compile()

    # ---------- 节点 ----------

    def _step(self, state: DiagnosisState, name: str, summary: str, **detail: Any) -> list[dict[str, Any]]:
        return list(state.get("steps", [])) + [{"step": name, "summary": summary, **detail}]

    def _intent(self, state: DiagnosisState) -> dict[str, Any]:
        query = str(state.get("query", "")).strip()
        device = _guess_device(query)
        steps = self._step(state, "intent", f"解析输入：{state.get('mode')}，设备提示“{device or '未指定'}”")
        update: dict[str, Any] = {"device_hint": device, "steps": steps, "rounds": int(state.get("rounds", 0)) + 1}
        observation = str(state.get("visual_observation", "")).strip()
        if observation:
            # 视觉观察是“当前输入证据”，与历史知识严格分开。
            evidence = list(state.get("evidence", []))
            evidence.append({"unit_id": "image:observation", "text": observation,
                             "subdomain": self.target_subdomain, "evidence_level": "input",
                             "applicable": True, "note": "视觉观察（当前输入）"})
            update["evidence"] = evidence
            steps = self._step({**state, "steps": steps}, "intent", "已纳入图片视觉观察作为当前输入证据")
            update["steps"] = steps
        if state.get("visual_conflict"):
            update["conflicts"] = [str(state["visual_conflict"])]
        return update

    def _retrieve(self, state: DiagnosisState) -> dict[str, Any]:
        query = str(state.get("query", ""))
        device = str(state.get("device_hint", ""))
        rounds = int(state.get("rounds", 0))
        tool_calls = int(state.get("tool_calls", 0))
        evidence = list(state.get("evidence", []))
        inapplicable = list(state.get("inapplicable_evidence", []))
        steps = list(state.get("steps", []))

        stop = self._budget_stop(state)
        if stop:
            steps.append({"step": "retrieve", "summary": "预算耗尽，停止检索", "reason": stop})
            return {"steps": steps, "budget_exhausted": True, "budget_reason": stop}
        rounds += 1

        try:
            result = self.tools.invoke("search_knowledge", {"query": query, "limit": 5})
            tool_calls += 1
        except ToolDenied as exc:
            steps.append({"step": "retrieve", "summary": f"检索被拒绝：{exc.reason}"})
            return {"steps": steps, "rounds": rounds, "tool_calls": tool_calls,
                    "error": f"检索工具被拒绝：{exc.reason}"}

        known = {item["unit_id"] for item in evidence}
        for item in result.get("results", []):
            if item["unit_id"] in known:
                continue
            subdomain = str(item.get("subdomain", ""))
            record = {"unit_id": item["unit_id"], "text": item.get("text", ""),
                      "subdomain": subdomain, "evidence_level": item.get("evidence_level", "")}
            if subdomain and subdomain != self.target_subdomain:
                inapplicable.append({**record, "applicable": False,
                                     "note": f"设备子域不匹配（证据 {subdomain} / 对象 {self.target_subdomain}）"})
            else:
                evidence.append({**record, "applicable": True})

        if device and tool_calls < self.budget.max_tool_calls:
            try:
                graph_result = self.tools.invoke("query_graph", {"entity": device, "depth": 1})
                tool_calls += 1
                if graph_result.get("matches"):
                    names = "、".join(m["name"] for m in graph_result["matches"][:3])
                    steps.append({"step": "retrieve", "summary": f"图谱命中：{names}"})
            except ToolDenied as exc:
                steps.append({"step": "retrieve", "summary": f"图谱查询被拒绝：{exc.reason}"})

        steps.append({"step": "retrieve",
                      "summary": f"检索到 {len(evidence)} 条适用证据，{len(inapplicable)} 条不适用证据"})
        return {"steps": steps, "rounds": rounds, "tool_calls": tool_calls,
                "evidence": evidence, "inapplicable_evidence": inapplicable}

    def _hypothesize(self, state: DiagnosisState) -> dict[str, Any]:
        texts = [e["text"] for e in state.get("evidence", []) if e.get("applicable", True)]
        parsed = _ask_json(self.provider, (
            "你是电力运检诊断助手。仅依据下列知识片段，给出候选原因（不要编造）。"
            '输出 JSON：{"hypotheses": ["原因1", "原因2"]}。\n\n片段：\n' + "\n".join(texts)[:6000]
        )) if texts else None
        names: list[str] = []
        if parsed and isinstance(parsed.get("hypotheses"), list):
            names = [str(n)[:100] for n in parsed["hypotheses"] if str(n).strip()]
        if not names:
            names = _heuristic_hypotheses(texts)
        hypotheses = [{"name": name, "supporting": [], "refuting": []} for name in names]
        steps = self._step(state, "hypothesize",
                           f"形成 {len(hypotheses)} 个候选假设" + ("" if hypotheses else "（证据未指向已知原因）"))
        return {"steps": steps, "hypotheses": hypotheses,
                "rounds": int(state.get("rounds", 0)) + 1}

    def _budget_stop(self, state: DiagnosisState) -> str:
        """预算是否已耗尽；返回原因或空串。"""

        rounds = int(state.get("rounds", 0))
        tool_calls = int(state.get("tool_calls", 0))
        if rounds >= self.budget.max_rounds:
            return f"轮次预算耗尽（{rounds}/{self.budget.max_rounds}）"
        if tool_calls >= self.budget.max_tool_calls:
            return f"工具调用预算耗尽（{tool_calls}/{self.budget.max_tool_calls}）"
        return ""

    def _verify(self, state: DiagnosisState) -> dict[str, Any]:
        stop = self._budget_stop(state)
        if stop:
            steps = list(state.get("steps", [])) + [
                {"step": "verify", "summary": "预算耗尽，停止核验", "reason": stop}]
            return {"steps": steps, "budget_exhausted": True, "budget_reason": stop}
        evidence = [e for e in state.get("evidence", []) if e.get("applicable", True)]
        hypotheses = [dict(h) for h in state.get("hypotheses", [])]
        for hypothesis in hypotheses:
            keywords = _CAUSE_KEYWORDS.get(hypothesis["name"], (hypothesis["name"],))
            for item in evidence:
                text = str(item.get("text", ""))
                if not any(k in text for k in keywords):
                    continue
                if any(w in text for w in _CONFLICT_WORDS):
                    hypothesis["refuting"].append(item["unit_id"])
                else:
                    hypothesis["supporting"].append(item["unit_id"])
            # 无支持也无反证的假设记为“证据缺失”，不强行排序。
            if not hypothesis["supporting"] and not hypothesis["refuting"]:
                hypothesis["unverified"] = True
        steps = self._step(state, "verify",
                           "逐假设核验完成：" + ("、".join(
                               f"{h['name']}(支持 {len(h['supporting'])}/反证 {len(h['refuting'])})" for h in hypotheses)
                               or "无假设可核验"))
        return {"steps": steps, "hypotheses": hypotheses,
                "rounds": int(state.get("rounds", 0)) + 1}

    def _after_verify(self, state: DiagnosisState) -> str:
        if state.get("budget_exhausted"):
            return "conflict"
        # 再核验一轮的收益：有假设既无支持也无反证，且预算允许。
        # 检索只发生一次，重复核验不会带来新证据，因此最多再核验一轮。
        rounds = int(state.get("rounds", 0))
        verify_runs = sum(1 for step in state.get("steps", []) if step.get("step") == "verify")
        unverified = any(h.get("unverified") for h in state.get("hypotheses", []))
        if (unverified and verify_runs < 2
                and rounds + 1 <= self.budget.max_rounds
                and int(state.get("tool_calls", 0)) < self.budget.max_tool_calls):
            return "verify"
        return "conflict"

    def _conflict(self, state: DiagnosisState) -> dict[str, Any]:
        conflicts = list(state.get("conflicts", []))
        for hypothesis in state.get("hypotheses", []):
            if hypothesis.get("supporting") and hypothesis.get("refuting"):
                conflicts.append(f"假设「{hypothesis['name']}」同时存在支持与反证证据，需进一步核验")
        missing = [f"假设「{h['name']}」无可用证据" for h in state.get("hypotheses", []) if h.get("unverified")]
        if not state.get("evidence"):
            missing.append("库内未检索到与该现象相关的知识")
        steps = self._step(state, "conflict",
                           f"冲突 {len(conflicts)} 项，缺失信息 {len(missing)} 项")
        return {"steps": steps, "conflicts": conflicts, "missing": missing,
                "rounds": int(state.get("rounds", 0)) + 1}

    def _after_conflict(self, state: DiagnosisState) -> str:
        return "grade" if state.get("mode") == "DEFECT" else "conclude"

    def _grade(self, state: DiagnosisState) -> dict[str, Any]:
        """缺陷等级评估：依据不足时不给等级。"""

        evidence = [e for e in state.get("evidence", []) if e.get("applicable", True)]
        procedure_backed = [e for e in evidence if e.get("evidence_level") in ("procedure", "standard")]
        grade: str | None = None
        basis: list[str] = []
        reason = ""
        if procedure_backed:
            parsed = _ask_json(self.provider, (
                "根据下列规程/标准片段，判断该缺陷等级。只依据片段，依据不足时 grade 给 null。"
                '输出 JSON：{"grade": "一般|严重|危急|null", "basis": ["依据要点"]}。\n\n'
                + "\n".join(e["text"][:300] for e in procedure_backed)[:4000]
            ))
            if parsed and parsed.get("grade"):
                grade = str(parsed["grade"])
                basis = [str(b) for b in parsed.get("basis", []) if str(b).strip()]
                if not basis:
                    grade = None
        if grade is None:
            reason = "库内缺少该缺陷的等级判定标准，暂不给出等级"
        steps = self._step(state, "grade",
                           f"等级评估：{grade or '未给出等级'}" + (f"（{reason}）" if reason else ""))
        return {"steps": steps, "grade": grade,
                "conclusion": {**state.get("conclusion", {}), "grade_basis": basis,
                               "grade_unavailable_reason": reason},
                "rounds": int(state.get("rounds", 0)) + 1}

    def _conclude(self, state: DiagnosisState) -> dict[str, Any]:
        evidence = [e for e in state.get("evidence", []) if e.get("applicable", True)]
        hypotheses = sorted(state.get("hypotheses", []),
                            key=lambda h: (-len(h.get("supporting", [])), h["name"]))
        supported = [h for h in hypotheses if h.get("supporting")]
        # 只统计“历史知识”证据的等级；视觉观察属于当前输入，不算知识依据。
        levels = {e.get("evidence_level") for e in evidence
                  if e.get("evidence_level") not in ("input", "")}
        level_note = ""
        if levels and levels <= {"general"}:
            level_note = "本库同类案例较少，以下为机理层面分析，不代表有同类案例支持。"
        insufficient = not supported

        if state.get("mode") == "DEFECT":
            conclusion: dict[str, Any] = {
                "summary": ("证据不足以下结论，需补充描述或试验数据。" if insufficient
                            else f"候选缺陷类型 {len(supported)} 个，按证据支持度排序。"),
                "candidate_defect_types": [
                    {"name": h["name"], "rank": index + 1,
                     "supporting": h["supporting"], "refuting": h["refuting"]}
                    for index, h in enumerate(supported)
                ],
                "grade": state.get("grade"),
                "grade_basis": state.get("conclusion", {}).get("grade_basis", []),
                "grade_unavailable_reason": state.get("conclusion", {}).get("grade_unavailable_reason", ""),
                "supplementary_tests": list(state.get("missing", [])),
                "disposal_advice": [] if insufficient else ["结合等级评估与规程条款确定处置方式"],
                "conflicts": list(state.get("conflicts", [])),
                "missing_information": list(state.get("missing", [])),
                "insufficient": insufficient,
            }
        else:
            conclusion = {
                "summary": ("当前证据不足以下结论。" if insufficient
                            else f"候选原因 {len(supported)} 个，按证据支持度排序。"),
                "candidates": [
                    {"name": h["name"], "rank": index + 1,
                     "supporting": h["supporting"], "refuting": h["refuting"],
                     "analysis": ""}
                    for index, h in enumerate(supported)
                ],
                "conflicts": list(state.get("conflicts", [])),
                "missing_information": list(state.get("missing", [])),
                "prevention_advice": [],
                "similar_cases": "",
                "evidence_level_note": level_note,
                "insufficient": insufficient,
            }
        if state.get("budget_reason"):
            conclusion["budget_reason"] = state["budget_reason"]
        steps = self._step(state, "conclude",
                           "结论生成：" + ("证据不足以下结论" if insufficient else "已生成候选与证据"))
        return {"steps": steps, "conclusion": conclusion,
                "rounds": int(state.get("rounds", 0)) + 1}


def build_diagnosis_graph(tools: ReadOnlyTools, **kwargs: Any) -> DiagnosisMachine:
    return DiagnosisMachine(tools, **kwargs)


__all__ = ["DiagnosisMachine", "build_diagnosis_graph"]
