"""登录、会话验证与限流应用服务。"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Callable
from uuid import uuid4

from sqlalchemy.engine import Connection

from app.core.config import Settings
from app.core.security import (
    hash_password, needs_rehash, new_csrf_token, new_session_token,
    token_digest, verify_password,
)
from app.repositories.accounts import AccountRepository, SessionRecord, UserRecord, attempt_key
from app.services.audit import AuditRepository


class AuthError(RuntimeError):
    def __init__(self, code: str, message: str, status_code: int = 401):
        super().__init__(message)
        self.code = code
        self.status_code = status_code


@dataclass(frozen=True)
class AuthenticatedUser:
    user: UserRecord
    session: SessionRecord


@dataclass(frozen=True)
class LoginResult:
    token: str
    csrf_token: str
    expires_at: datetime
    user: UserRecord


class AuthService:
    def __init__(self, connection: Connection, settings: Settings, *, clock: Callable[[], datetime] | None = None):
        self.repo = AccountRepository(connection)
        self.settings = settings
        self.connection = connection
        self.clock = clock or (lambda: datetime.now(timezone.utc).replace(tzinfo=None))

    def login(self, username: str, password: str, source_host: str) -> LoginResult:
        now = self.clock()
        self.repo.prune_old_failures(now, self.settings.login_window_seconds)
        normalized = username.strip()
        key = attempt_key(normalized, source_host)
        if self.repo.get_failed_count(key) >= self.settings.login_max_attempts:
            self._audit("anonymous", "login", "DENIED", {"username": normalized, "reason": "rate_limited"}, commit=True)
            raise AuthError("rate_limited", "登录尝试过多，请稍后重试", 429)
        user = self.repo.get_by_username(normalized)
        valid = bool(user and verify_password(password, user.password_hash))
        if not valid or user is None or not user.enabled:
            count = self.repo.record_failure(attempt_key=key, username=normalized[:64], source_host=source_host[:128], now=now)
            self._audit("anonymous", "login", "DENIED", {"username": normalized, "reason": "invalid_credentials"}, commit=True)
            if count >= self.settings.login_max_attempts:
                raise AuthError("rate_limited", "登录尝试过多，请稍后重试", 429)
            raise AuthError("invalid_credentials", "用户名或口令错误", 401)
        self.repo.clear_failures(key)
        if needs_rehash(user.password_hash):
            self.repo.set_password(user.user_id, hash_password(password), now, must_reset=user.must_reset)
            user = self.repo.get_by_user_id(user.user_id) or user
        token = new_session_token()
        csrf = new_csrf_token()
        expires = now + timedelta(seconds=self.settings.session_ttl_seconds)
        self.repo.insert_session(session_digest=token_digest(token), user_id=user.user_id, csrf_token=csrf, expires_at=expires, created_at=now)
        self._audit(user.user_id, "login", "ALLOWED", {})
        return LoginResult(token, csrf, expires, user)

    def authenticate(self, token: str | None) -> AuthenticatedUser:
        if not token:
            raise AuthError("unauthenticated", "需要登录", 401)
        now = self.clock()
        session = self.repo.get_session(token_digest(token))
        if session is None or session.revoked_at is not None or session.expires_at <= now:
            raise AuthError("invalid_session", "会话无效或已过期", 401)
        user = self.repo.get_by_user_id(session.user_id)
        if user is None or not user.enabled:
            raise AuthError("invalid_session", "会话无效或已过期", 401)
        self.repo.touch_session(session.session_digest, now)
        return AuthenticatedUser(user, session)

    def require_ready(self, actor: AuthenticatedUser) -> AuthenticatedUser:
        if actor.user.must_reset:
            raise AuthError("password_reset_required", "请先修改初始口令", 403)
        return actor

    def require_admin(self, actor: AuthenticatedUser) -> AuthenticatedUser:
        self.require_ready(actor)
        if actor.user.role != "admin" or not actor.user.enabled:
            AuditRepository(self.connection).record(actor_id=actor.user.user_id,
                actor_role=actor.user.role, action="authorization.denied", object_kind="admin",
                outcome="DENIED", detail={}, occurred_at=self.clock())
            raise AuthError("forbidden", "需要管理员权限", 403)
        return actor

    def change_password(self, actor: AuthenticatedUser, current_password: str, new_password: str) -> None:
        if not 12 <= len(new_password) <= 1024:
            raise AuthError("weak_password", "口令需要 12 至 1024 个字符", 422)
        if not verify_password(current_password, actor.user.password_hash):
            raise AuthError("invalid_credentials", "当前口令错误", 401)
        if verify_password(new_password, actor.user.password_hash):
            raise AuthError("password_unchanged", "新口令必须与旧口令不同", 422)
        now = self.clock()
        self.repo.set_password(actor.user.user_id, hash_password(new_password), now, must_reset=False)
        self.repo.revoke_user_sessions(actor.user.user_id, now)
        self._audit(actor.user.user_id, "user.password_change", "ALLOWED", {})

    def logout(self, token: str | None) -> None:
        if token:
            self.repo.revoke_session(token_digest(token), self.clock())

    def _audit(self, actor_id: str, action: str, outcome: str, detail: dict, commit: bool = False) -> None:
        AuditRepository(self.connection).record(actor_id=actor_id or "anonymous", actor_role="user", action=action, object_kind="auth", object_id="", outcome=outcome, detail=detail, occurred_at=self.clock())
        if commit:
            # 失败登录要留审计与限流计数：独立提交，不随异常回滚丢失。
            self.connection.commit()


__all__ = ["AuthError", "AuthService", "AuthenticatedUser", "LoginResult"]
