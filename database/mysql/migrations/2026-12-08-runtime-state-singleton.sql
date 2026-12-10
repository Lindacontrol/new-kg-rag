-- 迁移：补齐 runtime_state 单例行，并允许 active_release_id 为空。
--
-- 起因（真实缺陷）：``runtime_state`` 建表后**从未插入单例行**。
-- 于是 ``UPDATE runtime_state SET active_release_id=... WHERE singleton_id=1``
-- 匹配 0 行——**MySQL 不报错**，激活看起来成功了，活动代却根本没换。
-- 这类「静默无效」比报错危险得多。

ALTER TABLE runtime_state MODIFY COLUMN active_release_id VARCHAR(64)
    CHARACTER SET ascii COLLATE ascii_bin NULL;

INSERT INTO runtime_state (singleton_id, active_release_id, updated_at)
SELECT 1, NULL, UTC_TIMESTAMP(6)
WHERE NOT EXISTS (SELECT 1 FROM runtime_state WHERE singleton_id = 1);
