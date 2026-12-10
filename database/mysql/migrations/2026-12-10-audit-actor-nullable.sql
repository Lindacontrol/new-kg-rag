-- 审计表不应强制 actor 必须是真实用户：失败登录、未认证访问等审计事件
-- 操作者为匿名/未知，若外键强绑 users 会导致审计写入失败并连带请求 500。
-- 放宽为可空且不设外键；真实用户 id 仍按原样记录。
ALTER TABLE audit_log DROP FOREIGN KEY audit_actor_fk;
ALTER TABLE audit_log MODIFY actor_id VARCHAR(64) CHARACTER SET ascii COLLATE ascii_bin NULL;
