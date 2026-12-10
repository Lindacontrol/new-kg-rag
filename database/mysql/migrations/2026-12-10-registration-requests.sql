-- 注册申请（公开申请、管理员审核后建号）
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
