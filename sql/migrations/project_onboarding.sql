-- MySQL 8.4。在 workflow.sql、credit_code.sql 和 role_pages.sql 之后执行一次。
-- 升级前核对历史档案中相同的许可证编号，保留正确的项目档案及其关联。
ALTER TABLE project
    ADD COLUMN created_by BIGINT UNSIGNED NULL,
    ADD CONSTRAINT fk_project_creator FOREIGN KEY (created_by) REFERENCES workflow_user(id);

UPDATE project
SET construction_permit=NULLIF(REGEXP_REPLACE(UPPER(construction_permit), '[[:space:]]+', ''), '')
WHERE construction_permit IS NOT NULL;

ALTER TABLE project ADD UNIQUE KEY uq_project_permit (construction_permit);

CREATE TABLE project_permit_file (
    project_id VARCHAR(255) PRIMARY KEY,
    file_name VARCHAR(255) NOT NULL,
    media_type VARCHAR(40) NOT NULL,
    file_hash BINARY(32) NOT NULL,
    content MEDIUMBLOB NOT NULL,
    UNIQUE KEY uq_project_permit_file (file_hash),
    FOREIGN KEY (project_id) REFERENCES project(project_id) ON DELETE CASCADE
) COMMENT='施工许可证原件';

CREATE TABLE project_party (
    project_id VARCHAR(255) NOT NULL,
    org_type VARCHAR(40) NOT NULL,
    org_id BIGINT UNSIGNED NOT NULL,
    PRIMARY KEY (project_id,org_type),
    UNIQUE KEY uq_project_party_org (project_id,org_id),
    KEY ix_party_org (org_id,project_id),
    CHECK (org_type IN ('建设单位','施工企业','监理单位')),
    FOREIGN KEY (project_id) REFERENCES project(project_id) ON DELETE CASCADE,
    FOREIGN KEY (org_id) REFERENCES organization(id)
) COMMENT='施工许可证登记的建设、施工、监理三方';
