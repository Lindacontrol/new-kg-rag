"""P4-A：文档接收（真实 PDF/文本）。"""
from __future__ import annotations

import hashlib
import io
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Iterable

from pypdf import PdfReader

_ALLOWED_EXTENSIONS = {".pdf": "application/pdf", ".txt": "text/plain"}
DOCUMENT_KINDS = ("report", "public_case", "procedure", "vendor")


class DocumentReceiveError(ValueError):
    pass


@dataclass(frozen=True)
class ReceivedDocument:
    storage_id: str
    original_filename: str
    storage_path: Path
    sha256: str
    byte_size: int
    page_count: int
    mime_type: str
    document_kind: str
    subdomain: str
    text: str
    pages: tuple[str, ...]
    is_duplicate: bool = False
    duplicate_of: str | None = None


def _safe_filename(name: str) -> str:
    if not isinstance(name, str) or not name.strip():
        raise DocumentReceiveError("文件名不合法")
    if "/" in name or "\\" in name:
        raise DocumentReceiveError("文件名不合法")
    base = Path(name).name
    if not base or base in (".", "..") or ".." in base:
        raise DocumentReceiveError("文件名不合法")
    return base


def _extension(name: str) -> str:
    return Path(name).suffix.lower()


def _detect_mime(name: str, content_type: str | None) -> str:
    ext = _extension(name)
    if ext not in _ALLOWED_EXTENSIONS:
        raise DocumentReceiveError("不支持的文件类型：" + (ext or "(无扩展名)"))
    declared = (content_type or "").split(";")[0].strip().lower()
    expected = _ALLOWED_EXTENSIONS[ext]
    if declared and declared not in {expected, "application/octet-stream"}:
        raise DocumentReceiveError("Content-Type 与扩展名不匹配：" + declared)
    return expected


def _read_pdf(data, *, max_pages, max_chars):
    if not data.startswith(b"%PDF-"):
        raise DocumentReceiveError("不是合法的 PDF 文件（文件头错误）")
    try:
        reader = PdfReader(io.BytesIO(data))
    except Exception as exc:
        raise DocumentReceiveError("PDF 解析失败：" + type(exc).__name__) from exc
    if reader.is_encrypted:
        try:
            ok = reader.decrypt("")
        except Exception:
            ok = 0
        if not ok:
            raise DocumentReceiveError("PDF 已加密，无法解密")
    try:
        pages = reader.pages
        page_count = len(pages)
    except Exception as exc:
        raise DocumentReceiveError("PDF 页面读取失败：" + type(exc).__name__) from exc
    if page_count == 0:
        raise DocumentReceiveError("PDF 无可用页面")
    if page_count > max_pages:
        raise DocumentReceiveError("页数 %d 超过上限 %d" % (page_count, max_pages))
    texts = []
    total = 0
    for page in pages:
        try:
            txt = page.extract_text() or ""
        except Exception:
            txt = ""
        texts.append(txt)
        total += len(txt)
        if total > max_chars:
            raise DocumentReceiveError("可用文本量 %d 超过上限 %d" % (total, max_chars))
    if all(not t.strip() for t in texts):
        raise DocumentReceiveError("PDF 为扫描件或无文字层，本版不支持 OCR")
    return page_count, tuple(texts)


def _read_txt(data, *, max_chars):
    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise DocumentReceiveError("文本不是合法 UTF-8：" + str(exc)) from exc
    if len(text) > max_chars:
        raise DocumentReceiveError("文本长度 %d 超过上限 %d" % (len(text), max_chars))
    if not text.strip():
        raise DocumentReceiveError("文本内容为空")
    return 1, (text,)


class DocumentReceiver:
    def __init__(self, *, settings, storage_root, seen_shas=None):
        self.settings = settings
        self.storage_root = Path(storage_root)
        self.storage_root.mkdir(parents=True, exist_ok=True)
        self._seen_shas = seen_shas

    def store_original(self, data: bytes, filename: str, *, sha256: str | None = None):
        """把原始文件写进受保护目录；可先校验再落盘（避免坏文件占住内容哈希）。"""

        # 原文按内容寻址：<sha256>.pdf。同一内容重传/重建容器后都能找回原文。
        ext = _extension(filename)
        storage_path = self.storage_root / ((sha256 or uuid.uuid4().hex) + ext)
        root_resolved = self.storage_root.resolve()
        resolved = storage_path.resolve()
        if resolved != root_resolved and root_resolved not in resolved.parents:
            raise DocumentReceiveError("存储路径不安全")
        if not storage_path.is_file():
            storage_path.write_bytes(data)
        return storage_path.stem, storage_path

    def receive(self, data, *, filename, content_type=None, document_kind="report", subdomain="transmission"):
        if not isinstance(data, (bytes, bytearray)):
            raise DocumentReceiveError("上传数据必须是字节")
        data = bytes(data)
        if len(data) == 0:
            raise DocumentReceiveError("上传文件为空")
        if len(data) > self.settings.upload_max_bytes:
            raise DocumentReceiveError("文件大小 %d 超过上限 %d" % (len(data), self.settings.upload_max_bytes))

        safe_name = _safe_filename(filename)
        mime = _detect_mime(safe_name, content_type)
        if document_kind not in DOCUMENT_KINDS:
            raise DocumentReceiveError("不合法的 document_kind：" + document_kind)

        sha = hashlib.sha256(data).hexdigest()

        duplicate_of = None
        is_duplicate = False
        if self._seen_shas is not None:
            try:
                seen = set(self._seen_shas())
            except Exception:
                seen = set()
            if sha in seen:
                is_duplicate = True
                duplicate_of = sha

        if mime == "application/pdf":
            page_count, pages = _read_pdf(data, max_pages=self.settings.upload_max_pages, max_chars=self.settings.document_max_text_chars)
        else:
            page_count, pages = _read_txt(data, max_chars=self.settings.document_max_text_chars)

        storage_id, storage_path = self.store_original(data, safe_name, sha256=sha)

        if mime == "application/pdf":
            full_text = "\n\n".join("--- 第 %d 页 ---\n%s" % (i + 1, p) for i, p in enumerate(pages))
        else:
            full_text = pages[0]

        return ReceivedDocument(
            storage_id=storage_id,
            original_filename=safe_name,
            storage_path=storage_path,
            sha256=sha,
            byte_size=len(data),
            page_count=page_count,
            mime_type=mime,
            document_kind=document_kind,
            subdomain=subdomain,
            text=full_text,
            pages=pages,
            is_duplicate=is_duplicate,
            duplicate_of=duplicate_of,
        )


__all__ = ["DOCUMENT_KINDS", "DocumentReceiveError", "DocumentReceiver", "ReceivedDocument"]
