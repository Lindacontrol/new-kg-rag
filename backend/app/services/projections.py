"""三投影（MySQL 知识 / Neo4j 图谱 / 检索索引）的**投影器**。

FR-DOC-04：知识写入采用**不可变知识代 + 三投影 CAS 切换**——
所有相关写入与索引更新均完成后才切换到新代；任一环节失败则保留旧代可用视图，
**不暴露部分新知识**。

投影器分两类：

- **库内投影**（MySQL 的 ``release_nodes`` / ``release_relations`` / ``release_chunks``）——
  与知识代在同一事务里写，天然一致。
- **库外投影**（Neo4j 图谱、检索索引）—— 在事务外构建，
  **失败时不能留下「半套」**：要么整代就绪，要么整代标记失败。

**关键设计**：库外投影是**按知识代整体构建**的（写到一个独立的暂存区，
构建完成后整代原子切换）。这样中途失败时，旧代视图完全不受影响。
"""

from __future__ import annotations

from dataclasses import dataclass, field
import json
from pathlib import Path
from typing import Any, Protocol

from app.domain.knowledge_bundle import KnowledgeBundle


class ProjectionError(RuntimeError):
    """投影构建失败。"""


#: Windows 文件名里非法的字符（外加路径分隔符）。
_ILLEGAL_FILENAME_CHARS = '<>:"/\\|?*'


def _safe_dir_name(name: str) -> str:
    """把标识符变成合法的目录名。

    知识代 ID 形如 ``rel:<hex>``——冒号在 Windows 上不能出现在路径里，
    直接用会报 ``NotADirectoryError``。这里把非法字符替换成 ``_``。
    """

    result = "".join(
        "_" if char in _ILLEGAL_FILENAME_CHARS else char for char in name
    )
    return result or "_"


@dataclass(frozen=True)
class ProjectionResult:
    """一个投影的构建结果。"""

    artifact_kind: str
    state: str  # READY / FAILED
    manifest: dict[str, Any] = field(default_factory=dict)
    error: str | None = None

    def as_dict(self) -> dict[str, Any]:
        return {
            "artifact_kind": self.artifact_kind,
            "state": self.state,
            "manifest": self.manifest,
            "error": self.error,
        }


class GraphProjection(Protocol):
    """图谱投影器。"""

    artifact_kind: str

    def build(self, bundle: KnowledgeBundle, release_id: str) -> ProjectionResult:
        ...

    def activate(self, release_id: str) -> None:
        """把该代设为可见。失败必须抛异常。"""

    def drop(self, release_id: str) -> None:
        """清理该代的暂存内容。"""


class LexicalProjection(Protocol):
    """词法检索投影器（MySQL 侧的全文索引标记）。"""

    artifact_kind: str

    def build(self, bundle: KnowledgeBundle, release_id: str) -> ProjectionResult:
        ...

    def activate(self, release_id: str) -> None:
        ...

    def drop(self, release_id: str) -> None:
        ...


class VectorProjection(Protocol):
    """向量检索投影器。"""

    artifact_kind: str

    def build(self, bundle: KnowledgeBundle, release_id: str) -> ProjectionResult:
        ...

    def activate(self, release_id: str) -> None:
        ...

    def drop(self, release_id: str) -> None:
        ...


# --------------------------------------------------------------------------
# 文件型投影（词法与向量的本地实现）
# --------------------------------------------------------------------------


class FileIndexProjection:
    """基于文件的检索投影。

    每个知识代写到一个独立目录，构建完成写 ``manifest.json`` 标记就绪。
    **激活** = 更新一个指向当前代的小文件（原子替换）。
    这样即使构建中断，旧代目录仍然完整、激活指针不变。
    """

    artifact_kind = "LEXICAL"

    def __init__(self, root: Path, kind: str = "LEXICAL") -> None:
        self.root = Path(root)
        self.artifact_kind = kind
        self._active_pointer = self.root / "ACTIVE"

    def _generation_dir(self, release_id: str) -> Path:
        # 知识代 ID 形如 ``rel:<hex>``，**冒号在 Windows 文件名里非法**——
        # 目录名要用一个安全的替换。
        return self.root / _safe_dir_name(release_id)

    def build(self, bundle: KnowledgeBundle, release_id: str) -> ProjectionResult:
        try:
            target = self._generation_dir(release_id)
            target.mkdir(parents=True, exist_ok=True)
            # 先写临时文件再改名——避免半写文件被当成就绪。
            payload = {
                "release_id": release_id,
                "schema_version": bundle.schema_version,
                "digest": bundle.digest,
                "units": [chunk.as_dict() for chunk in bundle.chunks],
            }
            temp = target / "index.json.tmp"
            temp.write_text(
                json.dumps(payload, ensure_ascii=False, sort_keys=True),
                encoding="utf-8",
            )
            temp.replace(target / "index.json")
            manifest = {
                "release_id": release_id,
                "digest": bundle.digest,
                "units": len(bundle.chunks),
            }
            (target / "manifest.json").write_text(
                json.dumps(manifest, ensure_ascii=False, sort_keys=True),
                encoding="utf-8",
            )
            return ProjectionResult(
                artifact_kind=self.artifact_kind, state="READY", manifest=manifest
            )
        except Exception as exc:
            return ProjectionResult(
                artifact_kind=self.artifact_kind,
                state="FAILED",
                error=f"{type(exc).__name__}: {exc}",
            )

    def activate(self, release_id: str) -> None:
        target = self._generation_dir(release_id)
        if not (target / "manifest.json").is_file():
            raise ProjectionError(f"{self.artifact_kind} 投影未就绪：{release_id}")
        temp = self._active_pointer.with_suffix(".tmp")
        temp.write_text(release_id, encoding="utf-8")
        temp.replace(self._active_pointer)

    def active_release(self) -> str | None:
        if not self._active_pointer.is_file():
            return None
        return self._active_pointer.read_text(encoding="utf-8").strip() or None

    def drop(self, release_id: str) -> None:
        target = self._generation_dir(release_id)
        if target.is_dir():
            import shutil

            shutil.rmtree(target, ignore_errors=True)


class InMemoryGraphProjection:
    """内存图谱投影（测试与离线自检用）。

    语义与真实 Neo4j 投影一致：**按代构建、整代激活**。
    """

    artifact_kind = "GRAPH"

    def __init__(self, *, fail_on_build: bool = False, fail_on_activate: bool = False):
        self._generations: dict[str, dict[str, Any]] = {}
        self._active: str | None = None
        self.fail_on_build = fail_on_build
        self.fail_on_activate = fail_on_activate

    def build(self, bundle: KnowledgeBundle, release_id: str) -> ProjectionResult:
        if self.fail_on_build:
            return ProjectionResult(
                artifact_kind=self.artifact_kind,
                state="FAILED",
                error="注入的图谱构建失败",
            )
        self._generations[release_id] = {
            "digest": bundle.digest,
            "nodes": [node.as_dict() for node in bundle.nodes],
            "relations": [rel.as_dict() for rel in bundle.relations],
        }
        manifest = {
            "release_id": release_id,
            "digest": bundle.digest,
            "nodes": len(bundle.nodes),
            "relations": len(bundle.relations),
        }
        return ProjectionResult(
            artifact_kind=self.artifact_kind, state="READY", manifest=manifest
        )

    def activate(self, release_id: str) -> None:
        if self.fail_on_activate:
            raise ProjectionError("注入的图谱激活失败")
        if release_id not in self._generations:
            raise ProjectionError(f"图谱投影未就绪：{release_id}")
        self._active = release_id

    def active_release(self) -> str | None:
        return self._active

    def visible_nodes(self) -> list[dict[str, Any]]:
        """当前可见的节点（用于验证「旧代仍可用」）。"""

        if self._active is None:
            return []
        return list(self._generations[self._active]["nodes"])

    def drop(self, release_id: str) -> None:
        self._generations.pop(release_id, None)
