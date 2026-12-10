"""诊断工作台 API（P6）。

任务与报告共用 ``diagnosis_reports``；报告属于创建者，管理员可看全部。
路由只做参数校验与权限接线，业务在 ``DiagnosisService``。
"""
from __future__ import annotations

import base64
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Response
from pydantic import BaseModel, Field

from app.services.diagnosis.service import DiagnosisError, DiagnosisService


class TaskBody(BaseModel):
    mode: str = Field(pattern="^(FAULT|DEFECT)$")
    query: str = Field(min_length=1, max_length=12000)
    attachments: list[str] = Field(default_factory=list, max_length=4)
    device_subdomain: str | None = Field(default=None, max_length=64)


class MaintenanceBody(BaseModel):
    device_category: str = Field(min_length=1, max_length=100)
    description: str = Field(min_length=1, max_length=4000)
    test_values: list[dict[str, Any]] = Field(default_factory=list, max_length=20)
    defect_grade: str | None = Field(default=None, max_length=16)


class InspectionBody(BaseModel):
    device_category: str = Field(min_length=1, max_length=100)
    scenario: str = Field(default="例行巡视", max_length=16)


def _http(exc: DiagnosisError) -> HTTPException:
    return HTTPException(exc.status_code, detail={"code": "diagnosis_error", "message": str(exc)})


def _images(attachments: list[str]) -> list[bytes]:
    try:
        return [base64.b64decode(item, validate=True) for item in attachments]
    except Exception as exc:
        raise HTTPException(400, detail={"code": "invalid_attachment",
                                         "message": "图片附件必须是 base64"}) from exc


def create_diagnosis_router(get_connection, current_user, require_csrf, settings, *,
                             provider=None, vision_provider=None) -> APIRouter:
    router = APIRouter(prefix="/diagnosis", tags=["diagnosis"])

    def service(connection) -> DiagnosisService:
        return DiagnosisService(connection, settings, provider=provider,
                                vision_provider=vision_provider)

    @router.post("/tasks", dependencies=[Depends(require_csrf)])
    def create_task(body: TaskBody, actor=Depends(current_user), connection=Depends(get_connection)):
        try:
            return service(connection).create_task(
                actor, mode=body.mode, query=body.query,
                images=_images(body.attachments), device_subdomain=body.device_subdomain)
        except DiagnosisError as exc:
            raise _http(exc) from exc

    @router.get("/tasks/{report_id}")
    def get_task(report_id: str, actor=Depends(current_user), connection=Depends(get_connection)):
        try:
            return service(connection).get_task(actor, report_id)
        except DiagnosisError as exc:
            raise _http(exc) from exc

    @router.post("/tasks/{report_id}/cancel", dependencies=[Depends(require_csrf)])
    def cancel_task(report_id: str, actor=Depends(current_user), connection=Depends(get_connection)):
        try:
            return service(connection).cancel_task(actor, report_id)
        except DiagnosisError as exc:
            raise _http(exc) from exc

    @router.get("/reports")
    def list_reports(limit: int = 50, offset: int = 0, status: str | None = None,
                     object_keyword: str | None = None, mode: str | None = None,
                     actor=Depends(current_user), connection=Depends(get_connection)):
        try:
            return service(connection).list_reports(
                actor, limit=limit, offset=offset, status=status,
                object_keyword=object_keyword, mode=mode)
        except DiagnosisError as exc:
            raise _http(exc) from exc

    @router.get("/reports/{report_id}/export.{fmt}")
    def export_report(report_id: str, fmt: str, actor=Depends(current_user),
                      connection=Depends(get_connection)):
        try:
            media_type, content, filename = service(connection).export_report(actor, report_id, fmt=fmt)
        except DiagnosisError as exc:
            raise _http(exc) from exc
        return Response(content=content, media_type=media_type,
                        headers={"Content-Disposition": f'attachment; filename="{filename}"'})

    @router.get("/reports/{report_id}")
    def get_report(report_id: str, actor=Depends(current_user), connection=Depends(get_connection)):
        try:
            return service(connection).get_report(actor, report_id)
        except DiagnosisError as exc:
            raise _http(exc) from exc

    @router.post("/maintenance-advice", dependencies=[Depends(require_csrf)])
    def maintenance_advice(body: MaintenanceBody, actor=Depends(current_user),
                           connection=Depends(get_connection)):
        try:
            return service(connection).maintenance_advice(
                actor, device_category=body.device_category, description=body.description,
                test_values=body.test_values, defect_grade=body.defect_grade)
        except DiagnosisError as exc:
            raise _http(exc) from exc

    @router.post("/inspection-guidance", dependencies=[Depends(require_csrf)])
    def inspection_guidance(body: InspectionBody, actor=Depends(current_user),
                            connection=Depends(get_connection)):
        try:
            return service(connection).inspection_guidance(
                actor, device_category=body.device_category, scenario=body.scenario)
        except DiagnosisError as exc:
            raise _http(exc) from exc

    return router


__all__ = ["create_diagnosis_router"]
