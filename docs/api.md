# 工作台 API 索引

常规模式的 OpenAPI 声明包含 135 个路径和 162 个 HTTP 操作。该索引从应用生成，不含任何用户数据或访问令牌。

在本机运行独立服务后，可在 [Swagger UI](http://127.0.0.1:18080/docs) 查看参数模型，也可读取 [OpenAPI JSON](http://127.0.0.1:18080/openapi.json)。受保护接口需要登录并满足项目和岗位权限，详见[权限矩阵](PERMISSIONS.md)。请勿把个人访问令牌放入 URL、截图或工单。

## 建议阅读顺序

1. 登录后查询本人的项目范围。
2. 通过巡检接口创建批次、二次确认发起，并查询状态。
3. 从报告读取已核对的条款快照。资料管理员可在知识库按项目试查。
4. 通过数字员工的会话接口提交带唯一请求标识的问题，按请求标识恢复结果。
5. 依次查看清单、工单、整改反馈和审核记录。

此文件由 `python -m tools.api_index` 生成。演示专用的角色入口不会挂载到普通服务。

## AI 模型配置

| 方法 | 路径 | 操作 |
| --- | --- | --- |
| GET | `/ai/models` | 巡检和整改可选模型 |
| GET | `/ai/models/settings` | 读取 AI 模型配置 |
| PUT | `/ai/models/settings` | 保存巡检和整改复核的默认模型 |

## 住建局数据总览

| 方法 | 路径 | 操作 |
| --- | --- | --- |
| GET | `/data-overview` | Overview |
| GET | `/data-overview/export` | Export |

## 巡检初筛反馈

| 方法 | 路径 | 操作 |
| --- | --- | --- |
| POST | `/inspection/detection-feedback/export` | Export Samples |
| GET | `/inspection/tasks/{task_id}/detection-feedback` | Feedback State |
| POST | `/inspection/tasks/{task_id}/detection-feedback/withdraw/{feedback_id}` | Withdraw Feedback |
| POST | `/inspection/tasks/{task_id}/detection-feedback/{detail_id}` | Save Feedback |
| GET | `/inspection/tasks/{task_id}/hazard-events/{hazard_id}` | Related |
| POST | `/inspection/tasks/{task_id}/hazard-events/{hazard_id}` | Link |

## 巡检工作台

| 方法 | 路径 | 操作 |
| --- | --- | --- |
| GET | `/inspection/tasks` | 按创建时间、状态、批次、项目或设备查询巡检记录 |
| POST | `/inspection/tasks/delete` | 删除选中的巡检批次 |
| GET | `/inspection/tasks/{task_id}/images/{detail_id}/{frame}` | 读取本机报告中的指定画面 |
| GET | `/operations` | Operations Summary |
| GET | `/operations/devices` | Operations Devices |
| GET | `/operations/tasks` | Operations Tasks |

## 异步巡检

| 方法 | 路径 | 操作 |
| --- | --- | --- |
| POST | `/inspection/tasks` | 3. 创建巡检任务 |
| GET | `/inspection/tasks/{task_id}` | 6. 查询巡检结果 |
| GET | `/inspection/tasks/{task_id}/rectification-list` | 查看或导出原始隐患清单 |
| POST | `/inspection/tasks/{task_id}/start` | 4. 发起巡检 |
| GET | `/inspection/tasks/{task_id}/status` | 5. 轮询任务状态 |

## 手机短信

| 方法 | 路径 | 操作 |
| --- | --- | --- |
| GET | `/notifications/sms` | 平台管理员查看短信回执和手机回复 |
| POST | `/notifications/sms/check` | 检查已保存的签名、模板和队列授权，不发送短信 |
| GET | `/notifications/sms/settings` | 本机查看短信通道配置，不返回凭据 |
| PUT | `/notifications/sms/settings` | 加密保存本机短信配置并立即生效 |
| POST | `/notifications/sms/test` | 确认计费后向一个授权号码试发一条已配置的模板短信 |
| POST | `/notifications/sms/verification/{action}` | 平台管理员在本机试发或核验号码认证验证码 |
| PUT | `/users/{user_id}/notification-phone` | 平台管理员更新联系手机号，保留登录账号和密码 |

## 数字员工

| 方法 | 路径 | 操作 |
| --- | --- | --- |
| POST | `/ai/de/action` | Action |
| POST | `/ai/de/chat` | Chat |
| POST | `/ai/de/feedback` | Feedback |
| GET | `/ai/de/inbox` | Inbox |
| POST | `/ai/de/inspect` | Conversational Inspect |
| GET | `/ai/de/inspect/projects` | Inspection Projects |
| GET | `/ai/de/roster` | Roster |
| PATCH | `/ai/de/roster/{code}` | Change Status |
| POST | `/ai/de/run` | Run |
| GET | `/ai/de/runs` | Runs |
| GET | `/ai/de/runs/{run_id}` | Run Detail |
| GET | `/ai/de/runs/{run_id}/report/{fmt}` | Export |
| GET | `/ai/de/tools` | Available Tools |

## 数字员工历史会话

| 方法 | 路径 | 操作 |
| --- | --- | --- |
| GET | `/ai/de/conversation-requests/{request_id}` | Request Lookup |
| GET | `/ai/de/conversations` | Conversations |
| POST | `/ai/de/conversations` | Create Conversation |
| DELETE | `/ai/de/conversations/{conversation_id}` | Delete Conversation |
| GET | `/ai/de/conversations/{conversation_id}` | Conversation Detail |
| PATCH | `/ai/de/conversations/{conversation_id}` | Rename Conversation |
| GET | `/ai/de/conversations/{conversation_id}/messages` | Conversation Messages |
| POST | `/ai/de/conversations/{conversation_id}/messages` | Post Message |
| GET | `/ai/de/conversations/{conversation_id}/requests/{request_id}` | Request In Conversation |

## 整改与审核

| 方法 | 路径 | 操作 |
| --- | --- | --- |
| POST | `/inspection/tasks/{task_id}/rectification-list` | 7. 按项目生成或获取整改清单 |
| GET | `/rectification-details/{detail_id}` | 隐患与历次反馈、复核及审核意见 |
| POST | `/rectification-details/{detail_id}/approve` | 按当前审核岗位通过或驳回 |
| GET | `/rectification-details/{detail_id}/evidence/{kind}` | 查看本条隐患的原图或某轮整改证据 |
| POST | `/rectification-details/{detail_id}/feedback` | 提交整改说明、照片和可选的最新抓拍 |
| POST | `/rectification-details/{detail_id}/recheck` | 校验本轮照片、定位证据与隐患消除状态 |
| POST | `/rectification-feedback/batch` | 一次提交多条隐患的整改证据 |
| GET | `/rectification-flows` | 按监管或单位权限查看整改流程 |
| GET | `/rectification-flows/deletable` | 列出可全选删除的整改流程 |
| POST | `/rectification-flows/delete` | 删除选中的整改流程 |
| GET | `/rectification-flows/{list_id}` | 共享整改流程及各隐患当前节点 |
| GET | `/rectification-flows/{list_id}/items/{item_id}/evidence/{kind}` | 在所属流程中查看隐患或本轮整改照片 |
| GET | `/rectification-lists` | 本人项目的清单与派单统计 |
| GET | `/rectification-lists/{list_id}` | 清单条目、原始隐患和处理状态 |
| GET | `/rectification-lists/{list_id}/assignees` | 可接收清单交接的安全员 |
| POST | `/rectification-lists/{list_id}/claim` | 安全员领取整改任务 |
| POST | `/rectification-lists/{list_id}/merge` | 人工确认合并同设备、同类重复条目，保留原记录 |
| POST | `/rectification-lists/{list_id}/orders` | 交接给整改人员 |
| POST | `/rectification-reviews/batch` | 批量通过或驳回本人待审的整改证据 |
| GET | `/rectifications` | 我的整改任务与待审核明细 |

## 智能体草稿

| 方法 | 路径 | 操作 |
| --- | --- | --- |
| POST | `/agents/dispatch` | Assignment |
| POST | `/agents/inspection` | Inspection |
| POST | `/agents/reminder` | Reminder |
| POST | `/agents/report` | Reports |
| POST | `/agents/report/{fmt}` | Export |

## 注册与登录

| 方法 | 路径 | 操作 |
| --- | --- | --- |
| POST | `/auth/activate` | 凭一次性激活码设置首个密码 |
| POST | `/auth/activation-codes/{user_id}` | 为尚未设密的下级账号签发一次性激活码 |
| POST | `/auth/login` | 账号密码登录，签发 12 小时会话 |
| POST | `/auth/logout` | 退出本次密码会话，保留独立签发的个人令牌 |
| POST | `/auth/password` | 凭个人令牌首次设置登录密码 |
| POST | `/auth/register` | 注册单位唯一的一级账号，由平台审核 |
| GET | `/auth/requests` | 平台查看待审核的单位主账号申请 |
| POST | `/auth/requests/{request_id}/review` | 审核注册申请，通过时创建账号 |
| POST | `/auth/token` | 使用已有令牌登录 |

## 系统守护

| 方法 | 路径 | 操作 |
| --- | --- | --- |
| GET | `/operations/guard` | Status |
| POST | `/operations/guard/ack` | Ack |
| POST | `/operations/guard/ask` | Ask |
| GET | `/operations/guard/conversations` | Conversations |
| POST | `/operations/guard/conversations` | Create Conversation |
| GET | `/operations/guard/conversations/{conversation_id}/messages` | Conversation Messages |
| POST | `/operations/guard/conversations/{conversation_id}/messages` | Post Conversation Message |
| GET | `/operations/guard/incidents` | Incidents |
| GET | `/operations/guard/journal` | Journal |
| PUT | `/operations/guard/policy` | Update |
| GET | `/operations/guard/reports` | Reports |

## 网络巡检

| 方法 | 路径 | 操作 |
| --- | --- | --- |
| GET | `/inspection/schedules` | 网络巡检计划与最近运行结果 |
| POST | `/inspection/schedules` | 新建单次或每日网络巡检计划 |
| GET | `/inspection/schedules/projects` | 可用于网络巡检的项目与摄像头数量 |
| PATCH | `/inspection/schedules/{plan_id}` | 暂停或恢复网络巡检计划 |

## 规范知识库

| 方法 | 路径 | 操作 |
| --- | --- | --- |
| GET | `/ai/knowledge/categories` | Category Options |
| GET | `/ai/knowledge/closed-cases` | Closed Cases |
| POST | `/ai/knowledge/closed-cases/import` | Import Cases |
| GET | `/ai/knowledge/documents` | Documents |
| POST | `/ai/knowledge/documents` | Import Document |
| GET | `/ai/knowledge/documents/{document_id}` | Document Content |
| PATCH | `/ai/knowledge/documents/{document_id}` | Availability |
| POST | `/ai/knowledge/documents/{document_id}/verify` | Verify |
| POST | `/ai/knowledge/parse` | Parse File |
| GET | `/ai/knowledge/retrieval` | Config |
| PUT | `/ai/knowledge/retrieval` | Save |
| GET | `/ai/knowledge/scopes` | Scopes |
| POST | `/ai/knowledge/search` | Trial |
| POST | `/ai/knowledge/split` | Split |
| GET | `/ai/knowledge/uploads` | Pending |
| POST | `/ai/knowledge/uploads` | Begin |
| DELETE | `/ai/knowledge/uploads/{key}` | Remove |
| GET | `/ai/knowledge/uploads/{key}` | Status |
| PUT | `/ai/knowledge/uploads/{key}/chunk` | Receive |
| POST | `/ai/knowledge/uploads/{key}/parse` | Parse |
| GET | `/ai/knowledge/uploads/{key}/result` | Result |

## 视频监控

| 方法 | 路径 | 操作 |
| --- | --- | --- |
| GET | `/monitor/devices` | Devices |
| GET | `/monitor/history` | History |
| GET | `/monitor/image` | Image |
| POST | `/monitor/inspections` | Inspect |
| GET | `/monitor/play/{channel}` | Video |
| GET | `/monitor/play/{channel}/events/{task_id}/{detail_id}/{frame}` | 回放巡检事件所属的原录像 |

## 项目、抽检配置与人员

| 方法 | 路径 | 操作 |
| --- | --- | --- |
| GET | `/inspection/configs` | 抽检规则列表 |
| POST | `/inspection/configs` | 新增抽检规则 |
| PUT | `/inspection/configs/{config_id}` | 更新抽检规则，不改变已创建的任务 |
| GET | `/notifications` | 我的站内消息 |
| DELETE | `/notifications/read` | 清除本人的已读消息 |
| POST | `/notifications/read` | 标记选中的或全部本人消息为已读 |
| POST | `/notifications/{notice_id}/read` | 标记本人消息为已读 |
| GET | `/organizations` | 单位列表 |
| POST | `/organizations` | 登记单位 |
| GET | `/project-notes` | 查看授权项目的巡查日志或核查意见 |
| GET | `/projects` | 1. 查询项目与有效设备数 |
| PUT | `/projects/{project_id}` | 更新已有项目档案 |
| GET | `/projects/{project_id}/members` | 项目成员与岗位 |
| PUT | `/projects/{project_id}/members` | 授权项目角色或停用授权 |
| POST | `/projects/{project_id}/notes` | 记录巡查日志或提交核查意见 |
| GET | `/users` | 管理账号查看所属人员 |
| POST | `/users` | 管理账号开通一级主账号，其他单位主账号创建二级账号并分配项目岗位 |
| GET | `/users/assignment-options` | 单位主账号查询创建二级账号时可分配的项目及岗位 |
| GET | `/users/me` | 查看本人身份和项目角色 |
| POST | `/users/{user_id}/rotate-token` | 重置下级账号令牌，旧令牌立即失效 |

## 项目创建

| 方法 | 路径 | 操作 |
| --- | --- | --- |
| POST | `/projects` | 上传施工许可证并建立项目与三方单位账号 |
| POST | `/projects/permit-preview` | 本地识别施工许可证，返回项目和参建单位预填字段 |
| GET | `/projects/phone-verification` | 建档时是否需要验证参建方手机 |
| POST | `/projects/phone-verification` | 向指定参建方负责人发送建档验证码 |
| POST | `/projects/phone-verification/check` | 单独核验一个参建方手机号，创建项目时仍核对身份及有效期 |
| GET | `/projects/{project_id}/onboarding` | 查询项目三方配置进度与施工许可证原件名称 |
| GET | `/projects/{project_id}/permit` | 下载施工许可证原件 |

## 项目设备

| 方法 | 路径 | 操作 |
| --- | --- | --- |
| GET | `/projects/{project_id}/equipment` | 查询项目设备和媒体 |
| POST | `/projects/{project_id}/equipment` | 添加设备 |
| POST | `/projects/{project_id}/equipment/import` | 整批导入 Excel 设备表 |
| GET | `/projects/{project_id}/equipment/template` | 下载设备导入模板 |
| POST | `/projects/{project_id}/equipment/test` | 测试 RTSP 连接并返回一张抓拍 |
| DELETE | `/projects/{project_id}/equipment/{record_id}` | 删除项目设备绑定，保留历史记录和源文件 |
| PATCH | `/projects/{project_id}/equipment/{record_id}` | 启用或停用设备 |
| PUT | `/projects/{project_id}/equipment/{record_id}` | 修改设备位置或替换媒体 |
