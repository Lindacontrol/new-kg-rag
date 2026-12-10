-- 知线 · Grid Inspection Insight —— MySQL 8 权威表结构
--
-- 使用约定：
--   1. 本脚本**不创建/不删除数据库**，只对**操作者指定的专用空库**建表。
--      `python -m app.cli init-db` 会先检查目标库是否已存在本项目的表，存在即拒绝执行。
--   2. 不使用 DROP、不使用外键检查开关、不做已有数据转换。
--   3. 需要 MySQL 8.0.17+（CHECK 约束 + utf8mb4_0900_bin）、InnoDB DYNAMIC、行大小 16 KiB 及以上。
--   4. 所有连接：UTC 时区、严格 SQL 模式、READ COMMITTED 隔离级别、显式事务。
--   5. 节点/关系类型**不写死在 CHECK 里**，由 schema_node_types / schema_relation_types
--      两张字典表承载，运行时从 data/schema/graph_schema.v2.0.json 灌入
--      （BASE-17：新增设备类别或子域只改配置，不改核心代码）。
--
-- 表分组：
--   A 账号与会话    users / sessions / audit_log
--   B 文档与任务    documents / jobs / import_drafts / idempotency_keys
--   C 知识代三投影  knowledge_releases / release_artifacts / runtime_state
--                    release_nodes / release_relations / release_chunks
--                    release_entity_guards / deletion_previews / entity_registry
--   D 问答会话      conversations / messages
--   E 诊断报告      diagnosis_reports

SET NAMES utf8mb4 COLLATE utf8mb4_0900_bin;
SET SESSION sql_mode = 'STRICT_TRANS_TABLES,NO_ZERO_DATE,NO_ZERO_IN_DATE,ERROR_FOR_DIVISION_BY_ZERO,NO_ENGINE_SUBSTITUTION';
SET SESSION time_zone = '+00:00';
SET SESSION TRANSACTION ISOLATION LEVEL READ COMMITTED;

-- =====================================================================
-- A 账号与会话
-- =====================================================================

CREATE TABLE users (
    user_id        VARCHAR(64)  CHARACTER SET ascii COLLATE ascii_bin PRIMARY KEY,
    username       VARCHAR(64)  NOT NULL,
    password_hash  VARCHAR(512) CHARACTER SET ascii COLLATE ascii_bin NOT NULL,
    role           VARCHAR(16)  CHARACTER SET ascii COLLATE ascii_bin NOT NULL,
    enabled        TINYINT UNSIGNED NOT NULL DEFAULT 1,
    must_reset     TINYINT UNSIGNED NOT NULL DEFAULT 0,
    display_name   VARCHAR(128) NOT NULL DEFAULT '',
    created_at     DATETIME(6) NOT NULL,
    updated_at     DATETIME(6) NOT NULL,
    CONSTRAINT users_username_uq UNIQUE (username),
    CONSTRAINT users_role_ck     CHECK (role IN ('user','admin')),
    CONSTRAINT users_enabled_ck  CHECK (enabled IN (0,1)),
    CONSTRAINT users_reset_ck     CHECK (must_reset IN (0,1))
) ENGINE=InnoDB ROW_FORMAT=DYNAMIC DEFAULT CHARACTER SET utf8mb4 COLLATE utf8mb4_0900_bin;

-- 登录失败计数（限流）：FR-AUTH-01「同一来源窗口内失败次数超限返回 429」。
-- **只记失败**；成功登录清零。键是「账号名 + 来源」——
-- 只看账号名会让一个人锁死别人的账号，只看来源地址挡不住分布式猜测。
CREATE TABLE login_attempts (
    attempt_key    VARCHAR(160) CHARACTER SET ascii COLLATE ascii_bin NOT NULL,
    username       VARCHAR(64) NOT NULL,
    source_host    VARCHAR(128) NOT NULL,
    failed_count   INT UNSIGNED NOT NULL DEFAULT 0,
    first_failed_at DATETIME(6) NOT NULL,
    last_failed_at  DATETIME(6) NOT NULL,
    PRIMARY KEY (attempt_key),
    INDEX login_attempts_user (username, last_failed_at),
    CONSTRAINT login_attempts_count_ck CHECK (failed_count >= 0)
) ENGINE=InnoDB ROW_FORMAT=DYNAMIC DEFAULT CHARACTER SET utf8mb4 COLLATE utf8mb4_0900_bin;

-- 一次性恢复令牌：FR-AUTH-03「管理员为指定账号签发一次性令牌」。
-- 库里**只存令牌的 SHA-256 摘要**，明文只在签发响应里出现一次；
-- ``used_at`` 非空即已用过——用过即废。
CREATE TABLE recovery_tokens (
    token_digest  CHAR(64) CHARACTER SET ascii COLLATE ascii_bin PRIMARY KEY,
    user_id       VARCHAR(64) CHARACTER SET ascii COLLATE ascii_bin NOT NULL,
    issued_by     VARCHAR(64) CHARACTER SET ascii COLLATE ascii_bin NOT NULL,
    issued_at     DATETIME(6) NOT NULL,
    expires_at    DATETIME(6) NOT NULL,
    used_at       DATETIME(6),
    CONSTRAINT recovery_user_fk   FOREIGN KEY (user_id) REFERENCES users(user_id),
    CONSTRAINT recovery_issuer_fk FOREIGN KEY (issued_by) REFERENCES users(user_id),
    CONSTRAINT recovery_expiry_ck CHECK (expires_at > issued_at),
    CONSTRAINT recovery_used_ck   CHECK (used_at IS NULL OR used_at >= issued_at),
    INDEX recovery_user (user_id),
    INDEX recovery_expiry (expires_at)
) ENGINE=InnoDB ROW_FORMAT=DYNAMIC DEFAULT CHARACTER SET utf8mb4 COLLATE utf8mb4_0900_bin;

-- 注册申请：公开提交、管理员审核后建号。审核拒绝或通过后清空 password_hash。
CREATE TABLE registration_requests (
    request_id    VARCHAR(64) CHARACTER SET ascii COLLATE ascii_bin PRIMARY KEY,
    username      VARCHAR(64) CHARACTER SET ascii COLLATE ascii_bin NOT NULL,
    email         VARCHAR(254) NOT NULL DEFAULT '',
    requested_role VARCHAR(16) CHARACTER SET ascii COLLATE ascii_bin NOT NULL DEFAULT 'user',
    password_hash VARCHAR(512) CHARACTER SET ascii COLLATE ascii_bin NOT NULL DEFAULT '',
    status        VARCHAR(16) CHARACTER SET ascii COLLATE ascii_bin NOT NULL DEFAULT 'PENDING',
    review_note   VARCHAR(2000) NOT NULL DEFAULT '',
    reviewed_by   VARCHAR(64) CHARACTER SET ascii COLLATE ascii_bin NULL,
    created_user_id VARCHAR(64) CHARACTER SET ascii COLLATE ascii_bin NULL,
    created_at    DATETIME(6) NOT NULL,
    reviewed_at   DATETIME(6) NULL,
    CONSTRAINT registration_role_ck CHECK (requested_role IN ('user','admin')),
    CONSTRAINT registration_status_ck CHECK (status IN ('PENDING','APPROVED','REJECTED')),
    INDEX registration_status_time (status, created_at),
    INDEX registration_username (username, status)
) ENGINE=InnoDB ROW_FORMAT=DYNAMIC DEFAULT CHARACTER SET utf8mb4 COLLATE utf8mb4_0900_bin;

CREATE TABLE sessions (
    session_digest CHAR(64) CHARACTER SET ascii COLLATE ascii_bin PRIMARY KEY,
    user_id        VARCHAR(64) CHARACTER SET ascii COLLATE ascii_bin NOT NULL,
    csrf_token     VARCHAR(256) CHARACTER SET ascii COLLATE ascii_bin NOT NULL,
    expires_at     DATETIME(6) NOT NULL,
    revoked_at     DATETIME(6),
    created_at     DATETIME(6) NOT NULL,
    last_seen_at   DATETIME(6) NOT NULL,
    INDEX sessions_user (user_id),
    INDEX sessions_expiry (expires_at),
    CONSTRAINT sessions_revoked_ck CHECK (revoked_at IS NULL OR revoked_at >= created_at)
) ENGINE=InnoDB ROW_FORMAT=DYNAMIC DEFAULT CHARACTER SET utf8mb4 COLLATE utf8mb4_0900_bin;

-- 审计日志：只记录动作与结果，**不记录口令、密钥、原文正文、模型请求内容**。
CREATE TABLE audit_log (
    audit_id      BIGINT UNSIGNED NOT NULL AUTO_INCREMENT PRIMARY KEY,
    occurred_at   DATETIME(6) NOT NULL,
    actor_id      VARCHAR(64) CHARACTER SET ascii COLLATE ascii_bin NULL,
    actor_role    VARCHAR(16) CHARACTER SET ascii COLLATE ascii_bin NOT NULL,
    action        VARCHAR(64) CHARACTER SET ascii COLLATE ascii_bin NOT NULL,
    object_kind   VARCHAR(32) CHARACTER SET ascii COLLATE ascii_bin NOT NULL,
    object_id     VARCHAR(128) CHARACTER SET ascii COLLATE ascii_bin NOT NULL DEFAULT '',
    outcome       VARCHAR(16) CHARACTER SET ascii COLLATE ascii_bin NOT NULL,
    detail_json   JSON NOT NULL,
    request_id    VARCHAR(64) CHARACTER SET ascii COLLATE ascii_bin NOT NULL DEFAULT '',
    CONSTRAINT audit_outcome_ck CHECK (outcome IN ('ALLOWED','DENIED','FAILED')),
    CONSTRAINT audit_detail_ck  CHECK (JSON_TYPE(detail_json)='OBJECT'),
    INDEX audit_actor_time (actor_id, occurred_at),
    INDEX audit_action_time (action, occurred_at)
) ENGINE=InnoDB ROW_FORMAT=DYNAMIC DEFAULT CHARACTER SET utf8mb4 COLLATE utf8mb4_0900_bin;

-- =====================================================================
-- B 文档与任务
-- =====================================================================

CREATE TABLE documents (
    document_id         VARCHAR(64) CHARACTER SET ascii COLLATE ascii_bin PRIMARY KEY,
    filename            VARCHAR(512) NOT NULL,
    storage_key         VARCHAR(256) CHARACTER SET ascii COLLATE ascii_bin NOT NULL,
    sha256              CHAR(64) CHARACTER SET ascii COLLATE ascii_bin NOT NULL,
    byte_size           BIGINT UNSIGNED NOT NULL,
    page_count          INT UNSIGNED,
    document_kind       VARCHAR(24) CHARACTER SET ascii COLLATE ascii_bin NOT NULL DEFAULT 'report',
    source_kind         VARCHAR(24) CHARACTER SET ascii COLLATE ascii_bin NOT NULL DEFAULT 'internal_case',
    subdomain           VARCHAR(64) CHARACTER SET ascii COLLATE ascii_bin NOT NULL DEFAULT '',
    uploaded_by         VARCHAR(64) CHARACTER SET ascii COLLATE ascii_bin NOT NULL,
    current_job_id      VARCHAR(64) CHARACTER SET ascii COLLATE ascii_bin,
    published_release_id VARCHAR(64) CHARACTER SET ascii COLLATE ascii_bin,
    created_at          DATETIME(6) NOT NULL,
    CONSTRAINT documents_storage_uq UNIQUE (storage_key),
    CONSTRAINT documents_sha_uq    UNIQUE (sha256),
    CONSTRAINT documents_bytes_ck  CHECK (byte_size > 0),
    CONSTRAINT documents_pages_ck  CHECK (page_count IS NULL OR page_count > 0),
    CONSTRAINT documents_sha_ck    CHECK (CHAR_LENGTH(sha256) = 64),
    CONSTRAINT documents_kind_ck   CHECK (document_kind IN ('report','public_case','procedure','vendor')),
    CONSTRAINT documents_source_ck CHECK (source_kind IN ('internal_case','public_case','procedure','vendor','general'))
) ENGINE=InnoDB ROW_FORMAT=DYNAMIC DEFAULT CHARACTER SET utf8mb4 COLLATE utf8mb4_0900_bin;

CREATE TABLE jobs (
    job_id          VARCHAR(64) CHARACTER SET ascii COLLATE ascii_bin PRIMARY KEY,
    kind            VARCHAR(32) CHARACTER SET ascii COLLATE ascii_bin NOT NULL,
    document_id     VARCHAR(64) CHARACTER SET ascii COLLATE ascii_bin,
    actor_id        VARCHAR(64) CHARACTER SET ascii COLLATE ascii_bin NOT NULL,
    status          VARCHAR(24) CHARACTER SET ascii COLLATE ascii_bin NOT NULL,
    phase           VARCHAR(16) CHARACTER SET ascii COLLATE ascii_bin NOT NULL,
    request_json    JSON NOT NULL,
    result_json     JSON,
    error_code      VARCHAR(64) CHARACTER SET ascii COLLATE ascii_bin,
    error_message   VARCHAR(512),
    base_release_id VARCHAR(64) CHARACTER SET ascii COLLATE ascii_bin,
    target_release_id VARCHAR(64) CHARACTER SET ascii COLLATE ascii_bin,
    revision        BIGINT UNSIGNED NOT NULL DEFAULT 1,
    attempt         INT UNSIGNED NOT NULL DEFAULT 0,
    lease_token     VARCHAR(64) CHARACTER SET ascii COLLATE ascii_bin,
    lease_expires_at DATETIME(6),
    created_at      DATETIME(6) NOT NULL,
    updated_at      DATETIME(6) NOT NULL,
    running_slot    TINYINT GENERATED ALWAYS AS (IF(status='RUNNING',1,NULL)) STORED,
    CONSTRAINT jobs_single_running_uq UNIQUE (running_slot),
    INDEX jobs_queue (status, created_at),
    CONSTRAINT jobs_kind_ck   CHECK (kind IN ('DOCUMENT_IMPORT','NODE_CREATE','NODE_EDIT','NODE_DELETE','COLLECTION_ADMIT')),
    CONSTRAINT jobs_status_ck CHECK (status IN ('QUEUED','RUNNING','WAITING_REVIEW','SUCCEEDED','FAILED','CANCELLED')),
    CONSTRAINT jobs_phase_ck  CHECK (phase IN ('PARSE','EXTRACT','REVIEW','PUBLISH','ADMIT')),
    CONSTRAINT jobs_request_ck CHECK (JSON_TYPE(request_json)='OBJECT'),
    CONSTRAINT jobs_result_ck  CHECK (result_json IS NULL OR JSON_TYPE(result_json)='OBJECT'),
    CONSTRAINT jobs_revision_ck CHECK (revision > 0),
    CONSTRAINT jobs_lease_ck   CHECK (status <> 'RUNNING' OR (lease_token IS NOT NULL AND lease_expires_at IS NOT NULL))
) ENGINE=InnoDB ROW_FORMAT=DYNAMIC DEFAULT CHARACTER SET utf8mb4 COLLATE utf8mb4_0900_bin;

CREATE TABLE import_drafts (
    job_id           VARCHAR(64) CHARACTER SET ascii COLLATE ascii_bin PRIMARY KEY,
    draft_revision   BIGINT UNSIGNED NOT NULL,
    document_id      VARCHAR(64) CHARACTER SET ascii COLLATE ascii_bin NOT NULL,
    event_id         VARCHAR(64) CHARACTER SET ascii COLLATE ascii_bin,
    candidate_json   JSON NOT NULL,
    validation_json  JSON NOT NULL,
    updated_at       DATETIME(6) NOT NULL,
    CONSTRAINT drafts_revision_ck   CHECK (draft_revision > 0),
    CONSTRAINT drafts_candidate_ck  CHECK (JSON_TYPE(candidate_json)='OBJECT'),
    CONSTRAINT drafts_validation_ck CHECK (JSON_TYPE(validation_json)='OBJECT')
) ENGINE=InnoDB ROW_FORMAT=DYNAMIC DEFAULT CHARACTER SET utf8mb4 COLLATE utf8mb4_0900_bin;

CREATE TABLE idempotency_keys (
    actor_id        VARCHAR(64) CHARACTER SET ascii COLLATE ascii_bin NOT NULL,
    operation_scope VARCHAR(128) CHARACTER SET ascii COLLATE ascii_bin NOT NULL,
    `key`           VARCHAR(128) CHARACTER SET ascii COLLATE ascii_bin NOT NULL,
    request_digest  CHAR(64) CHARACTER SET ascii COLLATE ascii_bin NOT NULL,
    job_id          VARCHAR(64) CHARACTER SET ascii COLLATE ascii_bin,
    response_status SMALLINT UNSIGNED NOT NULL,
    response_json   JSON NOT NULL,
    created_at      DATETIME(6) NOT NULL,
    expires_at      DATETIME(6) NOT NULL,
    PRIMARY KEY (actor_id, operation_scope, `key`),
    CONSTRAINT idem_digest_ck CHECK (CHAR_LENGTH(request_digest)=64),
    CONSTRAINT idem_status_ck  CHECK (response_status BETWEEN 200 AND 599)
) ENGINE=InnoDB ROW_FORMAT=DYNAMIC DEFAULT CHARACTER SET utf8mb4 COLLATE utf8mb4_0900_bin;

-- =====================================================================
-- C 知识代与三投影
-- =====================================================================

-- 字典表：节点/关系类型来自 data/schema/graph_schema.v2.0.json，
-- 由 init-db 从配置灌入。核心代码不硬编码枚举。
-- label 是**中文标签**（如「杆塔」「母线」），因此必须用 utf8mb4；
-- node_type / layer / relation_type 是 ASCII 标识，保持 ascii_bin。
CREATE TABLE schema_node_types (
    node_type  VARCHAR(48) CHARACTER SET ascii COLLATE ascii_bin PRIMARY KEY,
    layer      VARCHAR(32) CHARACTER SET ascii COLLATE ascii_bin NOT NULL,
    label      VARCHAR(48) NOT NULL,
    enabled    TINYINT UNSIGNED NOT NULL DEFAULT 1,
    CONSTRAINT schema_node_enabled_ck CHECK (enabled IN (0,1))
) ENGINE=InnoDB ROW_FORMAT=DYNAMIC DEFAULT CHARACTER SET utf8mb4 COLLATE utf8mb4_0900_bin;

CREATE TABLE schema_relation_types (
    relation_type VARCHAR(48) CHARACTER SET ascii COLLATE ascii_bin PRIMARY KEY,
    layer         VARCHAR(32) CHARACTER SET ascii COLLATE ascii_bin NOT NULL,
    enabled       TINYINT UNSIGNED NOT NULL DEFAULT 1,
    CONSTRAINT schema_relation_enabled_ck CHECK (enabled IN (0,1))
) ENGINE=InnoDB ROW_FORMAT=DYNAMIC DEFAULT CHARACTER SET utf8mb4 COLLATE utf8mb4_0900_bin;

CREATE TABLE knowledge_releases (
    release_id     VARCHAR(64) CHARACTER SET ascii COLLATE ascii_bin PRIMARY KEY,
    base_release_id VARCHAR(64) CHARACTER SET ascii COLLATE ascii_bin,
    job_id         VARCHAR(64) CHARACTER SET ascii COLLATE ascii_bin,
    attempt_token  VARCHAR(64) CHARACTER SET ascii COLLATE ascii_bin NOT NULL,
    state          VARCHAR(16) CHARACTER SET ascii COLLATE ascii_bin NOT NULL,
    schema_version VARCHAR(32) CHARACTER SET ascii COLLATE ascii_bin NOT NULL,
    note           VARCHAR(512) NOT NULL DEFAULT '',
    created_at     DATETIME(6) NOT NULL,
    ready_at       DATETIME(6),
    CONSTRAINT releases_state_ck     CHECK (state IN ('BUILDING','READY','FAILED')),
    CONSTRAINT releases_ready_time_ck CHECK (state <> 'READY' OR ready_at IS NOT NULL)
) ENGINE=InnoDB ROW_FORMAT=DYNAMIC DEFAULT CHARACTER SET utf8mb4 COLLATE utf8mb4_0900_bin;

CREATE TABLE release_artifacts (
    release_id    VARCHAR(64) CHARACTER SET ascii COLLATE ascii_bin NOT NULL,
    artifact_kind VARCHAR(16) CHARACTER SET ascii COLLATE ascii_bin NOT NULL,
    state         VARCHAR(16) CHARACTER SET ascii COLLATE ascii_bin NOT NULL,
    manifest_json JSON NOT NULL,
    PRIMARY KEY (release_id, artifact_kind),
    CONSTRAINT artifacts_kind_ck  CHECK (artifact_kind IN ('GRAPH','LEXICAL','VECTOR')),
    CONSTRAINT artifacts_state_ck CHECK (state IN ('BUILDING','READY','FAILED','SKIPPED')),
    CONSTRAINT artifacts_manifest_ck CHECK (JSON_TYPE(manifest_json)='OBJECT')
) ENGINE=InnoDB ROW_FORMAT=DYNAMIC DEFAULT CHARACTER SET utf8mb4 COLLATE utf8mb4_0900_bin;

CREATE TABLE runtime_state (
    singleton_id     TINYINT UNSIGNED PRIMARY KEY,
    -- **可以为空**：库里还没有任何活动代时就是 NULL。
    -- 这行单例必须在建库时就插好（init-db 会插），否则
    -- 「切换活动代」的 UPDATE 会匹配不到任何行而**静默无效**。
    active_release_id VARCHAR(64) CHARACTER SET ascii COLLATE ascii_bin NULL,
    updated_at       DATETIME(6) NOT NULL,
    CONSTRAINT runtime_singleton_ck CHECK (singleton_id = 1)
) ENGINE=InnoDB ROW_FORMAT=DYNAMIC DEFAULT CHARACTER SET utf8mb4 COLLATE utf8mb4_0900_bin;

CREATE TABLE entity_registry (
    node_id    VARCHAR(64) CHARACTER SET ascii COLLATE ascii_bin PRIMARY KEY,
    entity_key VARCHAR(512) NOT NULL,
    node_type  VARCHAR(48) CHARACTER SET ascii COLLATE ascii_bin NOT NULL,
    created_at DATETIME(6) NOT NULL,
    CONSTRAINT registry_key_uq  UNIQUE (entity_key),
    CONSTRAINT registry_type_fk FOREIGN KEY (node_type) REFERENCES schema_node_types(node_type)
) ENGINE=InnoDB ROW_FORMAT=DYNAMIC DEFAULT CHARACTER SET utf8mb4 COLLATE utf8mb4_0900_bin;

CREATE TABLE release_nodes (
    release_id      VARCHAR(64) CHARACTER SET ascii COLLATE ascii_bin NOT NULL,
    node_id         VARCHAR(64) CHARACTER SET ascii COLLATE ascii_bin NOT NULL,
    node_type       VARCHAR(48) CHARACTER SET ascii COLLATE ascii_bin NOT NULL,
    business_key    VARCHAR(512) NOT NULL,
    name            VARCHAR(512) NOT NULL,
    aliases_json    JSON NOT NULL,
    properties_json JSON NOT NULL,
    entity_revision BIGINT UNSIGNED NOT NULL DEFAULT 1,
    created_at      DATETIME(6) NOT NULL,
    PRIMARY KEY (release_id, node_id),
    CONSTRAINT nodes_business_uq UNIQUE (release_id, node_type, business_key),
    INDEX release_nodes_search (release_id, node_type, name),
    CONSTRAINT nodes_name_ck       CHECK (CHAR_LENGTH(TRIM(name)) > 0),
    CONSTRAINT nodes_aliases_ck    CHECK (JSON_TYPE(aliases_json)='ARRAY'),
    CONSTRAINT nodes_properties_ck CHECK (JSON_TYPE(properties_json)='OBJECT'),
    CONSTRAINT nodes_revision_ck   CHECK (entity_revision > 0)
) ENGINE=InnoDB ROW_FORMAT=DYNAMIC DEFAULT CHARACTER SET utf8mb4 COLLATE utf8mb4_0900_bin;

CREATE TABLE release_relations (
    release_id     VARCHAR(64) CHARACTER SET ascii COLLATE ascii_bin NOT NULL,
    relation_id    VARCHAR(64) CHARACTER SET ascii COLLATE ascii_bin NOT NULL,
    relation_type  VARCHAR(48) CHARACTER SET ascii COLLATE ascii_bin NOT NULL,
    from_id        VARCHAR(64) CHARACTER SET ascii COLLATE ascii_bin NOT NULL,
    to_id          VARCHAR(64) CHARACTER SET ascii COLLATE ascii_bin NOT NULL,
    properties_json JSON NOT NULL,
    assertion_json JSON NOT NULL,
    PRIMARY KEY (release_id, relation_id),
    CONSTRAINT relations_business_uq UNIQUE (release_id, from_id, relation_type, to_id),
    INDEX release_relations_to (release_id, to_id),
    CONSTRAINT relations_properties_ck CHECK (JSON_TYPE(properties_json)='OBJECT'),
    CONSTRAINT relations_assertion_ck CHECK (JSON_TYPE(assertion_json)='OBJECT')
) ENGINE=InnoDB ROW_FORMAT=DYNAMIC DEFAULT CHARACTER SET utf8mb4 COLLATE utf8mb4_0900_bin;

CREATE TABLE release_memberships (
    release_id VARCHAR(64) CHARACTER SET ascii COLLATE ascii_bin NOT NULL,
    event_id  VARCHAR(64) CHARACTER SET ascii COLLATE ascii_bin NOT NULL,
    node_id   VARCHAR(64) CHARACTER SET ascii COLLATE ascii_bin NOT NULL,
    PRIMARY KEY (release_id, event_id, node_id)
) ENGINE=InnoDB ROW_FORMAT=DYNAMIC DEFAULT CHARACTER SET utf8mb4 COLLATE utf8mb4_0900_bin;

-- 检索文本单元：规程条款走独立 kind，便于独立召回通道。
CREATE TABLE release_chunks (
    release_id       VARCHAR(64) CHARACTER SET ascii COLLATE ascii_bin NOT NULL,
    unit_id          VARCHAR(64) CHARACTER SET ascii COLLATE ascii_bin NOT NULL,
    unit_kind        VARCHAR(24) CHARACTER SET ascii COLLATE ascii_bin NOT NULL,
    event_id         VARCHAR(64) CHARACTER SET ascii COLLATE ascii_bin,
    document_id      VARCHAR(64) CHARACTER SET ascii COLLATE ascii_bin,
    source_kind      VARCHAR(24) CHARACTER SET ascii COLLATE ascii_bin NOT NULL DEFAULT 'internal_case',
    evidence_level   VARCHAR(24) CHARACTER SET ascii COLLATE ascii_bin NOT NULL DEFAULT 'internal_case',
    subdomain        VARCHAR(64) CHARACTER SET ascii COLLATE ascii_bin NOT NULL DEFAULT '',
    content          MEDIUMTEXT NOT NULL,
    dependencies_json JSON NOT NULL,
    PRIMARY KEY (release_id, unit_id),
    INDEX release_chunks_source (release_id, source_kind),
    INDEX release_chunks_event (release_id, event_id),
    CONSTRAINT chunks_kind_ck    CHECK (unit_kind IN ('ORIGINAL','CANONICAL','PROCEDURE_CLAUSE','SUMMARY')),
    CONSTRAINT chunks_source_ck CHECK (source_kind IN ('internal_case','public_case','procedure','vendor','general')),
    CONSTRAINT chunks_evidence_ck CHECK (evidence_level IN ('internal_case','public_case','procedure','vendor','general')),
    CONSTRAINT chunks_content_ck CHECK (CHAR_LENGTH(TRIM(content)) > 0),
    CONSTRAINT chunks_dependencies_ck CHECK (JSON_TYPE(dependencies_json)='ARRAY')
) ENGINE=InnoDB ROW_FORMAT=DYNAMIC DEFAULT CHARACTER SET utf8mb4 COLLATE utf8mb4_0900_bin;

-- 人工保护：PINNED = 人工锁定不被模型抽取覆盖；TOMBSTONE = 已删除标记，事实不自动回流。
CREATE TABLE release_entity_guards (
    release_id      VARCHAR(64) CHARACTER SET ascii COLLATE ascii_bin NOT NULL,
    node_id         VARCHAR(64) CHARACTER SET ascii COLLATE ascii_bin NOT NULL,
    decision        VARCHAR(16) CHARACTER SET ascii COLLATE ascii_bin NOT NULL,
    match_keys_json JSON NOT NULL,
    decided_by      VARCHAR(64) CHARACTER SET ascii COLLATE ascii_bin NOT NULL,
    decided_at      DATETIME(6) NOT NULL,
    PRIMARY KEY (release_id, node_id),
    CONSTRAINT entity_guard_decision_ck CHECK (decision IN ('PINNED','TOMBSTONE')),
    CONSTRAINT entity_guard_keys_ck    CHECK (JSON_TYPE(match_keys_json)='ARRAY')
) ENGINE=InnoDB ROW_FORMAT=DYNAMIC DEFAULT CHARACTER SET utf8mb4 COLLATE utf8mb4_0900_bin;

-- 删除影响预览：先预览再删除，阻断依赖由应用层校验。
CREATE TABLE deletion_previews (
    token_digest      CHAR(64) CHARACTER SET ascii COLLATE ascii_bin PRIMARY KEY,
    actor_id          VARCHAR(64) CHARACTER SET ascii COLLATE ascii_bin NOT NULL,
    node_id           VARCHAR(64) CHARACTER SET ascii COLLATE ascii_bin NOT NULL,
    release_id        VARCHAR(64) CHARACTER SET ascii COLLATE ascii_bin NOT NULL,
    entity_revision   BIGINT UNSIGNED NOT NULL,
    dependency_digest CHAR(64) CHARACTER SET ascii COLLATE ascii_bin NOT NULL,
    blocked_count     INT UNSIGNED NOT NULL DEFAULT 0,
    expires_at        DATETIME(6) NOT NULL,
    consumed_by_job_id VARCHAR(64) CHARACTER SET ascii COLLATE ascii_bin,
    CONSTRAINT delete_revision_ck CHECK (entity_revision > 0),
    CONSTRAINT delete_digest_ck   CHECK (CHAR_LENGTH(dependency_digest) = 64)
) ENGINE=InnoDB ROW_FORMAT=DYNAMIC DEFAULT CHARACTER SET utf8mb4 COLLATE utf8mb4_0900_bin;

-- 采集产物登记（隔离区 → 人工审核 → 入库）。采集脚本无发布入口。
CREATE TABLE collection_artifacts (
    artifact_id    VARCHAR(64) CHARACTER SET ascii COLLATE ascii_bin PRIMARY KEY,
    source_id      VARCHAR(64) CHARACTER SET ascii COLLATE ascii_bin NOT NULL,
    url            VARCHAR(1024) NOT NULL,
    sha256         CHAR(64) CHARACTER SET ascii COLLATE ascii_bin NOT NULL,
    byte_size      BIGINT UNSIGNED NOT NULL,
    storage_key    VARCHAR(256) CHARACTER SET ascii COLLATE ascii_bin NOT NULL,
    quarantine_path VARCHAR(512) CHARACTER SET ascii COLLATE ascii_bin NOT NULL,
    event_group_id VARCHAR(64) CHARACTER SET ascii COLLATE ascii_bin NOT NULL DEFAULT '',
    review_state   VARCHAR(16) CHARACTER SET ascii COLLATE ascii_bin NOT NULL DEFAULT 'PENDING',
    fetched_at     DATETIME(6) NOT NULL,
    CONSTRAINT collection_sha_uq UNIQUE (sha256),
    CONSTRAINT collection_bytes_ck CHECK (byte_size > 0),
    CONSTRAINT collection_review_ck CHECK (review_state IN ('PENDING','ADMITTED','REJECTED','DUPLICATE')),
    INDEX collection_source (source_id, fetched_at),
    INDEX collection_event (event_group_id)
) ENGINE=InnoDB ROW_FORMAT=DYNAMIC DEFAULT CHARACTER SET utf8mb4 COLLATE utf8mb4_0900_bin;

-- =====================================================================
-- D 问答会话（多轮）
-- =====================================================================

CREATE TABLE conversations (
    conversation_id VARCHAR(64) CHARACTER SET ascii COLLATE ascii_bin PRIMARY KEY,
    owner_id        VARCHAR(64) CHARACTER SET ascii COLLATE ascii_bin NOT NULL,
    title           VARCHAR(255) NOT NULL DEFAULT '',
    intent_class    VARCHAR(32) CHARACTER SET ascii COLLATE ascii_bin NOT NULL DEFAULT '',
    summary_text    MEDIUMTEXT,
    summary_turns   INT UNSIGNED NOT NULL DEFAULT 0,
    active_release_id VARCHAR(64) CHARACTER SET ascii COLLATE ascii_bin,
    created_at      DATETIME(6) NOT NULL,
    updated_at      DATETIME(6) NOT NULL,
    INDEX conversations_owner (owner_id, updated_at),
    CONSTRAINT conversations_summary_ck CHECK (summary_turns >= 0)
) ENGINE=InnoDB ROW_FORMAT=DYNAMIC DEFAULT CHARACTER SET utf8mb4 COLLATE utf8mb4_0900_bin;

CREATE TABLE messages (
    message_id      VARCHAR(64) CHARACTER SET ascii COLLATE ascii_bin PRIMARY KEY,
    conversation_id VARCHAR(64) CHARACTER SET ascii COLLATE ascii_bin NOT NULL,
    turn_index      INT UNSIGNED NOT NULL,
    role            VARCHAR(16) CHARACTER SET ascii COLLATE ascii_bin NOT NULL,
    content         MEDIUMTEXT NOT NULL,
    attachments_json JSON NOT NULL,
    evidence_json   JSON NOT NULL,
    status          VARCHAR(16) CHARACTER SET ascii COLLATE ascii_bin NOT NULL DEFAULT 'COMPLETE',
    created_at      DATETIME(6) NOT NULL,
    CONSTRAINT messages_unique_turn UNIQUE (conversation_id, turn_index, role),
    CONSTRAINT messages_role_ck   CHECK (role IN ('user','assistant','system')),
    CONSTRAINT messages_status_ck CHECK (status IN ('PENDING','STREAMING','COMPLETE','STOPPED','FAILED')),
    CONSTRAINT messages_attach_ck  CHECK (JSON_TYPE(attachments_json)='ARRAY'),
    CONSTRAINT messages_evidence_ck CHECK (JSON_TYPE(evidence_json)='OBJECT'),
    INDEX messages_conversation (conversation_id, turn_index)
) ENGINE=InnoDB ROW_FORMAT=DYNAMIC DEFAULT CHARACTER SET utf8mb4 COLLATE utf8mb4_0900_bin;

-- =====================================================================
-- E 诊断报告
-- =====================================================================

CREATE TABLE diagnosis_reports (
    report_id      VARCHAR(64) CHARACTER SET ascii COLLATE ascii_bin PRIMARY KEY,
    owner_id       VARCHAR(64) CHARACTER SET ascii COLLATE ascii_bin NOT NULL,
    diagnosis_mode VARCHAR(16) CHARACTER SET ascii COLLATE ascii_bin NOT NULL,
    title          VARCHAR(255) NOT NULL DEFAULT '',
    input_summary  MEDIUMTEXT,
    output_json    JSON NOT NULL,
    status         VARCHAR(16) CHARACTER SET ascii COLLATE ascii_bin NOT NULL DEFAULT 'COMPLETE',
    model_usage_json JSON NOT NULL,
    created_at     DATETIME(6) NOT NULL,
    INDEX reports_owner_idx (owner_id, created_at),
    CONSTRAINT reports_mode_ck   CHECK (diagnosis_mode IN ('FAULT','DEFECT')),
    CONSTRAINT reports_status_ck CHECK (status IN ('RUNNING','COMPLETE','FAILED','CANCELLED')),
    CONSTRAINT reports_output_ck CHECK (JSON_TYPE(output_json)='OBJECT')
) ENGINE=InnoDB ROW_FORMAT=DYNAMIC DEFAULT CHARACTER SET utf8mb4 COLLATE utf8mb4_0900_bin;

-- =====================================================================
-- 外键（在所有表建立后统一添加）
-- =====================================================================

ALTER TABLE sessions ADD CONSTRAINT sessions_user_fk FOREIGN KEY (user_id) REFERENCES users(user_id);
-- audit_log.actor_id 不设外键：失败登录等匿名事件也需可审计（见 migrations/2026-12-10-audit-actor-nullable.sql）。
ALTER TABLE documents ADD CONSTRAINT documents_actor_fk FOREIGN KEY (uploaded_by) REFERENCES users(user_id),
    ADD CONSTRAINT documents_job_fk FOREIGN KEY (current_job_id) REFERENCES jobs(job_id),
    ADD CONSTRAINT documents_release_fk FOREIGN KEY (published_release_id) REFERENCES knowledge_releases(release_id);
ALTER TABLE jobs ADD CONSTRAINT jobs_actor_fk FOREIGN KEY (actor_id) REFERENCES users(user_id),
    ADD CONSTRAINT jobs_base_fk FOREIGN KEY (base_release_id) REFERENCES knowledge_releases(release_id),
    ADD CONSTRAINT jobs_target_fk FOREIGN KEY (target_release_id) REFERENCES knowledge_releases(release_id);
ALTER TABLE import_drafts ADD CONSTRAINT drafts_job_fk FOREIGN KEY (job_id) REFERENCES jobs(job_id),
    ADD CONSTRAINT drafts_document_fk FOREIGN KEY (document_id) REFERENCES documents(document_id);
ALTER TABLE idempotency_keys ADD CONSTRAINT idem_actor_fk FOREIGN KEY (actor_id) REFERENCES users(user_id),
    ADD CONSTRAINT idem_job_fk FOREIGN KEY (job_id) REFERENCES jobs(job_id);
ALTER TABLE knowledge_releases ADD CONSTRAINT releases_base_fk FOREIGN KEY (base_release_id) REFERENCES knowledge_releases(release_id),
    ADD CONSTRAINT releases_job_fk FOREIGN KEY (job_id) REFERENCES jobs(job_id);
ALTER TABLE release_artifacts ADD CONSTRAINT artifacts_release_fk FOREIGN KEY (release_id) REFERENCES knowledge_releases(release_id);
ALTER TABLE runtime_state ADD CONSTRAINT runtime_release_fk FOREIGN KEY (active_release_id) REFERENCES knowledge_releases(release_id);
ALTER TABLE release_nodes ADD CONSTRAINT nodes_release_fk FOREIGN KEY (release_id) REFERENCES knowledge_releases(release_id),
    ADD CONSTRAINT nodes_identity_fk FOREIGN KEY (node_id) REFERENCES entity_registry(node_id),
    ADD CONSTRAINT nodes_type_fk FOREIGN KEY (node_type) REFERENCES schema_node_types(node_type);
ALTER TABLE release_relations ADD CONSTRAINT relations_release_fk FOREIGN KEY (release_id) REFERENCES knowledge_releases(release_id),
    ADD CONSTRAINT relations_type_fk FOREIGN KEY (relation_type) REFERENCES schema_relation_types(relation_type),
    ADD CONSTRAINT relations_from_fk FOREIGN KEY (release_id, from_id) REFERENCES release_nodes(release_id, node_id),
    ADD CONSTRAINT relations_to_fk FOREIGN KEY (release_id, to_id) REFERENCES release_nodes(release_id, node_id);
ALTER TABLE release_memberships ADD CONSTRAINT memberships_release_fk FOREIGN KEY (release_id) REFERENCES knowledge_releases(release_id),
    ADD CONSTRAINT memberships_event_fk FOREIGN KEY (release_id, event_id) REFERENCES release_nodes(release_id, node_id),
    ADD CONSTRAINT memberships_node_fk FOREIGN KEY (release_id, node_id) REFERENCES release_nodes(release_id, node_id);
ALTER TABLE release_chunks ADD CONSTRAINT chunks_release_fk FOREIGN KEY (release_id) REFERENCES knowledge_releases(release_id),
    ADD CONSTRAINT chunks_document_fk FOREIGN KEY (document_id) REFERENCES documents(document_id),
    ADD CONSTRAINT chunks_event_fk FOREIGN KEY (release_id, event_id) REFERENCES release_nodes(release_id, node_id);
ALTER TABLE release_entity_guards ADD CONSTRAINT entity_guard_release_fk FOREIGN KEY (release_id) REFERENCES knowledge_releases(release_id),
    ADD CONSTRAINT entity_guard_identity_fk FOREIGN KEY (node_id) REFERENCES entity_registry(node_id);
ALTER TABLE deletion_previews ADD CONSTRAINT delete_actor_fk FOREIGN KEY (actor_id) REFERENCES users(user_id),
    ADD CONSTRAINT delete_identity_fk FOREIGN KEY (node_id) REFERENCES entity_registry(node_id),
    ADD CONSTRAINT delete_release_fk FOREIGN KEY (release_id) REFERENCES knowledge_releases(release_id),
    ADD CONSTRAINT delete_job_fk FOREIGN KEY (consumed_by_job_id) REFERENCES jobs(job_id);
ALTER TABLE conversations ADD CONSTRAINT conversations_owner_fk FOREIGN KEY (owner_id) REFERENCES users(user_id);
ALTER TABLE messages ADD CONSTRAINT messages_conversation_fk FOREIGN KEY (conversation_id) REFERENCES conversations(conversation_id);
ALTER TABLE diagnosis_reports ADD CONSTRAINT reports_owner_fk FOREIGN KEY (owner_id) REFERENCES users(user_id);

-- =====================================================================
-- 触发器（CAS 切换守卫）
-- 迁移执行器必须显式拆分 DELIMITER 段落，本脚本不能被 mysql 客户端直接
-- 以 --delimiter 之外的默认模式整段执行。
-- =====================================================================

DELIMITER $$

CREATE TRIGGER registry_update_guard BEFORE UPDATE ON entity_registry FOR EACH ROW
BEGIN
    SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT='registry identity is immutable';
END$$

CREATE TRIGGER registry_delete_guard BEFORE DELETE ON entity_registry FOR EACH ROW
BEGIN
    SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT='registry identity cannot be removed';
END$$

CREATE TRIGGER release_insert_guard BEFORE INSERT ON knowledge_releases FOR EACH ROW
BEGIN
    IF NEW.state <> 'BUILDING' THEN
        SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT='release must start BUILDING';
    END IF;
    IF (NEW.base_release_id IS NULL AND NEW.job_id IS NOT NULL)
       OR (NEW.base_release_id IS NOT NULL AND NEW.job_id IS NULL) THEN
        SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT='only a root bootstrap release may omit its job';
    END IF;
END$$

CREATE TRIGGER release_state_guard BEFORE UPDATE ON knowledge_releases FOR EACH ROW
BEGIN
    IF OLD.state <> 'BUILDING' OR NOT (BINARY NEW.release_id <=> BINARY OLD.release_id)
       OR NOT (BINARY NEW.base_release_id <=> BINARY OLD.base_release_id)
       OR NOT (BINARY NEW.job_id <=> BINARY OLD.job_id)
       OR NOT (BINARY NEW.attempt_token <=> BINARY OLD.attempt_token)
       OR NOT (BINARY NEW.schema_version <=> BINARY OLD.schema_version) THEN
        SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT='release content is immutable or identity changed';
    END IF;
END$$

-- 三投影全部 READY 且无被阻断原文、无活跃墓碑时才允许知识代转 READY。
CREATE TRIGGER release_ready_guard BEFORE UPDATE ON knowledge_releases FOR EACH ROW FOLLOWS release_state_guard
BEGIN
    DECLARE v_job_status VARCHAR(24) DEFAULT NULL;
    DECLARE v_phase VARCHAR(16) DEFAULT NULL;
    DECLARE v_token VARCHAR(64) DEFAULT NULL;
    DECLARE v_expires DATETIME(6) DEFAULT NULL;
    DECLARE v_graph VARCHAR(16) DEFAULT NULL;
    DECLARE v_lexical VARCHAR(16) DEFAULT NULL;
    DECLARE v_vector VARCHAR(16) DEFAULT NULL;
    DECLARE v_bad VARCHAR(128) DEFAULT NULL;
    DECLARE CONTINUE HANDLER FOR NOT FOUND SET v_bad=NULL;
    IF NEW.state = 'READY' THEN
        IF NEW.job_id IS NOT NULL THEN
            SELECT status, phase, lease_token, lease_expires_at
              INTO v_job_status, v_phase, v_token, v_expires
              FROM jobs WHERE job_id = NEW.job_id FOR UPDATE;
            IF v_job_status IS NULL OR v_job_status <> 'RUNNING' OR v_phase <> 'PUBLISH'
               OR v_token IS NULL OR NOT (BINARY v_token <=> BINARY NEW.attempt_token)
               OR v_expires IS NULL OR v_expires <= UTC_TIMESTAMP(6) THEN
                SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT='publication attempt lost its worker lease';
            END IF;
        END IF;
        SELECT state INTO v_graph FROM release_artifacts
         WHERE release_id = NEW.release_id AND artifact_kind = 'GRAPH' FOR SHARE;
        SELECT state INTO v_lexical FROM release_artifacts
         WHERE release_id = NEW.release_id AND artifact_kind = 'LEXICAL' FOR SHARE;
        SELECT state INTO v_vector FROM release_artifacts
         WHERE release_id = NEW.release_id AND artifact_kind = 'VECTOR' FOR SHARE;
        IF v_graph IS NULL OR v_lexical IS NULL OR v_vector IS NULL
           OR v_graph <> 'READY' OR v_lexical <> 'READY'
           OR (v_vector <> 'READY' AND v_vector <> 'SKIPPED') THEN
            SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT='all three artifacts must be READY';
        END IF;
        SELECT n.node_id INTO v_bad FROM release_entity_guards g
          JOIN release_nodes n ON n.release_id = g.release_id AND n.node_id = g.node_id
         WHERE g.release_id = NEW.release_id AND g.decision = 'TOMBSTONE'
         LIMIT 1 FOR SHARE;
        IF v_bad IS NOT NULL THEN
            SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT='tombstoned node remains active';
        END IF;
    END IF;
END$$

-- 运行时切换：只允许从当前活动代切到其直接后继，且必须持租约。
CREATE TRIGGER runtime_update_guard BEFORE UPDATE ON runtime_state FOR EACH ROW
BEGIN
    DECLARE v_state VARCHAR(16) DEFAULT NULL;
    DECLARE v_base VARCHAR(64) DEFAULT NULL;
    DECLARE v_job VARCHAR(64) DEFAULT NULL;
    DECLARE v_attempt VARCHAR(64) DEFAULT NULL;
    DECLARE v_job_status VARCHAR(24) DEFAULT NULL;
    DECLARE v_phase VARCHAR(16) DEFAULT NULL;
    DECLARE v_token VARCHAR(64) DEFAULT NULL;
    DECLARE v_expires DATETIME(6) DEFAULT NULL;
    DECLARE CONTINUE HANDLER FOR NOT FOUND SET v_state = NULL;
    SELECT state, base_release_id, job_id, attempt_token
      INTO v_state, v_base, v_job, v_attempt
      FROM knowledge_releases WHERE release_id = NEW.active_release_id FOR SHARE;
    IF NEW.singleton_id <> OLD.singleton_id OR v_state IS NULL OR v_state <> 'READY'
       OR NOT (BINARY v_base <=> BINARY OLD.active_release_id) THEN
        SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT='active release compare-and-swap failed';
    END IF;
    IF v_job IS NULL THEN
        -- **根引导代**（没有前一代）可以没有任务：此时根本没有「旧代」可被覆盖，
        -- 也就没有僵尸 worker 可防。库里第一个活动代只能这样产生。
        -- 一旦已经有过活动代，每次切换都**必须**持有有效的 worker 租约。
        IF OLD.active_release_id IS NOT NULL THEN
            SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT='active release switch requires a live worker lease';
        END IF;
    ELSE
        SELECT status, phase, lease_token, lease_expires_at
          INTO v_job_status, v_phase, v_token, v_expires
          FROM jobs WHERE job_id = v_job FOR UPDATE;
        IF v_job_status IS NULL OR v_job_status <> 'RUNNING' OR v_phase <> 'PUBLISH'
           OR v_token IS NULL OR NOT (BINARY v_token <=> BINARY v_attempt)
           OR v_expires IS NULL OR v_expires <= UTC_TIMESTAMP(6) THEN
            SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT='activation attempt lost its worker lease';
        END IF;
    END IF;
END$$

DELIMITER ;

-- 运行时指针的单例行：建库时就要存在，否则激活时的 UPDATE 会静默匹配不到行。
INSERT INTO runtime_state (singleton_id, active_release_id, updated_at)
VALUES (1, NULL, UTC_TIMESTAMP(6));

-- 初始化时的字典灌入（由 init-db 从 data/schema/graph_schema.v2.0.json 读取后执行，
-- 不是本文件的一部分）：
--   INSERT INTO schema_node_types (node_type, layer, label, enabled) VALUES ...
--   INSERT INTO schema_relation_types (relation_type, layer, enabled) VALUES ...
