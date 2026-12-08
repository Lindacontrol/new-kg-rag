"""pytest 共享夹具。

约定：
- ``PROJECT_ROOT`` 指向仓库根，测试一律用它定位 ``data/``、``internal/``；
- 需要真实数据库的测试用 ``db_engine`` 夹具，**数据库不可用时跳过**而不是失败，
  避免本地没起服务就把整个测试跑红。
"""

from __future__ import annotations

from pathlib import Path
import sys

import pytest

BACKEND_ROOT = Path(__file__).resolve().parents[1]
if str(BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(BACKEND_ROOT))

PROJECT_ROOT = BACKEND_ROOT.parent


@pytest.fixture(scope="session")
def project_root() -> Path:
    return PROJECT_ROOT


@pytest.fixture(scope="session")
def db_engine():
    """真实 MySQL 引擎；连不上就跳过该测试（而不是判失败）。"""

    from app.core.config import get_settings
    from app.core.db import build_engine

    settings = get_settings()
    if not settings.mysql_configured:
        pytest.skip("未配置 MYSQL_PASSWORD，跳过数据库相关测试")
    try:
        engine = build_engine(settings)
        with engine.connect() as connection:
            connection.exec_driver_sql("SELECT 1")
    except Exception as exc:  # pragma: no cover - 取决于本机环境
        pytest.skip(f"MySQL 不可用（{type(exc).__name__}），跳过数据库相关测试")
    yield engine
    engine.dispose()
