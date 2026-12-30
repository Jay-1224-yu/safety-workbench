-- 仅供参考。请根据部署环境替换示例数据库名和账号来源。
-- 本机消息中心权限修复；使用 MySQL 管理账号执行，可重复执行。
-- 账号与 Host 必须匹配应用连接的 CURRENT_USER()；其他环境请先核对。
-- 仅允许清除消息，不给巡检、隐患、整改或审核表增加 DELETE 权限。
GRANT DELETE ON `safety_workbench`.`notification`
    TO 'safety_app'@'localhost';

-- 执行后用应用账号运行以下只读检查，无需删除实际消息：
-- EXPLAIN DELETE FROM notification WHERE FALSE;
