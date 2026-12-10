"""公开注册：提交即建号并可直接登录，不经过管理员审核。"""
from __future__ import annotations

import re
from datetime import datetime, timezone
from typing import Callable
from uuid import uuid4

from sqlalchemy.engine import Connection

from app.core.security import hash_password
from app.repositories.accounts import AccountRepository
from app.services.audit import AuditRepository
from app.services.auth_service import AuthError

_EMAIL_RE = re.compile(r"^[^\s@]+@[^\s@]+\.[^\s@]+$")


class RegistrationService:
    def __init__(self, connection: Connection, *, clock: Callable[[], datetime] | None = None):
        self.connection = connection
        self.repo = AccountRepository(connection)
        self.clock = clock or (lambda: datetime.now(timezone.utc).replace(tzinfo=None))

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
            raise AuthError("invalid_role", "身份无效", 422)
        self.repo.lock_users()
        if self.repo.registration_username_exists(username):
            raise AuthError("username_exists", "用户名已存在，请换一个用户名或直接登录", 409)
        user_id = uuid4().hex
        self.repo.insert_user(
            user_id=user_id,
            username=username,
            password_hash=hash_password(password),
            role=requested_role,
            display_name="",
            must_reset=False,
            created_at=self.clock(),
        )
        AuditRepository(self.connection).record(
            actor_id="anonymous", actor_role="user", action="registration.created",
            object_kind="user", object_id=user_id[:128],
            outcome="ALLOWED", detail={"role": requested_role},
            occurred_at=self.clock(),
        )
        return {"status": "created", "account_created": True,
                "requires_admin_review": False, "user_id": user_id, "role": requested_role}


__all__ = ["RegistrationService"]
