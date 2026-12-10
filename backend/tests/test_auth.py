"""P3 auth service security invariants; SQL behavior is isolated behind repository mocks."""
from __future__ import annotations

from datetime import datetime, timedelta
from types import SimpleNamespace

import pytest

from app.core.config import Settings
from app.services.auth_service import AuthError, AuthService
from app.services.user_admin import UserAdminService


class Repo:
    def __init__(self, user=None, session=None, recovery=None):
        self.user, self.session, self.recovery = user, session, recovery
        self.failed = 0
        self.revoked_users = []
        self.enabled_calls = []
        self.recovery_used = False
        self.passwords = []

    def lock_users(self): pass
    def prune_old_failures(self, *a): pass
    def get_failed_count(self, key): return self.failed
    def get_by_username(self, name): return self.user if self.user and self.user.username == name else None
    def record_failure(self, **kw): self.failed += 1; return self.failed
    def clear_failures(self, key): self.failed = 0
    def insert_session(self, **kw): self.session = SimpleNamespace(**kw, revoked_at=None, last_seen_at=kw["created_at"])
    def get_session(self, digest): return self.session
    def get_by_user_id(self, uid): return self.user if self.user and self.user.user_id == uid else None
    def touch_session(self, *a): pass
    def revoke_session(self, *a):
        if self.session: self.session.revoked_at = a[1]
    def list_users(self): return [self.user] if self.user else []
    def count_admins(self, **kw): return 0
    def set_enabled(self, uid, enabled, now): self.enabled_calls.append((uid, enabled))
    def revoke_user_sessions(self, uid, now): self.revoked_users.append(uid); return 1
    def set_password(self, uid, password_hash, now, *, must_reset): self.passwords.append((uid, must_reset))
    def get_recovery_token(self, digest): return self.recovery
    def mark_recovery_used(self, digest, now):
        if self.recovery_used: return False
        self.recovery_used = True
        return True
    def insert_recovery_token(self, **kw): self.recovery = {**kw, "used_at": None}


class FakeConnection:
    def __init__(self):
        self.commits = 0
    def execute(self, *args, **kwargs): return SimpleNamespace(rowcount=1, scalar_one=lambda: 0, scalar_one_or_none=lambda: None, mappings=lambda: self, first=lambda: None, all=lambda: [])
    def commit(self): self.commits += 1


def user(role="user", enabled=True):
    return SimpleNamespace(user_id="u1", username="alice", password_hash="$argon2id$broken", role=role,
                           enabled=enabled, must_reset=False, display_name="Alice", created_at=datetime(2026, 1, 1))


def test_role_is_taken_from_user_record_and_disabled_session_denied(monkeypatch):
    service = AuthService(FakeConnection(), Settings(), clock=lambda: datetime(2026, 1, 2))
    repo = Repo(user=user("user"), session=SimpleNamespace(session_digest="x", user_id="u1", csrf_token="c",
        expires_at=datetime(2026, 1, 3), revoked_at=None))
    service.repo = repo
    principal = service.authenticate("opaque-token")
    assert principal.user.role == "user"
    repo.user.enabled = False
    with pytest.raises(AuthError, match="会话无效"):
        service.authenticate("opaque-token")


def test_invalid_session_and_expired_session_rejected():
    service = AuthService(FakeConnection(), Settings(), clock=lambda: datetime(2026, 1, 2))
    service.repo = Repo()
    with pytest.raises(AuthError): service.authenticate(None)
    service.repo.session = SimpleNamespace(session_digest="x", user_id="u1", csrf_token="c",
        expires_at=datetime(2026, 1, 1), revoked_at=None)
    service.repo.user = user()
    with pytest.raises(AuthError): service.authenticate("opaque-token")


def test_admin_api_service_rejects_role_escalation_from_untrusted_shape():
    service = UserAdminService(FakeConnection(), Settings())
    repo = Repo(user=user("user"))
    service.repo = repo
    actor = SimpleNamespace(user=user("user"), session=None)
    with pytest.raises(AuthError) as error:
        service.list_users(actor)
    assert error.value.status_code == 403


def test_disable_revokes_target_sessions_and_protects_self():
    service = UserAdminService(FakeConnection(), Settings(), clock=lambda: datetime(2026, 1, 2))
    repo = Repo(user=user("user"))
    service.repo = repo
    actor_user = user("admin")
    actor_user.user_id = "admin-id"
    actor = SimpleNamespace(user=actor_user, session=None)
    service.set_enabled(actor, "u1", False)
    assert repo.revoked_users == ["u1"]
    self_actor = SimpleNamespace(user=user("admin"), session=None)
    with pytest.raises(AuthError): service.set_enabled(self_actor, "u1", False)


def test_failed_login_audits_and_commits_so_rate_limit_survives_rollback():
    connection = FakeConnection()
    recorded = []

    class RecordingAudit:
        def __init__(self, conn):
            pass

        def record(self, **kw):
            recorded.append(kw)

    import app.services.auth_service as auth_module

    original = auth_module.AuditRepository
    auth_module.AuditRepository = RecordingAudit
    try:
        service = AuthService(connection, Settings(), clock=lambda: datetime(2026, 1, 2))
        service.repo = Repo(user=user())
        with pytest.raises(AuthError) as error:
            service.login("alice", "wrong-password", "127.0.0.1")
    finally:
        auth_module.AuditRepository = original
    assert error.value.status_code == 401
    assert recorded and recorded[-1]["outcome"] == "DENIED"
    assert recorded[-1]["detail"]["reason"] == "invalid_credentials"
    # 失败审计独立提交：不随请求事务回滚丢失，限流计数才能跨请求累计。
    assert connection.commits >= 1
    assert "wrong-password" not in str(recorded)


def test_recovery_token_is_one_time_and_password_reset_revokes_sessions(monkeypatch):
    service = UserAdminService(FakeConnection(), Settings(), clock=lambda: datetime(2026, 1, 2))
    repo = Repo(user=user(), recovery={"user_id": "u1", "used_at": None, "expires_at": datetime(2026, 1, 3)})
    service.repo = repo
    service.use_recovery_token("one-time-token", "long-enough-password")
    assert repo.recovery_used
    assert repo.passwords == [("u1", False)]
    assert repo.revoked_users == ["u1"]
    with pytest.raises(AuthError): service.use_recovery_token("one-time-token", "long-enough-password")
