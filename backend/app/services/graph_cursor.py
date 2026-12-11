"""签名游标分页（沿用旧项目 graph_read 口径，按当前 release 代适配）。

游标绑定：op + 查询参数摘要 + 活动代摘要 + offset。签名不匹配、参数被改、
或活动代已切换（知识代更新）时分别拒绝，避免翻页时读到半新半旧的图谱。
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
import re


class CursorError(ValueError):
    """游标无效（签名/参数不匹配）。"""


class CursorStaleError(CursorError):
    """游标绑定代已不是当前活动代，应刷新后重新查询。"""


def _encode(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")


def _decode(text: str) -> bytes:
    if not re.fullmatch(r"[A-Za-z0-9_-]+", text or ""):
        raise CursorError("游标格式不合法")
    try:
        raw = base64.b64decode(text + "=" * (-len(text) % 4), altchars=b"-_", validate=True)
    except Exception as exc:
        raise CursorError("游标格式不合法") from exc
    if _encode(raw) != text:
        raise CursorError("游标格式不合法")
    return raw


def release_digest(release_id: str) -> str:
    return hashlib.sha256(str(release_id).encode("utf-8")).hexdigest()


class GraphCursor:
    def __init__(self, secret: bytes):
        if not isinstance(secret, (bytes, bytearray)) or len(secret) < 16:
            raise ValueError("graph cursor secret 至少 16 字节")
        self._secret = bytes(secret)

    def _sign(self, raw: bytes) -> bytes:
        return hmac.new(self._secret, raw, hashlib.sha256).digest()

    def encode(self, *, release_id: str, offset: int, parameters: dict) -> str:
        payload = {"v": 1, "release": release_digest(release_id), "offset": int(offset), **parameters}
        raw = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
        token = _encode(raw) + "." + _encode(self._sign(raw))
        if len(token) > 2048:
            raise CursorError("游标过长")
        return token

    def decode(self, cursor: str, *, release_id: str, parameters: dict) -> int:
        if not cursor or cursor.count(".") != 1 or len(cursor) > 2048:
            raise CursorError("游标不合法")
        encoded, supplied_b64 = cursor.split(".")
        raw, supplied = _decode(encoded), _decode(supplied_b64)
        if not hmac.compare_digest(self._sign(raw), supplied):
            raise CursorError("游标签名不合法")
        try:
            payload = json.loads(raw.decode("utf-8"))
        except Exception as exc:
            raise CursorError("游标内容不合法") from exc
        expected_keys = {"v", "release", "offset", *parameters.keys()}
        if not isinstance(payload, dict) or set(payload) != expected_keys:
            raise CursorError("游标参数不匹配")
        if payload.get("v") != 1 or any(payload.get(k) != v for k, v in parameters.items()):
            raise CursorError("游标参数不匹配")
        if payload.get("release") != release_digest(release_id):
            raise CursorStaleError("知识图谱已更新，请刷新后重新查询")
        offset = payload.get("offset")
        if type(offset) is not int or offset < 0:
            raise CursorError("游标偏移不合法")
        return offset


def derive_cursor_secret(settings) -> bytes:
    """从部署配置派生稳定的游标密钥（不落日志）；无配置时用开发默认值。"""
    raw = ""
    getter = getattr(settings, "graph_cursor_secret", None)
    if getter is not None:
        raw = getter.get_secret_value() if hasattr(getter, "get_secret_value") else str(getter)
    if len(raw) >= 16:
        return hashlib.sha256(raw.encode("utf-8")).digest()
    seed = ""
    for attr in ("mysql_password", "neo4j_password", "llm_api_key"):
        val = getattr(settings, attr, None)
        if val is not None:
            seed += val.get_secret_value() if hasattr(val, "get_secret_value") else str(val)
    if seed:
        return hashlib.sha256(("graph-cursor:" + seed).encode("utf-8")).digest()
    return hashlib.sha256(b"graph-cursor:dev-only-secret-change-in-production").digest()
