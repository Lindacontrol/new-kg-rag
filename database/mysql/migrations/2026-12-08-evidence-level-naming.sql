-- 迁移：证据等级与来源种类的取值对齐配置。
--
-- 起因：P2 的内容包校验以 ``data/schema/graph_schema.v2.0.json`` 的
-- ``source_kinds`` 为准（internal_case / public_case / procedure / vendor /
-- general），而建表脚本里写的是另一套名字（public_notice /
-- vendor_bulletin / mechanism_only）。两套名字并存会导致
-- 「配置里合法的值被数据库 CHECK 拒绝」。
--
-- 处置：**以配置为准**。DROP 掉旧 CHECK，加上与配置一致的 CHECK。
-- 已有数据若存在旧取值，需先迁移；本次实测库中没有该类数据。

ALTER TABLE documents DROP CONSTRAINT documents_kind_ck;
ALTER TABLE documents DROP CONSTRAINT documents_source_ck;
ALTER TABLE documents
    ADD CONSTRAINT documents_kind_ck   CHECK (document_kind IN ('report','public_case','procedure','vendor')),
    ADD CONSTRAINT documents_source_ck CHECK (source_kind IN ('internal_case','public_case','procedure','vendor','general'));

ALTER TABLE release_chunks DROP CONSTRAINT chunks_source_ck;
ALTER TABLE release_chunks DROP CONSTRAINT chunks_evidence_ck;
ALTER TABLE release_chunks
    ADD CONSTRAINT chunks_source_ck CHECK (source_kind IN ('internal_case','public_case','procedure','vendor','general')),
    ADD CONSTRAINT chunks_evidence_ck CHECK (evidence_level IN ('internal_case','public_case','procedure','vendor','general'));
