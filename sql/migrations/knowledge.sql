-- MySQL 8.4。资料和条款原文按版本追加，停用保留历史引用。执行后再运行 knowledge_pipeline.sql。
ALTER TABLE ai_hazard
 MODIFY COLUMN regulations MEDIUMTEXT,
 MODIFY COLUMN regulation_summary MEDIUMTEXT,
 MODIFY COLUMN case_ref MEDIUMTEXT,
 DROP CHECK chk_ai_hazard_reg_status,
 ADD CONSTRAINT chk_ai_hazard_reg_status CHECK (regulation_status IN ('疑似不符合，待复核','检查项待核实','未匹配','待核实'));

CREATE TABLE IF NOT EXISTS knowledge_document (
 id BIGINT UNSIGNED AUTO_INCREMENT PRIMARY KEY,
 kind VARCHAR(24) NOT NULL,
 title VARCHAR(255) NOT NULL,
 standard_code VARCHAR(120) NOT NULL,
 version VARCHAR(80) NOT NULL,
 source_url VARCHAR(1000) NOT NULL,
 source_sha256 CHAR(64) NOT NULL,
 source_text MEDIUMTEXT NOT NULL,
 effective_from DATE NOT NULL,
 effective_to DATE NULL,
 site_types JSON NOT NULL,
 project_id VARCHAR(255) NULL,
 org_id BIGINT UNSIGNED NULL,
 city VARCHAR(100) NULL,
 district VARCHAR(100) NULL,
 verified BOOLEAN NOT NULL DEFAULT FALSE,
 verified_by BIGINT UNSIGNED NULL,
 verified_at DATETIME(3) NULL,
 case_feedback_id BIGINT UNSIGNED NULL UNIQUE,
 enabled BOOLEAN NOT NULL DEFAULT TRUE,
 import_sha256 CHAR(64) NOT NULL UNIQUE,
 created_by BIGINT UNSIGNED NOT NULL COMMENT '操作账号，0 为经核对的系统预置资料',
 updated_by BIGINT UNSIGNED NULL,
 created_at DATETIME(3) NOT NULL DEFAULT CURRENT_TIMESTAMP(3),
 updated_at DATETIME(3) NOT NULL DEFAULT CURRENT_TIMESTAMP(3) ON UPDATE CURRENT_TIMESTAMP(3),
 KEY idx_knowledge_scope(project_id,enabled,verified),
 FOREIGN KEY(project_id) REFERENCES project(project_id)
) COMMENT='规范与案例来源原文、版本及适用边界';

CREATE TABLE IF NOT EXISTS knowledge_clause (
 id BIGINT UNSIGNED AUTO_INCREMENT PRIMARY KEY,
 document_id BIGINT UNSIGNED NOT NULL,
 article VARCHAR(120) NOT NULL,
 original_text TEXT NOT NULL,
 locator VARCHAR(160) NOT NULL,
 hazard_codes JSON NOT NULL,
 verify TEXT NOT NULL,
 UNIQUE KEY uq_knowledge_clause(document_id,article,locator),
 FOREIGN KEY(document_id) REFERENCES knowledge_document(id)
) COMMENT='按条号切片的标准、检查项与整改案例';
