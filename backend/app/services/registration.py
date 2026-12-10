"""公开注册申请：提交只登记不建号；管理员审核后才建号，拒绝不建号。

安全约定沿用原项目设计：
- 公开接口返回统一的 ``received``，不向未登录者泄露用户名是否已存在（防枚举）。
- 申请角色只是意向；实际授予角色由审核管理员在审核时决定。
- 审核通过后立刻清空申请里保存的口令散列；拒绝同样清空。
"""
from __future__ import annotations

import re
from datetime import datetime, timezone
from typing import Callable
from uuid import uuid4

from sqlalchemy.engine import Connection

from app.core.security import hash_password
from app.repositories.accounts import AccountRepository
from app.services.audit import AuditRepository
from app.services.auth_service import AuthError, AuthenticatedUser

_EMAIL_RE = re.compile(r"^[^\s@]+@[^\s@]+\.[^\s@]+$")


class RegistrationService:
    def __init__(self, connection: Connection, *, clock: Callable[[], datetime] | None = None):
        self.connection = connection
        self.repo = AccountRepository(connection)
        self.clock = clock or (lambda: datetime.now(timezone.utc).replace(tzinfo=None))

    # ---- 公开提交 ----
    def submit(self, *, username: str, email: str, password: str, requested_role: str) -> dict:
        username = (username or "").strip()
        email = (email or "").strip()
        if not (3 <= len(username) <= 64):
            raise AuthError("invalid_username", "用户名长度须为 3–64 个字符", 422)
        if email and not _EMAIL_RE.match(email):
            raise AuthError("invalid_email", "邮箱格式不正确", 422)
        if len(password or "") < 12:
            raise AuthError("weak_password", "口令至少需要 12 个字符", 422)
        if requested_role not in {"user", "admin"}:
            raise AuthError("invalid_role", "申请身份无效", 422)
        if not self.repo.registration_username_exists(username) and not self.repo.pending_registration(username):
            self.repo.insert_registration(
                request_id="registration_" + uuid4().hex,
                username=username,
                email=email[:254],
                requested_role=requested_role,
                password_hash=hash_password(password),
                created_at=self.clock(),
            )
            self._audit_actorless("registration.request", username)
        # 无论是否实际登记，都返回同样的结果，避免枚举。
        return {"status": "received", "account_created": False, "requires_admin_review": True}

    # ---- 管理员审核 ----
    def _require_admin(self, actor: AuthenticatedUser) -> None:
        if not actor.user.enabled or actor.user.role != "admin":
            raise AuthError("forbidden", "需要管理员权限", 403)

    def list_requests(self, actor: AuthenticatedUser) -> list[dict]:
        self._require_admin(actor)
        return self.repo.list_registrations()

    def review(self, actor: AuthenticatedUser, request_id: str, *, decision: str,
               granted_role: str, note: str) -> dict:
        self._require_admin(actor)
        note = (note or "").strip()
        if decision not in {"approve", "reject"}:
            raise AuthError("invalid_decision", "审核结论无效", 422)
        if granted_role not in {"user", "admin"}:
            raise AuthError("invalid_role", "授予角色无效", 422)
        if len(note) < 10:
            raise AuthError("note_too_short", "审核记录至少 10 个字符，请记录核验依据", 422)
        self.repo.lock_users()
        row = self.repo.get_registration(request_id, for_update=True)
        if row is None:
            raise AuthError("registration_not_found", "注册申请不存在", 404)
        if row["status"] != "PENDING":
            raise AuthError("registration_reviewed", "该申请已处理，不能重复审核", 409)
        now = self.clock()
        created_user_id: str | None = None
        if decision == "approve":
            if self.repo.registration_username_exists(str(row["username"])):
                raise AuthError("username_exists", "用户名已存在，请核对申请", 409)
            created_user_id = uuid4().hex
            self.repo.insert_user(
                user_id=created_user_id,
                username=str(row["username"]),
                password_hash=str(row["password_hash"]),
                role=granted_role,
                display_name="",
                must_reset=False,
                created_at=now,
            )
            status = "APPROVED"
        else:
            status = "REJECTED"
        self.repo.finish_registration_review(
            request_id=request_id, status=status, reviewed_by=actor.user.user_id,
            review_note=note[:2000], created_user_id=created_user_id, reviewed_at=now,
        )
        AuditRepository(self.connection).record(
            actor_id=actor.user.user_id, actor_role=actor.user.role,
            action="registration.approved" if created_user_id else "registration.rejected",
            object_kind="registration_request", object_id=request_id[:128],
            outcome="ALLOWED", detail={"granted_role": granted_role if created_user_id else ""},
            occurred_at=now,
        )
        return {"status": status, "user_id": created_user_id,
                "granted_role": granted_role if created_user_id else None}

    def _audit_actorless(self, action: str, object_id: str) -> None:
        AuditRepository(self.connection).record(
            actor_id="anonymous", actor_role="user", action=action,
            object_kind="registration_request", object_id=object_id[:128],
            outcome="ALLOWED", detail={}, occurred_at=self.clock(),
        )


__all__ = ["RegistrationService"]
