"""隔离区落盘与指纹去重。

对应 FR-COL-03 / FR-COL-04：

- 原件写入**隔离区**（``runtime/acquisition/``），不进仓库、不进产品库。
- 以内容 SHA-256 去重：不同 URL 相同字节，保留链接记录并指向已保存原件。
- 原件已存在且哈希核验通过时，重跑**直接复用**，不重复下载。
- PDF 校验文件头；本机有 ``pdftotext`` 时提取正文并保留分页符；
  HTML 生成阅读辅助文本。**无法提取文字的原件仍保留**并标记状态。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import UTC, datetime
import hashlib
import json
from pathlib import Path
import shutil
import subprocess

from app.domain.collection.fetcher import looks_like_pdf

QUARANTINE_DIR = "runtime/acquisition"
PDF_MAGIC = b"%PDF-"


@dataclass
class StoredFile:
    """一份已落盘的原件。"""

    url: str
    source_id: str
    path: str
    sha256: str
    size: int
    content_type: str
    extension: str
    state: str  # saved | already_saved | duplicate_content
    text_path: str | None = None
    text_sha256: str | None = None
    text_state: str = "not_extracted"

    def as_dict(self) -> dict:
        return {
            "url": self.url,
            "source_id": self.source_id,
            "path": self.path,
            "sha256": self.sha256,
            "size": self.size,
            "content_type": self.content_type,
            "extension": self.extension,
            "state": self.state,
            "text_path": self.text_path,
            "text_sha256": self.text_sha256,
            "text_state": self.text_state,
        }


@dataclass
class Quarantine:
    """隔离区目录。所有下载物落在这里。"""

    root: Path
    files: list[StoredFile] = field(default_factory=list)

    @property
    def objects_dir(self) -> Path:
        return self.root / "objects"

    @property
    def index_path(self) -> Path:
        return self.root / "capture-index.json"

    def ensure(self) -> None:
        self.objects_dir.mkdir(parents=True, exist_ok=True)

    def object_path(self, sha256: str, extension: str) -> Path:
        return self.objects_dir / f"{sha256}{extension}"

    def load_index(self) -> dict[str, dict]:
        """载入「URL → 已保存原件」与「哈希 → 已保存原件」两张索引。"""

        if not self.index_path.is_file():
            return {"by_url": {}, "by_hash": {}}
        try:
            data = json.loads(self.index_path.read_text(encoding="utf-8"))
        except json.JSONDecodeError:
            return {"by_url": {}, "by_hash": {}}
        return {
            "by_url": data.get("by_url", {}),
            "by_hash": data.get("by_hash", {}),
        }

    def save_index(self, index: dict) -> None:
        self.ensure()
        payload = {
            "version": 1,
            "updated_at": datetime.now(UTC).isoformat(),
            "by_url": index["by_url"],
            "by_hash": index["by_hash"],
        }
        self.index_path.write_text(
            json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
        )

    def store(
        self,
        url: str,
        source_id: str,
        body: bytes,
        content_type: str = "",
        index: dict | None = None,
    ) -> StoredFile:
        """落盘一份原件，并做哈希去重。

        ``index`` 传入时会被就地更新，便于一次批次内复用。
        """

        self.ensure()
        if index is None:
            index = self.load_index()

        sha256 = hashlib.sha256(body).hexdigest()

        # URL 已下过 → 复用（并核验哈希仍一致）。
        existing_by_url = index["by_url"].get(url)
        if existing_by_url:
            path = self.root / existing_by_url["path"]
            if path.is_file() and hashlib.sha256(path.read_bytes()).hexdigest() == sha256:
                # 同一 URL 可能被**不同来源**引用（转载站链到原文）。
                # 这里要把当前来源补进来源列表——
                # 否则后来这个来源下筛不出这份材料。
                source_ids = list(existing_by_url.get("source_ids") or [])
                if source_id not in source_ids:
                    source_ids.append(source_id)
                existing_by_url["source_ids"] = source_ids
                hash_record = index["by_hash"].get(sha256)
                if hash_record is not None:
                    hash_ids = list(hash_record.get("source_ids") or [])
                    if source_id not in hash_ids:
                        hash_ids.append(source_id)
                    hash_record["source_ids"] = hash_ids
                return StoredFile(
                    url=url,
                    source_id=source_id,
                    path=existing_by_url["path"],
                    sha256=sha256,
                    size=existing_by_url.get("size", len(body)),
                    content_type=existing_by_url.get("content_type", content_type),
                    extension=existing_by_url.get("extension", ""),
                    state="already_saved",
                    text_path=existing_by_url.get("text_path"),
                    text_sha256=existing_by_url.get("text_sha256"),
                    text_state=existing_by_url.get("text_state", "not_extracted"),
                )

        # 内容重复 → 指向已保存原件，保留链接记录。
        existing_by_hash = index["by_hash"].get(sha256)
        if existing_by_hash:
            record = dict(existing_by_hash)
            record.setdefault("urls", [])
            if url not in record["urls"]:
                record["urls"].append(url)
            # **同一份内容可能来自多个来源**（官方站点与转载站发同一份通报）。
            # 索引里必须把**所有**来源都记下来，而不是只留第一个——
            # 否则后来的来源会被算到前一个来源头上，
            # 筛选时用错 ``material_type``，事件归并也就跟着错。
            record.setdefault("source_ids", [])
            if source_id not in record["source_ids"]:
                record["source_ids"].append(source_id)
            index["by_hash"][sha256] = record
            index["by_url"][url] = {
                "path": record["path"],
                "sha256": sha256,
                "size": record.get("size", len(body)),
                "content_type": record.get("content_type", content_type),
                "extension": record.get("extension", ""),
                # 这条 URL **确实是**当前来源下载的，所以记当前来源；
                # 全部来源另存于 ``source_ids``。
                "source_id": source_id,
                "source_ids": list(record["source_ids"]),
                "text_path": record.get("text_path"),
                "text_sha256": record.get("text_sha256"),
                "text_state": record.get("text_state", "not_extracted"),
            }
            return StoredFile(
                url=url,
                source_id=source_id,
                path=record["path"],
                sha256=sha256,
                size=record.get("size", len(body)),
                content_type=record.get("content_type", content_type),
                extension=record.get("extension", ""),
                state="duplicate_content",
                text_path=record.get("text_path"),
                text_sha256=record.get("text_sha256"),
                text_state=record.get("text_state", "not_extracted"),
            )

        extension = _extension_for(content_type, body)
        path = self.object_path(sha256, extension)
        path.write_bytes(body)

        record = {
            "path": path.relative_to(self.root).as_posix(),
            "sha256": sha256,
            "size": len(body),
            "content_type": content_type,
            "extension": extension,
            "urls": [url],
            "source_id": source_id,
            # 全部来源（同一份内容可能来自多个站点）。
            "source_ids": [source_id],
        }
        index["by_hash"][sha256] = record
        index["by_url"][url] = {
            "path": record["path"],
            "sha256": sha256,
            "size": record["size"],
            "content_type": content_type,
            "extension": extension,
            "source_id": source_id,
            "source_ids": [source_id],
            "text_path": None,
            "text_sha256": None,
            "text_state": "not_extracted",
        }

        stored = StoredFile(
            url=url,
            source_id=source_id,
            path=record["path"],
            sha256=sha256,
            size=len(body),
            content_type=content_type,
            extension=extension,
            state="saved",
        )
        self._extract_text(stored, index)
        return stored

    def _extract_text(self, stored: StoredFile, index: dict) -> None:
        """提取阅读辅助文本。**提取失败不影响原件留存。**"""

        source_path = self.root / stored.path
        text_state = "not_extracted"
        text_bytes: bytes | None = None

        if stored.extension == ".pdf":
            if not looks_like_pdf(source_path.read_bytes()[:8]):
                text_state = "invalid_pdf_header"
            else:
                text_bytes, text_state = _extract_pdf_text(source_path)
        elif stored.extension in {".html", ".htm"}:
            text_bytes, text_state = _extract_html_text(source_path)
        else:
            text_state = "no_extractor_for_kind"

        if text_bytes is not None:
            text_path = self.objects_dir / f"{stored.sha256}.text"
            text_path.write_bytes(text_bytes)
            stored.text_path = text_path.relative_to(self.root).as_posix()
            stored.text_sha256 = hashlib.sha256(text_bytes).hexdigest()
            stored.text_state = text_state
        else:
            stored.text_state = text_state

        index["by_hash"][stored.sha256].update(
            {
                "text_path": stored.text_path,
                "text_sha256": stored.text_sha256,
                "text_state": stored.text_state,
            }
        )
        index["by_url"][stored.url].update(
            {
                "text_path": stored.text_path,
                "text_sha256": stored.text_sha256,
                "text_state": stored.text_state,
            }
        )


def _extension_for(content_type: str, body: bytes) -> str:
    lowered = (content_type or "").lower()
    if "pdf" in lowered or body.startswith(PDF_MAGIC):
        return ".pdf"
    if "html" in lowered:
        return ".html"
    if "text/plain" in lowered:
        return ".txt"
    if "zip" in lowered:
        return ".zip"
    return ".bin"


def _extract_pdf_text(path: Path) -> tuple[bytes | None, str]:
    """用本机 ``pdftotext`` 提取正文，保留分页符。"""

    binary = shutil.which("pdftotext")
    if not binary:
        return None, "pdftotext_unavailable"
    try:
        completed = subprocess.run(
            [binary, "-layout", "-enc", "UTF-8", str(path), "-"],
            capture_output=True,
            timeout=120,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return None, "pdftotext_failed"
    if completed.returncode != 0:
        return None, "pdftotext_failed"
    return completed.stdout, "extracted"


def _extract_html_text(path: Path) -> tuple[bytes | None, str]:
    from app.domain.collection.discover import decode_html, extract_text_lines

    try:
        raw = path.read_bytes()
    except OSError:
        return None, "read_failed"
    html = decode_html(raw, None)
    lines = extract_text_lines(html)
    if not lines:
        return None, "no_readable_text"
    return ("\n".join(lines) + "\n").encode("utf-8"), "extracted"
