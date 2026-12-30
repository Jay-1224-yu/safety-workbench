-- Apply once after project_onboarding.sql. Existing batches and orders keep their recorded route.
ALTER TABLE task
 ADD COLUMN rectification_route VARCHAR(16) NULL COMMENT '整改流程：bureau、supervision、construction、platform';
ALTER TABLE rectification
 MODIFY COLUMN deadline DATETIME(3) NULL COMMENT '整改截止时间，上海时间';
