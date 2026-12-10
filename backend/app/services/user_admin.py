"""管理员用户管理及一次性恢复令牌。"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Callable
from uuid import uuid4

from sqlalchemy.engine import Connection

from app.core.config import Settings
from app.core.security import hash_password, new_session_token, token_digest, verify_password
from app.repositories.accounts import AccountRepository, UserRecord
from app.services.audit import AuditRepository
from app.services.auth_service import AuthError, AuthenticatedUser


class UserAdminService:
    def __init__(self, connection: Connection, settings: Settings, *, clock: Callable[[], datetime] | None = None):
        self.connection = connection
        self.repo = AccountRepository(connection)
        self.settings = settings
        self.clock = clock or (lambda: datetime.now(timezone.utc).replace(tzinfo=None))

    def _require_admin(self, actor: AuthenticatedUser) -> None:
        # Role always comes from the database-backed authenticated record.
        if not actor.user.enabled or actor.user.role != "admin":
            raise AuthError("forbidden", "需要管理员权限", 403)
        self.repo.lock_users()

    def list_users(self, actor: AuthenticatedUser) -> list[dict[str, object]]:
        self._require_admin(actor)
        # No password hashes, sessions, or recovery records leave this boundary.
        return [{"user_id": u.user_id, "username": u.username, "role": u.role,
                 "enabled": u.enabled, "must_reset": u.must_reset,
                 "display_name": u.display_name, "created_at": u.created_at}
                for u in self.repo.list_users()]

    def create_user(self, actor: AuthenticatedUser, *, username: str, password: str,
                    display_name: str = "", role: str = "user") -> UserRecord:
        self._require_admin(actor)
        username = username.strip()
        if not username or len(username) > 64 or role not in {"user", "admin"}:
            raise AuthError("invalid_user", "账号或角色无效", 422)
        if len(password) < 12:
            raise AuthError("weak_password", "口令至少需要 12 个字符", 422)
        if self.repo.get_by_username(username):
            raise AuthError("username_exists", "用户名已存在", 409)
        now = self.clock()
        user = self.repo.insert_user(user_id=uuid4().hex, username=username,
            password_hash=hash_password(password), role=role, display_name=display_name[:128],
            must_reset=True, created_at=now)
        self._audit(actor, "user.create", user.user_id, "ALLOWED")
        return user

    def set_enabled(self, actor: AuthenticatedUser, user_id: str, enabled: bool) -> None:
        self._require_admin(actor)
        target = self.repo.get_by_user_id(user_id)
        if target is None:
            raise AuthError("user_not_found", "账号不存在", 404)
        if not enabled and (user_id == actor.user.user_id or
                            (target.role == "admin" and self.repo.count_admins(excluding_user_id=user_id) == 0)):
            raise AuthError("last_admin_protected", "不能停用自己或最后一个管理员", 409)
        now = self.clock()
        self.repo.set_enabled(user_id, enabled, now)
        if not enabled:
            self.repo.revoke_user_sessions(user_id, now)
        self._audit(actor, "user.enable" if enabled else "user.disable", user_id, "ALLOWED")

    def reset_password(self, actor: AuthenticatedUser, user_id: str, password: str) -> None:
        self._require_admin(actor)
        target = self.repo.get_by_user_id(user_id)
        if target is None:
            raise AuthError("user_not_found", "账号不存在", 404)
        if len(password) < 12:
            raise AuthError("weak_password", "口令至少需要 12 个字符", 422)
        now = self.clock()
        self.repo.set_password(user_id, hash_password(password), now, must_reset=True)
        self.repo.revoke_user_sessions(user_id, now)
        self._audit(actor, "user.password_reset", user_id, "ALLOWED")

    def issue_recovery_token(self, actor: AuthenticatedUser, user_id: str,
                             *, ttl_seconds: int = 86400) -> tuple[str, datetime]:
        self._require_admin(actor)
        target = self.repo.get_by_user_id(user_id)
        if target is None:
            raise AuthError("user_not_found", "账号不存在", 404)
        if not 60 <= ttl_seconds <= 7 * 86400:
            raise AuthError("invalid_ttl", "恢复令牌有效期无效", 422)
        now = self.clock()
        token = new_session_token()
        expires = now + timedelta(seconds=ttl_seconds)
        self.repo.insert_recovery_token(token_digest=token_digest(token), user_id=user_id,
                                        issued_by=actor.user.user_id, issued_at=now, expires_at=expires)
        self._audit(actor, "user.recovery_token_issue", user_id, "ALLOWED")
        return token, expires

    def use_recovery_token(self, token: str, new_password: str) -> None:
        if len(new_password) < 12:
            raise AuthError("weak_password", "口令至少需要 12 个字符", 422)
        now = self.clock()
        digest = token_digest(token)
        record = self.repo.get_recovery_token(digest)
        if record is None or record["used_at"] is not None or record["expires_at"] <= now:
            raise AuthError("invalid_recovery_token", "恢复令牌无效或已过期", 400)
        # Atomic compare-and-set prevents concurrent reuse.
        if not self.repo.mark_recovery_used(digest, now):
            raise AuthError("invalid_recovery_token", "恢复令牌无效或已过期", 400)
        self.repo.set_password(str(record["user_id"]), hash_password(new_password), now, must_reset=False)
        self.repo.revoke_user_sessions(str(record["user_id"]), now)
        self._audit_actorless("user.recovery_complete", str(record["user_id"]))

    def _audit(self, actor: AuthenticatedUser, action: str, object_id: str, outcome: str) -> None:
        AuditRepository(self.connection).record(actor_id=actor.user.user_id, actor_role=actor.user.role,
            action=action, object_kind="user", object_id=object_id, outcome=outcome,
            detail={}, occurred_at=self.clock())

    def _audit_actorless(self, action: str, object_id: str) -> None:
        AuditRepository(self.connection).record(actor_id=object_id, actor_role="user", action=action,
            object_kind="user", object_id=object_id, outcome="ALLOWED", detail={}, occurred_at=self.clock())


__all__ = ["UserAdminService"]
