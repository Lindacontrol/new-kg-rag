"""账号、会话与审计的仓储层。

本层只做**数据存取**，不含授权判断——那是 :mod:`app.services.auth_service`
与 :mod:`app.services.user_admin` 的事。

**一条贯穿的设计约束**：客户端传来的 ``role`` 字段一律忽略。
角色只从 ``users.role`` 读，改角色只能走管理员接口。
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone


def _datetime(value):
    if value is None:
        return None
    if isinstance(value, datetime):
        return value if value.tzinfo is None else value.astimezone(timezone.utc).replace(tzinfo=None)
    return datetime.fromisoformat(value)
import hashlib
from typing import Any, Iterable

from sqlalchemy import text
from sqlalchemy.engine import Connection

from app.core.security import token_digest


class AccountError(RuntimeError):
    """账号操作失败。"""


@dataclass(frozen=True)
class UserRecord:
    """一个账号。**不含明文口令**——只有 Argon2id 摘要。"""

    user_id: str
    username: str
    password_hash: str
    role: str
    enabled: bool
    must_reset: bool
    display_name: str
    created_at: datetime | None = None
    updated_at: datetime | None = None

    @property
    def is_admin(self) -> bool:
        return self.role == "admin"


@dataclass(frozen=True)
class SessionRecord:
    """一个会话。``session_digest`` 是令牌的 SHA-256 摘要，不是令牌本身。"""

    session_digest: str
    user_id: str
    csrf_token: str
    expires_at: datetime
    revoked_at: datetime | None
    created_at: datetime
    last_seen_at: datetime


class AccountRepository:
    """``users`` / ``sessions`` / ``login_attempts`` / ``recovery_tokens`` 的读写。"""

    def __init__(self, connection: Connection) -> None:
        self.connection = connection

    # ------------------------------------------------------------------
    # 账号
    # ------------------------------------------------------------------

    def get_by_username(self, username: str) -> UserRecord | None:
        row = self.connection.execute(
            text(
                "SELECT user_id, username, password_hash, role, enabled, must_reset,"
                " display_name, created_at, updated_at"
                " FROM users WHERE username = :u"
            ),
            {"u": username},
        ).mappings().first()
        return _to_user(row) if row else None

    def get_by_user_id(self, user_id: str) -> UserRecord | None:
        row = self.connection.execute(
            text(
                "SELECT user_id, username, password_hash, role, enabled, must_reset,"
                " display_name, created_at, updated_at"
                " FROM users WHERE user_id = :uid"
            ),
            {"uid": user_id},
        ).mappings().first()
        return _to_user(row) if row else None

    def list_users(self) -> list[UserRecord]:
        rows = self.connection.execute(
            text(
                "SELECT user_id, username, password_hash, role, enabled, must_reset,"
                " display_name, created_at, updated_at"
                " FROM users ORDER BY created_at, user_id"
            )
        ).mappings().all()
        return [_to_user(row) for row in rows]

    def lock_users(self) -> None:
        """Serialize account administration (and bootstrap) against role changes."""
        if self.connection.dialect.name == "mysql":
            self.connection.execute(text("SELECT user_id FROM users ORDER BY user_id FOR UPDATE")).fetchall()

    def lock_user(self, user_id: str) -> None:
        if self.connection.dialect.name == "mysql":
            self.connection.execute(text("SELECT user_id FROM users WHERE user_id = :uid FOR UPDATE"), {"uid": user_id}).fetchall()

    def count_admins(self, *, excluding_user_id: str | None = None) -> int:
        """管理员数量。用于「不允许停用最后一个管理员」。"""

        sql = "SELECT COUNT(*) FROM users WHERE role = 'admin' AND enabled = 1"
        params: dict[str, Any] = {}
        if excluding_user_id:
            sql += " AND user_id <> :uid"
            params["uid"] = excluding_user_id
        return int(self.connection.execute(text(sql), params).scalar_one())

    def insert_user(
        self,
        *,
        user_id: str,
        username: str,
        password_hash: str,
        role: str,
        display_name: str,
        must_reset: bool,
        created_at: datetime,
    ) -> UserRecord:
        self.connection.execute(
            text(
                "INSERT INTO users (user_id, username, password_hash, role, enabled,"
                " must_reset, display_name, created_at, updated_at)"
                " VALUES (:uid, :u, :h, :role, 1, :reset, :d, :now, :now)"
            ),
            {
                "uid": user_id,
                "u": username,
                "h": password_hash,
                "role": role,
                "reset": 1 if must_reset else 0,
                "d": display_name,
                "now": created_at,
            },
        )
        record = self.get_by_user_id(user_id)
        assert record is not None
        return record

    def set_enabled(self, user_id: str, enabled: bool, updated_at: datetime) -> None:
        self.connection.execute(
            text("UPDATE users SET enabled = :e, updated_at = :now WHERE user_id = :uid"),
            {"e": 1 if enabled else 0, "now": updated_at, "uid": user_id},
        )

    def set_password(
        self, user_id: str, password_hash: str, updated_at: datetime, *, must_reset: bool
    ) -> None:
        self.connection.execute(
            text(
                "UPDATE users SET password_hash = :h, must_reset = :reset, updated_at = :now"
                " WHERE user_id = :uid"
            ),
            {
                "h": password_hash,
                "reset": 1 if must_reset else 0,
                "now": updated_at,
                "uid": user_id,
            },
        )

    def set_role(self, user_id: str, role: str, updated_at: datetime) -> None:
        """改角色。**只能由服务端的管理员接口调用**。"""

        self.connection.execute(
            text("UPDATE users SET role = :role, updated_at = :now WHERE user_id = :uid"),
            {"role": role, "now": updated_at, "uid": user_id},
        )

    # ------------------------------------------------------------------
    # 会话
    # ------------------------------------------------------------------

    def insert_session(
        self,
        *,
        session_digest: str,
        user_id: str,
        csrf_token: str,
        expires_at: datetime,
        created_at: datetime,
    ) -> None:
        self.connection.execute(
            text(
                "INSERT INTO sessions (session_digest, user_id, csrf_token,"
                " expires_at, revoked_at, created_at, last_seen_at)"
                " VALUES (:d, :uid, :csrf, :expires, NULL, :now, :now)"
            ),
            {
                "d": session_digest,
                "uid": user_id,
                "csrf": csrf_token,
                "expires": expires_at,
                "now": created_at,
            },
        )

    def get_session(self, session_digest: str) -> SessionRecord | None:
        row = self.connection.execute(
            text(
                "SELECT session_digest, user_id, csrf_token, expires_at, revoked_at,"
                " created_at, last_seen_at FROM sessions WHERE session_digest = :d"
            ),
            {"d": session_digest},
        ).mappings().first()
        if row is None:
            return None
        return SessionRecord(
            session_digest=str(row["session_digest"]),
            user_id=str(row["user_id"]),
            csrf_token=str(row["csrf_token"]),
            expires_at=_datetime(row["expires_at"]),
            revoked_at=_datetime(row["revoked_at"]),
            created_at=_datetime(row["created_at"]),
            last_seen_at=_datetime(row["last_seen_at"]),
        )

    def touch_session(self, session_digest: str, seen_at: datetime) -> None:
        self.connection.execute(
            text("UPDATE sessions SET last_seen_at = :now WHERE session_digest = :d"),
            {"now": seen_at, "d": session_digest},
        )

    def revoke_session(self, session_digest: str, revoked_at: datetime) -> None:
        """撤销单个会话。幂等——已撤销的会话再撤一次不报错。"""

        self.connection.execute(
            text(
                "UPDATE sessions SET revoked_at = :now"
                " WHERE session_digest = :d AND revoked_at IS NULL"
            ),
            {"now": revoked_at, "d": session_digest},
        )

    def revoke_user_sessions(self, user_id: str, revoked_at: datetime) -> int:
        """撤销某账号的**全部**会话。

        停用账号时必须调用：FR-AUTH-03「停用后该账号的会话立即失效」。
        """

        result = self.connection.execute(
            text(
                "UPDATE sessions SET revoked_at = :now"
                " WHERE user_id = :uid AND revoked_at IS NULL"
            ),
            {"now": revoked_at, "uid": user_id},
        )
        return int(result.rowcount or 0)

    def purge_expired_sessions(self, now: datetime) -> int:
        result = self.connection.execute(
            text("DELETE FROM sessions WHERE expires_at < :now OR revoked_at IS NOT NULL"),
            {"now": now},
        )
        return int(result.rowcount or 0)

    # ------------------------------------------------------------------
    # 登录限流计数
    # ------------------------------------------------------------------

    def get_failed_count(self, attempt_key: str) -> int:
        value = self.connection.execute(
            text("SELECT failed_count FROM login_attempts WHERE attempt_key = :k"),
            {"k": attempt_key},
        ).scalar_one_or_none()
        return int(value or 0)

    def record_failure(
        self,
        *,
        attempt_key: str,
        username: str,
        source_host: str,
        now: datetime,
    ) -> int:
        """记一次失败并返回累计失败次数。"""

        conflict = (
            " ON DUPLICATE KEY UPDATE failed_count = failed_count + 1, last_failed_at = VALUES(last_failed_at)"
            if self.connection.dialect.name == "mysql" else
            " ON CONFLICT(attempt_key) DO UPDATE SET failed_count = failed_count + 1, last_failed_at = excluded.last_failed_at"
        )
        self.connection.execute(text(
            "INSERT INTO login_attempts (attempt_key, username, source_host,"
            " failed_count, first_failed_at, last_failed_at)"
            " VALUES (:k, :u, :h, 1, :now, :now)" + conflict
        ), {"k": attempt_key, "u": username, "h": source_host, "now": now})
        return self.get_failed_count(attempt_key)

    def clear_failures(self, attempt_key: str) -> None:
        self.connection.execute(
            text("DELETE FROM login_attempts WHERE attempt_key = :k"), {"k": attempt_key}
        )

    def prune_old_failures(self, now: datetime, window_seconds: int) -> int:
        """清掉窗口外的计数——限流是「窗口内」的概念。"""

        from datetime import timedelta

        cutoff = now - timedelta(seconds=window_seconds)
        result = self.connection.execute(
            text("DELETE FROM login_attempts WHERE last_failed_at < :cutoff"),
            {"cutoff": cutoff},
        )
        return int(result.rowcount or 0)

    # ------------------------------------------------------------------
    # 恢复令牌
    # ------------------------------------------------------------------

    def insert_recovery_token(
        self,
        *,
        token_digest: str,
        user_id: str,
        issued_by: str,
        issued_at: datetime,
        expires_at: datetime,
    ) -> None:
        self.connection.execute(
            text(
                "INSERT INTO recovery_tokens (token_digest, user_id, issued_by,"
                " issued_at, expires_at, used_at)"
                " VALUES (:d, :uid, :by, :now, :expires, NULL)"
            ),
            {
                "d": token_digest,
                "uid": user_id,
                "by": issued_by,
                "now": issued_at,
                "expires": expires_at,
            },
        )

    def get_recovery_token(self, token_digest: str) -> dict[str, Any] | None:
        row = self.connection.execute(
            text(
                "SELECT token_digest, user_id, issued_by, issued_at, expires_at, used_at"
                " FROM recovery_tokens WHERE token_digest = :d"
            ),
            {"d": token_digest},
        ).mappings().first()
        if row is None:
            return None
        record = dict(row)
        for field in ("issued_at", "expires_at", "used_at"):
            record[field] = _datetime(record[field])
        return record

    def mark_recovery_used(self, token_digest: str, used_at: datetime) -> bool:
        """把令牌标记为已用。**返回是否真的标记了**——

        已用过的令牌必须**不再生效**（FR-AUTH-03「令牌用过即废」）。
        这里用条件 UPDATE 保证并发下只有一个请求能成功。
        """

        result = self.connection.execute(
            text(
                "UPDATE recovery_tokens SET used_at = :now"
                " WHERE token_digest = :d AND used_at IS NULL"
            ),
            {"now": used_at, "d": token_digest},
        )
        return int(result.rowcount or 0) == 1

    # ------------------------------------------------------------------
    # 注册申请
    # ------------------------------------------------------------------

    def registration_username_exists(self, username: str) -> bool:
        return bool(self.connection.execute(
            text("SELECT user_id FROM users WHERE username = :u"), {"u": username}).first())

    def pending_registration(self, username: str) -> bool:
        return bool(self.connection.execute(
            text("SELECT request_id FROM registration_requests WHERE username = :u AND status = 'PENDING'"),
            {"u": username}).first())

    def insert_registration(self, *, request_id: str, username: str, email: str,
                            requested_role: str, password_hash: str, created_at: datetime) -> None:
        self.connection.execute(
            text(
                "INSERT INTO registration_requests"
                " (request_id, username, email, requested_role, password_hash, status, created_at)"
                " VALUES (:id, :u, :e, :r, :h, 'PENDING', :now)"
            ),
            {"id": request_id, "u": username, "e": email, "r": requested_role,
             "h": password_hash, "now": created_at},
        )

    def list_registrations(self, *, limit: int = 200) -> list[dict[str, Any]]:
        rows = self.connection.execute(
            text(
                "SELECT request_id, username, email, requested_role, status, review_note,"
                " reviewed_by, created_user_id, created_at, reviewed_at"
                " FROM registration_requests ORDER BY created_at DESC LIMIT :n"
            ),
            {"n": limit},
        ).mappings().all()
        out = []
        for row in rows:
            item = dict(row)
            for field in ("created_at", "reviewed_at"):
                value = item.get(field)
                item[field] = value.isoformat() if isinstance(value, datetime) else value
            out.append(item)
        return out

    def get_registration(self, request_id: str, *, for_update: bool = False) -> dict[str, Any] | None:
        sql = ("SELECT * FROM registration_requests WHERE request_id = :id"
               + (" FOR UPDATE" if for_update and self.connection.dialect.name == "mysql" else ""))
        row = self.connection.execute(text(sql), {"id": request_id}).mappings().first()
        return dict(row) if row else None

    def finish_registration_review(self, *, request_id: str, status: str, reviewed_by: str,
                                   review_note: str, created_user_id: str | None,
                                   reviewed_at: datetime) -> None:
        self.connection.execute(
            text(
                "UPDATE registration_requests SET status = :s, reviewed_by = :by,"
                " review_note = :note, created_user_id = :uid, reviewed_at = :now,"
                " password_hash = '' WHERE request_id = :id"
            ),
            {"s": status, "by": reviewed_by, "note": review_note,
             "uid": created_user_id, "now": reviewed_at, "id": request_id},
        )

    def purge_expired_recovery_tokens(self, now: datetime) -> int:
        result = self.connection.execute(
            text("DELETE FROM recovery_tokens WHERE expires_at < :now"),
            {"now": now},
        )
        return int(result.rowcount or 0)


def _to_user(row: Any) -> UserRecord:
    return UserRecord(
        user_id=str(row["user_id"]),
        username=str(row["username"]),
        password_hash=str(row["password_hash"]),
        role=str(row["role"]),
        enabled=bool(row["enabled"]),
        must_reset=bool(row["must_reset"]),
        display_name=str(row["display_name"]),
        created_at=row["created_at"],
        updated_at=row["updated_at"],
    )


def attempt_key(username: str, source_host: str) -> str:
    """登录限流计数键：「账号名 + 来源」。

    只用账号名 → 一个人能锁死所有人的账号（拒绝服务）。
    只用来源 → 换 IP 就能绕过。两者都要。
    """

    raw = f"{username.strip().casefold()}|{source_host.strip().lower()}"
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


__all__ = [
    "AccountError",
    "AccountRepository",
    "SessionRecord",
    "UserRecord",
    "attempt_key",
    "token_digest",
]
