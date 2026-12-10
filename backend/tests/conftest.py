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


def pytest_configure(config: pytest.Config) -> None:
    """把 ``--basetemp`` 定到**仓库根**下的绝对路径。

    两个原因：

    1. **相对路径随工作目录漂移**。``--basetemp=runtime/pytest-tmp``
       在 ini 里只能写相对路径，从仓库根跑和从 ``backend/`` 跑
       解析到两个不同的地方，后者的父目录还不存在 → 直接报错。
       测试从哪个目录跑都该得到同一个结果。
    2. **系统临时目录可能不可用**。本机上
       ``%TEMP%\\pytest-of-<user>`` 会抛 ``PermissionError: [WinError 5]``，
       pytest 于是无法创建 ``tmp_path``——26 个测试直接 error。
       指定仓库内的路径就绕开了这个坑。

    用户显式传了 ``--basetemp`` 就尊重用户的值。
    """

    if config.getoption("basetemp", None):
        return
    basetemp = PROJECT_ROOT / "runtime" / "pytest-tmp"
    basetemp.mkdir(parents=True, exist_ok=True)
    config.option.basetemp = str(basetemp)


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
