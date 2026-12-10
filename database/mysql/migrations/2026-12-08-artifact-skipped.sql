-- 迁移：允许投影状态为 SKIPPED（未配置的投影不参与切换）。
--
-- 起因：向量投影依赖 embedding 服务，本机 ``.env`` 里
-- ``EMBEDDING_BASE_URL`` / ``EMBEDDING_API_KEY`` 都为空，
-- 因此三投影里的向量投影**无法构建**。按 FR-DOC-04 的要求，
-- 未配置的投影必须**标记为不参与切换，而不是假装成功**——
-- 所以需要一个显式的 SKIPPED 状态。
--
-- 触发器 ``release_ready_guard`` 同步放宽：VECTOR 允许 READY 或 SKIPPED；
-- GRAPH 与 LEXICAL **仍然必须 READY**（这两个投影是本地能力，不该缺席）。

ALTER TABLE release_artifacts DROP CONSTRAINT artifacts_state_ck;
ALTER TABLE release_artifacts
    ADD CONSTRAINT artifacts_state_ck CHECK (state IN ('BUILDING','READY','FAILED','SKIPPED'));

DROP TRIGGER IF EXISTS release_ready_guard;

DELIMITER $$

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

DELIMITER ;
