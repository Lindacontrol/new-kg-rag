// 知线 · Grid Inspection Insight —— Neo4j 5 图谱投影
//
// 设计约束（对应需求 NFR / 关键约束）：
//   1. 图谱是**投影**，权威数据在 MySQL。外部请求不直接提交 Cypher。
//   2. 所有节点与关系都带 release_id，**按知识代隔离**；查询只读当前活动代的指针。
//   3. 业务类型存为 node_type / relation_type 属性，不做标签爆炸（schema 可配置扩展）。
//   4. properties_json / aliases_json 存 JSON **字符串**，不把嵌套 MAP 直接存成属性。
//
// 本文件包含「可批量执行的约束/索引」部分；
// 写入与读取语句是参数化模板（$release_id 等），由 backend/app/projections/ 使用。

// ---------- 约束与索引 ----------
CREATE CONSTRAINT knowledge_node_snapshot_identity IF NOT EXISTS
FOR (n:KnowledgeNode) REQUIRE (n.release_id, n.node_id) IS UNIQUE;

CREATE INDEX knowledge_node_type IF NOT EXISTS
FOR (n:KnowledgeNode) ON (n.release_id, n.node_type);

CREATE INDEX knowledge_node_name IF NOT EXISTS
FOR (n:KnowledgeNode) ON (n.release_id, n.name);

CREATE INDEX knowledge_node_business_key IF NOT EXISTS
FOR (n:KnowledgeNode) ON (n.release_id, n.node_type, n.business_key);

CREATE INDEX knowledge_relation_type IF NOT EXISTS
FOR ()-[r:KnowledgeRelation]-() ON (r.release_id, r.relation_type);

CREATE INDEX knowledge_relation_from IF NOT EXISTS
FOR ()-[r:KnowledgeRelation]-() ON (r.release_id, r.from_id);

CREATE INDEX knowledge_relation_to IF NOT EXISTS
FOR ()-[r:KnowledgeRelation]-() ON (r.release_id, r.to_id);

// ---------- 写入模板（仅 worker 在 BUILDING 代使用）----------
//
// UNWIND $nodes AS item
// MERGE (n:KnowledgeNode {release_id: $release_id, node_id: item.node_id})
// SET n.node_type = item.node_type,
//     n.business_key = item.business_key,
//     n.name = item.name,
//     n.properties_json = item.properties_json,
//     n.aliases_json = item.aliases_json,
//     n.entity_revision = item.entity_revision;
//
// UNWIND $relations AS item
// MATCH (a:KnowledgeNode {release_id: $release_id, node_id: item.from_id})
// MATCH (b:KnowledgeNode {release_id: $release_id, node_id: item.to_id})
// MERGE (a)-[r:KnowledgeRelation {release_id: $release_id, relation_id: item.relation_id}]->(b)
// SET r.relation_type = item.relation_type,
//     r.properties_json = item.properties_json,
//     r.assertion_json = item.assertion_json,
//     r.statement_kind = item.statement_kind,
//     r.fact_state = item.fact_state,
//     r.certainty = item.certainty,
//     r.available_stage = item.available_stage,
//     r.available_step = item.available_step,
//     r.availability_basis = item.availability_basis,
//     r.review_status = item.review_status;
//
// ---------- 读取模板 ----------
//
// 单跳展开（页面浏览）：
// MATCH (a:KnowledgeNode {release_id: $release_id, node_id: $node_id})
// MATCH (a)-[r:KnowledgeRelation]-(b:KnowledgeNode)
// WHERE r.release_id = $release_id AND b.release_id = $release_id
// RETURN a, r, b
// LIMIT $limit;
//
// 实体检索（同名实体按业务上下文分别显示：business_key 参与去重键）：
// MATCH (n:KnowledgeNode {release_id: $release_id})
// WHERE n.name CONTAINS $keyword OR n.business_key CONTAINS $keyword
// RETURN n.node_id, n.node_type, n.name, n.business_key
// LIMIT $limit;
