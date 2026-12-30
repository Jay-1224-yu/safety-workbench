-- 已有数据库的增量升级；不重写历史复核记录。
-- 在目标库执行。新建环境 workflow.sql 已包含此字段。
ALTER TABLE ai_recheck ADD COLUMN verification JSON
  COMMENT '本轮照片哈希、配准、差异、置信度和证据框；历史记录为空' AFTER reason;
