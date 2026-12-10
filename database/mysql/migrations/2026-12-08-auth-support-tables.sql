-- 迁移：P3 认证与会话所需的支撑表。
--
-- 两张表都对应需求文档里的明确要求：
--   FR-AUTH-01「登录限流：同一来源窗口内失败次数超限返回 429」
--   FR-AUTH-03「签发恢复令牌：管理员为指定账号签发一次性令牌」
--
-- 原 schema.sql 里没有这两张表——``sessions`` 表已经能存会话，
-- 但限流计数与恢复令牌无处安放。

-- ---------------------------------------------------------------------------
-- 登录失败计数（限流）
-- ---------------------------------------------------------------------------
-- **只存失败**。成功登录后清零。
-- 计数键是「账号名 + 来源」——只看账号名会让一个人锁死所有人的账号，
-- 只看来源地址则挡不住分布式猜测。
CREATE TABLE login_attempts (
    attempt_key   VARCHAR(160) CHARACTER SET ascii COLLATE ascii_bin NOT NULL,
    username      VARCHAR(64) NOT NULL,
    source_host   VARCHAR(128) NOT NULL,
    failed_count  INT UNSIGNED NOT NULL DEFAULT 0,
    first_failed_at DATETIME(6) NOT NULL,
    last_failed_at  DATETIME(6) NOT NULL,
    PRIMARY KEY (attempt_key),
    INDEX login_attempts_user (username, last_failed_at),
    CONSTRAINT login_attempts_count_ck CHECK (failed_count >= 0)
) ENGINE=InnoDB ROW_FORMAT=DYNAMIC DEFAULT CHARACTER SET utf8mb4 COLLATE utf8mb4_0900_bin;

-- ---------------------------------------------------------------------------
-- 一次性恢复令牌
-- ---------------------------------------------------------------------------
-- 库里**只存令牌的 SHA-256 摘要**，明文只在签发响应里出现一次。
-- ``used_at`` 非空即表示已用过——用过即废，不做二次复用。
CREATE TABLE recovery_tokens (
    token_digest  CHAR(64) CHARACTER SET ascii COLLATE ascii_bin PRIMARY KEY,
    user_id       VARCHAR(64) CHARACTER SET ascii COLLATE ascii_bin NOT NULL,
    issued_by     VARCHAR(64) CHARACTER SET ascii COLLATE ascii_bin NOT NULL,
    issued_at     DATETIME(6) NOT NULL,
    expires_at    DATETIME(6) NOT NULL,
    used_at       DATETIME(6),
    CONSTRAINT recovery_user_fk  FOREIGN KEY (user_id) REFERENCES users(user_id),
    CONSTRAINT recovery_issuer_fk FOREIGN KEY (issued_by) REFERENCES users(user_id),
    CONSTRAINT recovery_expiry_ck CHECK (expires_at > issued_at),
    CONSTRAINT recovery_used_ck   CHECK (used_at IS NULL OR used_at >= issued_at),
    INDEX recovery_user (user_id),
    INDEX recovery_expiry (expires_at)
) ENGINE=InnoDB ROW_FORMAT=DYNAMIC DEFAULT CHARACTER SET utf8mb4 COLLATE utf8mb4_0900_bin;
