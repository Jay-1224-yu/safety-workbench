-- 住建局仅保留一级账号；一级账号在应用内自动拥有全部业务权限。
-- 停用已有住建局二级账号及项目岗位，保留历史记录；停用后其令牌和会话立即失效。
UPDATE project_member m
JOIN workflow_user u ON u.id=m.user_id
JOIN organization o ON o.id=u.org_id
SET m.enabled=0
WHERE o.org_type='住建局' AND u.account_level=2 AND m.enabled=1;

UPDATE workflow_user u
JOIN organization o ON o.id=u.org_id
SET u.enabled=0,u.session_hash=NULL,u.session_expires=NULL
WHERE o.org_type='住建局' AND u.account_level=2 AND u.enabled=1;
