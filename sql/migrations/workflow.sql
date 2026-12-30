-- 使用 inspection_tasks.sql 升级后的 MySQL 8 数据库，一次性迁移。保留旧任务与隐患。
CREATE TABLE project (
 project_id VARCHAR(255) PRIMARY KEY COMMENT '项目编号',
 project_name VARCHAR(255) NOT NULL COMMENT '项目名称，初始使用项目编号',
 project_address VARCHAR(500) COMMENT '项目地址',
 project_type VARCHAR(100) COMMENT '项目类型',
 process_status VARCHAR(100) COMMENT '施工阶段',
 project_status VARCHAR(40) NOT NULL DEFAULT '在建' COMMENT '项目状态，在建、停工或竣工',
 construction_permit VARCHAR(255) COMMENT '施工许可证编号',
 is_az BOOLEAN COMMENT '安责险状态，空为未登记',
 start_date DATE COMMENT '开工日期',
 end_date DATE COMMENT '计划竣工日期',
 is_eav BOOLEAN NOT NULL DEFAULT TRUE COMMENT '是否需要项目经理审核',
 inspection_enabled BOOLEAN NOT NULL DEFAULT TRUE COMMENT '是否允许随机抽检',
 created_at DATETIME(3) DEFAULT CURRENT_TIMESTAMP(3) COMMENT '创建时间'
) COMMENT='项目档案';
INSERT INTO project(project_id,project_name)
 SELECT DISTINCT project_id,project_id FROM equipment WHERE TRIM(project_id)<>'';

CREATE TABLE inspection_config (
 id BIGINT UNSIGNED AUTO_INCREMENT PRIMARY KEY COMMENT '配置编号',
 config_name VARCHAR(120) NOT NULL COMMENT '抽检配置名称',
 project_count INT UNSIGNED NOT NULL COMMENT '随机抽取项目数',
 device_count INT UNSIGNED COMMENT '每个项目设备数量上限，空表示全部',
 exclude_recent_days INT UNSIGNED DEFAULT 0 COMMENT '排除最近已发起抽检的天数',
 enabled BOOLEAN DEFAULT TRUE COMMENT '是否启用',
 created_at DATETIME(3) DEFAULT CURRENT_TIMESTAMP(3) COMMENT '创建时间'
) COMMENT='抽检配置';
INSERT INTO inspection_config(config_name,project_count) VALUES ('随机抽取一个项目，巡检全部有效设备',1);

ALTER TABLE task
 ADD COLUMN inspection_mode VARCHAR(16) NOT NULL DEFAULT 'equipment' COMMENT 'equipment指定设备，project指定项目，random随机抽检',
 ADD COLUMN config_snapshot JSON COMMENT '创建时使用的抽检配置快照',
 ADD COLUMN project_count INT UNSIGNED NOT NULL DEFAULT 0 COMMENT '已确定归属的项目总数，历史任务未统计',
 ADD COLUMN creator_id BIGINT UNSIGNED COMMENT '发起创建的账号，旧接口可为空';
ALTER TABLE task_detail
 ADD COLUMN inspection_id CHAR(32) COMMENT '项目巡检编号',
 ADD COLUMN project_id VARCHAR(255) COMMENT '创建设备任务时的项目编号',
 ADD COLUMN media_snapshot JSON COMMENT '创建设备任务时的媒体路径列表',
 ADD COLUMN analyzed_count INT UNSIGNED NOT NULL DEFAULT 0 COMMENT '成功分析的画面数',
 ADD KEY idx_detail_inspection(inspection_id),
 ADD KEY idx_detail_task_id_id(task_id,id),
 ADD UNIQUE KEY uq_inspection_device(task_id,project_id,equipment_id),
 DROP INDEX uq_task_equipment;
CREATE TABLE inspection_task (
 inspection_id CHAR(32) PRIMARY KEY COMMENT '项目巡检编号',
 task_id VARCHAR(255) NOT NULL COMMENT '巡检批次编号',
 project_id VARCHAR(255) NOT NULL COMMENT '项目编号',
 project_name VARCHAR(255) NOT NULL COMMENT '创建时项目名',
 status TINYINT UNSIGNED DEFAULT 0 COMMENT '0待发起 1执行中 2全部成功 3部分成功 4全部失败',
 total_count INT UNSIGNED NOT NULL COMMENT '设备数',
 success_count INT UNSIGNED DEFAULT 0 COMMENT '成功设备数',
 fail_count INT UNSIGNED DEFAULT 0 COMMENT '失败设备数',
 hazard_count INT UNSIGNED DEFAULT 0 COMMENT '隐患数',
 processed_images INT UNSIGNED DEFAULT 0 COMMENT '成功分析图片和视频帧总数',
 created_at DATETIME(3) DEFAULT CURRENT_TIMESTAMP(3) COMMENT '创建时间',
 start_time DATETIME(3) COMMENT '发起时间',
 end_time DATETIME(3) COMMENT '项目巡检结束时间',
 UNIQUE KEY uq_batch_project(task_id,project_id),
 KEY ix_recent(project_id,start_time),
 FOREIGN KEY(task_id) REFERENCES task(task_id),
 FOREIGN KEY(project_id) REFERENCES project(project_id)
) COMMENT='项目巡检任务';

CREATE TABLE organization (
 id BIGINT UNSIGNED AUTO_INCREMENT PRIMARY KEY COMMENT '单位编号',
 name VARCHAR(255) NOT NULL UNIQUE COMMENT '单位名称',
 org_type VARCHAR(40) NOT NULL COMMENT '单位类型'
) COMMENT='单位档案';
CREATE TABLE workflow_user (
 id BIGINT UNSIGNED AUTO_INCREMENT PRIMARY KEY COMMENT '账号编号',
 username VARCHAR(80) NOT NULL UNIQUE COMMENT '登录账号',
 real_name VARCHAR(100) NOT NULL COMMENT '姓名',
 org_id BIGINT UNSIGNED COMMENT '所属单位，平台管理员为空',
 parent_user_id BIGINT UNSIGNED COMMENT '二级账号关联的一级账号',
 account_level TINYINT NOT NULL COMMENT '0平台管理员 1单位管理员 2业务人员',
 token_hash CHAR(64) NOT NULL UNIQUE COMMENT '个人访问令牌摘要',
 enabled BOOLEAN DEFAULT TRUE COMMENT '账号有效状态',
 created_at DATETIME(3) DEFAULT CURRENT_TIMESTAMP(3) COMMENT '创建时间',
 FOREIGN KEY(org_id) REFERENCES organization(id),
 FOREIGN KEY(parent_user_id) REFERENCES workflow_user(id)
) COMMENT='业务账号';
CREATE TABLE project_member (
 project_id VARCHAR(255) NOT NULL COMMENT '项目编号',
 user_id BIGINT UNSIGNED NOT NULL COMMENT '人员账号编号',
 role_code VARCHAR(32) NOT NULL COMMENT 'manager项目经理 safety安全员 dispatcher派单人 worker整改人 contractor施工单位 supervisor监理',
 receive_notice BOOLEAN NOT NULL DEFAULT TRUE COMMENT '是否接收项目清单通知',
 enabled BOOLEAN NOT NULL DEFAULT TRUE COMMENT '项目授权是否有效',
 PRIMARY KEY(project_id,user_id,role_code),
 FOREIGN KEY(project_id) REFERENCES project(project_id),
 FOREIGN KEY(user_id) REFERENCES workflow_user(id)
) COMMENT='项目人员与岗位授权';

CREATE TABLE rectification_list (
 id BIGINT UNSIGNED AUTO_INCREMENT PRIMARY KEY COMMENT '清单编号',
 inspection_id CHAR(32) NOT NULL UNIQUE COMMENT '一个项目巡检只生成一份清单',
 project_id VARCHAR(255) NOT NULL COMMENT '所属项目',
 created_at DATETIME(3) DEFAULT CURRENT_TIMESTAMP(3) COMMENT '生成时间',
 FOREIGN KEY(inspection_id) REFERENCES inspection_task(inspection_id)
) COMMENT='项目隐患清单';
CREATE TABLE rectification_list_item (
 id BIGINT UNSIGNED AUTO_INCREMENT PRIMARY KEY COMMENT '清单条目编号',
 list_id BIGINT UNSIGNED NOT NULL COMMENT '清单编号',
 hazard_id BIGINT UNSIGNED NOT NULL UNIQUE COMMENT '原始隐患主键',
 duplicate_of BIGINT UNSIGNED COMMENT '经人工确认合并到的同清单条目',
 confirmed_by BIGINT UNSIGNED COMMENT '合并操作人',
 merge_reason VARCHAR(500) COMMENT '重复隐患确认理由',
 confirmed_at DATETIME(3) COMMENT '确认时间',
 FOREIGN KEY(list_id) REFERENCES rectification_list(id),
 FOREIGN KEY(hazard_id) REFERENCES ai_hazard(id)
) COMMENT='清单与隐患对应关系';
CREATE TABLE rectification (
 id BIGINT UNSIGNED AUTO_INCREMENT PRIMARY KEY COMMENT '整改任务编号',
 list_id BIGINT UNSIGNED NOT NULL COMMENT '来源清单',
 project_id VARCHAR(255) NOT NULL COMMENT '项目编号',
 creator_id BIGINT UNSIGNED NOT NULL COMMENT '派单人',
 responsible_id BIGINT UNSIGNED NOT NULL COMMENT '整改负责人',
 requirement VARCHAR(1000) NOT NULL COMMENT '整改要求',
 deadline DATETIME(3) NOT NULL COMMENT '整改截止时间，上海时间',
 stages JSON NOT NULL COMMENT '派单时确定的审核顺序',
 created_at DATETIME(3) DEFAULT CURRENT_TIMESTAMP(3) COMMENT '派单时间',
 completed_at DATETIME(3) COMMENT '最后一条整改销项时间',
 FOREIGN KEY(list_id) REFERENCES rectification_list(id),
 FOREIGN KEY(creator_id) REFERENCES workflow_user(id),
 FOREIGN KEY(responsible_id) REFERENCES workflow_user(id)
) COMMENT='整改派单';
CREATE TABLE rectification_detail (
 id BIGINT UNSIGNED AUTO_INCREMENT PRIMARY KEY COMMENT '整改明细编号',
 rectification_id BIGINT UNSIGNED NOT NULL COMMENT '整改任务',
 item_id BIGINT UNSIGNED NOT NULL UNIQUE COMMENT '清单条目，避免重复派发',
 current_node VARCHAR(32) NOT NULL DEFAULT 'worker' COMMENT 'worker待整改、recheck待复核、审核角色、rejected退回、done销项',
 round_no INT UNSIGNED NOT NULL DEFAULT 0 COMMENT '提交轮次',
 completed_at DATETIME(3) COMMENT '销项时间',
 FOREIGN KEY(rectification_id) REFERENCES rectification(id),
 FOREIGN KEY(item_id) REFERENCES rectification_list_item(id)
) COMMENT='逐条整改状态';
CREATE TABLE rectification_feedback (
 id BIGINT UNSIGNED AUTO_INCREMENT PRIMARY KEY COMMENT '反馈编号',
 detail_id BIGINT UNSIGNED NOT NULL COMMENT '整改明细',
 round_no INT UNSIGNED NOT NULL COMMENT '反馈版本',
 submitter_id BIGINT UNSIGNED NOT NULL COMMENT '提交者',
 description VARCHAR(1500) NOT NULL COMMENT '整改说明',
 after_image TEXT NOT NULL COMMENT '整改现场照片',
 camera_image TEXT COMMENT '原设备更新后的快照或人工补充的抓拍',
 camera_source VARCHAR(20) COMMENT 'device来自设备更新，manual人工提供，空为缺少抓拍',
 created_at DATETIME(3) DEFAULT CURRENT_TIMESTAMP(3) COMMENT '提交时间',
 UNIQUE(detail_id,round_no),
 FOREIGN KEY(detail_id) REFERENCES rectification_detail(id)
) COMMENT='历次整改反馈';
CREATE TABLE ai_recheck (
 feedback_id BIGINT UNSIGNED PRIMARY KEY COMMENT '反馈编号，每轮一次结论',
 result VARCHAR(20) NOT NULL COMMENT 'pass通过 fail未通过 uncertain无法判断',
 reason TEXT NOT NULL COMMENT '判断理由',
 verification JSON COMMENT '本轮照片哈希、配准、差异、置信度和证据框；历史记录为空',
 created_at DATETIME(3) DEFAULT CURRENT_TIMESTAMP(3) COMMENT '复核时间',
 FOREIGN KEY(feedback_id) REFERENCES rectification_feedback(id)
) COMMENT='AI复核记录';
CREATE TABLE approval_record (
 id BIGINT UNSIGNED AUTO_INCREMENT PRIMARY KEY COMMENT '审核流水号',
 feedback_id BIGINT UNSIGNED NOT NULL COMMENT '反馈版本',
 node_code VARCHAR(32) NOT NULL COMMENT '审核岗位',
 approver_id BIGINT UNSIGNED NOT NULL COMMENT '审核账号',
 approved BOOLEAN NOT NULL COMMENT '是否通过',
 opinion VARCHAR(1000) NOT NULL COMMENT '审核意见',
 created_at DATETIME(3) DEFAULT CURRENT_TIMESTAMP(3) COMMENT '审核时间',
 UNIQUE(feedback_id,node_code),
 FOREIGN KEY(feedback_id) REFERENCES rectification_feedback(id)
) COMMENT='逐轮审核历史';
CREATE TABLE notification (
 id BIGINT UNSIGNED AUTO_INCREMENT PRIMARY KEY COMMENT '通知流水号',
 user_id BIGINT UNSIGNED NOT NULL COMMENT '接收用户',
 project_id VARCHAR(255) NOT NULL COMMENT '所属项目',
 event_type VARCHAR(32) NOT NULL COMMENT 'list清单 order派单 review审核 rejected退回 done销项',
 object_id BIGINT UNSIGNED NOT NULL COMMENT '清单、整改任务或明细编号',
 message VARCHAR(500) NOT NULL COMMENT '通知内容',
 created_at DATETIME(3) DEFAULT CURRENT_TIMESTAMP(3) COMMENT '发送时间',
 read_at DATETIME(3) COMMENT '已读时间',
 KEY ix_inbox(user_id,id),
 FOREIGN KEY(user_id) REFERENCES workflow_user(id)
) COMMENT='系统内消息';
