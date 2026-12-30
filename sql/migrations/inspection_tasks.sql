-- MySQL 8，选中 anquanjianguan 后执行一次。原始 task 为 id、task_id、task_type、project_id、equipment_id。
ALTER TABLE task
    MODIFY COLUMN id INT NOT NULL AUTO_INCREMENT COMMENT '主任务记录的自增主键',
    MODIFY COLUMN task_id VARCHAR(255) DEFAULT NULL COMMENT '巡检任务唯一编号，用于发起巡检、查询进度和结果，关联 task_detail.task_id',
    MODIFY COLUMN task_type VARCHAR(255) DEFAULT NULL COMMENT '任务类型，当前为 AI巡检',
    MODIFY COLUMN project_id VARCHAR(255) DEFAULT NULL COMMENT '限定巡检范围的项目编号，为空时按设备编号跨项目查询',
    MODIFY COLUMN equipment_id VARCHAR(255) DEFAULT NULL COMMENT '单台巡检的设备编号，多台巡检时为空，完整设备列表见 task_detail',
    ADD COLUMN status TINYINT UNSIGNED NOT NULL DEFAULT 0 COMMENT '任务状态，0 待发起，1 执行中（含排队），2 全部成功，3 部分成功，4 全部失败',
    ADD COLUMN total_count INT UNSIGNED NOT NULL DEFAULT 0 COMMENT '本次巡检的设备总数，按设备编号去重',
    ADD COLUMN success_count INT UNSIGNED NOT NULL DEFAULT 0 COMMENT '巡检成功的设备数，包含未发现隐患的设备',
    ADD COLUMN fail_count INT UNSIGNED NOT NULL DEFAULT 0 COMMENT '巡检失败的设备数，失败原因见 task_detail.error_message',
    ADD COLUMN hazard_count INT UNSIGNED NOT NULL DEFAULT 0 COMMENT '成功巡检设备已入库的隐患总条数，录像按去重事件计数',
    ADD COLUMN created_at DATETIME(3) NOT NULL DEFAULT CURRENT_TIMESTAMP(3) COMMENT '任务创建时间，由数据库自动记录',
    ADD COLUMN start_time DATETIME(3) DEFAULT NULL COMMENT '首次发起巡检的时间，尚未发起时为空',
    ADD COLUMN end_time DATETIME(3) DEFAULT NULL COMMENT '全部设备巡检结束的时间，含失败设备，任务未结束时为空',
    ADD COLUMN updated_at DATETIME(3) NOT NULL DEFAULT CURRENT_TIMESTAMP(3) ON UPDATE CURRENT_TIMESTAMP(3) COMMENT '主任务记录最后更新时间，数据变更时自动更新',
    ADD UNIQUE KEY uq_task_id (task_id);

CREATE TABLE task_detail (
    id BIGINT UNSIGNED NOT NULL AUTO_INCREMENT PRIMARY KEY,
    task_id VARCHAR(255) NOT NULL,
    equipment_id VARCHAR(255) NOT NULL,
    status TINYINT UNSIGNED NOT NULL DEFAULT 0 COMMENT '0等待 1执行 2成功 3失败',
    attempts INT UNSIGNED NOT NULL DEFAULT 0 COMMENT '领取次数，用于阻止旧执行者重复写入',
    hazard_count INT UNSIGNED NOT NULL DEFAULT 0,
    result JSON COMMENT '设备完整报告，含抽帧路径和复核说明',
    error_message TEXT,
    created_at DATETIME(3) NOT NULL DEFAULT CURRENT_TIMESTAMP(3),
    start_time DATETIME(3),
    end_time DATETIME(3),
    UNIQUE KEY uq_task_equipment (task_id, equipment_id),
    KEY idx_detail_queue (status, id),
    CONSTRAINT fk_detail_task FOREIGN KEY (task_id) REFERENCES task (task_id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;

ALTER TABLE ai_hazard
    ADD COLUMN task_id VARCHAR(255),
    ADD COLUMN task_detail_id BIGINT UNSIGNED,
    ADD COLUMN equipment_id VARCHAR(255),
    ADD COLUMN media_path TEXT,
    ADD COLUMN frame_index INT UNSIGNED,
    ADD KEY idx_hazard_task (task_id, equipment_id);

-- 应用账号另需 task、task_detail 的 SELECT, INSERT, UPDATE 及 equipment.project_id 的 SELECT。
-- 巡检与整改采用逻辑删除，这些业务表不需要 DELETE 或建表权限。
-- 消息中心清除已读需要 notification 表的 DELETE，见 notification_permissions.sql。
