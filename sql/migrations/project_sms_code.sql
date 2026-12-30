-- MySQL 8.4，先安装 sms.sql。短信发送流水仅保存脱敏号码，验证码只保存带密钥的摘要。
CREATE TABLE IF NOT EXISTS project_sms_code (
 out_id CHAR(32) CHARACTER SET ascii COLLATE ascii_bin PRIMARY KEY,
 actor_id BIGINT UNSIGNED NOT NULL,
 phone_hash BINARY(32) NOT NULL,
 scope_hash BINARY(32) NOT NULL,
 code_digest BINARY(32),
 attempts TINYINT UNSIGNED NOT NULL DEFAULT 0,
 created_at DATETIME(3) NOT NULL DEFAULT CURRENT_TIMESTAMP(3),
 expires_at DATETIME(3) NOT NULL,
 used_at DATETIME(3),
 KEY ix_project_sms_actor(actor_id,created_at),
 KEY ix_project_sms_number(phone_hash,created_at),
 KEY ix_project_sms_scope(scope_hash,expires_at),
 FOREIGN KEY(out_id) REFERENCES sms_outbox(out_id)
) ENGINE=InnoDB COMMENT='项目建档参建方手机号核验';
