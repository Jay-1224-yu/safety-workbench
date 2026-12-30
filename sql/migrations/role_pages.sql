-- MySQL 8.4。已有库在 people.sql 和 registration.sql 之后执行一次。
ALTER TABLE organization DROP CHECK ck_org_type,
    ADD CONSTRAINT ck_org_type CHECK (org_type IN ('住建局','建设单位','监理单位','施工企业'));

ALTER TABLE registration_request DROP CHECK registration_request_chk_2,
    ADD CONSTRAINT ck_registration_org_type CHECK (org_type IN ('住建局','建设单位','监理单位','施工企业'));

CREATE TABLE project_note (
    id BIGINT UNSIGNED AUTO_INCREMENT PRIMARY KEY,
    project_id VARCHAR(255) NOT NULL,
    user_id BIGINT UNSIGNED NOT NULL,
    kind ENUM('logs','opinions') NOT NULL,
    content TEXT NOT NULL,
    created_at DATETIME(3) NOT NULL DEFAULT CURRENT_TIMESTAMP(3),
    KEY ix_project_note_project (project_id,kind,id),
    FOREIGN KEY (project_id) REFERENCES project(project_id),
    FOREIGN KEY (user_id) REFERENCES workflow_user(id)
) COMMENT='监理巡查日志与核查意见';
