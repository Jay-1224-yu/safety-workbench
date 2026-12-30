-- 在 registration.sql 之后执行一次。先核对同单位多个主账号、重复待审申请和旧二级待审申请。
-- 保留已完成的注册记录。停用的主账号仍占用该单位的唯一主账号名额。
ALTER TABLE workflow_user
    ADD COLUMN owner_org_id BIGINT UNSIGNED GENERATED ALWAYS AS
        (IF(account_level=1,org_id,NULL)) VIRTUAL,
    ADD UNIQUE KEY uq_unit_owner (owner_org_id),
    ADD CONSTRAINT ck_unit_owner CHECK (
        account_level<>1 OR (org_id IS NOT NULL AND parent_user_id IS NULL)
    );

ALTER TABLE registration_request
    ADD COLUMN pending_org_name VARCHAR(255) GENERATED ALWAYS AS
        (IF(status='pending',org_name,NULL)) VIRTUAL,
    ADD UNIQUE KEY uq_pending_org (pending_org_name),
    ADD CONSTRAINT ck_pending_owner CHECK (status<>'pending' OR account_level=1);
