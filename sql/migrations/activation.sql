-- 旧版升级专用。schema.sql 已包含，一次性执行。
ALTER TABLE workflow_user
    ADD COLUMN activation_hash CHAR(64) NULL COMMENT '一次性激活码摘要',
    ADD COLUMN activation_expires DATETIME NULL COMMENT '激活码截止时间';
