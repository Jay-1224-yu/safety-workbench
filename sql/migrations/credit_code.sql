-- 在 unique_owner.sql 后执行一次。升级前先处理旧的待审申请。存量单位与历史审批保留空值。
ALTER TABLE organization
    ADD COLUMN credit_code VARCHAR(18) DEFAULT NULL COMMENT '统一社会信用代码',
    ADD UNIQUE KEY uq_unit_credit (credit_code);

ALTER TABLE registration_request
    ADD COLUMN credit_code VARCHAR(18) DEFAULT NULL COMMENT '申请单位统一社会信用代码',
    ADD COLUMN pending_credit_code VARCHAR(18) GENERATED ALWAYS AS
        (IF(status='pending',credit_code,NULL)) VIRTUAL,
    ADD UNIQUE KEY uq_pending_credit (pending_credit_code),
    ADD CONSTRAINT ck_pending_credit CHECK
        (status<>'pending' OR (credit_code IS NOT NULL AND CHAR_LENGTH(credit_code)=18));
