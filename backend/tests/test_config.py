"""配置层冒烟测试：只验证加载与校验规则，不连接任何外部服务。"""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from app.core.config import Settings


def _base(**overrides) -> dict:
    data = {
        "environment": "development",
        "mysql_host": "127.0.0.1",
        "mysql_port": 3306,
        "mysql_database": "grid_insight",
        "mysql_username": "grid_insight",
        "mysql_password": "secret",
        "neo4j_uri": "bolt://127.0.0.1:17687",
        "neo4j_username": "neo4j",
        "neo4j_password": "secret",
        "allowed_origins": ["http://localhost:5173"],
    }
    data.update(overrides)
    return data


def test_settings_load_without_side_effect():
    settings = Settings(**_base())
    assert settings.mysql_database == "grid_insight"
    assert settings.docs_enabled is True


def test_secret_is_masked():
    settings = Settings(**_base())
    assert settings.mysql_password.get_secret_value() == "secret"
    assert "secret" not in repr(settings.mysql_password)


@pytest.mark.parametrize(
    "uri",
    [
        "http://127.0.0.1:7687",
        "bolt://user:pass@127.0.0.1:7687",
        "bolt://127.0.0.1:7687/db",
        "bolt://",
    ],
)
def test_bad_neo4j_uri_rejected(uri):
    with pytest.raises(ValidationError):
        Settings(**_base(neo4j_uri=uri))


@pytest.mark.parametrize(
    "origin",
    ["http://example.com", "https://*", "http://localhost:5173/path", "localhost:5173"],
)
def test_bad_origin_rejected(origin):
    with pytest.raises(ValidationError):
        Settings(**_base(allowed_origins=[origin]))


def test_production_requires_secure_cookie():
    with pytest.raises(ValidationError):
        Settings(**_base(environment="production", cookie_secure=False))


def test_production_rejects_loopback_http_origin():
    with pytest.raises(ValidationError):
        Settings(
            **_base(
                environment="production",
                cookie_secure=True,
                allowed_origins=["http://localhost:5173"],
            )
        )


def test_development_insecure_cookie_only_loopback():
    with pytest.raises(ValidationError):
        Settings(**_base(allowed_origins=["http://example.com"]))


def test_external_service_requires_https():
    with pytest.raises(ValidationError):
        Settings(**_base(llm_base_url="http://example.com/v1"))


def test_external_service_allows_loopback_http():
    settings = Settings(**_base(llm_base_url="http://127.0.0.1:8000/v1/"))
    assert settings.llm_base_url == "http://127.0.0.1:8000/v1"


def test_database_identifier_rejects_injection():
    with pytest.raises(ValidationError):
        Settings(**_base(mysql_database="grid_insight; DROP DATABASE x"))
