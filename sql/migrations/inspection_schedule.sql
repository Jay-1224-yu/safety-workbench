CREATE TABLE IF NOT EXISTS inspection_schedule (
    id BIGINT UNSIGNED AUTO_INCREMENT PRIMARY KEY,
    name VARCHAR(120) NOT NULL,
    project_ids JSON NOT NULL,
    creator_id BIGINT UNSIGNED NOT NULL,
    frequency ENUM('once', 'daily') NOT NULL,
    next_run_at DATETIME(3) NOT NULL COMMENT 'UTC',
    enabled BOOLEAN NOT NULL DEFAULT TRUE,
    last_run_at DATETIME(3) NULL COMMENT 'UTC',
    last_task_id VARCHAR(255) NULL,
    last_error VARCHAR(500) NULL,
    KEY ix_schedule_due(enabled,next_run_at,id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;
