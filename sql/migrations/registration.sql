-- 在 people.sql 之后执行。待审资料与有效账号分开，申请本身不会产生权限。
CREATE TABLE registration_request (
 id BIGINT UNSIGNED AUTO_INCREMENT PRIMARY KEY,
 username VARCHAR(255) NOT NULL,
 real_name VARCHAR(50) NOT NULL,
 phone VARCHAR(255) NOT NULL,
 password_hash VARCHAR(255) COMMENT '申请结束后清除',
 org_name VARCHAR(255) NOT NULL,
 org_type VARCHAR(40) NOT NULL,
 account_level TINYINT NOT NULL,
 status ENUM('pending','approved','rejected') NOT NULL DEFAULT 'pending',
 pending_username VARCHAR(255) GENERATED ALWAYS AS
     (IF(status='pending',username,NULL)) STORED UNIQUE,
 created_at DATETIME(3) NOT NULL DEFAULT CURRENT_TIMESTAMP(3),
 reviewed_at DATETIME(3),
 reviewer_id BIGINT UNSIGNED,
 FOREIGN KEY(reviewer_id) REFERENCES workflow_user(id),
 CHECK (account_level IN (1,2)),
 CHECK (org_type IN ('住建局','监理单位','施工企业')),
 KEY ix_requests(status,org_name,org_type)
) COMMENT='单位人员注册审批';
