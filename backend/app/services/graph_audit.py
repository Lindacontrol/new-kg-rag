"""发布前图谱审计：悬空边、孤儿 chunk、重复标识在激活前拦截。"""
from __future__ import annotations

class GraphAuditError(RuntimeError):
    pass

def audit_bundle(bundle) -> dict:
    problems=[]
    node_ids=[n.node_id for n in bundle.nodes]
    if len(node_ids)!=len(set(node_ids)):
        problems.append("重复 node_id")
    idset=set(node_ids)
    dangling=[r.relation_id for r in bundle.relations if r.from_id not in idset or r.to_id not in idset]
    if dangling: problems.append(f"{len(dangling)} 条关系端点悬空")
    orphan=[c.unit_id for c in bundle.chunks if c.event_id and c.event_id not in idset]
    if orphan: problems.append(f"{len(orphan)} 条文本单元引用不存在的事件")
    dup_bk=len(bundle.nodes)-len({(n.node_type,n.business_key) for n in bundle.nodes})
    if dup_bk: problems.append(f"{dup_bk} 个重复业务键")
    report={"nodes":len(bundle.nodes),"relations":len(bundle.relations),"chunks":len(bundle.chunks),
            "dangling_relations":dangling,"orphan_chunks":orphan,"problems":problems,"ok":not problems}
    if problems: raise GraphAuditError("；".join(problems))
    return report
