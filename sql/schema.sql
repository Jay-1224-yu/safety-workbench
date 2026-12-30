-- 安全监管工作台 · MySQL 8.4 空库基线
-- 请先选择全新的 utf8mb4 数据库。只创建表，已有同名表会报错，不清空旧数据。
-- 此文件已合并历史迁移。初始化后只需执行 seed.sql。
SET NAMES utf8mb4;

CREATE TABLE `ai_hazard` (
  `id` bigint unsigned NOT NULL AUTO_INCREMENT COMMENT '记录主键，全表唯一',
  `index` int unsigned NOT NULL COMMENT '同一次图片分析中的隐患序号，从1开始，允许跨图片重复',
  `category_code` varchar(8) NOT NULL COMMENT '一级分类编码，保留前导零，如05',
  `category` varchar(100) NOT NULL COMMENT '一级分类名称，如基坑工程',
  `sub_category` varchar(200) NOT NULL COMMENT '二级隐患分类，如坑边集中堆载',
  `hazard_code` varchar(32) NOT NULL DEFAULT 'OTH001' COMMENT '隐患细类编码，如PIT003',
  `title` varchar(500) NOT NULL COMMENT '隐患标题',
  `severity` varchar(8) NOT NULL COMMENT '风险等级，高、中、低，独立于重大事故隐患复核状态',
  `confidence` double NOT NULL COMMENT 'AI对可见缺陷的置信度，范围0至1',
  `location` varchar(500) NOT NULL COMMENT '画面中的位置及参照物',
  `evidence` text NOT NULL COMMENT '支持本条隐患判断的可见事实',
  `consequence` text NOT NULL COMMENT '可能造成的后果',
  `recommendation` text NOT NULL COMMENT '即时处置建议',
  `rectification` text COMMENT '后续整改措施及复核标准',
  `compound_risk` text COMMENT '多个危险因素之间的相互影响，无则为空',
  `regulation_status` varchar(40) NOT NULL COMMENT '普通法规及标准匹配状态，未匹配不代表合规',
  `regulation_count` smallint unsigned NOT NULL COMMENT '本条隐患关联的普通依据数量',
  `regulations` mediumtext,
  `regulation_summary` mediumtext,
  `regulation_check` text NOT NULL COMMENT '条款适用条件和现场核查事项，与依据逐行对应',
  `major_hazard_status` varchar(40) NOT NULL COMMENT '重大事故隐患初筛状态，仅用于复核',
  `major_hazard_basis` text COMMENT '重大事故隐患待核查的标准和条目',
  `major_hazard_reason` text COMMENT '触发重大事故隐患复核的可见证据',
  `major_hazard_check` text COMMENT '重大事故隐患判定所需的补充核查事项',
  `major_hazard_source` text COMMENT '重大事故隐患判定依据的官方来源链接',
  `review_required` tinyint unsigned NOT NULL COMMENT '是否需要人工复核，1是，0否',
  `case_ref` mediumtext,
  `x1` int unsigned DEFAULT NULL COMMENT '隐患红框左上角横坐标，单位像素，未定位时为空',
  `y1` int unsigned DEFAULT NULL COMMENT '隐患红框左上角纵坐标，单位像素，未定位时为空',
  `x2` int unsigned DEFAULT NULL COMMENT '隐患红框右下角横坐标，单位像素，含该端点',
  `y2` int unsigned DEFAULT NULL COMMENT '隐患红框右下角纵坐标，单位像素，含该端点',
  `original_path` text NOT NULL COMMENT '原图或上传副本的本机绝对路径',
  `annotated_path` text COMMENT '同一图片的红框标注图绝对路径，未生成时为空',
  `created_at` datetime(3) NOT NULL DEFAULT CURRENT_TIMESTAMP(3) COMMENT '记录入库时间，精确到毫秒',
  `task_id` varchar(255) DEFAULT NULL,
  `task_detail_id` bigint unsigned DEFAULT NULL,
  `equipment_id` varchar(255) DEFAULT NULL,
  `media_path` text,
  `frame_index` int unsigned DEFAULT NULL,
  PRIMARY KEY (`id`),
  KEY `idx_ai_hazard_created` (`created_at`),
  KEY `idx_ai_hazard_code` (`hazard_code`,`created_at`),
  KEY `idx_ai_hazard_review` (`review_required`,`severity`,`created_at`),
  KEY `idx_ai_hazard_major` (`major_hazard_status`,`created_at`),
  KEY `idx_hazard_task` (`task_id`,`equipment_id`),
  CONSTRAINT `chk_ai_hazard_bbox` CHECK ((((`x1` is null) and (`y1` is null) and (`x2` is null) and (`y2` is null)) or ((`x1` is not null) and (`y1` is not null) and (`x2` is not null) and (`y2` is not null) and (`x1` <= `x2`) and (`y1` <= `y2`)))),
  CONSTRAINT `chk_ai_hazard_confidence` CHECK ((`confidence` between 0 and 1)),
  CONSTRAINT `chk_ai_hazard_major_status` CHECK ((`major_hazard_status` in (_utf8mb4'未发现相关迹象',_utf8mb4'待核实',_utf8mb4'高度疑似',_utf8mb4'无法判断'))),
  CONSTRAINT `chk_ai_hazard_reg_status` CHECK ((`regulation_status` in (_utf8mb4'疑似不符合，待复核',_utf8mb4'检查项待核实',_utf8mb4'未匹配',_utf8mb4'待核实'))),
  CONSTRAINT `chk_ai_hazard_review` CHECK ((`review_required` in (0,1))),
  CONSTRAINT `chk_ai_hazard_seq` CHECK ((`index` >= 1)),
  CONSTRAINT `chk_ai_hazard_severity` CHECK ((`severity` in (_utf8mb4'高',_utf8mb4'中',_utf8mb4'低')))
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci COMMENT='施工现场AI隐患识别明细，每条隐患一行，对应 /analyze/rows';

CREATE TABLE `ai_model_settings` (
  `id` tinyint unsigned NOT NULL,
  `inspection_model` varchar(64) NOT NULL,
  `recheck_model` varchar(64) DEFAULT NULL COMMENT '空则优先沿用原批次模型',
  `revision` bigint unsigned NOT NULL,
  `updated_by` bigint unsigned NOT NULL,
  `updated_at` datetime(3) NOT NULL DEFAULT CURRENT_TIMESTAMP(3) ON UPDATE CURRENT_TIMESTAMP(3),
  PRIMARY KEY (`id`),
  CONSTRAINT `ai_model_settings_chk_1` CHECK ((`id` = 1))
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci COMMENT='工作台模型默认值，不存密钥';

CREATE TABLE `digital_conversation` (
  `id` bigint unsigned NOT NULL AUTO_INCREMENT,
  `owner_id` bigint unsigned NOT NULL,
  `org_id` bigint unsigned NOT NULL,
  `title` varchar(50) NOT NULL,
  `title_source` enum('auto','manual') NOT NULL DEFAULT 'auto',
  `title_template` varchar(50) DEFAULT NULL,
  `title_refs_json` json NOT NULL,
  `visibility_scope_json` json NOT NULL,
  `context_json` json NOT NULL,
  `context_schema_version` int unsigned NOT NULL DEFAULT '1',
  `context_version` bigint unsigned NOT NULL DEFAULT '1',
  `revision` bigint unsigned NOT NULL DEFAULT '1',
  `last_message_at` datetime(3) NOT NULL,
  `deleted_at` datetime(3) DEFAULT NULL,
  `create_date` datetime(3) NOT NULL,
  `updated_at` datetime(3) NOT NULL,
  PRIMARY KEY (`id`),
  KEY `ix_de_conv_owner` (`owner_id`,`org_id`,`deleted_at`,`last_message_at`,`id`),
  KEY `ix_de_conv_revision` (`owner_id`,`org_id`,`id`,`revision`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci COMMENT='数字员工历史会话，逻辑删除';

CREATE TABLE `digital_employee` (
  `owner_id` bigint unsigned NOT NULL,
  `org_id` bigint unsigned NOT NULL,
  `code` char(5) NOT NULL,
  `role_name` varchar(32) NOT NULL,
  `level` enum('L0','L1') NOT NULL,
  `status` enum('active','rest','disabled') NOT NULL DEFAULT 'active',
  `tools_json` json NOT NULL,
  `blocked_count` int unsigned NOT NULL DEFAULT '0',
  `last_blocked_at` datetime(3) DEFAULT NULL,
  `updated_at` datetime(3) NOT NULL DEFAULT CURRENT_TIMESTAMP(3) ON UPDATE CURRENT_TIMESTAMP(3),
  `create_date` datetime(3) NOT NULL DEFAULT CURRENT_TIMESTAMP(3),
  PRIMARY KEY (`owner_id`,`org_id`,`code`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci COMMENT='数字员工名册与独立值班开关';

CREATE TABLE `equipment` (
  `id` int NOT NULL,
  `equipment_id` varchar(255) DEFAULT NULL,
  `project_id` varchar(255) DEFAULT NULL,
  `equipment_url` varchar(255) DEFAULT NULL,
  `equipment_status` varchar(255) DEFAULT NULL,
  `equipment_position` varchar(255) DEFAULT NULL,
  PRIMARY KEY (`id`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;

CREATE TABLE `hazard_detection_feedback` (
  `id` bigint unsigned NOT NULL AUTO_INCREMENT,
  `task_id` varchar(255) NOT NULL,
  `project_id` varchar(255) NOT NULL,
  `detail_id` bigint unsigned NOT NULL,
  `image_index` int unsigned NOT NULL,
  `target_key` char(64) CHARACTER SET ascii COLLATE ascii_general_ci NOT NULL,
  `actor_id` bigint unsigned NOT NULL,
  `label` enum('accepted','false_positive','missed','clear') NOT NULL,
  `human` json NOT NULL,
  `snapshot` json NOT NULL,
  `created_at` datetime(3) NOT NULL DEFAULT CURRENT_TIMESTAMP(3),
  `updated_at` datetime(3) NOT NULL DEFAULT CURRENT_TIMESTAMP(3) ON UPDATE CURRENT_TIMESTAMP(3),
  `withdrawn_at` datetime(3) DEFAULT NULL,
  PRIMARY KEY (`id`),
  UNIQUE KEY `uq_feedback_target` (`detail_id`,`image_index`,`actor_id`,`target_key`),
  KEY `idx_feedback_task` (`task_id`,`project_id`,`id`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;

CREATE TABLE `hazard_event_decision` (
  `id` bigint unsigned NOT NULL AUTO_INCREMENT,
  `hazard_id` bigint unsigned NOT NULL,
  `peer_id` bigint unsigned DEFAULT NULL,
  `actor_id` bigint unsigned NOT NULL,
  `decision` enum('link','different','unlink') NOT NULL,
  `created_at` datetime(3) NOT NULL DEFAULT CURRENT_TIMESTAMP(3),
  PRIMARY KEY (`id`),
  KEY `idx_decision_pair` (`hazard_id`,`peer_id`,`id`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;

CREATE TABLE `hazard_event_observation` (
  `hazard_id` bigint unsigned NOT NULL,
  `detail_id` bigint unsigned NOT NULL,
  `image_index` int unsigned NOT NULL,
  `hazard_index` int unsigned NOT NULL,
  `project_id` varchar(255) DEFAULT NULL,
  `equipment_id` varchar(255) NOT NULL,
  `view_key` char(64) CHARACTER SET ascii COLLATE ascii_general_ci DEFAULT NULL,
  `captured_at` datetime(3) DEFAULT NULL COMMENT 'UTC; never inferred from report completion',
  `scene_hash` bigint unsigned DEFAULT NULL,
  `content_sha` char(64) CHARACTER SET ascii COLLATE ascii_general_ci DEFAULT NULL,
  `capture_box` json DEFAULT NULL,
  `observations` int unsigned NOT NULL,
  `canonical_id` bigint unsigned DEFAULT NULL,
  PRIMARY KEY (`hazard_id`),
  UNIQUE KEY `uq_event_report` (`detail_id`,`image_index`,`hazard_index`),
  KEY `idx_event_candidate` (`project_id`,`equipment_id`,`view_key`,`captured_at`),
  KEY `idx_event_group` (`canonical_id`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;

CREATE TABLE `inspection_config` (
  `id` bigint unsigned NOT NULL AUTO_INCREMENT COMMENT '配置编号',
  `config_name` varchar(120) NOT NULL COMMENT '抽检配置名称',
  `project_count` int unsigned NOT NULL COMMENT '随机抽取项目数',
  `device_count` int unsigned DEFAULT NULL COMMENT '每个项目设备数量上限，空表示全部',
  `exclude_recent_days` int unsigned DEFAULT '0' COMMENT '排除最近已发起抽检的天数',
  `enabled` tinyint(1) DEFAULT '1' COMMENT '是否启用',
  `created_at` datetime(3) DEFAULT CURRENT_TIMESTAMP(3) COMMENT '创建时间',
  PRIMARY KEY (`id`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci COMMENT='抽检配置';

CREATE TABLE `inspection_schedule` (
  `id` bigint unsigned NOT NULL AUTO_INCREMENT,
  `name` varchar(120) NOT NULL,
  `project_ids` json NOT NULL,
  `creator_id` bigint unsigned NOT NULL,
  `frequency` enum('once','daily') NOT NULL,
  `next_run_at` datetime(3) NOT NULL COMMENT 'UTC',
  `enabled` tinyint(1) NOT NULL DEFAULT '1',
  `last_run_at` datetime(3) DEFAULT NULL COMMENT 'UTC',
  `last_task_id` varchar(255) DEFAULT NULL,
  `last_error` varchar(500) DEFAULT NULL,
  `ai_model` varchar(64) DEFAULT NULL COMMENT '计划固定模型，空则跟随系统默认',
  PRIMARY KEY (`id`),
  KEY `ix_schedule_due` (`enabled`,`next_run_at`,`id`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;

CREATE TABLE `knowledge_retrieval` (
  `id` tinyint unsigned NOT NULL,
  `method` varchar(16) NOT NULL,
  `model` varchar(80) NOT NULL,
  `citation_model` varchar(80) DEFAULT NULL,
  `revision` int unsigned NOT NULL,
  `updated_by` bigint unsigned NOT NULL,
  `updated_at` datetime(3) NOT NULL DEFAULT CURRENT_TIMESTAMP(3) ON UPDATE CURRENT_TIMESTAMP(3),
  PRIMARY KEY (`id`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci COMMENT='知识库检索配置，整个平台共享';

CREATE TABLE `knowledge_upload` (
  `id` char(32) NOT NULL,
  `owner_id` bigint unsigned NOT NULL,
  `filename` varchar(255) NOT NULL,
  `extension` varchar(8) NOT NULL,
  `file_sha256` char(64) NOT NULL,
  `file_size` bigint unsigned NOT NULL,
  `received` bigint unsigned NOT NULL DEFAULT '0',
  `state` varchar(16) NOT NULL DEFAULT 'uploading',
  `first_page` int unsigned NOT NULL DEFAULT '1',
  `last_page` int unsigned DEFAULT NULL,
  `total_pages` int unsigned DEFAULT NULL,
  `processed` int unsigned NOT NULL DEFAULT '0',
  `error_message` varchar(300) DEFAULT NULL,
  `updated_at` datetime(3) NOT NULL DEFAULT CURRENT_TIMESTAMP(3) ON UPDATE CURRENT_TIMESTAMP(3),
  PRIMARY KEY (`id`),
  UNIQUE KEY `uq_knowledge_upload` (`owner_id`,`file_sha256`,`extension`),
  KEY `idx_knowledge_upload_state` (`state`,`updated_at`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci COMMENT='本机管理员的断点和解析任务';

CREATE TABLE `organization` (
  `id` bigint unsigned NOT NULL AUTO_INCREMENT COMMENT '单位编号',
  `name` varchar(255) NOT NULL COMMENT '单位名称',
  `org_type` varchar(40) NOT NULL COMMENT '单位类型',
  `credit_code` varchar(18) DEFAULT NULL COMMENT '统一社会信用代码',
  PRIMARY KEY (`id`),
  UNIQUE KEY `name` (`name`),
  UNIQUE KEY `uq_unit_credit` (`credit_code`),
  CONSTRAINT `ck_org_type` CHECK ((`org_type` in (_utf8mb4'住建局',_utf8mb4'建设单位',_utf8mb4'监理单位',_utf8mb4'施工企业')))
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci COMMENT='单位档案';

CREATE TABLE `sms_outbox` (
  `id` bigint unsigned NOT NULL AUTO_INCREMENT,
  `project_id` varchar(255) NOT NULL,
  `project_name` varchar(255) NOT NULL,
  `user_id` bigint unsigned NOT NULL,
  `event_type` varchar(16) NOT NULL,
  `object_id` bigint unsigned NOT NULL COMMENT '项目为0，其余为清单、工单或明细ID',
  `scope_id` bigint unsigned NOT NULL COMMENT '清单或工单ID，建档为0',
  `node` varchar(32) NOT NULL DEFAULT '',
  `round_no` int unsigned NOT NULL DEFAULT '0',
  `phone_hash` binary(32) DEFAULT NULL,
  `phone_mask` varchar(16) DEFAULT NULL,
  `state` varchar(16) NOT NULL DEFAULT 'pending',
  `reason` varchar(100) DEFAULT NULL,
  `item_count` int unsigned NOT NULL DEFAULT '1',
  `merged_into` bigint unsigned DEFAULT NULL,
  `out_id` char(32) CHARACTER SET ascii COLLATE ascii_bin DEFAULT NULL,
  `biz_id` varchar(128) CHARACTER SET ascii COLLATE ascii_bin DEFAULT NULL,
  `created_at` datetime(3) NOT NULL DEFAULT CURRENT_TIMESTAMP(3),
  `ready_at` datetime(3) NOT NULL,
  `submitted_at` datetime(3) DEFAULT NULL,
  `report_at` datetime(3) DEFAULT NULL,
  PRIMARY KEY (`id`),
  UNIQUE KEY `uq_sms_event` (`project_id`,`event_type`,`object_id`,`user_id`,`node`,`round_no`),
  UNIQUE KEY `uq_sms_out` (`out_id`),
  UNIQUE KEY `uq_sms_biz` (`biz_id`),
  KEY `ix_sms_pending` (`state`,`ready_at`,`id`),
  KEY `ix_sms_group` (`user_id`,`event_type`,`scope_id`,`node`,`state`),
  KEY `ix_sms_watch` (`state`,`submitted_at`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci COMMENT='短信发件箱与送达回执';

CREATE TABLE `sms_reply` (
  `id` bigint unsigned NOT NULL AUTO_INCREMENT,
  `sequence_id` varchar(128) CHARACTER SET ascii COLLATE ascii_bin NOT NULL,
  `phone_mask` varchar(16) NOT NULL,
  `phone_hash` binary(32) NOT NULL,
  `content` text NOT NULL,
  `sent_at` datetime NOT NULL,
  `received_at` datetime(3) NOT NULL DEFAULT CURRENT_TIMESTAMP(3),
  PRIMARY KEY (`id`),
  UNIQUE KEY `uq_sms_reply` (`sequence_id`,`phone_hash`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci COMMENT='上行短信，只留档，不驱动业务状态';

CREATE TABLE `task` (
  `id` int NOT NULL AUTO_INCREMENT COMMENT '主任务记录的自增主键',
  `task_id` varchar(255) DEFAULT NULL COMMENT '巡检任务唯一编号，用于发起巡检、查询进度和结果，关联 task_detail.task_id',
  `task_type` varchar(255) DEFAULT NULL COMMENT '任务类型，当前为 AI巡检',
  `project_id` varchar(255) DEFAULT NULL COMMENT '限定巡检范围的项目编号，为空时按设备编号跨项目查询',
  `equipment_id` varchar(255) DEFAULT NULL COMMENT '单台巡检的设备编号，多台巡检时为空，完整设备列表见 task_detail',
  `status` tinyint unsigned NOT NULL DEFAULT '0' COMMENT '任务状态，0 待发起，1 执行中（含排队），2 全部成功，3 部分成功，4 全部失败',
  `total_count` int unsigned NOT NULL DEFAULT '0' COMMENT '本次巡检的设备总数，按设备编号去重',
  `success_count` int unsigned NOT NULL DEFAULT '0' COMMENT '巡检成功的设备数，包含未发现隐患的设备',
  `fail_count` int unsigned NOT NULL DEFAULT '0' COMMENT '巡检失败的设备数，失败原因见 task_detail.error_message',
  `hazard_count` int unsigned NOT NULL DEFAULT '0' COMMENT '成功巡检设备已入库的隐患总条数，同一隐患出现在不同画面时分别计数',
  `created_at` datetime(3) NOT NULL DEFAULT CURRENT_TIMESTAMP(3) COMMENT '任务创建时间，由数据库自动记录',
  `start_time` datetime(3) DEFAULT NULL COMMENT '首次发起巡检的时间，尚未发起时为空',
  `end_time` datetime(3) DEFAULT NULL COMMENT '全部设备巡检结束的时间，含失败设备，任务未结束时为空',
  `updated_at` datetime(3) NOT NULL DEFAULT CURRENT_TIMESTAMP(3) ON UPDATE CURRENT_TIMESTAMP(3) COMMENT '主任务记录最后更新时间，数据变更时自动更新',
  `inspection_mode` varchar(16) NOT NULL DEFAULT 'equipment' COMMENT 'equipment指定设备，project指定项目，random随机抽检',
  `config_snapshot` json DEFAULT NULL COMMENT '创建时使用的抽检配置快照',
  `project_count` int unsigned NOT NULL DEFAULT '0' COMMENT '已确定归属的项目总数，历史任务未统计',
  `creator_id` bigint unsigned DEFAULT NULL COMMENT '发起创建的账号，旧接口可为空',
  `rectification_route` varchar(16) DEFAULT NULL COMMENT '整改流程：bureau、supervision、construction、platform',
  `inspection_started_by` bigint unsigned DEFAULT NULL COMMENT '实际发起巡检的账号',
  `deleted_at` datetime(3) DEFAULT NULL COMMENT '巡检批次删除时间',
  `deleted_by` bigint unsigned DEFAULT NULL COMMENT '删除账号',
  `ai_model` varchar(64) DEFAULT NULL COMMENT '发起时选定的百炼模型',
  PRIMARY KEY (`id`),
  UNIQUE KEY `uq_task_id` (`task_id`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;

CREATE TABLE `digital_conversation_action` (
  `action_id` varchar(36) NOT NULL,
  `owner_id` bigint unsigned NOT NULL,
  `org_id` bigint unsigned NOT NULL,
  `conversation_id` bigint unsigned NOT NULL,
  `kind` varchar(24) NOT NULL,
  `project_id` varchar(255) DEFAULT NULL,
  `payload_json` json NOT NULL,
  `status` enum('pending','executing','executed','cancelled','expired','unconfirmed') NOT NULL,
  `version` bigint unsigned NOT NULL DEFAULT '1',
  `source_version_json` json NOT NULL,
  `expires_at` datetime(3) NOT NULL,
  `task_id` varchar(255) DEFAULT NULL,
  `result_json` json DEFAULT NULL,
  `create_date` datetime(3) NOT NULL,
  `updated_at` datetime(3) NOT NULL,
  PRIMARY KEY (`action_id`),
  KEY `ix_de_conv_action_conv` (`conversation_id`,`status`,`action_id`),
  KEY `ix_de_conv_action_owner` (`owner_id`,`org_id`,`action_id`,`status`),
  CONSTRAINT `fk_de_conv_action` FOREIGN KEY (`conversation_id`) REFERENCES `digital_conversation` (`id`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci COMMENT='数字员工待执行操作，确认、取消和执行均以操作身份去重';

CREATE TABLE `digital_conversation_message` (
  `id` bigint unsigned NOT NULL AUTO_INCREMENT,
  `conversation_id` bigint unsigned NOT NULL,
  `sequence` bigint unsigned NOT NULL,
  `role` enum('user','assistant','system') NOT NULL,
  `emp_code` char(5) DEFAULT NULL,
  `content` mediumtext NOT NULL,
  `payload_json` json NOT NULL,
  `payload_schema_version` int unsigned NOT NULL DEFAULT '1',
  `source_refs_json` json NOT NULL,
  `request_id` varchar(64) NOT NULL,
  `run_id` bigint unsigned DEFAULT NULL,
  `task_id` varchar(255) DEFAULT NULL,
  `create_date` datetime(3) NOT NULL,
  PRIMARY KEY (`id`),
  UNIQUE KEY `uq_de_conv_sequence` (`conversation_id`,`sequence`),
  KEY `ix_de_conv_message_request` (`conversation_id`,`request_id`,`sequence`),
  KEY `ix_de_conv_message_date` (`conversation_id`,`create_date`,`sequence`),
  CONSTRAINT `fk_de_conv_message` FOREIGN KEY (`conversation_id`) REFERENCES `digital_conversation` (`id`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci COMMENT='数字员工会话消息，保留历史正文和来源关系';

CREATE TABLE `digital_conversation_request` (
  `id` bigint unsigned NOT NULL AUTO_INCREMENT,
  `owner_id` bigint unsigned NOT NULL,
  `org_id` bigint unsigned NOT NULL,
  `request_id` varchar(64) NOT NULL,
  `conversation_id` bigint unsigned NOT NULL,
  `request_fingerprint` char(64) NOT NULL,
  `kind` varchar(24) NOT NULL,
  `payload_json` json NOT NULL,
  `status` enum('received','processing','completed','failed','reconciling','unconfirmed','cancelled') NOT NULL,
  `retry_of` varchar(64) DEFAULT NULL,
  `attempt` int unsigned NOT NULL DEFAULT '0',
  `lease_until` datetime(3) DEFAULT NULL,
  `action_id` varchar(36) DEFAULT NULL,
  `action_version` bigint unsigned DEFAULT NULL,
  `run_id` bigint unsigned DEFAULT NULL,
  `task_id` varchar(255) DEFAULT NULL,
  `error_code` varchar(64) DEFAULT NULL,
  `error_message` varchar(500) DEFAULT NULL,
  `create_date` datetime(3) NOT NULL,
  `updated_at` datetime(3) NOT NULL,
  PRIMARY KEY (`id`),
  UNIQUE KEY `uq_de_conv_request` (`owner_id`,`org_id`,`request_id`),
  KEY `ix_de_conv_request_conv` (`conversation_id`,`status`,`id`),
  KEY `ix_de_conv_request_action` (`owner_id`,`org_id`,`action_id`,`status`),
  KEY `ix_de_conv_request_lease` (`status`,`lease_until`),
  CONSTRAINT `fk_de_conv_request` FOREIGN KEY (`conversation_id`) REFERENCES `digital_conversation` (`id`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci COMMENT='数字员工发送请求，同一请求的用户消息和回复共享标识';

CREATE TABLE `digital_run` (
  `id` bigint unsigned NOT NULL AUTO_INCREMENT,
  `owner_id` bigint unsigned NOT NULL,
  `org_id` bigint unsigned NOT NULL,
  `emp_code` char(5) NOT NULL,
  `role_name` varchar(32) NOT NULL,
  `level` enum('L0','L1') NOT NULL,
  `trigger_type` enum('manual') NOT NULL DEFAULT 'manual',
  `io_key` binary(32) NOT NULL,
  `input_json` json NOT NULL,
  `steps_json` json NOT NULL,
  `scope_json` json NOT NULL,
  `output_json` json NOT NULL,
  `output_type` enum('text','pending_confirm') NOT NULL,
  `tokens` int unsigned NOT NULL DEFAULT '0',
  `cost` decimal(12,6) NOT NULL DEFAULT '0.000000',
  `duration_ms` int unsigned NOT NULL,
  `human_action` enum('accepted','modified','rejected') DEFAULT NULL,
  `human_by` bigint unsigned DEFAULT NULL,
  `human_text` mediumtext,
  `handled_at` datetime(3) DEFAULT NULL,
  `manual_seconds` int unsigned DEFAULT NULL,
  `review_seconds` int unsigned DEFAULT NULL,
  `create_date` datetime(3) NOT NULL DEFAULT CURRENT_TIMESTAMP(3),
  PRIMARY KEY (`id`),
  UNIQUE KEY `uq_de_once` (`owner_id`,`org_id`,`emp_code`,`io_key`),
  KEY `ix_de_actor` (`owner_id`,`org_id`,`id`),
  KEY `ix_de_role` (`owner_id`,`org_id`,`emp_code`,`create_date`),
  CONSTRAINT `fk_de_roster` FOREIGN KEY (`owner_id`, `org_id`, `emp_code`) REFERENCES `digital_employee` (`owner_id`, `org_id`, `code`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci COMMENT='数字员工运行记录，原始建议和人工处理分开保存';

CREATE TABLE `knowledge_upload_chunk` (
  `upload_id` char(32) NOT NULL,
  `offset_bytes` bigint unsigned NOT NULL,
  `data` mediumblob NOT NULL,
  PRIMARY KEY (`upload_id`,`offset_bytes`),
  CONSTRAINT `knowledge_upload_chunk_ibfk_1` FOREIGN KEY (`upload_id`) REFERENCES `knowledge_upload` (`id`) ON DELETE CASCADE
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci COMMENT='待导入原件分片，完成导入或过期时随任务移除';

CREATE TABLE `knowledge_upload_page` (
  `upload_id` char(32) NOT NULL,
  `page_number` int unsigned NOT NULL,
  `content` mediumtext NOT NULL,
  `ocr` tinyint(1) NOT NULL DEFAULT '0',
  PRIMARY KEY (`upload_id`,`page_number`),
  CONSTRAINT `knowledge_upload_page_ibfk_1` FOREIGN KEY (`upload_id`) REFERENCES `knowledge_upload` (`id`) ON DELETE CASCADE
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci COMMENT='整本解析的分页进度与预览缓存';

CREATE TABLE `project_sms_code` (
  `out_id` char(32) CHARACTER SET ascii COLLATE ascii_bin NOT NULL,
  `actor_id` bigint unsigned NOT NULL,
  `phone_hash` binary(32) NOT NULL,
  `scope_hash` binary(32) NOT NULL,
  `code_digest` binary(32) DEFAULT NULL,
  `attempts` tinyint unsigned NOT NULL DEFAULT '0',
  `created_at` datetime(3) NOT NULL DEFAULT CURRENT_TIMESTAMP(3),
  `expires_at` datetime(3) NOT NULL,
  `used_at` datetime(3) DEFAULT NULL,
  PRIMARY KEY (`out_id`),
  KEY `ix_project_sms_actor` (`actor_id`,`created_at`),
  KEY `ix_project_sms_number` (`phone_hash`,`created_at`),
  KEY `ix_project_sms_scope` (`scope_hash`,`expires_at`),
  CONSTRAINT `project_sms_code_ibfk_1` FOREIGN KEY (`out_id`) REFERENCES `sms_outbox` (`out_id`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci COMMENT='项目建档参建方手机号核验';

CREATE TABLE `task_detail` (
  `id` bigint unsigned NOT NULL AUTO_INCREMENT,
  `task_id` varchar(255) NOT NULL,
  `equipment_id` varchar(255) NOT NULL,
  `status` tinyint unsigned NOT NULL DEFAULT '0' COMMENT '0等待 1执行 2成功 3失败',
  `attempts` int unsigned NOT NULL DEFAULT '0' COMMENT '领取次数，用于阻止旧执行者重复写入',
  `hazard_count` int unsigned NOT NULL DEFAULT '0',
  `result` json DEFAULT NULL COMMENT '设备完整报告，含抽帧路径和复核说明',
  `error_message` text,
  `created_at` datetime(3) NOT NULL DEFAULT CURRENT_TIMESTAMP(3),
  `start_time` datetime(3) DEFAULT NULL,
  `end_time` datetime(3) DEFAULT NULL,
  `inspection_id` char(32) DEFAULT NULL COMMENT '项目巡检编号',
  `project_id` varchar(255) DEFAULT NULL COMMENT '创建设备任务时的项目编号',
  `media_snapshot` json DEFAULT NULL COMMENT '创建设备任务时的媒体路径列表',
  `analyzed_count` int unsigned NOT NULL DEFAULT '0' COMMENT '成功分析的画面数',
  PRIMARY KEY (`id`),
  UNIQUE KEY `uq_inspection_device` (`task_id`,`project_id`,`equipment_id`),
  KEY `idx_detail_queue` (`status`,`id`),
  KEY `idx_detail_inspection` (`inspection_id`),
  CONSTRAINT `fk_detail_task` FOREIGN KEY (`task_id`) REFERENCES `task` (`task_id`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;

CREATE TABLE `workflow_user` (
  `id` bigint unsigned NOT NULL AUTO_INCREMENT COMMENT '账号编号',
  `username` varchar(255) NOT NULL COMMENT '登录账号',
  `real_name` varchar(100) NOT NULL COMMENT '姓名',
  `org_id` bigint unsigned DEFAULT NULL COMMENT '所属单位，平台管理员为空',
  `parent_user_id` bigint unsigned DEFAULT NULL COMMENT '二级账号关联的一级账号',
  `account_level` tinyint NOT NULL COMMENT '0平台管理员 1单位管理员 2业务人员',
  `token_hash` char(64) NOT NULL COMMENT '个人访问令牌摘要',
  `enabled` tinyint(1) DEFAULT '1' COMMENT '账号有效状态',
  `created_at` datetime(3) DEFAULT CURRENT_TIMESTAMP(3) COMMENT '创建时间',
  `phone` varchar(255) DEFAULT NULL COMMENT '联系电话',
  `password_hash` varchar(255) DEFAULT NULL COMMENT '加盐密码摘要，空值表示仅令牌登录',
  `login_date` date DEFAULT NULL COMMENT '最近成功登录日期',
  `activation_hash` char(64) DEFAULT NULL COMMENT '一次性激活码摘要',
  `activation_expires` datetime DEFAULT NULL COMMENT '激活码截止时间',
  `session_hash` char(64) DEFAULT NULL COMMENT '密码登录的会话令牌摘要',
  `session_expires` datetime DEFAULT NULL COMMENT '密码会话到期时间',
  `owner_org_id` bigint unsigned GENERATED ALWAYS AS (if((`account_level` = 1),`org_id`,NULL)) VIRTUAL,
  PRIMARY KEY (`id`),
  UNIQUE KEY `username` (`username`),
  UNIQUE KEY `token_hash` (`token_hash`),
  UNIQUE KEY `session_hash` (`session_hash`),
  UNIQUE KEY `uq_unit_owner` (`owner_org_id`),
  KEY `org_id` (`org_id`),
  KEY `parent_user_id` (`parent_user_id`),
  CONSTRAINT `workflow_user_ibfk_1` FOREIGN KEY (`org_id`) REFERENCES `organization` (`id`),
  CONSTRAINT `workflow_user_ibfk_2` FOREIGN KEY (`parent_user_id`) REFERENCES `workflow_user` (`id`),
  CONSTRAINT `ck_unit_owner` CHECK (((`account_level` <> 1) or ((`org_id` is not null) and (`parent_user_id` is null))))
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci COMMENT='业务账号';

CREATE TABLE `digital_inbox` (
  `run_id` bigint unsigned NOT NULL,
  `owner_id` bigint unsigned NOT NULL,
  `org_id` bigint unsigned NOT NULL,
  `emp_code` char(5) NOT NULL,
  `handled_at` datetime(3) DEFAULT NULL,
  `create_date` datetime(3) NOT NULL DEFAULT CURRENT_TIMESTAMP(3),
  PRIMARY KEY (`run_id`),
  KEY `ix_de_pending` (`owner_id`,`org_id`,`handled_at`,`run_id`),
  CONSTRAINT `fk_de_run` FOREIGN KEY (`run_id`) REFERENCES `digital_run` (`id`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci COMMENT='数字员工建议待确认，人工处理记录见运行台账';

CREATE TABLE `digital_run_feedback` (
  `id` bigint unsigned NOT NULL AUTO_INCREMENT,
  `run_id` bigint unsigned NOT NULL,
  `owner_id` bigint unsigned NOT NULL,
  `org_id` bigint unsigned NOT NULL,
  `feedback_type` enum('helpful','irrelevant','incomplete','incorrect') NOT NULL,
  `comment` varchar(500) DEFAULT NULL,
  `create_date` datetime(3) NOT NULL DEFAULT CURRENT_TIMESTAMP(3),
  `updated_at` datetime(3) NOT NULL DEFAULT CURRENT_TIMESTAMP(3) ON UPDATE CURRENT_TIMESTAMP(3),
  PRIMARY KEY (`id`),
  UNIQUE KEY `uq_de_run_feedback` (`owner_id`,`org_id`,`run_id`),
  KEY `ix_de_feedback_run` (`run_id`),
  CONSTRAINT `fk_de_feedback_run` FOREIGN KEY (`run_id`) REFERENCES `digital_run` (`id`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci COMMENT='数字员工结果相关性反馈，不改变业务状态';

CREATE TABLE `notification` (
  `id` bigint unsigned NOT NULL AUTO_INCREMENT COMMENT '通知流水号',
  `user_id` bigint unsigned NOT NULL COMMENT '接收用户',
  `project_id` varchar(255) NOT NULL COMMENT '所属项目',
  `event_type` varchar(32) NOT NULL COMMENT 'list清单 order派单 review审核 rejected退回 done销项',
  `object_id` bigint unsigned NOT NULL COMMENT '清单、整改任务或明细编号',
  `message` varchar(500) NOT NULL COMMENT '通知内容',
  `created_at` datetime(3) DEFAULT CURRENT_TIMESTAMP(3) COMMENT '发送时间',
  `read_at` datetime(3) DEFAULT NULL COMMENT '已读时间',
  PRIMARY KEY (`id`),
  KEY `ix_inbox` (`user_id`,`id`),
  CONSTRAINT `notification_ibfk_1` FOREIGN KEY (`user_id`) REFERENCES `workflow_user` (`id`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci COMMENT='系统内消息';

CREATE TABLE `project` (
  `project_id` varchar(255) NOT NULL COMMENT '项目编号',
  `project_name` varchar(255) NOT NULL COMMENT '项目名称，初始使用项目编号',
  `project_address` varchar(500) DEFAULT NULL COMMENT '项目地址',
  `project_type` varchar(100) DEFAULT NULL COMMENT '项目类型',
  `process_status` varchar(100) DEFAULT NULL COMMENT '施工阶段',
  `project_status` varchar(40) NOT NULL DEFAULT '在建' COMMENT '项目状态，在建、停工或竣工',
  `construction_permit` varchar(255) DEFAULT NULL COMMENT '施工许可证编号',
  `is_az` tinyint(1) DEFAULT NULL COMMENT '安责险状态，空为未登记',
  `start_date` date DEFAULT NULL COMMENT '开工日期',
  `end_date` date DEFAULT NULL COMMENT '计划竣工日期',
  `is_eav` tinyint(1) NOT NULL DEFAULT '1' COMMENT '是否需要项目经理审核',
  `inspection_enabled` tinyint(1) NOT NULL DEFAULT '1' COMMENT '是否允许随机抽检',
  `created_at` datetime(3) DEFAULT CURRENT_TIMESTAMP(3) COMMENT '创建时间',
  `created_by` bigint unsigned DEFAULT NULL,
  `city` varchar(100) DEFAULT NULL COMMENT '项目所属市',
  `district` varchar(100) DEFAULT NULL COMMENT '项目所属区',
  PRIMARY KEY (`project_id`),
  UNIQUE KEY `uq_project_permit` (`construction_permit`),
  KEY `fk_project_creator` (`created_by`),
  CONSTRAINT `fk_project_creator` FOREIGN KEY (`created_by`) REFERENCES `workflow_user` (`id`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci COMMENT='项目档案';

CREATE TABLE `registration_request` (
  `id` bigint unsigned NOT NULL AUTO_INCREMENT,
  `username` varchar(255) NOT NULL,
  `real_name` varchar(50) NOT NULL,
  `phone` varchar(255) NOT NULL,
  `password_hash` varchar(255) DEFAULT NULL COMMENT '申请结束后清除',
  `org_name` varchar(255) NOT NULL,
  `org_type` varchar(40) NOT NULL,
  `account_level` tinyint NOT NULL,
  `status` enum('pending','approved','rejected') NOT NULL DEFAULT 'pending',
  `pending_username` varchar(255) GENERATED ALWAYS AS (if((`status` = _utf8mb4'pending'),`username`,NULL)) STORED,
  `created_at` datetime(3) NOT NULL DEFAULT CURRENT_TIMESTAMP(3),
  `reviewed_at` datetime(3) DEFAULT NULL,
  `reviewer_id` bigint unsigned DEFAULT NULL,
  `pending_org_name` varchar(255) GENERATED ALWAYS AS (if((`status` = _utf8mb4'pending'),`org_name`,NULL)) VIRTUAL,
  `credit_code` varchar(18) DEFAULT NULL COMMENT '申请单位统一社会信用代码',
  `pending_credit_code` varchar(18) GENERATED ALWAYS AS (if((`status` = _utf8mb4'pending'),`credit_code`,NULL)) VIRTUAL,
  PRIMARY KEY (`id`),
  UNIQUE KEY `pending_username` (`pending_username`),
  UNIQUE KEY `uq_pending_org` (`pending_org_name`),
  UNIQUE KEY `uq_pending_credit` (`pending_credit_code`),
  KEY `reviewer_id` (`reviewer_id`),
  KEY `ix_requests` (`status`,`org_name`,`org_type`),
  CONSTRAINT `registration_request_ibfk_1` FOREIGN KEY (`reviewer_id`) REFERENCES `workflow_user` (`id`),
  CONSTRAINT `ck_pending_credit` CHECK (((`status` <> _utf8mb4'pending') or ((`credit_code` is not null) and (char_length(`credit_code`) = 18)))),
  CONSTRAINT `ck_pending_owner` CHECK (((`status` <> _utf8mb4'pending') or (`account_level` = 1))),
  CONSTRAINT `ck_registration_org_type` CHECK ((`org_type` in (_utf8mb4'住建局',_utf8mb4'建设单位',_utf8mb4'监理单位',_utf8mb4'施工企业'))),
  CONSTRAINT `registration_request_chk_1` CHECK ((`account_level` in (1,2)))
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci COMMENT='单位人员注册审批';

CREATE TABLE `inspection_task` (
  `inspection_id` char(32) NOT NULL COMMENT '项目巡检编号',
  `task_id` varchar(255) NOT NULL COMMENT '巡检批次编号',
  `project_id` varchar(255) NOT NULL COMMENT '项目编号',
  `project_name` varchar(255) NOT NULL COMMENT '创建时项目名',
  `status` tinyint unsigned DEFAULT '0' COMMENT '0待发起 1执行中 2全部成功 3部分成功 4全部失败',
  `total_count` int unsigned NOT NULL COMMENT '设备数',
  `success_count` int unsigned DEFAULT '0' COMMENT '成功设备数',
  `fail_count` int unsigned DEFAULT '0' COMMENT '失败设备数',
  `hazard_count` int unsigned DEFAULT '0' COMMENT '隐患数',
  `processed_images` int unsigned DEFAULT '0' COMMENT '成功分析图片和视频帧总数',
  `created_at` datetime(3) DEFAULT CURRENT_TIMESTAMP(3) COMMENT '创建时间',
  `start_time` datetime(3) DEFAULT NULL COMMENT '发起时间',
  `end_time` datetime(3) DEFAULT NULL COMMENT '项目巡检结束时间',
  PRIMARY KEY (`inspection_id`),
  UNIQUE KEY `uq_batch_project` (`task_id`,`project_id`),
  KEY `ix_recent` (`project_id`,`start_time`),
  CONSTRAINT `inspection_task_ibfk_1` FOREIGN KEY (`task_id`) REFERENCES `task` (`task_id`),
  CONSTRAINT `inspection_task_ibfk_2` FOREIGN KEY (`project_id`) REFERENCES `project` (`project_id`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci COMMENT='项目巡检任务';

CREATE TABLE `knowledge_document` (
  `id` bigint unsigned NOT NULL AUTO_INCREMENT,
  `kind` varchar(24) NOT NULL,
  `title` varchar(255) NOT NULL,
  `standard_code` varchar(120) NOT NULL,
  `version` varchar(80) NOT NULL,
  `source_url` varchar(1000) NOT NULL,
  `source_sha256` char(64) NOT NULL,
  `source_text` mediumtext NOT NULL,
  `effective_from` date NOT NULL,
  `effective_to` date DEFAULT NULL,
  `site_types` json NOT NULL,
  `project_id` varchar(255) DEFAULT NULL,
  `org_id` bigint unsigned DEFAULT NULL,
  `city` varchar(100) DEFAULT NULL,
  `district` varchar(100) DEFAULT NULL,
  `verified` tinyint(1) NOT NULL DEFAULT '0',
  `enabled` tinyint(1) NOT NULL DEFAULT '1',
  `import_sha256` char(64) NOT NULL,
  `created_by` bigint unsigned NOT NULL,
  `updated_by` bigint unsigned DEFAULT NULL,
  `created_at` datetime(3) NOT NULL DEFAULT CURRENT_TIMESTAMP(3),
  `updated_at` datetime(3) NOT NULL DEFAULT CURRENT_TIMESTAMP(3) ON UPDATE CURRENT_TIMESTAMP(3),
  `verified_by` bigint unsigned DEFAULT NULL,
  `verified_at` datetime(3) DEFAULT NULL,
  `case_feedback_id` bigint unsigned DEFAULT NULL,
  PRIMARY KEY (`id`),
  UNIQUE KEY `import_sha256` (`import_sha256`),
  UNIQUE KEY `case_feedback_id` (`case_feedback_id`),
  KEY `idx_knowledge_scope` (`project_id`,`enabled`,`verified`),
  CONSTRAINT `knowledge_document_ibfk_1` FOREIGN KEY (`project_id`) REFERENCES `project` (`project_id`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci COMMENT='规范与案例来源原文、版本及适用边界';

CREATE TABLE `project_member` (
  `project_id` varchar(255) NOT NULL COMMENT '项目编号',
  `user_id` bigint unsigned NOT NULL COMMENT '人员账号编号',
  `role_code` varchar(32) NOT NULL COMMENT 'manager项目经理 safety安全员 dispatcher派单人 worker整改人 contractor施工单位 supervisor监理',
  `receive_notice` tinyint(1) NOT NULL DEFAULT '1' COMMENT '是否接收项目清单通知',
  `enabled` tinyint(1) NOT NULL DEFAULT '1' COMMENT '项目授权是否有效',
  PRIMARY KEY (`project_id`,`user_id`,`role_code`),
  KEY `user_id` (`user_id`),
  CONSTRAINT `project_member_ibfk_1` FOREIGN KEY (`project_id`) REFERENCES `project` (`project_id`),
  CONSTRAINT `project_member_ibfk_2` FOREIGN KEY (`user_id`) REFERENCES `workflow_user` (`id`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci COMMENT='项目人员与岗位授权';

CREATE TABLE `project_note` (
  `id` bigint unsigned NOT NULL AUTO_INCREMENT,
  `project_id` varchar(255) NOT NULL,
  `user_id` bigint unsigned NOT NULL,
  `kind` enum('logs','opinions') NOT NULL,
  `content` text NOT NULL,
  `created_at` datetime(3) NOT NULL DEFAULT CURRENT_TIMESTAMP(3),
  PRIMARY KEY (`id`),
  KEY `ix_project_note_project` (`project_id`,`kind`,`id`),
  KEY `user_id` (`user_id`),
  CONSTRAINT `project_note_ibfk_1` FOREIGN KEY (`project_id`) REFERENCES `project` (`project_id`),
  CONSTRAINT `project_note_ibfk_2` FOREIGN KEY (`user_id`) REFERENCES `workflow_user` (`id`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci COMMENT='监理巡查日志与核查意见';

CREATE TABLE `project_party` (
  `project_id` varchar(255) NOT NULL,
  `org_type` varchar(40) NOT NULL,
  `org_id` bigint unsigned NOT NULL,
  PRIMARY KEY (`project_id`,`org_type`),
  UNIQUE KEY `uq_project_party_org` (`project_id`,`org_id`),
  KEY `ix_party_org` (`org_id`,`project_id`),
  CONSTRAINT `project_party_ibfk_1` FOREIGN KEY (`project_id`) REFERENCES `project` (`project_id`) ON DELETE CASCADE,
  CONSTRAINT `project_party_ibfk_2` FOREIGN KEY (`org_id`) REFERENCES `organization` (`id`),
  CONSTRAINT `project_party_chk_1` CHECK ((`org_type` in (_utf8mb4'建设单位',_utf8mb4'施工企业',_utf8mb4'监理单位')))
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci COMMENT='施工许可证登记的建设、施工、监理三方';

CREATE TABLE `project_permit_file` (
  `project_id` varchar(255) NOT NULL,
  `file_name` varchar(255) NOT NULL,
  `media_type` varchar(40) NOT NULL,
  `file_hash` binary(32) NOT NULL,
  `content` mediumblob NOT NULL,
  PRIMARY KEY (`project_id`),
  UNIQUE KEY `uq_project_permit_file` (`file_hash`),
  CONSTRAINT `project_permit_file_ibfk_1` FOREIGN KEY (`project_id`) REFERENCES `project` (`project_id`) ON DELETE CASCADE
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci COMMENT='施工许可证原件';

CREATE TABLE `knowledge_clause` (
  `id` bigint unsigned NOT NULL AUTO_INCREMENT,
  `document_id` bigint unsigned NOT NULL,
  `article` varchar(120) NOT NULL,
  `original_text` text NOT NULL,
  `locator` varchar(160) NOT NULL,
  `hazard_codes` json NOT NULL,
  `verify` text NOT NULL,
  PRIMARY KEY (`id`),
  UNIQUE KEY `uq_knowledge_clause` (`document_id`,`article`,`locator`),
  CONSTRAINT `knowledge_clause_ibfk_1` FOREIGN KEY (`document_id`) REFERENCES `knowledge_document` (`id`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci COMMENT='按条号切片的标准、检查项与整改案例';

CREATE TABLE `rectification_list` (
  `id` bigint unsigned NOT NULL AUTO_INCREMENT COMMENT '清单编号',
  `inspection_id` char(32) NOT NULL COMMENT '一个项目巡检只生成一份清单',
  `project_id` varchar(255) NOT NULL COMMENT '所属项目',
  `created_at` datetime(3) DEFAULT CURRENT_TIMESTAMP(3) COMMENT '生成时间',
  `deleted_at` datetime(3) DEFAULT NULL COMMENT '流程删除时间',
  `deleted_by` bigint unsigned DEFAULT NULL COMMENT '执行流程删除的账号',
  PRIMARY KEY (`id`),
  UNIQUE KEY `inspection_id` (`inspection_id`),
  CONSTRAINT `rectification_list_ibfk_1` FOREIGN KEY (`inspection_id`) REFERENCES `inspection_task` (`inspection_id`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci COMMENT='项目隐患清单';

CREATE TABLE `knowledge_vector` (
  `clause_id` bigint unsigned NOT NULL,
  `model` varchar(80) NOT NULL,
  `fingerprint` char(64) NOT NULL,
  `embedding` blob NOT NULL,
  PRIMARY KEY (`clause_id`,`model`),
  CONSTRAINT `knowledge_vector_ibfk_1` FOREIGN KEY (`clause_id`) REFERENCES `knowledge_clause` (`id`) ON DELETE CASCADE
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci COMMENT='本机模型向量缓存，按条款、模型名称和内容指纹隔离';

CREATE TABLE `rectification` (
  `id` bigint unsigned NOT NULL AUTO_INCREMENT COMMENT '整改任务编号',
  `list_id` bigint unsigned NOT NULL COMMENT '来源清单',
  `project_id` varchar(255) NOT NULL COMMENT '项目编号',
  `creator_id` bigint unsigned NOT NULL COMMENT '派单人',
  `responsible_id` bigint unsigned NOT NULL COMMENT '整改负责人',
  `requirement` varchar(1000) NOT NULL COMMENT '整改要求',
  `deadline` datetime(3) DEFAULT NULL COMMENT '整改截止时间，上海时间',
  `stages` json NOT NULL COMMENT '派单时确定的审核顺序',
  `created_at` datetime(3) DEFAULT CURRENT_TIMESTAMP(3) COMMENT '派单时间',
  `completed_at` datetime(3) DEFAULT NULL COMMENT '最后一条整改销项时间',
  PRIMARY KEY (`id`),
  KEY `list_id` (`list_id`),
  KEY `creator_id` (`creator_id`),
  KEY `responsible_id` (`responsible_id`),
  CONSTRAINT `rectification_ibfk_1` FOREIGN KEY (`list_id`) REFERENCES `rectification_list` (`id`),
  CONSTRAINT `rectification_ibfk_2` FOREIGN KEY (`creator_id`) REFERENCES `workflow_user` (`id`),
  CONSTRAINT `rectification_ibfk_3` FOREIGN KEY (`responsible_id`) REFERENCES `workflow_user` (`id`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci COMMENT='整改派单';

CREATE TABLE `rectification_list_item` (
  `id` bigint unsigned NOT NULL AUTO_INCREMENT COMMENT '清单条目编号',
  `list_id` bigint unsigned NOT NULL COMMENT '清单编号',
  `hazard_id` bigint unsigned NOT NULL COMMENT '原始隐患主键',
  `duplicate_of` bigint unsigned DEFAULT NULL COMMENT '经人工确认合并到的同清单条目',
  `confirmed_by` bigint unsigned DEFAULT NULL COMMENT '合并操作人',
  `merge_reason` varchar(500) DEFAULT NULL COMMENT '重复隐患确认理由',
  `confirmed_at` datetime(3) DEFAULT NULL COMMENT '确认时间',
  PRIMARY KEY (`id`),
  UNIQUE KEY `hazard_id` (`hazard_id`),
  KEY `list_id` (`list_id`),
  CONSTRAINT `rectification_list_item_ibfk_1` FOREIGN KEY (`list_id`) REFERENCES `rectification_list` (`id`),
  CONSTRAINT `rectification_list_item_ibfk_2` FOREIGN KEY (`hazard_id`) REFERENCES `ai_hazard` (`id`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci COMMENT='清单与隐患对应关系';

CREATE TABLE `rectification_detail` (
  `id` bigint unsigned NOT NULL AUTO_INCREMENT COMMENT '整改明细编号',
  `rectification_id` bigint unsigned NOT NULL COMMENT '整改任务',
  `item_id` bigint unsigned NOT NULL COMMENT '清单条目，避免重复派发',
  `current_node` varchar(32) NOT NULL DEFAULT 'worker' COMMENT 'worker待整改、recheck待复核、审核角色、rejected退回、done销项',
  `round_no` int unsigned NOT NULL DEFAULT '0' COMMENT '提交轮次',
  `completed_at` datetime(3) DEFAULT NULL COMMENT '销项时间',
  PRIMARY KEY (`id`),
  UNIQUE KEY `item_id` (`item_id`),
  KEY `rectification_id` (`rectification_id`),
  CONSTRAINT `rectification_detail_ibfk_1` FOREIGN KEY (`rectification_id`) REFERENCES `rectification` (`id`),
  CONSTRAINT `rectification_detail_ibfk_2` FOREIGN KEY (`item_id`) REFERENCES `rectification_list_item` (`id`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci COMMENT='逐条整改状态';

CREATE TABLE `rectification_feedback` (
  `id` bigint unsigned NOT NULL AUTO_INCREMENT COMMENT '反馈编号',
  `detail_id` bigint unsigned NOT NULL COMMENT '整改明细',
  `round_no` int unsigned NOT NULL COMMENT '反馈版本',
  `submitter_id` bigint unsigned NOT NULL COMMENT '提交者',
  `description` varchar(1500) NOT NULL COMMENT '整改说明',
  `after_image` text NOT NULL COMMENT '整改现场照片',
  `camera_image` text COMMENT '原设备更新后的快照或人工补充的抓拍',
  `camera_source` varchar(20) DEFAULT NULL COMMENT 'device来自设备更新，manual人工提供，空为缺少抓拍',
  `created_at` datetime(3) DEFAULT CURRENT_TIMESTAMP(3) COMMENT '提交时间',
  `recheck_model` varchar(64) DEFAULT NULL COMMENT '本轮选定的复核模型',
  PRIMARY KEY (`id`),
  UNIQUE KEY `detail_id` (`detail_id`,`round_no`),
  CONSTRAINT `rectification_feedback_ibfk_1` FOREIGN KEY (`detail_id`) REFERENCES `rectification_detail` (`id`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci COMMENT='历次整改反馈';

CREATE TABLE `ai_recheck` (
  `feedback_id` bigint unsigned NOT NULL COMMENT '反馈编号，每轮一次结论',
  `result` varchar(20) NOT NULL COMMENT 'pass通过 fail未通过 uncertain无法判断',
  `reason` text NOT NULL COMMENT '判断理由',
  `verification` json DEFAULT NULL COMMENT '本轮照片哈希、配准、差异、置信度和证据框；历史记录为空',
  `created_at` datetime(3) DEFAULT CURRENT_TIMESTAMP(3) COMMENT '复核时间',
  PRIMARY KEY (`feedback_id`),
  CONSTRAINT `ai_recheck_ibfk_1` FOREIGN KEY (`feedback_id`) REFERENCES `rectification_feedback` (`id`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci COMMENT='AI复核记录';

CREATE TABLE `approval_record` (
  `id` bigint unsigned NOT NULL AUTO_INCREMENT COMMENT '审核流水号',
  `feedback_id` bigint unsigned NOT NULL COMMENT '反馈版本',
  `node_code` varchar(32) NOT NULL COMMENT '审核岗位',
  `approver_id` bigint unsigned NOT NULL COMMENT '审核账号',
  `approved` tinyint(1) NOT NULL COMMENT '是否通过',
  `opinion` varchar(1000) NOT NULL COMMENT '审核意见',
  `created_at` datetime(3) DEFAULT CURRENT_TIMESTAMP(3) COMMENT '审核时间',
  PRIMARY KEY (`id`),
  UNIQUE KEY `feedback_id` (`feedback_id`,`node_code`),
  CONSTRAINT `approval_record_ibfk_1` FOREIGN KEY (`feedback_id`) REFERENCES `rectification_feedback` (`id`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci COMMENT='逐轮审核历史';
