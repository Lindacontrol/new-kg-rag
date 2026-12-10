"""把已发布知识代包装成工具可见的只读范围。

只读**活动代**：工具的每一次读取都从这里出发，
因此“越界读取”在结构上就不可能发生。
"""
from __future__ import annotations

from app.repositories.knowledge import KnowledgeRepository
from app.services.diagnosis.tools import EvidenceUnit, GraphSubject
from app.services.qa.retrieval import bm25_scores


class ReleaseKnowledgeScope:
    """活动代的知识范围（文本单元 + 图谱主体 + 邻接）。"""

    def __init__(self, connection) -> None:
        self.connection = connection
        self.knowledge = KnowledgeRepository(connection)
        self._release_id = self.knowledge.active_release_id()
        self._units: list[EvidenceUnit] | None = None
        self._subjects: list[GraphSubject] | None = None
        self._neighbors: dict[str, list[str]] | None = None

    # ---------- 范围 ----------

    @property
    def release_id(self) -> str | None:
        return self._release_id

    # ---------- 读取 ----------

    def _load_units(self) -> list[EvidenceUnit]:
        if self._units is None:
            units: list[EvidenceUnit] = []
            if self._release_id:
                for chunk in self.knowledge.read_chunks(self._release_id):
                    units.append(EvidenceUnit(
                        unit_id=chunk.unit_id,
                        text=chunk.content,
                        subdomain=chunk.subdomain,
                        evidence_level=chunk.evidence_level,
                        release_id=self._release_id,
                    ))
            self._units = units
        return self._units

    def _load_subjects(self) -> list[GraphSubject]:
        if self._subjects is None:
            subjects: list[GraphSubject] = []
            if self._release_id:
                for node in self.knowledge.read_nodes(self._release_id):
                    subdomain = str((node.properties or {}).get("subdomain") or "")
                    subjects.append(GraphSubject(
                        node_id=node.node_id,
                        name=node.name,
                        node_type=node.node_type,
                        subdomain=subdomain,
                    ))
            self._subjects = subjects
        return self._subjects

    def _load_neighbors(self) -> dict[str, list[str]]:
        if self._neighbors is None:
            neighbors: dict[str, list[str]] = {}
            if self._release_id:
                for relation in self.knowledge.read_relations(self._release_id):
                    neighbors.setdefault(relation.from_id, []).append(relation.to_id)
                    neighbors.setdefault(relation.to_id, []).append(relation.from_id)
            self._neighbors = neighbors
        return self._neighbors

    def units(self) -> list[EvidenceUnit]:
        return list(self._load_units())

    def subjects(self) -> list[GraphSubject]:
        return list(self._load_subjects())

    def search(self, query: str, limit: int) -> list[EvidenceUnit]:
        units = self._load_units()
        if not units:
            return []
        scores = bm25_scores(query, [{"text": unit.text} for unit in units])
        order = sorted(range(len(units)), key=lambda i: -scores[i])
        return [units[i] for i in order if scores[i] > 0][:limit]

    def neighbors(self, node_id: str, depth: int) -> list[GraphSubject]:
        adjacency = self._load_neighbors()
        by_id = {subject.node_id: subject for subject in self._load_subjects()}
        seen = {node_id}
        frontier = [node_id]
        for _ in range(max(1, depth)):
            next_frontier = []
            for current in frontier:
                for other in adjacency.get(current, []):
                    if other not in seen:
                        seen.add(other)
                        next_frontier.append(other)
            frontier = next_frontier
        return [by_id[item] for item in sorted(seen - {node_id}) if item in by_id]

    def unit(self, unit_id: str) -> EvidenceUnit | None:
        for unit in self._load_units():
            if unit.unit_id == unit_id:
                return unit
        return None


__all__ = ["ReleaseKnowledgeScope"]
