# 后端模块索引

`backend/` 保存工作台的业务实现，按功能子包组织。源码使用完整包路径导入，例如 `from backend.platform.workflow_access import identity`。根目录的 `main.py`、`site_guard.py` 和兼容脚本只负责启动或转发。

| 子包 | 职责 | 主要模块 |
| --- | --- | --- |
| `backend/api/` | 应用接口 | `ai.py`、`console_routes.py`、`data_overview.py` |
| `backend/platform/` | 应用与权限 | `account_auth.py`、`ai_models.py`、`project_names.py`、`role_permissions.py`、`workflow_access.py`、`workflow_visibility.py` |
| `backend/inspection/` | 巡检与整改 | `inspection_deletion.py`、`inspection_schedule.py`、`inspection_tasks.py`、`project_inspection.py`、`rectification.py`、`rectification_verification.py`、`remediation.py`、`hazard_aggregation.py`、`hazard_evaluation.py`、`hazard_learning.py` |
| `backend/equipment/` | 设备与媒体 | `equipment_management.py`、`equipment_media.py`、`equipment_sheet.py`、`media_quality.py` |
| `backend/video/` | 视频分析 | `video_analysis.py`、`video_events.py`、`video_monitor.py` |
| `backend/knowledge/` | 规范知识库 | `knowledge.py`、`knowledge_files.py`、`knowledge_install.py`、`knowledge_jobs.py`、`knowledge_sections.py`、`knowledge_vectors.py` |
| `backend/digital/` | 数字员工与草稿 | `digital_conversation.py`、`digital_employee.py`、`digital_model.py`、`digital_results.py`、`digital_tools.py`、`draft_agents.py`、`draft_exports.py`、`draft_inspection.py`、`draft_rectification.py`、`draft_reports.py` |
| `backend/project/` | 项目建档 | `permit_recognition.py`、`project_onboarding.py`、`project_sms_code.py` |
| `backend/sms/` | 短信服务 | `sms_aliyun.py`、`sms_outbox.py`、`sms_pnvs.py`、`sms_service.py`、`sms_settings.py` |
| `backend/operations/` | 运维与演示 | `demo_people.py`、`demo_project_regions.py`、`guard_monitor.py`、`guard_service.py`、`guard_store.py`、`workflow_admin.py` |

离线评测、知识库安装和演示命令仍从项目根目录执行。对应根脚本会转发到相应子包的实现，现有文档命令无需改变。
