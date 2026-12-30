-- MySQL 8.4。先执行 workflow.sql，再执行本文件一次。已有库只执行本文件。
-- 先核对原单位类型。保留原接口的“施工单位”作为输入别名。
UPDATE organization SET org_type='施工企业' WHERE org_type='施工单位';
ALTER TABLE organization
    ADD CONSTRAINT ck_org_type CHECK (org_type IN ('住建局','监理单位','施工企业'));

ALTER TABLE workflow_user
    MODIFY username VARCHAR(255) NOT NULL COMMENT '登录账号',
    ADD COLUMN phone VARCHAR(255) DEFAULT NULL COMMENT '联系电话',
    ADD COLUMN password_hash VARCHAR(255) DEFAULT NULL COMMENT '加盐密码摘要，空值表示仅令牌登录',
    ADD COLUMN login_date DATE DEFAULT NULL COMMENT '最近成功登录日期',
    ADD COLUMN session_hash CHAR(64) DEFAULT NULL UNIQUE COMMENT '密码登录的会话令牌摘要',
    ADD COLUMN session_expires DATETIME DEFAULT NULL COMMENT '密码会话到期时间';

-- 兼容截图的字段名。按主表和父子关系实时查询，平台管理员不计入业务人员。
-- 仅供数据库管理人员查询。不要授予前端直接查询本视图的权限。
CREATE SQL SECURITY INVOKER VIEW `user` AS
SELECT u.id, u.real_name AS name, u.username AS user_name, u.password_hash AS password,
       u.phone, CAST(u.account_level AS CHAR(1)) AS user_auth,
       DATE(u.created_at) AS crate_date, u.login_date,
       (SELECT GROUP_CONCAT(c.id ORDER BY c.id SEPARATOR ',')
          FROM workflow_user c WHERE c.parent_user_id=u.id) AS chiid_user,
       o.org_type AS role_type, u.org_id, o.name AS org_name, u.parent_user_id, u.enabled
FROM workflow_user u JOIN organization o ON o.id=u.org_id
WHERE u.account_level IN (1,2);
