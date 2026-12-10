"""session_scope：服务层中途提交后，外层收尾不再报「事务不活动」。"""

import pytest

from app.core.db import session_scope


class _Transaction:
    def __init__(self):
        self.active = True
        self.committed = False
        self.rolled_back = False

    @property
    def is_active(self):
        return self.active

    def commit(self):
        self.committed = True
        self.active = False

    def rollback(self):
        self.rolled_back = True
        self.active = False


class _Connection:
    def __init__(self):
        self.transaction = _Transaction()
        self.closed = False

    def begin(self):
        return self.transaction

    def commit(self):
        # 服务层在请求中途独立提交：连接上的事务随之结束。
        self.transaction.commit()

    def close(self):
        self.closed = True


class _Engine:
    def __init__(self):
        self.connection = _Connection()

    def connect(self):
        return self.connection


def test_scope_tolerates_mid_request_commit():
    engine = _Engine()
    with session_scope(engine) as connection:
        connection.commit()  # 模拟失败态独立提交
    assert engine.connection.transaction.committed
    assert engine.connection.closed


def test_scope_still_rolls_back_on_error():
    engine = _Engine()
    with pytest.raises(RuntimeError):
        with session_scope(engine):
            raise RuntimeError("boom")
    assert engine.connection.transaction.rolled_back
    assert engine.connection.closed
