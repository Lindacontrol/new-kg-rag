"""诊断服务：任务/报告生命周期、权限与落库。

任务与报告共用 ``diagnosis_reports`` 一行：
执行中为 RUNNING，完成即报告（COMPLETE / FAILED / CANCELLED）。
报告属于创建者，管理员可查看全部（FR-DG-06）。
"""
from __future__ import annotations

import uuid
from datetime import datetime, timezone
from typing import Any

from sqlalchemy import text

from app.services.audit import AuditRepository
from app.services.diagnosis.contracts import ContractViolation, validate
from app.services.diagnosis.graph import DiagnosisMachine
from app.services.diagnosis.scope import ReleaseKnowledgeScope
from app.services.diagnosis.state import Budget
from app.services.diagnosis.tools import ReadOnlyTools


class DiagnosisError(RuntimeError):
    def __init__(self, message: str, status_code: int = 400):
        super().__init__(message)
        self.status_code = status_code


def _now() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


def _json(value: Any) -> str:
    import json
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"), allow_nan=False,
                      default=lambda o: o.as_dict() if hasattr(o, "as_dict") else str(o))


class DiagnosisService:
    def __init__(self, connection, settings, *, provider=None, vision_provider=None,
                 machine_factory=None) -> None:
        self.connection = connection
        self.settings = settings
        self.provider = provider
        self.vision_provider = vision_provider
        self._machine_factory = machine_factory

    # ---------- 权限 ----------

    @staticmethod
    def _actor(actor) -> Any:
        try:
            return actor.user
        except AttributeError as exc:
            raise DiagnosisError("未认证", 401) from exc

    def _owned(self, report_id: str, actor) -> dict[str, Any]:
        user = self._actor(actor)
        row = self.connection.execute(text(
            "SELECT * FROM diagnosis_reports WHERE report_id=:id"), {"id": report_id}
        ).mappings().first()
        if row is None:
            raise DiagnosisError("诊断报告不存在", 404)
        if row["owner_id"] != user.user_id and user.role != "admin":
            raise DiagnosisError("诊断报告不存在", 404)
        return dict(row)

    # ---------- 构造 ----------

    def _scope(self) -> ReleaseKnowledgeScope:
        return ReleaseKnowledgeScope(self.connection)

    def _machine(self, scope: ReleaseKnowledgeScope, target_subdomain: str) -> DiagnosisMachine:
        if self._machine_factory is not None:
            return self._machine_factory(ReadOnlyTools(scope))
        budget = Budget(
            max_rounds=int(getattr(self.settings, "agent_max_rounds", 8)),
            max_tool_calls=int(getattr(self.settings, "agent_max_tool_calls", 12)),
        )
        provider = self._provider()
        return DiagnosisMachine(
            ReadOnlyTools(scope), provider=provider, budget=budget,
            target_subdomain=target_subdomain,
            subdomain_of=self._subdomain_of(scope),
        )

    def _provider(self):
        if self.provider is not None:
            return self.provider
        try:
            from app.services.qa.providers import TextProvider
            return TextProvider(settings=self.settings)
        except Exception:
            return None

    @staticmethod
    def _subdomain_of(scope: ReleaseKnowledgeScope):
        """证据子域：文本单元自带；图谱主体从节点属性取，缺失时按输电默认。"""

        unit_subdomain = {unit.unit_id: unit.subdomain for unit in scope.units()}
        subject_subdomain = {subject.node_id: subject.subdomain for subject in scope.subjects()}

        def lookup(identifier: str) -> str:
            return unit_subdomain.get(identifier) or subject_subdomain.get(identifier) or "transmission"

        return lookup

    def _vision_observation(self, images: list[bytes], query: str) -> tuple[str, str]:
        """返回 (视觉观察, 不可用说明)。观察与历史知识严格分开。"""

        if not images:
            return "", ""
        if self.vision_provider is None:
            return "", "视觉服务不可用，已降级为纯文本诊断。"
        try:
            result = self.vision_provider.analyze(
                images,
                query + "\n请只描述图片中你实际看到的现场情况，不要推断。",
            )
        except Exception:
            return "", "视觉服务调用失败，已降级为纯文本诊断。"
        from app.services.qa.output_parse import output_text

        content = result.get("content") if isinstance(result, dict) else result
        text = output_text(content).strip()
        return text, ""

    # ---------- 任务 ----------

    def create_task(self, actor, *, mode: str, query: str, images: list[bytes] | None = None,
                    device_subdomain: str | None = None) -> dict[str, Any]:
        user = self._actor(actor)
        if mode not in ("FAULT", "DEFECT"):
            raise DiagnosisError("诊断模式必须是 FAULT 或 DEFECT")
        query = (query or "").strip()
        if not query:
            raise DiagnosisError("请输入现象描述")
        images = images or []
        if not getattr(self.settings, "agent_enabled", True):
            raise DiagnosisError("诊断功能未启用", 503)

        report_id = "diag:" + uuid.uuid4().hex
        now = _now()
        self.connection.execute(text(
            "INSERT INTO diagnosis_reports (report_id, owner_id, diagnosis_mode, title,"
            " input_summary, output_json, status, model_usage_json, created_at)"
            " VALUES (:id, :owner, :mode, :title, :summary, :output, 'RUNNING', :usage, :now)"),
            {"id": report_id, "owner": user.user_id, "mode": mode,
             "title": query[:80], "summary": query[:2000], "output": _json({}),
             "usage": _json({}), "now": now})

        scope = self._scope()
        target = device_subdomain or "transmission"
        observation, vision_note = self._vision_observation(images, query)
        machine = self._machine(scope, target)
        state = machine.run(mode=mode, query=query, image_count=len(images),
                            visual_observation=observation)
        trace = [entry.as_dict() for entry in machine.tools.trace]

        status = "CANCELLED" if state.get("cancelled") else "COMPLETE"
        if state.get("error"):
            status = "FAILED"
        if state.get("budget_exhausted") and status == "COMPLETE" and not state.get("conclusion"):
            status = "COMPLETE"
        conclusion = dict(state.get("conclusion") or {})
        if vision_note:
            conclusion.setdefault("missing_information", [])
            conclusion["missing_information"] = list(conclusion.get("missing_information", [])) + [vision_note]
        if state.get("budget_reason"):
            conclusion["budget_reason"] = state["budget_reason"]
        conclusion["evidence_level_note"] = conclusion.get("evidence_level_note", "")

        output = {
            "mode": mode,
            "evidence": state.get("evidence", []),
            "inapplicable_evidence": state.get("inapplicable_evidence", []),
            "hypotheses": state.get("hypotheses", []),
            "conflicts": state.get("conflicts", []),
            "missing_information": state.get("missing", []),
            "steps": state.get("steps", []),
            "tool_trace": trace,
            "release_id": scope.release_id,
            "rounds": state.get("rounds", 0),
            "tool_calls": state.get("tool_calls", 0),
            "conclusion": conclusion,
        }
        if state.get("error"):
            output["error"] = state["error"]

        usage = {"rounds": state.get("rounds", 0), "tool_calls": state.get("tool_calls", 0)}
        self.connection.execute(text(
            "UPDATE diagnosis_reports SET output_json=:output, status=:status,"
            " model_usage_json=:usage WHERE report_id=:id"),
            {"output": _json(output), "status": status, "usage": _json(usage), "id": report_id})
        return {"report_id": report_id, "status": status, "mode": mode,
                "release_id": scope.release_id, "conclusion": conclusion}

    # ---------- 查询与取消 ----------

    def get_task(self, actor, report_id: str) -> dict[str, Any]:
        row = self._owned(report_id, actor)
        import json
        output = row["output_json"]
        if isinstance(output, str):
            output = json.loads(output)
        return {
            "report_id": row["report_id"],
            "owner_id": row["owner_id"],
            "mode": row["diagnosis_mode"],
            "title": row["title"],
            "status": row["status"],
            "created_at": row["created_at"].isoformat() if row["created_at"] else None,
            "steps": (output or {}).get("steps", []),
            "tool_trace": (output or {}).get("tool_trace", []),
            "conclusion": (output or {}).get("conclusion", {}),
            "error": (output or {}).get("error", ""),
        }

    def cancel_task(self, actor, report_id: str) -> dict[str, Any]:
        row = self._owned(report_id, actor)
        if row["status"] != "RUNNING":
            return {"report_id": report_id, "status": row["status"], "cancelled": False}
        now = _now()
        self.connection.execute(text(
            "UPDATE diagnosis_reports SET status='CANCELLED' WHERE report_id=:id"),
            {"id": report_id})
        AuditRepository(self.connection).record(
            actor_id=row["owner_id"], actor_role=self._actor(actor).role,
            action="diagnosis.cancel", object_kind="diagnosis_report",
            object_id=report_id, outcome="ALLOWED", occurred_at=now)
        return {"report_id": report_id, "status": "CANCELLED", "cancelled": True}

    def list_reports(self, actor, *, limit: int = 50, offset: int = 0,
                     status: str | None = None, object_keyword: str | None = None,
                     mode: str | None = None) -> dict[str, Any]:
        """报告列表：倒序、按状态/故障对象筛选、分页（FR-RPT-01）。

        普通用户只看本人报告，管理员可看全部。
        """

        user = self._actor(actor)
        limit = max(1, min(int(limit), 200))
        offset = max(0, int(offset))
        conditions: list[str] = []
        params: dict[str, Any] = {}
        if user.role != "admin":
            conditions.append("owner_id=:owner")
            params["owner"] = user.user_id
        if status:
            if status not in ("RUNNING", "COMPLETE", "FAILED", "CANCELLED"):
                raise DiagnosisError(f"不支持的报告状态：{status}", 400)
            conditions.append("status=:status")
            params["status"] = status
        if mode:
            if mode not in ("FAULT", "DEFECT"):
                raise DiagnosisError(f"不支持的诊断模式：{mode}", 400)
            conditions.append("diagnosis_mode=:mode")
            params["mode"] = mode
        if object_keyword and object_keyword.strip():
            # 「故障对象」是标题与输入摘要里出现的设备/线路标识。
            keyword = f"%{object_keyword.strip()}%"
            conditions.append("(title LIKE :keyword OR input_summary LIKE :keyword)")
            params["keyword"] = keyword
        where = ("WHERE " + " AND ".join(conditions)) if conditions else ""
        total = int(self.connection.execute(
            text(f"SELECT COUNT(*) FROM diagnosis_reports {where}"), params).scalar_one())
        rows = self.connection.execute(
            text("SELECT report_id, owner_id, diagnosis_mode, title, status, created_at"
                 f" FROM diagnosis_reports {where}"
                 " ORDER BY created_at DESC, report_id DESC LIMIT :limit OFFSET :offset"),
            {**params, "limit": limit, "offset": offset},
        ).mappings()
        reports = [{"report_id": r["report_id"], "owner_id": r["owner_id"],
                    "mode": r["diagnosis_mode"], "title": r["title"],
                    "status": r["status"],
                    "created_at": r["created_at"].isoformat() if r["created_at"] else None}
                   for r in rows]
        return {"reports": reports, "total": total, "limit": limit, "offset": offset}

    def get_report(self, actor, report_id: str) -> dict[str, Any]:
        row = self._owned(report_id, actor)
        import json
        output = row["output_json"]
        if isinstance(output, str):
            output = json.loads(output)
        return {"report_id": row["report_id"], "owner_id": row["owner_id"],
                "mode": row["diagnosis_mode"], "title": row["title"],
                "status": row["status"], "input_summary": row["input_summary"],
                "output": output, "model_usage": json.loads(row["model_usage_json"] or "{}"),
                "created_at": row["created_at"].isoformat() if row["created_at"] else None}

    def export_report(self, actor, report_id: str, *, fmt: str = "md") -> tuple[str, bytes, str]:
        """导出报告。返回 ``(media_type, content, filename)``。

        归属规则与查看一致（创建者本人，管理员可看全部）；
        内容遵循不溯源约定，不含原文引用与来源路径（FR-RPT-02）。
        """

        from app.services.reports.export import render_markdown, render_pdf

        report = self.get_report(actor, report_id)
        markdown = render_markdown(report)
        safe_id = report_id.replace(":", "-").replace("/", "-")
        if fmt in ("md", "markdown"):
            return "text/markdown; charset=utf-8", markdown.encode("utf-8"), f"{safe_id}.md"
        if fmt == "pdf":
            return "application/pdf", render_pdf(markdown), f"{safe_id}.pdf"
        raise DiagnosisError(f"不支持的导出格式：{fmt}", 400)

    # ---------- 运检建议 ----------

    def maintenance_advice(self, actor, *, device_category: str, description: str,
                           test_values: list[dict[str, Any]] | None = None,
                           defect_grade: str | None = None) -> dict[str, Any]:
        self._actor(actor)
        scope = self._scope()
        tools = ReadOnlyTools(scope)
        query = f"{device_category} {description}"
        try:
            result = tools.invoke("search_knowledge", {"query": query, "limit": 5})
        except Exception:
            result = {"results": []}
        hits = result.get("results", [])
        test_values = test_values or []
        has_criteria = any(item.get("criterion") for item in test_values)
        if not hits and not has_criteria:
            return validate("MAINTENANCE", {
                "recommended_disposal": None, "basis": [],
                "supplementary_information": ["该设备类别的缺陷描述与试验判定标准"],
                "insufficient": True,
                "insufficient_reason": "依据不足，无法给出处置建议",
            })
        basis = [f"知识单元 {hit['unit_id']}（证据等级 {hit['evidence_level']}）" for hit in hits]
        if defect_grade:
            basis.append(f"已给缺陷等级：{defect_grade}")
        disposal = "带电检测" if not has_criteria else "停电试验"
        try:
            return validate("MAINTENANCE", {
                "recommended_disposal": disposal, "basis": basis,
                "supplementary_information": [] if has_criteria else ["试验值对应的判定标准"],
                "insufficient": False,
            })
        except ContractViolation as exc:
            raise DiagnosisError(str(exc), 500) from exc

    def inspection_guidance(self, actor, *, device_category: str,
                            scenario: str = "例行巡视") -> dict[str, Any]:
        self._actor(actor)
        scope = self._scope()
        tools = ReadOnlyTools(scope)
        try:
            result = tools.invoke("search_knowledge", {"query": f"{device_category} 巡视", "limit": 5})
        except Exception:
            result = {"results": []}
        procedure_hits = [hit for hit in result.get("results", [])
                          if hit.get("evidence_level") in ("procedure", "standard")]
        if not procedure_hits:
            return validate("INSPECTION", {
                "device": device_category, "scenario": scenario, "items": [],
                "parameters": [], "standard_available": False,
                "unavailable_reason": "本库缺少该设备的巡视标准",
            })
        items = [{"item": f"依据知识单元 {hit['unit_id']} 的巡视要求",
                  "criterion": hit.get("text", "")[:200],
                  "abnormal_handling": "按现行规程处置"}
                 for hit in procedure_hits]
        return validate("INSPECTION", {
            "device": device_category, "scenario": scenario, "items": items,
            "parameters": [], "standard_available": True,
        })


__all__ = ["DiagnosisError", "DiagnosisService"]
