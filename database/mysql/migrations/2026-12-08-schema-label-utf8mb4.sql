-- 迁移：schema_node_types.label 改为 utf8mb4。
--
-- 起因：P2 接入分层 schema 运行时后，节点标签要显示配置里的**中文名**
-- （如「杆塔」「母线」）。原列是 VARCHAR(48) ASCII —— 在 utf8mb4 表里
-- 用 ASCII 列存中文会报 DataError 1366。
--
-- 语义变化：仅字符集与排序规则，**不改变列的可空性、默认值与语义**。
-- ASCII 标识列（node_type / layer / relation_type）保持 ascii_bin 不动——
-- 那些是标识符，必须大小写敏感且字节确定。

ALTER TABLE schema_node_types
    MODIFY COLUMN label VARCHAR(48) NOT NULL;

-- 迁移后自检：标签列必须能存中文。
INSERT INTO schema_node_types (node_type, layer, label, enabled)
VALUES ('__migration_probe__', 'core', '迁移自检', 1)
ON DUPLICATE KEY UPDATE label = VALUES(label);

DELETE FROM schema_node_types WHERE node_type = '__migration_probe__';
