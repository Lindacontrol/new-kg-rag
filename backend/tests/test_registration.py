"""注册申请：公开提交防枚举；管理员审核后建号，拒绝不建号。"""
from datetime import datetime
from types import SimpleNamespace

import pytest

from app.core.config import Settings
from app.services.auth_service import AuthError
from app.services.registration import RegistrationService


class FakeRepo:
    def __init__(self, *, exists=False, pending=False):
        self.exists = exists
        self.pending = pending
        self.inserted = None
        self.finished = None
        self.inserted_user = None
        self.registration = {
            "request_id": "registration_1", "username": "bob", "email": "b@x.cn",
            "requested_role": "user", "password_hash": "$argon2id$hash", "status": "PENDING",
        }

    def registration_username_exists(self, username):
        return self.exists

    def pending_registration(self, username):
        return self.pending

    def insert_registration(self, **kw):
        self.inserted = kw

    def lock_users(self):
        pass

    def get_registration(self, request_id, *, for_update=False):
        return dict(self.registration) if request_id == "registration_1" else None

    def insert_user(self, **kw):
        self.inserted_user = kw
        return SimpleNamespace(**kw)

    def finish_registration_review(self, **kw):
        self.finished = kw

    def list_registrations(self, *, limit=200):
        return [self.registration]


class FakeConnection:
    def execute(self, *a, **kw):
        return SimpleNamespace(rowcount=1)


def svc(repo):
    service = RegistrationService(FakeConnection(), clock=lambda: datetime(2026, 1, 2))
    service.repo = repo
    return service


def admin_actor():
    user = SimpleNamespace(user_id="a1", username="root", role="admin", enabled=True)
    return SimpleNamespace(user=user, session=None)


def test_submit_creates_pending_request_without_account():
    repo = FakeRepo()
    result = svc(repo).submit(username="bob", email="b@x.cn", password="long-enough-password", requested_role="admin")
    assert result == {"status": "received", "account_created": False, "requires_admin_review": True}
    assert repo.inserted["username"] == "bob"
    assert repo.inserted["requested_role"] == "admin"
    assert repo.inserted["password_hash"] != "long-enough-password"


def test_submit_existing_or_pending_still_generic_ack():
    for repo in (FakeRepo(exists=True), FakeRepo(pending=True)):
        result = svc(repo).submit(username="bob", email="", password="long-enough-password", requested_role="user")
        assert result["status"] == "received"
        assert repo.inserted is None


def test_submit_validates_input():
    service = svc(FakeRepo())
    with pytest.raises(AuthError):
        service.submit(username="bo", email="", password="long-enough-password", requested_role="user")
    with pytest.raises(AuthError):
        service.submit(username="bob", email="bad", password="long-enough-password", requested_role="user")
    with pytest.raises(AuthError):
        service.submit(username="bob", email="", password="short", requested_role="user")


def test_review_approve_creates_user_with_granted_role(monkeypatch):
    repo = FakeRepo()
    service = svc(repo)

    class NoAudit:
        def __init__(self, conn):
            pass
        def record(self, **kw):
            pass

    monkeypatch.setattr("app.services.registration.AuditRepository", NoAudit)
    out = service.review(admin_actor(), "registration_1", decision="approve", granted_role="admin", note="已核验身份与业务权限，批准。")
    assert out["status"] == "APPROVED"
    assert out["granted_role"] == "admin"
    assert repo.inserted_user["role"] == "admin"
    assert repo.finished["status"] == "APPROVED"
    assert repo.finished["created_user_id"] == repo.inserted_user["user_id"]


def test_review_reject_creates_no_user(monkeypatch):
    repo = FakeRepo()
    service = svc(repo)

    class NoAudit:
        def __init__(self, conn):
            pass
        def record(self, **kw):
            pass

    monkeypatch.setattr("app.services.registration.AuditRepository", NoAudit)
    out = service.review(admin_actor(), "registration_1", decision="reject", granted_role="user", note="身份核验不通过，拒绝申请。")
    assert out["status"] == "REJECTED"
    assert repo.inserted_user is None


def test_review_requires_admin_and_note(monkeypatch):
    service = svc(FakeRepo())
    user_actor = SimpleNamespace(user=SimpleNamespace(user_id="u1", role="user", enabled=True), session=None)
    with pytest.raises(AuthError) as exc:
        service.review(user_actor, "registration_1", decision="approve", granted_role="user", note="1234567890")
    assert exc.value.status_code == 403
    with pytest.raises(AuthError):
        service.review(admin_actor(), "registration_1", decision="approve", granted_role="user", note="short")
