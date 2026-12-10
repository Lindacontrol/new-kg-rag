"""公开注册即时建号，无管理员审核。"""
from datetime import datetime
from types import SimpleNamespace

import pytest

from app.services.auth_service import AuthError
from app.services.registration import RegistrationService


class FakeRepo:
    def __init__(self, *, exists=False):
        self.exists = exists
        self.inserted_user = None

    def registration_username_exists(self, username):
        return self.exists

    def lock_users(self):
        pass

    def insert_user(self, **kw):
        self.inserted_user = kw
        return SimpleNamespace(**kw)


class FakeConnection:
    def execute(self, *a, **kw):
        return SimpleNamespace(rowcount=1)


def svc(repo, monkeypatch):
    class NoAudit:
        def __init__(self, conn):
            pass
        def record(self, **kw):
            pass
    monkeypatch.setattr("app.services.registration.AuditRepository", NoAudit)
    service = RegistrationService(FakeConnection(), clock=lambda: datetime(2026, 1, 2))
    service.repo = repo
    return service


def test_submit_creates_account_immediately(monkeypatch):
    repo = FakeRepo()
    result = svc(repo, monkeypatch).submit(username="bob", email="b@x.cn", password="long-enough-password", requested_role="admin")
    assert result["status"] == "created"
    assert result["account_created"] is True
    assert result["requires_admin_review"] is False
    assert result["role"] == "admin"
    assert repo.inserted_user["username"] == "bob"
    assert repo.inserted_user["role"] == "admin"
    assert repo.inserted_user["must_reset"] is False
    assert repo.inserted_user["password_hash"] != "long-enough-password"


def test_submit_existing_username_conflicts(monkeypatch):
    repo = FakeRepo(exists=True)
    with pytest.raises(AuthError) as exc:
        svc(repo, monkeypatch).submit(username="bob", email="", password="long-enough-password", requested_role="user")
    assert exc.value.status_code == 409
    assert repo.inserted_user is None


def test_submit_validates_input(monkeypatch):
    service = svc(FakeRepo(), monkeypatch)
    with pytest.raises(AuthError):
        service.submit(username="bo", email="", password="long-enough-password", requested_role="user")
    with pytest.raises(AuthError):
        service.submit(username="bob", email="bad", password="long-enough-password", requested_role="user")
    with pytest.raises(AuthError):
        service.submit(username="bob", email="", password="short", requested_role="user")
