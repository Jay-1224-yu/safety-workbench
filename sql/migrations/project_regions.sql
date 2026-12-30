-- MySQL 8.4，执行一次。市区以项目为准，任务和各参建单位视图通过项目关联读取。
ALTER TABLE project
    ADD COLUMN city VARCHAR(100) NULL COMMENT '项目所属市',
    ADD COLUMN district VARCHAR(100) NULL COMMENT '项目所属区';
