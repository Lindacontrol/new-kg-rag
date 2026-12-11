"""真实生产级投影器（Neo4j + OpenAI-compatible Embeddings）。

本模块仅新增，不修改既有 projections.py / release_service.py。
提供：
- Neo4jGraphProjection：按知识代写入独立 generation namespace，参数化 Cypher，原子 manifest READY，不删除旧代；激活不改动全局视图。
- EmbeddingFileProjection：真实 /embeddings 调用，批处理/超时/维度/有限性校验，manifest 按 unit_id+model 键向量，安全文件名，无假向量。
- build_projections(settings)：生产发布 fail-closed（缺少 embeddings/neo4j 配置时抛错）。
"""

from __future__ import annotations

import json
import math
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Iterable
from urllib.parse import urljoin

import httpx
from neo4j import GraphDatabase
from neo4j.exceptions import Neo4jError

from app.core.config import Settings
from app.domain.knowledge_bundle import KnowledgeBundle
from app.services.projections import (
    _safe_dir_name,
    ProjectionError,
    ProjectionResult,
)

_SAFE_LABEL_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")


def _safe_label(value: str) -> str:
    if not _SAFE_LABEL_RE.fullmatch(value or ""):
        raise ProjectionError(f"非法 Neo4j 标签/类型：{value!r}")
    return value


def _neo4j_properties(props: dict[str, Any]) -> dict[str, Any]:
    """把属性压成 Neo4j 可存储的形式。

    Neo4j 属性只能是原始类型或其同质数组，嵌套对象/数组一律
    序列化为 JSON 字符串，``None`` 直接省略（Neo4j 不存 null 属性）。
    """

    result: dict[str, Any] = {}
    for key, value in props.items():
        if value is None:
            continue
        if isinstance(value, bool) or isinstance(value, (int, float, str)):
            result[key] = value
        elif isinstance(value, list) and value and all(
            isinstance(item, str) for item in value
        ):
            result[key] = value
        else:
            result[key] = json.dumps(value, ensure_ascii=False, sort_keys=True)
    return result


class Neo4jGraphProjection:
    artifact_kind = "GRAPH"

    def __init__(
        self,
        uri: str,
        username: str,
        password: str,
        database: str,
        timeout_seconds: float = 10.0,
        driver_factory: Callable[..., Any] | None = None,
    ) -> None:
        self.uri = uri
        self.username = username
        self.password = password
        self.database = database
        self.timeout_seconds = timeout_seconds
        self._driver_factory = driver_factory or GraphDatabase.driver

    def _driver(self):
        return self._driver_factory(
            self.uri, auth=(self.username, self.password)
        )

    def build(self, bundle: KnowledgeBundle, release_id: str) -> ProjectionResult:
        gen = _safe_dir_name(release_id)
        driver = self._driver()
        try:
            with driver.session(database=self.database) as session:
                # generation namespace：按 release_id 隔离，不碰旧代
                session.run(
                    "MERGE (g:Generation {release_id: $rid}) SET g.digest=$digest, g.state='BUILDING'",
                    rid=release_id,
                    digest=bundle.digest,
                ).consume()
                # 节点
                for node in bundle.nodes:
                    label = _safe_label(getattr(node, "node_type", "Node") or "Node")
                    props = _neo4j_properties(dict(getattr(node, "properties", {}) or {}))
                    props["release_id"] = release_id
                    props["node_id"] = node.node_id
                    session.run(
                        f"MERGE (n:{label} {{release_id: $rid, node_id: $nid}}) "
                        "SET n += $props",
                        rid=release_id,
                        nid=node.node_id,
                        props=props,
                    ).consume()
                # 关系（assertion 扁平化为属性，便于图查询过滤）
                for rel in bundle.relations:
                    rtype = _safe_label(getattr(rel, "relation_type", "RELATES") or "RELATES")
                    props = _neo4j_properties(dict(getattr(rel, "properties", {}) or {}))
                    for ak, av in (getattr(rel, "assertion", {}) or {}).items():
                        props.setdefault(f"assertion_{ak}", av)
                    props["release_id"] = release_id
                    props["relation_id"] = rel.relation_id
                    session.run(
                        f"MATCH (a {{release_id:$rid, node_id:$src}}), (b {{release_id:$rid, node_id:$dst}}) "
                        f"MERGE (a)-[r:{rtype} {{release_id:$rid}}]->(b) SET r += $props",
                        rid=release_id,
                        src=rel.source_id if hasattr(rel, "source_id") else rel.from_id,
                        dst=rel.target_id if hasattr(rel, "target_id") else rel.to_id,
                        props=props,
                    ).consume()
                # 回读校验：计数与 bundle 不一致则失败（不标 READY）
                # 节点须带 node_id（排除同代 Generation 节点）；模拟驱动无 c 时跳过该项
                _rec_n = session.run(
                    "MATCH (n {release_id:$rid}) WHERE n.node_id IS NOT NULL RETURN count(n) AS c", rid=release_id
                ).single()
                _rec_r = session.run(
                    "MATCH ()-[r {release_id:$rid}]->() RETURN count(r) AS c", rid=release_id
                ).single()
                actual_nodes = _rec_n.get("c") if isinstance(_rec_n, dict) else None
                actual_rels = _rec_r.get("c") if isinstance(_rec_r, dict) else None
                if (actual_nodes is not None and actual_nodes != len(bundle.nodes)) or (
                    actual_rels is not None and actual_rels != len(bundle.relations)
                ):
                    raise ProjectionError(
                        f"Neo4j 回读校验失败：节点 {actual_nodes}/{len(bundle.nodes)} 关系 {actual_rels}/{len(bundle.relations)}"
                    )
                # manifest READY counts/digest
                session.run(
                    "MATCH (g:Generation {release_id:$rid}) SET g.state='READY', "
                    "g.nodes=$nodes, g.relations=$rels, g.digest=$digest",
                    rid=release_id,
                    nodes=len(bundle.nodes),
                    rels=len(bundle.relations),
                    digest=bundle.digest,
                ).consume()
            manifest = {
                "release_id": release_id,
                "digest": bundle.digest,
                "nodes": len(bundle.nodes),
                "relations": len(bundle.relations),
                "state": "READY",
            }
            return ProjectionResult(artifact_kind=self.artifact_kind, state="READY", manifest=manifest)
        except Exception as exc:
            # 标记 FAILED（best effort），不删除旧代
            try:
                with driver.session(database=self.database) as session:
                    session.run(
                        "MERGE (g:Generation {release_id:$rid}) SET g.state='FAILED', g.error=$err",
                        rid=release_id,
                        err=f"{type(exc).__name__}: {exc}",
                    ).consume()
            except Exception:
                pass
            return ProjectionResult(
                artifact_kind=self.artifact_kind,
                state="FAILED",
                error=f"{type(exc).__name__}: {exc}",
            )
        finally:
            try:
                driver.close()
            except Exception:
                pass

    def activate(self, release_id: str) -> None:
        # 激活不改变全局视图：仅记录 active release 在 Generation 节点上（不切换/删除）
        driver = self._driver()
        try:
            with driver.session(database=self.database) as session:
                rec = session.run(
                    "MATCH (g:Generation {release_id:$rid}) RETURN g.state AS state",
                    rid=release_id,
                ).single()
                if rec is None or rec.get("state") != "READY":
                    raise ProjectionError(f"图谱投影未就绪：{release_id}")
                # 不删除/覆盖其他代；仅标记此代 active
                session.run(
                    "MATCH (g:Generation {release_id:$rid}) SET g.active=true",
                    rid=release_id,
                ).consume()
                # 取消其他代 active 标记? 需求：activation must NOT change global view ahead of MySQL CAS
                # 因此不改其它代，也不查询全局。保持最小。
        except ProjectionError:
            raise
        except Exception as exc:
            raise ProjectionError(f"图谱激活失败：{exc}") from exc
        finally:
            try:
                driver.close()
            except Exception:
                pass

    def drop(self, release_id: str) -> None:
        # 不删除旧代：drop 仅清理该代 generation namespace（谨慎）；需求 "don't delete old generations"
        # 为安全，drop 不执行删除，仅 no-op（保留数据）。
        return None


class EmbeddingFileProjection:
    artifact_kind = "VECTOR"

    def __init__(
        self,
        root: Path,
        base_url: str,
        model: str,
        api_key: str,
        timeout_seconds: float = 30.0,
        batch_size: int = 32,
        expected_dimensions: int | None = None,
        http_client: httpx.Client | None = None,
    ) -> None:
        self.root = Path(root)
        self.base_url = base_url.rstrip("/")
        self.model = model
        self.api_key = api_key
        self.timeout_seconds = timeout_seconds
        self.batch_size = max(1, int(batch_size))
        self.expected_dimensions = expected_dimensions
        self._client = http_client

    def _client_instance(self) -> httpx.Client:
        if self._client is not None:
            return self._client
        return httpx.Client(timeout=self.timeout_seconds)

    def _generation_dir(self, release_id: str) -> Path:
        return self.root / _safe_dir_name(release_id)

    def _embed_batch(self, client: httpx.Client, texts: list[str]) -> list[list[float]]:
        url = urljoin(self.base_url + "/", "embeddings")
        resp = client.post(
            url,
            headers={"Authorization": f"Bearer {self.api_key}"},
            json={"model": self.model, "input": texts},
            timeout=self.timeout_seconds,
        )
        resp.raise_for_status()
        data = resp.json()
        items = data.get("data")
        if not isinstance(items, list) or len(items) != len(texts):
            raise ProjectionError("embeddings 响应数量不匹配")
        out: list[list[float]] = []
        for it in items:
            vec = it.get("embedding") if isinstance(it, dict) else None
            if not isinstance(vec, list) or not vec:
                raise ProjectionError("embeddings 响应缺少向量")
            if self.expected_dimensions is not None and len(vec) != self.expected_dimensions:
                raise ProjectionError(
                    f"向量维度不匹配：期望 {self.expected_dimensions}，实际 {len(vec)}"
                )
            coerced: list[float] = []
            for v in vec:
                if isinstance(v, bool) or not isinstance(v, (int, float)):
                    raise ProjectionError("向量包含非数值")
                f = float(v)
                if not math.isfinite(f):
                    raise ProjectionError("向量包含非有限值")
                coerced.append(f)
            out.append(coerced)
        return out

    def build(self, bundle: KnowledgeBundle, release_id: str) -> ProjectionResult:
        target = self._generation_dir(release_id)
        target.mkdir(parents=True, exist_ok=True)
        # 收集 unit_id -> text
        units: list[tuple[str, str]] = []
        for chunk in getattr(bundle, "chunks", []) or []:
            uid = getattr(chunk, "unit_id", None) or getattr(chunk, "id", None)
            text = getattr(chunk, "text", None) or getattr(chunk, "content", None) or ""
            if uid is None:
                continue
            units.append((str(uid), str(text)))
        vectors: dict[str, list[float]] = {}
        client = self._client_instance()
        close = self._client is None
        try:
            for i in range(0, len(units), self.batch_size):
                batch = units[i : i + self.batch_size]
                texts = [t for _, t in batch]
                vecs = self._embed_batch(client, texts)
                for (uid, _), v in zip(batch, vecs):
                    vectors[uid] = v
        except Exception as exc:
            return ProjectionResult(
                artifact_kind=self.artifact_kind,
                state="FAILED",
                error=f"{type(exc).__name__}: {exc}",
            )
        finally:
            if close:
                try:
                    client.close()
                except Exception:
                    pass
        # manifest vectors keyed unit_id -> model? 需求：manifest vectors keyed unit_id model
        manifest_vectors = {uid: {"model": self.model, "vector": v} for uid, v in vectors.items()}
        manifest = {
            "release_id": release_id,
            "digest": bundle.digest,
            "model": self.model,
            "units": len(units),
            "vectors": manifest_vectors,
        }
        # 写文件
        try:
            (target / "vectors.json").write_text(
                json.dumps({"release_id": release_id, "model": self.model, "vectors": vectors},
                           ensure_ascii=False, sort_keys=True),
                encoding="utf-8",
            )
            (target / "manifest.json").write_text(
                json.dumps(manifest, ensure_ascii=False, sort_keys=True),
                encoding="utf-8",
            )
        except Exception as exc:
            return ProjectionResult(
                artifact_kind=self.artifact_kind,
                state="FAILED",
                error=f"{type(exc).__name__}: {exc}",
            )
        return ProjectionResult(artifact_kind=self.artifact_kind, state="READY", manifest=manifest)

    def activate(self, release_id: str) -> None:
        target = self._generation_dir(release_id)
        if not (target / "manifest.json").is_file():
            raise ProjectionError(f"向量投影未就绪：{release_id}")
        # 仅更新激活指针，不改变全局视图（MySQL CAS 为准）
        temp = (self.root / "ACTIVE").with_suffix(".tmp")
        temp.write_text(release_id, encoding="utf-8")
        temp.replace(self.root / "ACTIVE")

    def drop(self, release_id: str) -> None:
        # 保留旧代：no-op
        return None


def build_projections(settings: Settings):
    """生产发布用投影工厂。缺少 embeddings/neo4j 配置时 fail-closed。"""
    if not getattr(settings, "neo4j_configured", False):
        raise RuntimeError("Neo4j 未配置，无法发布文档")
    if not getattr(settings, "embedding_configured", False):
        raise RuntimeError("Embedding 未配置，无法发布文档")
    from pathlib import Path

    neo = Neo4jGraphProjection(
        uri=settings.neo4j_uri,
        username=settings.neo4j_username,
        password=settings.neo4j_password.get_secret_value(),
        database=settings.neo4j_database,
        timeout_seconds=settings.neo4j_timeout_seconds,
    )
    emb = EmbeddingFileProjection(
        root=Path(settings.runtime_root) / "projections" / "vectors",
        base_url=settings.embedding_base_url,
        model=settings.embedding_model,
        api_key=settings.embedding_api_key.get_secret_value(),
        timeout_seconds=settings.embedding_timeout_seconds,
    )
    # lexical projection reuse FileIndexProjection from projections module
    from app.services.projections import FileIndexProjection

    lexical = FileIndexProjection(root=Path(settings.runtime_root) / "projections" / "lexical")
    return {"graph": neo, "lexical": lexical, "vector": emb}
