# 一条隐患如何进入整改流程

应用由 FastAPI 提供静态页面和业务接口。项目授权、任务状态与审批记录存于 MySQL，图片原件和标注文件留在本地目录。守护进程使用独立 SQLite 保存运行事件。

```mermaid
flowchart TB
  Browser[工作台与移动浏览器] --> API[FastAPI / Pydantic]
  API --> Auth[身份检查与项目权限]
  Auth --> Queue[批次与设备调度]
  Auth --> Digital[数字员工与会话]
  Auth --> Flow[整改与审批]
  Queue --> Media[校验 · 抽帧 · 画面质量]
  Media --> Vision[视觉接口]
  Vision --> Retrieve[按项目与类别检索]
  Retrieve --> Verify[引用核对与证据保存]
  Verify --> Flow
  Flow --> Review[同位置比对与人工复核]
  Review --> Cases[销项案例]
  Cases --> Retrieve
  Digital --> Tools[授权工具与本地统计]
  Tools --> Retrieve
  Tools --> Flow
  Queue --> DB[(MySQL 8.4)]
  Flow --> DB
  Digital --> DB
  Media --> Files[(本地证据文件)]
  Guard[可选 Windows 守护] --> Events[(SQLite)]
```

## 核心业务关系

下图用逻辑关联表达实体边界。完整字段、物理外键、索引与约束见 [MySQL 空库基线](../sql/schema.sql)。

```mermaid
erDiagram
  ORGANIZATION ||--o{ WORKFLOW_USER : contains
  WORKFLOW_USER ||--o{ PROJECT_MEMBER : assigned
  PROJECT ||--o{ PROJECT_MEMBER : authorizes
  PROJECT ||--o{ EQUIPMENT : owns
  TASK ||--o{ INSPECTION_TASK : divides
  PROJECT ||--o{ INSPECTION_TASK : scopes
  INSPECTION_TASK ||--o{ TASK_DETAIL : inspects
  TASK_DETAIL ||--o{ AI_HAZARD : identifies
  INSPECTION_TASK ||--o| RECTIFICATION_LIST : generates
  RECTIFICATION_LIST ||--|{ RECTIFICATION_LIST_ITEM : contains
  AI_HAZARD ||--o| RECTIFICATION_LIST_ITEM : provides
  RECTIFICATION_LIST ||--o{ RECTIFICATION : assigns
  RECTIFICATION ||--|{ RECTIFICATION_DETAIL : groups
  RECTIFICATION_DETAIL ||--o{ RECTIFICATION_FEEDBACK : receives
  RECTIFICATION_FEEDBACK ||--o| AI_RECHECK : rechecks
  RECTIFICATION_FEEDBACK ||--o{ APPROVAL_RECORD : reviews
  KNOWLEDGE_DOCUMENT ||--o{ KNOWLEDGE_CLAUSE : indexes
  DIGITAL_CONVERSATION ||--o{ DIGITAL_CONVERSATION_MESSAGE : stores
  DIGITAL_CONVERSATION ||--o{ DIGITAL_CONVERSATION_REQUEST : tracks
```

- **项目与设备**　按项目 ID 限定范围。同名项目和不同项目的同编号设备可以共存。显示时优先查当前项目名称，档案缺失才回退历史名称。
- **批次和工单**　批次可跨项目，清单按一次项目巡检生成。一张清单可拆为多张工单。按工单 ID 聚合，同一个项目中的不同工单分别流转。
- **复核**　每次反馈带轮次和证据。提交审核时核对最新反馈 ID 和当前节点，旧轮次不能替新一轮审批。AI 对照结果仅作参考。
- **知识库**　先按有效期、核验状态、项目、单位等过滤再排序。模型只提交候选编号与条号，后端验证范围并保存引用快照。没有可靠依据时标为待核实。
- **数字员工**　会话请求携带唯一请求 ID。使用工具前及读取历史记录时复核身份和数据范围，产生业务写入的巡检动作需确认。详见[岗位说明](数字员工.md)。

## 演示边界

`tools.lab` 在本地新建临时库，启动前明确指定媒体目录。`backend/demo/fixtures.py` 通过正式队列写入巡检报告和清单。`backend/demo/adapter.py` 只对随附合成图像返回预设视觉结果，后端继续运行画面检查、条款检索、引用核验与状态流转。普通登录服务不会挂载角色切换接口。
