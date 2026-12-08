-- 知线 · Grid Inspection Insight —— MySQL 引导脚本（**由操作者手动执行一次**）
--
-- 用途：创建**专用空库**与**专用应用账号**。
-- 本脚本与 `python -m app.cli init-db` 分工：
--   * 本脚本（引导）：建库 + 建账号，属于「环境准备」，操作者用管理员凭据执行；
--   * init-db（应用）：只在**已存在且为空**的专用库中建表，绝不建库/删库/改数据。
--
-- 执行方式（把 <口令> 换成自己的强口令）：
--   mysql -uroot -p < 引导脚本
--   或在 MySQL Workbench 中打开本文件执行。
--
-- 注意：口令不要写进版本库文件；执行后请把同一口令填入 backend/.env 的 MYSQL_PASSWORD。

-- ---- 专用库 ----
CREATE DATABASE IF NOT EXISTS `grid_insight`
    CHARACTER SET utf8mb4 COLLATE utf8mb4_0900_bin;

-- ---- 专用应用账号 ----
-- 只授予本库权限，不给全局权限；应用账号不能建库、不能改其他库。
CREATE USER IF NOT EXISTS 'grid_insight'@'localhost' IDENTIFIED BY '<口令>';
CREATE USER IF NOT EXISTS 'grid_insight'@'127.0.0.1' IDENTIFIED BY '<口令>';
GRANT SELECT, INSERT, UPDATE, DELETE, CREATE, ALTER, INDEX, REFERENCES, TRIGGER
    ON `grid_insight`.* TO 'grid_insight'@'localhost';
GRANT SELECT, INSERT, UPDATE, DELETE, CREATE, ALTER, INDEX, REFERENCES, TRIGGER
    ON `grid_insight`.* TO 'grid_insight'@'127.0.0.1';
FLUSH PRIVILEGES;

-- ---- 允许应用账号创建触发器 ----
-- 本项目用触发器守住「知识代 CAS 切换」不变量（发布三投影未全部就绪不得转 READY、
-- 运行时只允许从当前代切到直接后继）。MySQL 开启 binlog 时，非 SUPER 账号创建
-- 触发器会被拒绝（错误 1419），因此需要打开 log_bin_trust_function_creators。
-- 该开关只影响「能否创建触发器/函数」，不影响复制与 binlog 本身。
-- 需要管理员（root）权限执行；如所在服务器不允许修改该变量，
-- 可改为用管理员账号执行 `python -m app.cli init-db`（一次性建表动作）。
SET GLOBAL log_bin_trust_function_creators = 1;

-- ---- 校验 ----
-- SHOW DATABASES LIKE 'grid_insight';
-- SHOW GRANTS FOR 'grid_insight'@'localhost';
-- SHOW VARIABLES LIKE 'log_bin_trust_function_creators';
