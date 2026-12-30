-- 适用于新装和已有知识库，须先建立 knowledge_document / knowledge_clause。
CREATE TABLE IF NOT EXISTS knowledge_retrieval (
 id TINYINT UNSIGNED PRIMARY KEY,
 method VARCHAR(16) NOT NULL,
 model VARCHAR(80) NOT NULL,
 citation_model VARCHAR(80) NULL,
 revision INT UNSIGNED NOT NULL,
 updated_by BIGINT UNSIGNED NOT NULL,
 updated_at DATETIME(3) NOT NULL DEFAULT CURRENT_TIMESTAMP(3) ON UPDATE CURRENT_TIMESTAMP(3)
) COMMENT='知识库检索配置，整个平台共享';

CREATE TABLE IF NOT EXISTS knowledge_vector (
 clause_id BIGINT UNSIGNED NOT NULL,
 model VARCHAR(80) NOT NULL,
 fingerprint CHAR(64) NOT NULL,
 embedding BLOB NOT NULL,
 PRIMARY KEY(clause_id,model),
 FOREIGN KEY(clause_id) REFERENCES knowledge_clause(id) ON DELETE CASCADE
) COMMENT='本机模型向量缓存，按条款、模型名称和内容指纹隔离';

CREATE TABLE IF NOT EXISTS knowledge_upload (
 id CHAR(32) PRIMARY KEY,
 owner_id BIGINT UNSIGNED NOT NULL,
 filename VARCHAR(255) NOT NULL,
 extension VARCHAR(8) NOT NULL,
 file_sha256 CHAR(64) NOT NULL,
 file_size BIGINT UNSIGNED NOT NULL,
 received BIGINT UNSIGNED NOT NULL DEFAULT 0,
 state VARCHAR(16) NOT NULL DEFAULT 'uploading',
 first_page INT UNSIGNED NOT NULL DEFAULT 1,
 last_page INT UNSIGNED NULL,
 total_pages INT UNSIGNED NULL,
 processed INT UNSIGNED NOT NULL DEFAULT 0,
 error_message VARCHAR(300) NULL,
 updated_at DATETIME(3) NOT NULL DEFAULT CURRENT_TIMESTAMP(3) ON UPDATE CURRENT_TIMESTAMP(3),
 UNIQUE KEY uq_knowledge_upload(owner_id,file_sha256,extension),
 KEY idx_knowledge_upload_state(state,updated_at)
) COMMENT='本机管理员的断点和解析任务';

CREATE TABLE IF NOT EXISTS knowledge_upload_page (
 upload_id CHAR(32) NOT NULL,
 page_number INT UNSIGNED NOT NULL,
 content MEDIUMTEXT NOT NULL,
 ocr BOOLEAN NOT NULL DEFAULT FALSE,
 PRIMARY KEY(upload_id,page_number),
 FOREIGN KEY(upload_id) REFERENCES knowledge_upload(id) ON DELETE CASCADE
) COMMENT='整本解析的分页进度与预览缓存';
CREATE TABLE IF NOT EXISTS knowledge_upload_chunk (
 upload_id CHAR(32) NOT NULL,
 offset_bytes BIGINT UNSIGNED NOT NULL,
 data MEDIUMBLOB NOT NULL,
 PRIMARY KEY(upload_id,offset_bytes),
 FOREIGN KEY(upload_id) REFERENCES knowledge_upload(id) ON DELETE CASCADE
) COMMENT='待导入原件分片，完成导入或过期时随任务移除';
