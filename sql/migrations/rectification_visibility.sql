-- Run after rectification_routes.sql. Older batches use their recorded creator.
ALTER TABLE task ADD COLUMN inspection_started_by BIGINT UNSIGNED NULL COMMENT '实际发起巡检的账号';
