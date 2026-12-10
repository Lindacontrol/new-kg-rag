"""FastAPI adapters for authentication and account management."""
from __future__ import annotations

from fastapi import APIRouter, Depends, FastAPI, Header, HTTPException, Request, Response
from pydantic import BaseModel, Field
from sqlalchemy.engine import Engine

from app.core.config import Settings, get_settings
from app.core.db import build_engine, session_scope
from app.services.auth_service import AuthError, AuthService, AuthenticatedUser
from app.services.registration import RegistrationService
from app.services.user_admin import UserAdminService


class LoginBody(BaseModel):
    username: str = Field(min_length=1, max_length=64)
    password: str = Field(min_length=1, max_length=1024)


class RecoveryBody(BaseModel):
    token: str = Field(min_length=20, max_length=256)
    new_password: str = Field(min_length=12, max_length=1024)


class CreateUserBody(BaseModel):
    username: str = Field(min_length=1, max_length=64)
    password: str = Field(min_length=12, max_length=1024)
    display_name: str = Field(default="", max_length=128)
    role: str = Field(default="user", pattern="^(user|admin)$")


class PasswordBody(BaseModel):
    password: str = Field(min_length=12, max_length=1024)


class ChangePasswordBody(BaseModel):
    current_password: str = Field(min_length=1, max_length=1024)
    new_password: str = Field(min_length=12, max_length=1024)


class RegistrationBody(BaseModel):
    username: str = Field(min_length=3, max_length=64)
    email: str = Field(default="", max_length=254)
    password: str = Field(min_length=12, max_length=128)
    role: str = Field(default="user", pattern="^(user|admin)$")


class RegistrationReviewBody(BaseModel):
    decision: str = Field(pattern="^(approve|reject)$")
    role: str = Field(default="user", pattern="^(user|admin)$")
    note: str = Field(min_length=10, max_length=2000)


def create_app(*, engine: Engine | None = None, settings: Settings | None = None) -> FastAPI:
    config = settings or get_settings()
    db_engine = engine
    app = FastAPI(title="Grid Insight API", docs_url="/docs" if config.docs_enabled else None,
                  redoc_url=None)
    app.state.settings = config
    app.state.engine = db_engine

    def get_connection():
        nonlocal db_engine
        if db_engine is None:
            db_engine = build_engine(config)
            app.state.engine = db_engine
        with session_scope(db_engine) as connection:
            yield connection

    def as_http(exc: AuthError) -> HTTPException:
        return HTTPException(status_code=exc.status_code, detail={"code": exc.code, "message": str(exc)})

    def current_user(request: Request, connection=Depends(get_connection)) -> AuthenticatedUser:
        service = AuthService(connection, config)
        try:
            return service.authenticate(request.cookies.get(config.session_cookie_name))
        except AuthError as exc:
            raise as_http(exc) from exc

    def require_csrf(request: Request, csrf: str | None = Header(default=None, alias="X-CSRF-Token"),
                     actor: AuthenticatedUser = Depends(current_user)) -> AuthenticatedUser:
        origin = request.headers.get("origin")
        if not origin or origin not in config.allowed_origins:
            raise HTTPException(403, detail={"code": "origin_denied", "message": "Origin 不允许"})
        from app.core.security import constant_time_equals
        if not csrf or not constant_time_equals(csrf, actor.session.csrf_token):
            raise HTTPException(403, detail={"code": "csrf_denied", "message": "CSRF 校验失败"})
        return actor

    app.state.current_user = current_user
    app.state.require_csrf = require_csrf
    router = APIRouter()

    @router.post("/auth/login")
    def login(body: LoginBody, request: Request, response: Response,
              connection=Depends(get_connection)):
        host = request.client.host if request.client else "unknown"
        try:
            result = AuthService(connection, config).login(body.username, body.password, host)
        except AuthError as exc:
            raise as_http(exc) from exc
        # 过期时间来自数据库（朴素 UTC），Starlette 要求带时区的 UTC。
        expires = result.expires_at
        if expires.tzinfo is None:
            from datetime import timezone
            expires = expires.replace(tzinfo=timezone.utc)
        response.set_cookie(config.session_cookie_name, result.token, httponly=True,
            secure=config.cookie_secure, samesite="lax", path="/", expires=expires)
        return {"user": {"user_id": result.user.user_id, "username": result.user.username,
                          "role": result.user.role, "display_name": result.user.display_name,
                          "must_reset": result.user.must_reset}, "csrf_token": result.csrf_token,
                "expires_at": result.expires_at.isoformat()}

    @router.post("/auth/logout")
    def logout(response: Response, request: Request,
               actor: AuthenticatedUser = Depends(require_csrf), connection=Depends(get_connection)):
        AuthService(connection, config).logout(request.cookies.get(config.session_cookie_name))
        response.delete_cookie(config.session_cookie_name, path="/", httponly=True,
                               secure=config.cookie_secure, samesite="lax")
        return {"ok": True}

    @router.get("/auth/me")
    def me(actor: AuthenticatedUser = Depends(current_user)):
        u = actor.user
        return {"user_id": u.user_id, "username": u.username, "role": u.role,
                "display_name": u.display_name, "must_reset": u.must_reset,
                "csrf_token": actor.session.csrf_token}

    @router.post("/auth/change-password")
    def change_password(body: ChangePasswordBody, actor: AuthenticatedUser = Depends(require_csrf),
                         connection=Depends(get_connection)):
        try:
            AuthService(connection, config).change_password(actor, body.current_password, body.new_password)
        except AuthError as exc:
            raise as_http(exc) from exc
        return {"ok": True}

    @router.post("/auth/register")
    def register(body: RegistrationBody, connection=Depends(get_connection)):
        try:
            return RegistrationService(connection).submit(
                username=body.username, email=body.email,
                password=body.password, requested_role=body.role)
        except AuthError as exc:
            raise as_http(exc) from exc

    @router.post("/auth/recover")
    def recover(body: RecoveryBody, connection=Depends(get_connection)):
        try:
            UserAdminService(connection, config).use_recovery_token(body.token, body.new_password)
        except AuthError as exc:
            raise as_http(exc) from exc
        return {"ok": True}

    admin = APIRouter(prefix="/admin/users", dependencies=[Depends(require_csrf)])

    @admin.get("")
    def users(actor: AuthenticatedUser = Depends(current_user), connection=Depends(get_connection)):
        try:
            return UserAdminService(connection, config).list_users(actor)
        except AuthError as exc:
            raise as_http(exc) from exc

    @admin.post("")
    def create_user(body: CreateUserBody, actor: AuthenticatedUser = Depends(current_user),
                    connection=Depends(get_connection)):
        try:
            user = UserAdminService(connection, config).create_user(actor, username=body.username,
                password=body.password, display_name=body.display_name, role=body.role)
            return {"user_id": user.user_id, "username": user.username, "role": user.role,
                    "enabled": user.enabled, "must_reset": user.must_reset}
        except AuthError as exc:
            raise as_http(exc) from exc

    @admin.post("/{user_id}/disable")
    def disable_user(user_id: str, actor: AuthenticatedUser = Depends(current_user),
                     connection=Depends(get_connection)):
        try:
            UserAdminService(connection, config).set_enabled(actor, user_id, False)
            return {"ok": True}
        except AuthError as exc:
            raise as_http(exc) from exc

    @admin.post("/{user_id}/enable")
    def enable_user(user_id: str, actor: AuthenticatedUser = Depends(current_user),
                    connection=Depends(get_connection)):
        try:
            UserAdminService(connection, config).set_enabled(actor, user_id, True)
            return {"ok": True}
        except AuthError as exc:
            raise as_http(exc) from exc

    @admin.post("/{user_id}/reset-password")
    def reset_password(user_id: str, body: PasswordBody,
                       actor: AuthenticatedUser = Depends(current_user), connection=Depends(get_connection)):
        try:
            UserAdminService(connection, config).reset_password(actor, user_id, body.password)
            return {"ok": True}
        except AuthError as exc:
            raise as_http(exc) from exc

    @admin.get("/registrations")
    def registrations(actor: AuthenticatedUser = Depends(current_user), connection=Depends(get_connection)):
        try:
            return {"items": RegistrationService(connection).list_requests(actor)}
        except AuthError as exc:
            raise as_http(exc) from exc

    @admin.post("/registrations/{request_id}/review")
    def review_registration(request_id: str, body: RegistrationReviewBody,
                            actor: AuthenticatedUser = Depends(current_user),
                            connection=Depends(get_connection)):
        try:
            return RegistrationService(connection).review(
                actor, request_id, decision=body.decision, granted_role=body.role, note=body.note)
        except AuthError as exc:
            raise as_http(exc) from exc

    @admin.post("/{user_id}/recovery-token")
    def issue_recovery(user_id: str, actor: AuthenticatedUser = Depends(current_user),
                       connection=Depends(get_connection)):
        try:
            token, expires = UserAdminService(connection, config).issue_recovery_token(actor, user_id)
            return {"token": token, "expires_at": expires.isoformat()}
        except AuthError as exc:
            raise as_http(exc) from exc

    app.include_router(router)
    app.include_router(admin)

    # Service routers: import failures must surface instead of silently
    # disabling the API surface.
    from app.web.qa import create_qa_router
    from app.web.documents import create_documents_router
    from app.services.documents_service import build_document_workflow
    from app.services.qa.providers import (
        EmbeddingProvider,
        TextProvider,
        VisionProvider,
    )

    # 未配置的模型不构造（保持 None，服务层据此返回明确的 503）。
    provider = TextProvider(settings=config) if config.llm_configured else None
    embedder = EmbeddingProvider(settings=config) if config.embedding_configured else None
    vision_provider = VisionProvider(settings=config) if config.vision_configured else None

    app.include_router(
        create_qa_router(
            get_connection,
            current_user,
            require_csrf,
            config,
            provider=provider,
            embedder=embedder,
            vision_provider=vision_provider,
        )
    )

    from app.web.diagnosis import create_diagnosis_router

    app.include_router(
        create_diagnosis_router(
            get_connection,
            current_user,
            require_csrf,
            config,
            provider=provider,
            vision_provider=vision_provider,
        )
    )
    from app.web.graph import create_graph_router
    from app.services.node_service import build_node_admin_service

    app.include_router(
        create_graph_router(
            get_connection,
            current_user,
            require_csrf,
            runtime_factory=lambda connection: build_node_admin_service(connection, config),
        )
    )
    app.include_router(
        create_documents_router(
            get_connection,
            config,
            current_user,
            require_csrf,
            workflow_factory=lambda connection: build_document_workflow(connection, config),
        )
    )

    return app


app = create_app()
__all__ = ["app", "create_app"]
