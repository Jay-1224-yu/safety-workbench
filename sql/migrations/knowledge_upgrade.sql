-- 仅供已安装旧版 knowledge.sql 的库升级，执行一次。新增列不改变已有引用。
ALTER TABLE knowledge_document
 ADD COLUMN verified_by BIGINT UNSIGNED NULL,
 ADD COLUMN verified_at DATETIME(3) NULL,
 ADD COLUMN case_feedback_id BIGINT UNSIGNED NULL UNIQUE;
-- 只识别由旧版工作台生成且对应原明细、轮次、反馈、项目的快照。
UPDATE knowledge_document k
 JOIN knowledge_clause c ON c.document_id=k.id
 JOIN rectification_detail d ON k.standard_code=CONCAT('RECT-',d.id)
 JOIN rectification r ON r.id=d.rectification_id AND r.project_id=k.project_id
 JOIN rectification_feedback f ON f.detail_id=d.id AND k.version=CONCAT('第',f.round_no,'轮')
 SET k.case_feedback_id=f.id
 WHERE k.kind='case' AND k.case_feedback_id IS NULL AND c.article=CONCAT('整改明细 ',d.id)
 AND c.locator=CONCAT('第',f.round_no,'轮反馈 ',f.id)
 AND k.source_url LIKE CONCAT('%/workbench#detail/',d.id);
