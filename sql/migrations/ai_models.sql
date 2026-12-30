-- MySQL 8，完成 workflow.sql、inspection_schedule.sql 后执行一次。
-- 既有批次和反馈没有可验证的模型记录，保留 NULL。旧计划按触发时默认值执行。
ALTER TABLE task ADD COLUMN ai_model VARCHAR(64) NULL COMMENT '发起时选定的视觉模型', ALGORITHM=INSTANT;
ALTER TABLE inspection_schedule ADD COLUMN ai_model VARCHAR(64) NULL COMMENT '计划固定模型，空则跟随系统默认', ALGORITHM=INSTANT;
ALTER TABLE rectification_feedback ADD COLUMN recheck_model VARCHAR(64) NULL COMMENT '本轮选定的复核模型', ALGORITHM=INSTANT;

CREATE TABLE IF NOT EXISTS ai_model_settings (
    id TINYINT UNSIGNED PRIMARY KEY CHECK (id=1),
    inspection_model VARCHAR(64) NOT NULL,
    recheck_model VARCHAR(64) NULL COMMENT '空则优先沿用原批次模型',
    revision BIGINT UNSIGNED NOT NULL,
    updated_by BIGINT UNSIGNED NOT NULL,
    updated_at DATETIME(3) NOT NULL DEFAULT CURRENT_TIMESTAMP(3) ON UPDATE CURRENT_TIMESTAMP(3)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COMMENT='工作台模型默认值，不存密钥';
-- 应用账号需对 ai_model_settings 拥有 SELECT, INSERT, UPDATE 权限。
