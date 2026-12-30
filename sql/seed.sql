-- 基础配置，不含单位、人员、密钥或业务记录。可重复执行。
INSERT INTO inspection_config (config_name, project_count)
SELECT '随机抽取一个项目，巡检全部有效设备', 1
WHERE NOT EXISTS (SELECT 1 FROM inspection_config);
