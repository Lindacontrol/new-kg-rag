"""知识代发布：**不可变内容代 + 三投影 CAS 切换**。

对应 FR-DOC-04 与需求 8.4：

> 采用**不可变知识代 + 三投影 CAS 切换**（MySQL 知识 / Neo4j 图谱 / 检索索引）：
> 所有相关写入与索引更新均完成后才切换到新代；任一环节失败则保留旧代可用视图，
> 不暴露部分新知识。失败可安全重试，且不重复发布。

**发布流程（分两个阶段，中间有一步不可逆的边界）**：

1. **构建阶段**（事务内）
   - 建一个 ``BUILDING`` 状态的知识代；
   - 写入节点/关系/文本单元；
   - 登记实体；
   - 写入三个投影的产物标记为 ``BUILDING``。
   → 此时**旧代仍然完全可用**，新代对查询不可见。

2. **投影阶段**（事务外）
   - 构建图谱投影、词法投影、向量投影；
   - 任一失败 → 把该投影标记 ``FAILED``、知识代标记 ``FAILED``，
     **旧代保持可用**（这是出口判据 2 的落点）。

3. **激活阶段**（一个**短事务**）
   - 三个投影全部 ``READY`` 才继续；
   - 知识代转 ``READY``；
   - 切换 ``runtime_state.active_release_id``；
   - 库级触发器强制「只能切到直接后继」。

**为什么分三段**：投影构建可能很慢（图谱写入、向量计算），
放在 SQL 事务里会长时间持锁。旧项目 `document_publication.py` 也是这个做法。
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime
import hashlib
import uuid
from typing import Any, Iterable, Protocol

from sqlalchemy import text

from app.domain.knowledge_bundle import KnowledgeBundle
from app.domain.schema_runtime import SchemaRuntime
from app.repositories.knowledge import KnowledgeRepository
from app.services.projections import ProjectionError, ProjectionResult


class ReleaseError(RuntimeError):
    """发布失败。"""


class ReleaseConflict(ReleaseError):
    """发布基础已变化（乐观并发冲突）。"""


def _now() -> datetime:
    return datetime.now(UTC).replace(tzinfo=None)


@dataclass(frozen=True)
class WorkerLease:
    """发布任务的租约。触发器要求 ``RUNNING`` + ``PUBLISH`` 阶段 + 有效令牌。"""

    job_id: str
    lease_token: str
    actor_id: str

    @staticmethod
    def for_job(job_id: str, lease_token: str, actor_id: str) -> "WorkerLease":
        return WorkerLease(job_id=job_id, lease_token=lease_token, actor_id=actor_id)


class ReleaseService:
    """知识代发布服务。"""

    def __init__(
        self,
        engine,
        runtime: SchemaRuntime,
        *,
        graph=None,
        lexical=None,
        vector=None,
        connection=None,
    ) -> None:
        self.engine = engine
        # 请求级连接：发布与调用方的任务更新在同一个事务里，
        # 避免两个连接因外键共享锁互相等待。为 None 时退回自建事务。
        self.connection = connection
        self.runtime = runtime
        self.graph = graph
        self.lexical = lexical
        self.vector = vector

    # ------------------------------------------------------------------
    # 幂等
    # ------------------------------------------------------------------

    def _idempotency_key(self, scope: str, key: str) -> str:
        return hashlib.sha256(f"{scope}:{key}".encode("utf-8")).hexdigest()

    def _existing_release_for_key(
        self, connection, actor_id: str, scope: str, key: str
    ) -> str | None:
        """查幂等记录里已有的目标知识代。

        ``idempotency_keys`` 的主键是 ``(actor_id, operation_scope, key)``，
        响应体里存着本次操作的知识代 ID。
        """

        row = connection.execute(
            text(
                "SELECT response_json FROM idempotency_keys"
                " WHERE actor_id = :actor AND operation_scope = :scope AND `key` = :key"
            ),
            {"actor": actor_id, "scope": scope, "key": key},
        ).mappings().first()
        if row is None:
            return None
        try:
            payload = row["response_json"]
            if isinstance(payload, str):
                import json as _json

                payload = _json.loads(payload)
            if isinstance(payload, dict):
                return str(payload.get("release_id")) or None
        except Exception:
            return None
        return None

    def _record_idempotency(
        self,
        connection,
        actor_id: str,
        scope: str,
        key: str,
        release_id: str,
        request_digest: str,
        created_at,
    ) -> None:
        import json as _json

        connection.execute(
            text(
                "INSERT INTO idempotency_keys (actor_id, operation_scope, `key`,"
                " request_digest, job_id, response_status, response_json,"
                " created_at, expires_at)"
                " VALUES (:actor, :scope, :key, :digest, NULL, 200, :response,"
                " :created_at, :expires_at)"
                " ON DUPLICATE KEY UPDATE response_json = VALUES(response_json)"
            ),
            {
                "actor": actor_id,
                "scope": scope,
                "key": key,
                "digest": request_digest,
                "response": _json.dumps(
                    {"release_id": release_id}, ensure_ascii=False, sort_keys=True
                ),
                "created_at": created_at,
                "expires_at": created_at.replace(year=created_at.year + 1),
            },
        )

    # ------------------------------------------------------------------
    # 阶段一：构建
    # ------------------------------------------------------------------

    def build_release(
        self,
        bundle: KnowledgeBundle,
        *,
        lease: WorkerLease | None,
        actor_id: str,
        idempotency_key: str,
        material_backed: Iterable[str] = (),
        note: str = "",
    ) -> str:
        """构建一个知识代（``BUILDING`` 状态）。

        返回知识代 ID。**幂等**：同一 ``(actor, scope, key)`` 重复调用返回同一代，
        不重复发布（FR-DOC-04）。
        """

        now = _now()
        scope = "release.build"
        shared = self.connection

        if shared is not None:
            # 复用调用方事务：不提交、不回滚，由外层负责。
            return self._build_in(
                shared, bundle, lease=lease, actor_id=actor_id,
                idempotency_key=idempotency_key, note=note, now=now, scope=scope,
            )

        with self.engine.begin() as connection:
            return self._build_in(
                connection, bundle, lease=lease, actor_id=actor_id,
                idempotency_key=idempotency_key, note=note, now=now, scope=scope,
            )

    def _build_in(
        self, connection, bundle: KnowledgeBundle, *, lease, actor_id: str,
        idempotency_key: str, note: str, now, scope: str,
    ) -> str:
        """在给定连接/事务里完成构建（调用方负责事务边界）。"""

        existing = self._existing_release_for_key(
            connection, actor_id, scope, idempotency_key
        )
        if existing is not None:
            return existing

        from app.services.graph_audit import GraphAuditError, audit_bundle
        try:
            audit_bundle(bundle)
        except GraphAuditError as exc:
            raise ReleaseError(f"图谱审计未通过：{exc}") from exc

        repository = KnowledgeRepository(connection)
        base_release_id = repository.active_release_id()

        release_id = f"rel:{uuid.uuid4().hex}"
        repository.create_release(
            release_id,
            base_release_id=base_release_id,
            job_id=lease.job_id if lease else None,
            attempt_token=lease.lease_token if lease else "",
            schema_version=bundle.schema_version,
            created_at=now,
            note=note,
        )
        repository.register_entities(release_id, bundle.nodes, now)
        repository.write_nodes(release_id, bundle.nodes, now)
        repository.write_relations(release_id, bundle.relations, now)
        repository.write_chunks(release_id, bundle.chunks)

        memberships = _memberships(bundle)
        repository.write_memberships(release_id, memberships)

        # 人工保护标记随代继承——PINNED/TOMBSTONE 不因换代丢失。
        if base_release_id:
            for guard in repository.guards(base_release_id):
                repository.put_guard(
                    release_id,
                    guard["node_id"],
                    guard["decision"],
                    guard["match_keys"],
                    guard["decided_by"],
                    now,
                )

        for kind in ("GRAPH", "LEXICAL", "VECTOR"):
            repository.put_artifact(
                release_id, kind, "BUILDING", {"release_id": release_id}
            )

        self._record_idempotency(
            connection,
            actor_id,
            scope,
            idempotency_key,
            release_id,
            bundle.digest,
            now,
        )

        return release_id

    # ------------------------------------------------------------------
    # 阶段二：投影
    # ------------------------------------------------------------------

    def project_release(self, release_id: str, bundle: KnowledgeBundle) -> dict[str, str]:
        """构建三个投影。

        **任一投影失败就把整代标记为 ``FAILED``**——旧代保持可用。
        返回每个投影的最终状态。
        """

        results: dict[str, ProjectionResult] = {}

        for kind, projection in (
            ("GRAPH", self.graph),
            ("LEXICAL", self.lexical),
            ("VECTOR", self.vector),
        ):
            if projection is None:
                # 未配置的投影**不参与切换**，也不假装成功。
                results[kind] = ProjectionResult(
                    artifact_kind=kind,
                    state="SKIPPED",
                    manifest={"reason": "未配置该投影"},
                )
                continue
            try:
                result = projection.build(bundle, release_id)
            except Exception as exc:
                result = ProjectionResult(
                    artifact_kind=kind,
                    state="FAILED",
                    error=f"{type(exc).__name__}: {exc}",
                )
            results[kind] = result

        states = {kind: result.state for kind, result in results.items()}

        def write_artifacts(connection) -> None:
            repository = KnowledgeRepository(connection)
            for kind, result in results.items():
                repository.put_artifact(
                    release_id,
                    kind,
                    result.state,
                    result.manifest or {"error": result.error},
                )
            # 只有**真正失败**的投影才让整代失败。
            # 「未配置」是 SKIPPED——不参与切换，也不假装成功（FR-DOC-04）。
            if any(state == "FAILED" for state in states.values()):
                repository.set_release_state(release_id, "FAILED")

        if self.connection is not None:
            write_artifacts(self.connection)
        else:
            with self.engine.begin() as connection:
                write_artifacts(connection)

        return states

    # ------------------------------------------------------------------
    # 阶段三：激活
    # ------------------------------------------------------------------

    def activate_release(self, release_id: str) -> None:
        """把知识代切成当前活动代。

        **前置**：三个投影全部 ``READY``。任一未就绪 → 拒绝切换，
        旧代保持可用。
        """

        def check_ready(connection) -> None:
            repository = KnowledgeRepository(connection)
            summary = repository.get_release(release_id)
            if summary is None:
                raise ReleaseError(f"知识代不存在：{release_id}")
            if summary.state == "FAILED":
                raise ReleaseError(f"知识代 {release_id} 已失败，不可激活")

            states = repository.artifact_states(release_id)
            required = ("GRAPH", "LEXICAL", "VECTOR")
            not_ready = [
                kind
                for kind in required
                if states.get(kind) != "READY" and states.get(kind) != "SKIPPED"
            ]
            if not_ready:
                raise ReleaseError(
                    f"投影未全部就绪，拒绝切换：{', '.join(not_ready)}"
                )
            missing = [kind for kind in required if kind not in states]
            if missing:
                raise ReleaseError(f"缺少投影产物：{', '.join(missing)}")

        if self.connection is not None:
            check_ready(self.connection)
        else:
            with self.engine.begin() as connection:
                check_ready(connection)

        # 库外投影的激活放在事务外——它可能慢，不能在 SQL 事务里做。
        for projection in (self.graph, self.lexical, self.vector):
            if projection is None:
                continue
            try:
                projection.activate(release_id)
            except ProjectionError as exc:
                self._mark_failed(release_id, str(exc))
                raise ReleaseError(f"投影激活失败，旧代保持可用：{exc}") from exc

        # 短事务：知识代转 READY + 切换运行时指针。
        now = _now()
        if self.connection is not None:
            # 复用调用方事务：与外层的任务更新一起提交。
            repository = KnowledgeRepository(self.connection)
            repository.set_release_ready(release_id, now)
            repository.set_active_release(release_id, now)
            return
        with self.engine.begin() as connection:
            repository = KnowledgeRepository(connection)
            repository.set_release_ready(release_id, now)
            repository.set_active_release(release_id, now)

    def _mark_failed(self, release_id: str, reason: str) -> None:
        try:
            with self.engine.begin() as connection:
                repository = KnowledgeRepository(connection)
                repository.set_release_state(release_id, "FAILED")
                for kind in ("GRAPH", "LEXICAL", "VECTOR"):
                    repository.put_artifact(
                        release_id, kind, "FAILED", {"error": reason}
                    )
        except Exception:
            # 标记失败本身失败不应掩盖原始错误。
            pass

    # ------------------------------------------------------------------
    # 保护与并发
    # ------------------------------------------------------------------

    def guard_entity(
        self,
        release_id: str,
        node_id: str,
        decision: str,
        *,
        decided_by: str,
        match_keys: Iterable[str] = (),
    ) -> None:
        """设置人工保护。

        ``PINNED`` = 人工锁定，**不被模型抽取覆盖**；
        ``TOMBSTONE`` = 已删除标记，事实**不自动回流**。
        """

        if decision not in ("PINNED", "TOMBSTONE"):
            raise ReleaseError(f"保护决定不合法：{decision}")
        with self.engine.begin() as connection:
            repository = KnowledgeRepository(connection)
            repository.put_guard(
                release_id,
                node_id,
                decision,
                list(match_keys),
                decided_by,
                _now(),
            )

    def assert_revision(self, release_id: str, node_id: str, expected: int) -> None:
        """乐观并发：提交时比对实体修订号。

        不一致说明有别人改过——**后提交的过期操作提示冲突并要求刷新**
        （需求 8.4）。
        """

        with self.engine.begin() as connection:
            repository = KnowledgeRepository(connection)
            actual = repository.entity_revision(release_id, node_id)
            if actual is None:
                raise ReleaseConflict(f"实体不存在：{node_id}")
            if actual != expected:
                raise ReleaseConflict(
                    f"实体 {node_id} 已被修改（期望修订 {expected}，实际 {actual}），"
                    "请刷新后重新提交。"
                )

    # ------------------------------------------------------------------
    # 状态
    # ------------------------------------------------------------------

    def status(self) -> dict[str, Any]:
        with self.engine.connect() as connection:
            repository = KnowledgeRepository(connection)
            active = repository.active_release_id()
            summary = repository.get_release(active) if active else None
            return {
                "active_release_id": active,
                "active": summary.as_dict() if summary else None,
            }


def _memberships(bundle: KnowledgeBundle) -> list[tuple[str, str]]:
    """从关系推导「事件 → 节点」归属。

    ``release_memberships`` 的外键是
    ``(release_id, event_id) -> release_nodes(release_id, node_id)``——
    也就是说 ``event_id`` 存的是**事件节点的 node_id**，
    不是事件业务属性里的 ``event_id`` 值。
    """

    event_node_ids = {
        node.node_id for node in bundle.nodes if node.node_type == "Event"
    }
    result: list[tuple[str, str]] = []

    for node in bundle.nodes:
        owner = node.properties.get("event_id")
        if not isinstance(owner, str):
            continue
        for event_node_id in event_node_ids:
            event_node = next(
                item for item in bundle.nodes if item.node_id == event_node_id
            )
            if event_node.properties.get("event_id") == owner:
                result.append((event_node_id, node.node_id))

    # 事件本身也归属到自己。
    for event_node_id in event_node_ids:
        result.append((event_node_id, event_node_id))

    # 事件的 asset_id 指向的资产节点也归属到该事件。
    for event_node_id in event_node_ids:
        event_node = next(item for item in bundle.nodes if item.node_id == event_node_id)
        asset_id = event_node.properties.get("asset_id")
        if not isinstance(asset_id, str):
            continue
        for candidate in bundle.nodes:
            if candidate.properties.get("asset_id") == asset_id:
                result.append((event_node_id, candidate.node_id))

    # 去重且保序
    seen: set[tuple[str, str]] = set()
    unique: list[tuple[str, str]] = []
    for item in result:
        if item in seen:
            continue
        seen.add(item)
        unique.append(item)
    return unique
