-- Apply after rectification_visibility.sql.
ALTER TABLE rectification_list
    ADD COLUMN deleted_at DATETIME(3) NULL COMMENT '流程删除时间',
    ADD COLUMN deleted_by BIGINT UNSIGNED NULL COMMENT '执行流程删除的账号';
