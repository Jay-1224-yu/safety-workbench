-- 仅供参考。请根据部署环境替换示例数据库名和账号来源。
-- 本机工作台的数据库连接账号。其他环境先核对 SELECT DATABASE(),CURRENT_USER()。
-- 沿用 equipment 的原有查询权限，不授予修改项目归属、设备编号和主键的权限。
GRANT INSERT (id,project_id,equipment_id,equipment_position,equipment_url,equipment_status),
      UPDATE (equipment_position,equipment_url,equipment_status), DELETE
ON `safety_workbench`.`equipment` TO 'safety_app'@'localhost';
