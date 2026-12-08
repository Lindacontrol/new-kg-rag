"""口令散列与会话摘要工具。

- 口令用 **Argon2id**（argon2-cffi 的 recommended 参数集）散列，绝不明文保存或记录。
- 会话令牌不落库明文：数据库只存 **SHA-256 摘要**。
"""

from __future__ import annotations

import hashlib
import hmac
import secrets

from argon2 import PasswordHasher

_hasher = PasswordHasher()


def hash_password(password: str) -> str:
    """生成 Argon2id 口令散列。"""

    return _hasher.hash(password)


def verify_password(password: str, password_hash: str) -> bool:
    """校验口令；散列损坏时返回 False 而不抛异常。"""

    try:
        return _hasher.verify(password_hash, password)
    except Exception:
        return False


def needs_rehash(password_hash: str) -> bool:
    try:
        return _hasher.check_needs_rehash(password_hash)
    except Exception:
        return True


def new_session_token() -> str:
    """生成高熵会话令牌（明文只在响应 Cookie 中出现一次）。"""

    return secrets.token_urlsafe(48)


def token_digest(token: str) -> str:
    """会话令牌摘要；数据库与日志中只出现该值。"""

    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def new_csrf_token() -> str:
    return secrets.token_urlsafe(32)


def constant_time_equals(left: str, right: str) -> bool:
    return hmac.compare_digest(left, right)
