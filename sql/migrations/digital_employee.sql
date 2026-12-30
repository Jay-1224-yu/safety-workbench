-- MySQL 8，沿用工作台账号。每个业务主账号和单位独立排班、独立收件。
CREATE TABLE IF NOT EXISTS digital_employee (
  owner_id BIGINT UNSIGNED NOT NULL,
  org_id BIGINT UNSIGNED NOT NULL,
  code CHAR(5) NOT NULL,
  role_name VARCHAR(32) NOT NULL,
  level ENUM('L0','L1') NOT NULL,
  status ENUM('active','rest','disabled') NOT NULL DEFAULT 'active',
  tools_json JSON NOT NULL,
  blocked_count INT UNSIGNED NOT NULL DEFAULT 0,
  last_blocked_at DATETIME(3),
  updated_at DATETIME(3) NOT NULL DEFAULT CURRENT_TIMESTAMP(3) ON UPDATE CURRENT_TIMESTAMP(3),
  create_date DATETIME(3) NOT NULL DEFAULT CURRENT_TIMESTAMP(3),
  PRIMARY KEY(owner_id,org_id,code)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COMMENT='数字员工名册与独立值班开关';

CREATE TABLE IF NOT EXISTS digital_run (
  id BIGINT UNSIGNED AUTO_INCREMENT PRIMARY KEY,
  owner_id BIGINT UNSIGNED NOT NULL,
  org_id BIGINT UNSIGNED NOT NULL,
  emp_code CHAR(5) NOT NULL,
  role_name VARCHAR(32) NOT NULL,
  level ENUM('L0','L1') NOT NULL,
  trigger_type ENUM('manual') NOT NULL DEFAULT 'manual',
  io_key BINARY(32) NOT NULL,
  input_json JSON NOT NULL,
  steps_json JSON NOT NULL,
  scope_json JSON NOT NULL,
  output_json JSON NOT NULL,
  output_type ENUM('text','pending_confirm') NOT NULL,
  tokens INT UNSIGNED NOT NULL DEFAULT 0,
  cost DECIMAL(12,6) NOT NULL DEFAULT 0,
  duration_ms INT UNSIGNED NOT NULL,
  human_action ENUM('accepted','modified','rejected'),
  human_by BIGINT UNSIGNED,
  human_text MEDIUMTEXT,
  handled_at DATETIME(3),
  manual_seconds INT UNSIGNED,
  review_seconds INT UNSIGNED,
  create_date DATETIME(3) NOT NULL DEFAULT CURRENT_TIMESTAMP(3),
  UNIQUE KEY uq_de_once (owner_id,org_id,emp_code,io_key),
  KEY ix_de_actor(owner_id,org_id,id),
  KEY ix_de_role(owner_id,org_id,emp_code,create_date),
  CONSTRAINT fk_de_roster FOREIGN KEY (owner_id,org_id,emp_code) REFERENCES digital_employee(owner_id,org_id,code)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COMMENT='数字员工运行记录，原始建议和人工处理分开保存';

CREATE TABLE IF NOT EXISTS digital_inbox (
  run_id BIGINT UNSIGNED PRIMARY KEY,
  owner_id BIGINT UNSIGNED NOT NULL,
  org_id BIGINT UNSIGNED NOT NULL,
  emp_code CHAR(5) NOT NULL,
  handled_at DATETIME(3),
  create_date DATETIME(3) NOT NULL DEFAULT CURRENT_TIMESTAMP(3),
  KEY ix_de_pending (owner_id,org_id,handled_at,run_id),
  CONSTRAINT fk_de_run FOREIGN KEY (run_id) REFERENCES digital_run(id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COMMENT='数字员工建议待确认，人工处理记录见运行台账';

CREATE TABLE IF NOT EXISTS digital_run_feedback (
  id BIGINT UNSIGNED AUTO_INCREMENT PRIMARY KEY,
  run_id BIGINT UNSIGNED NOT NULL,
  owner_id BIGINT UNSIGNED NOT NULL,
  org_id BIGINT UNSIGNED NOT NULL,
  feedback_type ENUM('helpful','irrelevant','incomplete','incorrect') NOT NULL,
  comment VARCHAR(500),
  create_date DATETIME(3) NOT NULL DEFAULT CURRENT_TIMESTAMP(3),
  updated_at DATETIME(3) NOT NULL DEFAULT CURRENT_TIMESTAMP(3) ON UPDATE CURRENT_TIMESTAMP(3),
  UNIQUE KEY uq_de_run_feedback(owner_id,org_id,run_id),
  KEY ix_de_feedback_run(run_id),
  CONSTRAINT fk_de_feedback_run FOREIGN KEY (run_id) REFERENCES digital_run(id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COMMENT='数字员工结果相关性反馈，不改变业务状态';

-- 历史会话。新表时间统一保存 UTC；ID 由接口以十进制字符串输出。
CREATE TABLE IF NOT EXISTS digital_conversation (
  id BIGINT UNSIGNED AUTO_INCREMENT PRIMARY KEY,
  owner_id BIGINT UNSIGNED NOT NULL,
  org_id BIGINT UNSIGNED NOT NULL,
  title VARCHAR(50) NOT NULL,
  title_source ENUM('auto','manual') NOT NULL DEFAULT 'auto',
  title_template VARCHAR(50),
  title_refs_json JSON NOT NULL,
  visibility_scope_json JSON NOT NULL,
  context_json JSON NOT NULL,
  context_schema_version INT UNSIGNED NOT NULL DEFAULT 1,
  context_version BIGINT UNSIGNED NOT NULL DEFAULT 1,
  revision BIGINT UNSIGNED NOT NULL DEFAULT 1,
  last_message_at DATETIME(3) NOT NULL,
  deleted_at DATETIME(3),
  create_date DATETIME(3) NOT NULL,
  updated_at DATETIME(3) NOT NULL,
  KEY ix_de_conv_owner (owner_id,org_id,deleted_at,last_message_at,id),
  KEY ix_de_conv_revision (owner_id,org_id,id,revision)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COMMENT='数字员工历史会话，逻辑删除';

CREATE TABLE IF NOT EXISTS digital_conversation_message (
  id BIGINT UNSIGNED AUTO_INCREMENT PRIMARY KEY,
  conversation_id BIGINT UNSIGNED NOT NULL,
  sequence BIGINT UNSIGNED NOT NULL,
  role ENUM('user','assistant','system') NOT NULL,
  emp_code CHAR(5),
  content MEDIUMTEXT NOT NULL,
  payload_json JSON NOT NULL,
  payload_schema_version INT UNSIGNED NOT NULL DEFAULT 1,
  source_refs_json JSON NOT NULL,
  request_id VARCHAR(64) NOT NULL,
  run_id BIGINT UNSIGNED,
  task_id VARCHAR(255),
  create_date DATETIME(3) NOT NULL,
  UNIQUE KEY uq_de_conv_sequence (conversation_id,sequence),
  KEY ix_de_conv_message_request (conversation_id,request_id,sequence),
  KEY ix_de_conv_message_date (conversation_id,create_date,sequence),
  CONSTRAINT fk_de_conv_message FOREIGN KEY (conversation_id) REFERENCES digital_conversation(id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COMMENT='数字员工会话消息，保留历史正文和来源关系';

CREATE TABLE IF NOT EXISTS digital_conversation_request (
  id BIGINT UNSIGNED AUTO_INCREMENT PRIMARY KEY,
  owner_id BIGINT UNSIGNED NOT NULL,
  org_id BIGINT UNSIGNED NOT NULL,
  request_id VARCHAR(64) NOT NULL,
  conversation_id BIGINT UNSIGNED NOT NULL,
  request_fingerprint CHAR(64) NOT NULL,
  kind VARCHAR(24) NOT NULL,
  payload_json JSON NOT NULL,
  status ENUM('received','processing','completed','failed','reconciling','unconfirmed','cancelled') NOT NULL,
  retry_of VARCHAR(64),
  attempt INT UNSIGNED NOT NULL DEFAULT 0,
  lease_until DATETIME(3),
  action_id VARCHAR(36),
  action_version BIGINT UNSIGNED,
  run_id BIGINT UNSIGNED,
  task_id VARCHAR(255),
  error_code VARCHAR(64),
  error_message VARCHAR(500),
  create_date DATETIME(3) NOT NULL,
  updated_at DATETIME(3) NOT NULL,
  UNIQUE KEY uq_de_conv_request (owner_id,org_id,request_id),
  KEY ix_de_conv_request_conv (conversation_id,status,id),
  KEY ix_de_conv_request_action (owner_id,org_id,action_id,status),
  KEY ix_de_conv_request_lease (status,lease_until),
  CONSTRAINT fk_de_conv_request FOREIGN KEY (conversation_id) REFERENCES digital_conversation(id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COMMENT='数字员工发送请求，同一请求的用户消息和回复共享标识';

CREATE TABLE IF NOT EXISTS digital_conversation_action (
  action_id VARCHAR(36) PRIMARY KEY,
  owner_id BIGINT UNSIGNED NOT NULL,
  org_id BIGINT UNSIGNED NOT NULL,
  conversation_id BIGINT UNSIGNED NOT NULL,
  kind VARCHAR(24) NOT NULL,
  project_id VARCHAR(255),
  payload_json JSON NOT NULL,
  status ENUM('pending','executing','executed','cancelled','expired','unconfirmed') NOT NULL,
  version BIGINT UNSIGNED NOT NULL DEFAULT 1,
  source_version_json JSON NOT NULL,
  expires_at DATETIME(3) NOT NULL,
  task_id VARCHAR(255),
  result_json JSON,
  create_date DATETIME(3) NOT NULL,
  updated_at DATETIME(3) NOT NULL,
  KEY ix_de_conv_action_conv (conversation_id,status,action_id),
  KEY ix_de_conv_action_owner (owner_id,org_id,action_id,status),
  CONSTRAINT fk_de_conv_action FOREIGN KEY (conversation_id) REFERENCES digital_conversation(id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COMMENT='数字员工待执行操作，确认、取消和执行均以操作身份去重';

-- 历史会话四张表需要应用账号的 SELECT、INSERT、UPDATE；不提供物理删除会话的权限。
-- digital_conversation 逻辑删除后，业务任务、运行台账和人工处理记录继续保留。
