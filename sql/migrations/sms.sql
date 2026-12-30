-- MySQL 8.4，选定应用数据库后执行。站内消息可单独清理，不级联删除短信记录。
CREATE TABLE IF NOT EXISTS sms_outbox (
 id BIGINT UNSIGNED AUTO_INCREMENT PRIMARY KEY,
 project_id VARCHAR(255) NOT NULL,
 project_name VARCHAR(255) NOT NULL,
 user_id BIGINT UNSIGNED NOT NULL,
 event_type VARCHAR(16) NOT NULL,
 object_id BIGINT UNSIGNED NOT NULL COMMENT '项目为0，其余为清单、工单或明细ID',
 scope_id BIGINT UNSIGNED NOT NULL COMMENT '清单或工单ID，建档为0',
 node VARCHAR(32) NOT NULL DEFAULT '',
 round_no INT UNSIGNED NOT NULL DEFAULT 0,
 phone_hash BINARY(32),
 phone_mask VARCHAR(16),
 state VARCHAR(16) NOT NULL DEFAULT 'pending',
 reason VARCHAR(100),
 item_count INT UNSIGNED NOT NULL DEFAULT 1,
 merged_into BIGINT UNSIGNED,
 out_id CHAR(32) CHARACTER SET ascii COLLATE ascii_bin,
 biz_id VARCHAR(128) CHARACTER SET ascii COLLATE ascii_bin,
 created_at DATETIME(3) NOT NULL DEFAULT CURRENT_TIMESTAMP(3),
 ready_at DATETIME(3) NOT NULL,
 submitted_at DATETIME(3),
 report_at DATETIME(3),
 UNIQUE KEY uq_sms_event(project_id,event_type,object_id,user_id,node,round_no),
 UNIQUE KEY uq_sms_out(out_id),
 UNIQUE KEY uq_sms_biz(biz_id),
 KEY ix_sms_pending(state,ready_at,id),
 KEY ix_sms_group(user_id,event_type,scope_id,node,state),
 KEY ix_sms_watch(state,submitted_at)
) ENGINE=InnoDB COMMENT='短信发件箱与送达回执';

CREATE TABLE IF NOT EXISTS sms_reply (
 id BIGINT UNSIGNED AUTO_INCREMENT PRIMARY KEY,
 sequence_id VARCHAR(128) CHARACTER SET ascii COLLATE ascii_bin NOT NULL,
 phone_mask VARCHAR(16) NOT NULL,
 phone_hash BINARY(32) NOT NULL,
 content TEXT NOT NULL,
 sent_at DATETIME NOT NULL,
 received_at DATETIME(3) NOT NULL DEFAULT CURRENT_TIMESTAMP(3),
 UNIQUE KEY uq_sms_reply(sequence_id,phone_hash)
) ENGINE=InnoDB COMMENT='上行短信，只留档，不驱动业务状态';
