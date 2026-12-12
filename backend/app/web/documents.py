"""Admin-only document import and review API."""
from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from pydantic import BaseModel, Field
from app.services.documents.workflow import DocumentWorkflow


class CandidateEdit(BaseModel):
    revision: int = Field(ge=1)
    candidate: dict

class PublishRequest(BaseModel):
    revision: int = Field(ge=1)
    selected_events: list[str]
    excluded_events: list[str] = Field(default_factory=list)
    idempotency_key: str = Field(min_length=1, max_length=128)


def create_documents_router(get_connection, settings, current_user, require_csrf, *, workflow_factory=None):
    router = APIRouter(prefix="/documents", tags=["documents"])

    def workflow(connection):
        if workflow_factory:
            return workflow_factory(connection)
        configured = getattr(settings, "document_workflow_factory", None)
        if configured:
            return configured(connection)
        raise HTTPException(503, detail="document workflow is not configured")

    def admin(actor):
        if actor.user.role != "admin" or not actor.user.enabled or actor.user.must_reset:
            raise HTTPException(403, detail="administrator access required")
        return actor

    @router.post("/upload", dependencies=[Depends(require_csrf)])
    async def upload(request: Request, filename: str, actor=Depends(current_user), connection=Depends(get_connection)):
        admin(actor)
        data = await request.body()
        try:
            return workflow(connection).receive(actor, data, filename=filename,
                document_kind=request.headers.get("X-Document-Kind", "report"),
                subdomain=request.headers.get("X-Subdomain", "transmission"))
        except Exception as exc:
            raise HTTPException(422, detail=str(exc)) from exc

    @router.get("/jobs")
    def list_jobs(limit: int = Query(default=20, ge=1, le=100), cursor: str | None = None,
                  actor=Depends(current_user), connection=Depends(get_connection)):
        admin(actor)
        try:
            return workflow(connection).list_jobs(actor, limit=limit, cursor=cursor)
        except ValueError as exc:
            raise HTTPException(400, detail=str(exc)) from exc

    @router.get("/jobs/{job_id}")
    def get_job(job_id: str, actor=Depends(current_user), connection=Depends(get_connection)):
        try:
            return workflow(connection).status(job_id, actor)
        except KeyError as exc:
            raise HTTPException(404, detail=str(exc)) from exc

    @router.post("/jobs/{job_id}/process", dependencies=[Depends(require_csrf)])
    def process(job_id: str, actor=Depends(current_user), connection=Depends(get_connection)):
        """解析并抽取一次（本部署的文档 Worker 由用户触发）。"""
        try:
            return workflow(connection).process(job_id, actor)
        except KeyError as exc:
            raise HTTPException(404, detail=str(exc)) from exc
        except Exception as exc:
            raise HTTPException(422, detail=str(exc)) from exc

    @router.post("/jobs/{job_id}/retry", dependencies=[Depends(require_csrf)])
    def retry(job_id: str, actor=Depends(current_user), connection=Depends(get_connection)):
        try:
            return workflow(connection).retry(job_id, actor)
        except KeyError as exc:
            raise HTTPException(404, detail=str(exc)) from exc
        except Exception as exc:
            raise HTTPException(422, detail=str(exc)) from exc

    @router.post("/jobs/{job_id}/extract", dependencies=[Depends(require_csrf)])
    def extract(job_id: str, request: Request, actor=Depends(current_user), connection=Depends(get_connection)):
        service = workflow(connection)
        parsed_loader = getattr(service, "parsed_loader", None)
        if parsed_loader is None:
            raise HTTPException(503, detail="protected document parser is not configured")
        try:
            return service.extract(job_id, actor, parsed_loader(job_id))
        except Exception as exc:
            raise HTTPException(422, detail=str(exc)) from exc

    @router.get("/jobs/{job_id}/preview")
    def preview(job_id: str, actor=Depends(current_user), connection=Depends(get_connection)):
        try:
            return workflow(connection).preview(job_id, actor)
        except KeyError as exc:
            raise HTTPException(404, detail=str(exc)) from exc

    @router.put("/jobs/{job_id}/candidate", dependencies=[Depends(require_csrf)])
    def edit(job_id: str, body: CandidateEdit, actor=Depends(current_user), connection=Depends(get_connection)):
        try:
            return workflow(connection).edit(job_id, actor, body.candidate, expected_revision=body.revision)
        except KeyError as exc:
            raise HTTPException(404, detail=str(exc)) from exc
        except RuntimeError as exc:
            raise HTTPException(409, detail=str(exc)) from exc

    @router.post("/jobs/{job_id}/publish", dependencies=[Depends(require_csrf)])
    def publish(job_id: str, body: PublishRequest, actor=Depends(current_user), connection=Depends(get_connection)):
        try:
            return workflow(connection).publish(job_id, actor, selected_events=body.selected_events,
                excluded_events=body.excluded_events, expected_revision=body.revision,
                idempotency_key=body.idempotency_key)
        except KeyError as exc:
            raise HTTPException(404, detail=str(exc)) from exc
        except RuntimeError as exc:
            raise HTTPException(409, detail=str(exc)) from exc
        except Exception as exc:
            raise HTTPException(422, detail=str(exc)) from exc

    return router


__all__ = ["create_documents_router"]
