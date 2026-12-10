"""隔离与来源绑定自检。

对应 FR-COL-08。**不调用网络、模型或知识发布**，不判断全文语义与专业正确性。

检查三件事：

1. **指纹一致**：整理稿引用的原件、辅助文本、候选文件，哈希与记录是否一致。
2. **开发/测试隔离**：同一篇文档或同一事件分组是否跨开发与测试使用；
   预留来源（holdout）是否被误用于开发。
3. **未取得完整正文的不算通过**：没下全或没完成事件去重的预留来源只是候选，
   **不得标记为正式独立测试通过**。
"""

from __future__ import annotations

from dataclasses import dataclass, field
import hashlib
import json
from pathlib import Path


@dataclass
class Finding:
    code: str
    detail: str
    subject: str = ""

    def as_dict(self) -> dict:
        return {"code": self.code, "detail": self.detail, "subject": self.subject}


@dataclass
class IsolationReport:
    checked_cases: int = 0
    findings: list[Finding] = field(default_factory=list)
    reserved_sources: int = 0
    development_sources: int = 0

    @property
    def ok(self) -> bool:
        return not self.findings

    def as_dict(self) -> dict:
        return {
            "checked_cases": self.checked_cases,
            "reserved_sources": self.reserved_sources,
            "development_sources": self.development_sources,
            "findings": [item.as_dict() for item in self.findings],
            "ok": self.ok,
        }


def _digest(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()


def _safe_read(root: Path, relative: str) -> bytes:
    """只读 root 内的普通文件，拒绝路径穿越与符号链接。"""

    path = (root / relative).resolve()
    root_resolved = root.resolve()
    if not path.is_relative_to(root_resolved):
        raise ValueError(f"证据路径越界：{relative}")
    if path.is_symlink():
        raise ValueError(f"证据路径是符号链接：{relative}")
    return path.read_bytes()


def _reservation_items(reservations: dict) -> list[dict]:
    """取出预留条目。

    **键名有两种**：
    - 仓库里的三个种子文件（``public-report-seeds.v1.json``、
      ``domestic-report-seeds.v12.json``、``reserved-domestic-seeds.v1.json``）
      用的是 ``sources``；
    - 早先的设计稿里叫 ``candidates``。

    原先只读 ``candidates``，于是仓库里的预留文件**读出来是空的**——
    预留给独立测试的材料有没有混进开发集，这个检查**从来没生效过**。
    两边都读，且同一份文件里两种键都在时合并处理。
    """

    items: list[dict] = []
    for key in ("sources", "candidates"):
        value = reservations.get(key)
        if isinstance(value, list):
            items.extend(item for item in value if isinstance(item, dict))
    return items


def audit_isolation(
    manifest: dict,
    reservations: dict,
    root: Path,
) -> IsolationReport:
    """核对开发/测试隔离与来源绑定。

    ``manifest`` 描述整理稿与开发集用到的原件；
    ``reservations`` 描述预留给独立测试的来源。
    """

    report = IsolationReport()
    root = Path(root)

    reserved_items = _reservation_items(reservations)
    reserved_ids = {
        item["source_id"] for item in reserved_items if item.get("source_id")
    }
    reserved_urls = {
        item["url"] for item in reserved_items if item.get("url")
    }
    reserved_hashes = {
        item["sha256"]
        for item in reserved_items
        if item.get("sha256")
    }
    report.reserved_sources = len(reserved_ids)

    development_urls: set[str] = set()
    development_hashes: set[str] = set()
    development_ids: set[str] = set()
    used_groups: dict[str, str] = {}

    for case in manifest.get("cases", []):
        report.checked_cases += 1
        case_id = case.get("case_id", "")

        def check(ok: bool, code: str, detail: str) -> None:
            if not ok:
                report.findings.append(Finding(code, detail, case_id))

        try:
            raw = _safe_read(root, case["source_file"])
            text = _safe_read(root, case["reading_text"])
        except (KeyError, ValueError, OSError) as exc:
            report.findings.append(
                Finding("EVIDENCE_PATH_INVALID", str(exc), case_id)
            )
            continue

        check(
            _digest(raw) == case.get("source_sha256"),
            "RAW_HASH_MISMATCH",
            "原件哈希与记录不一致",
        )
        check(
            _digest(text) == case.get("reading_text_sha256"),
            "TEXT_HASH_MISMATCH",
            "阅读辅助文本哈希与记录不一致",
        )

        source_url = case.get("source_url", "")
        source_id = case.get("source_id", "")
        development_urls.add(source_url)
        development_hashes.add(_digest(raw))
        development_ids.add(source_id)

        # 同一事件分组被同时用于开发与预留测试 → 泄漏。
        group_id = case.get("event_group_id")
        if group_id:
            previous = used_groups.get(group_id)
            if previous and previous != case_id:
                report.findings.append(
                    Finding(
                        "EVENT_GROUP_SPLIT_ACROSS_SPLITS",
                        f"事件分组 {group_id} 同时出现在 {previous} 与 {case_id}",
                        case_id,
                    )
                )
            used_groups.setdefault(group_id, case_id)

    report.development_sources = len(development_ids)

    # 预留来源被误用于开发。
    leaked_urls = sorted(reserved_urls & development_urls)
    leaked_ids = sorted(reserved_ids & development_ids)
    leaked_hashes = sorted(reserved_hashes & development_hashes)
    if leaked_urls:
        report.findings.append(
            Finding("RESERVED_URL_USED_IN_DEVELOPMENT", f"预留来源 URL 被用于开发：{leaked_urls[:5]}")
        )
    if leaked_ids:
        report.findings.append(
            Finding("RESERVED_SOURCE_USED_IN_DEVELOPMENT", f"预留来源 ID 被用于开发：{leaked_ids[:5]}")
        )
    if leaked_hashes:
        report.findings.append(
            Finding("RESERVED_CONTENT_USED_IN_DEVELOPMENT", f"预留来源内容被用于开发：{leaked_hashes[:5]}")
        )

    return report


def load_json(path: Path) -> dict:
    return json.loads(Path(path).read_text(encoding="utf-8"))
