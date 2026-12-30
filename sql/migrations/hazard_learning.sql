-- MySQL 8. Run in the selected application schema before deploying the code.
-- The application account needs SELECT, INSERT, UPDATE on these tables.
CREATE TABLE IF NOT EXISTS hazard_event_observation (
    hazard_id BIGINT UNSIGNED PRIMARY KEY,
    detail_id BIGINT UNSIGNED NOT NULL,
    image_index INT UNSIGNED NOT NULL,
    hazard_index INT UNSIGNED NOT NULL,
    project_id VARCHAR(255),
    equipment_id VARCHAR(255) NOT NULL,
    view_key CHAR(64) CHARACTER SET ascii,
    captured_at DATETIME(3) COMMENT 'UTC; never inferred from report completion',
    scene_hash BIGINT UNSIGNED,
    content_sha CHAR(64) CHARACTER SET ascii,
    capture_box JSON,
    observations INT UNSIGNED NOT NULL,
    canonical_id BIGINT UNSIGNED,
    UNIQUE KEY uq_event_report (detail_id,image_index,hazard_index),
    KEY idx_event_candidate (project_id,equipment_id,view_key,captured_at),
    KEY idx_event_group (canonical_id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;

CREATE TABLE IF NOT EXISTS hazard_event_decision (
    id BIGINT UNSIGNED AUTO_INCREMENT PRIMARY KEY,
    hazard_id BIGINT UNSIGNED NOT NULL,
    peer_id BIGINT UNSIGNED,
    actor_id BIGINT UNSIGNED NOT NULL,
    decision ENUM('link','different','unlink') NOT NULL,
    created_at DATETIME(3) NOT NULL DEFAULT CURRENT_TIMESTAMP(3),
    KEY idx_decision_pair (hazard_id,peer_id,id)
) ENGINE=InnoDB;

CREATE TABLE IF NOT EXISTS hazard_detection_feedback (
    id BIGINT UNSIGNED AUTO_INCREMENT PRIMARY KEY,
    task_id VARCHAR(255) NOT NULL,
    project_id VARCHAR(255) NOT NULL,
    detail_id BIGINT UNSIGNED NOT NULL,
    image_index INT UNSIGNED NOT NULL,
    target_key CHAR(64) CHARACTER SET ascii NOT NULL,
    actor_id BIGINT UNSIGNED NOT NULL,
    label ENUM('accepted','false_positive','missed','clear') NOT NULL,
    human JSON NOT NULL,
    snapshot JSON NOT NULL,
    created_at DATETIME(3) NOT NULL DEFAULT CURRENT_TIMESTAMP(3),
    updated_at DATETIME(3) NOT NULL DEFAULT CURRENT_TIMESTAMP(3) ON UPDATE CURRENT_TIMESTAMP(3),
    withdrawn_at DATETIME(3),
    UNIQUE KEY uq_feedback_target (detail_id,image_index,actor_id,target_key),
    KEY idx_feedback_task (task_id,project_id,id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;

-- Import the existing hit count of historical video events. Original reports and work items stay intact.
INSERT IGNORE INTO hazard_event_observation(hazard_id,detail_id,image_index,hazard_index,project_id,equipment_id,observations)
SELECT h.id,td.id,f.frame_no-1,f.hazard_no-1,td.project_id,td.equipment_id,f.hit_count
FROM ai_hazard h JOIN task_detail td ON td.id=h.task_detail_id
JOIN JSON_TABLE(td.result, '$.results[*]' COLUMNS (
    frame_no FOR ORDINALITY,
    original_path VARCHAR(4096) PATH '$.report.original_path',
    NESTED PATH '$.report.hazards[*]' COLUMNS (
        hazard_no FOR ORDINALITY,
        hit_count INT PATH '$.video_event.observations' NULL ON EMPTY NULL ON ERROR
    )
)) f ON f.original_path=h.original_path AND f.hazard_no=h.`index`
LEFT JOIN hazard_event_observation existing ON existing.hazard_id=h.id
WHERE h.frame_index IS NOT NULL AND td.status=2 AND f.hit_count>0 AND existing.hazard_id IS NULL;
