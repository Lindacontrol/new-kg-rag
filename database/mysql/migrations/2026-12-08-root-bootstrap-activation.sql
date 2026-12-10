-- 迁移：允许**根引导代**在没有 worker 租约的情况下成为活动代。
--
-- 起因：``release_insert_guard`` 要求 ``base_release_id`` 与 ``job_id``
-- **同在或同缺**。根引导代（库里第一代）没有前一代，因此也没有任务——
-- 它的 ``base_release_id`` 与 ``job_id`` 都是 NULL。
--
-- 但 ``runtime_update_guard`` 原来**无条件**要求切换时持有有效的
-- worker 租约，于是「把第一代切成活动代」永远无法完成——
-- 库初始化后第一次发布必然失败。这是死锁，不是保护。
--
-- 修正：只有在**已经存在旧活动代**时，切换才必须有活的 worker 租约。
-- 第一次切换没有「旧代」可被覆盖，也就没有僵尸 worker 可防。

DROP TRIGGER IF EXISTS runtime_update_guard;

DELIMITER $$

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
        -- 根引导代：没有前一代，也就没有僵尸 worker 可防。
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
