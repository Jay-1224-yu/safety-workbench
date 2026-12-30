# 安全监管工作台

面向施工现场的 AI 辅助巡检系统。巡检员从图像中定位隐患，核对检索到的原文，再把证据交给有权限的人员整改、复核和销项。数字员工能就同一项目回答问题、汇总风险，并起草待确认的任务。

[快速体验](#快速体验) · [架构与数据关系](docs/architecture.md) · [独立部署](docs/setup.md) · [API 索引](docs/api.md) · [验证记录](docs/verification.md)

[![两处隐患，如何销项？点击观看安全监管工作台 80 秒实录](docs/screenshots/demo-cover.jpg)](docs/demo/safety-workbench.mp4)

**[观看 80 秒演示](docs/demo/safety-workbench.mp4)** · [中文字幕](docs/demo/zh-CN.srt) · [章节与演示说明](docs/demo/README.md) · [工作台首页截图](docs/screenshots/walkthrough.png)

从一段护栏缺口和一处楼板洞口开始，看巡检员如何查原文、向数字员工提问，再跟随同一张工单完成整改与人工销项。视频使用合成现场图与预设模型结果，在隔离工作台中实际操作。普通话女声连贯讲解，全程原速、无配乐，39 条短字幕，1080p，约 9.5 MB。若当前页面无法直接播放，请下载 MP4 后观看。

## 快速体验

**只看效果**　下载并完整解压项目，双击根目录的 [preview.html](preview.html)。在两个点位间切换，比较原图、标注与整改对照。下方可放大查看五组实机截图。整个过程无需联网。

**操作工作台**　准备 Windows、Python 3.15 和已运行的本地 Docker Desktop（Linux 容器模式）。在项目根目录用 PowerShell 运行以下命令。首次运行会创建独立虚拟环境并安装依赖，缺少 MySQL 8.4 镜像时需要下载。

```powershell
.\start-demo.ps1
```

看到启动提示后访问 [本地演示](http://127.0.0.1:18081/)。按 `Ctrl+C` 停止，临时库和演示上传件随进程正常退出清理。无需个人账号、模型密钥、短信或摄像头。端口被占用时可运行 `.\start-demo.ps1 -Port 18082`。不使用 Docker 时，可通过 `-MySQLHome` 指向 Windows 便携版 MySQL 8.4 的解压目录。手动步骤和独立部署见[安装说明](docs/setup.md)。

> 演示采用虚构项目、合成图像与预设的视觉结果。图像质量检查、知识库检索、项目权限、数字员工本地工具与工单流转均在本机执行。演示清单由项目自编，不能用于工程判定。真实环境必须由具备职责的人员核实 AI 初筛和复核建议。

## 跟着一条隐患看系统

### 1. 识别位置，保留证据

在「查看识别报告」中核对五层南侧护栏缺口和六层预留洞口。报告同时保留发现位置、原图、标注、引用和复核提示。录像分析先进行本地检测和关键帧选择，再合并同一目标在连续画面中出现的同类事件。

![带位置、证据、引用状态和核查要求的报告](docs/screenshots/inspection.png)

### 2. 核对知识库依据

从「规范知识库」进入同一项目的条文试查。把现场描述中的“护栏”改成“盖板”，并切换到洞口类别，比较候选条款。再试着换到没有这份项目资料的工地，检查授权范围与适用范围是否生效。

![按项目、类别与关键词试查自编巡检清单](docs/screenshots/knowledge.png)

### 3. 向数字员工提问

选择「查临边防护条款」，或输入“晴川科创中心二期的临边防护有哪些规范要求？”。数字讲解员会返回白话说明、现场检查项和原文。试试“今天应该优先巡检哪个项目？”，比较巡检员与讲解员各自调用的工具。会话按账号保存，涉及发起巡检的动作需再次确认。

![数字讲解员从项目清单提取原文并提供现场检查要点](docs/screenshots/assistant.png)

### 4. 切换角色处理整改

回到「演示首页」，展开「切换角色体验整改」。总监理工程师交接清单，现场安全员提交说明和配套整改图，最后由监理审核人确认或退回。可以把两条隐患分到两张工单，分别处理，查看消息、进度和汇总变化。

<details>
<summary>查看监管总览和手机布局</summary>

![三个虚构项目的监管总览](docs/screenshots/overview.png)

<img src="docs/screenshots/mobile.png" width="350" alt="适配手机宽度的演示入口">

</details>

## 技术实现

| 模块 | 设计与实现 |
| --- | --- |
| 视觉巡检 | Pillow、OpenCV、PyAV、FFmpeg 和 NanoDet 用于图像质量、抽帧、目标跟踪与标注。真实环境可配置兼容的视觉模型。 |
| 知识检索 | 先过滤场景、项目、单位、地区与有效期，再做中文 BM25、可选向量或混合检索。引用需与候选编号和条号匹配。 |
| 数字员工 | 7 个岗位使用受权限约束的本地工具，支持多轮会话、来源、建议、反馈和人工确认。 |
| 工作流 | FastAPI、Pydantic、MySQL 8.4 管理身份、批次、设备任务、工单、复核轮次、站内通知和报表。 |
| 前端与运维 | 原生 HTML、CSS 和 JavaScript 由 FastAPI 直接提供。Windows OCR、服务守护、云短信按需接入。 |

```mermaid
flowchart LR
  A[图片 · 录像 · 抓拍] --> B[画面质量与关键帧]
  B --> C[视觉初筛]
  C --> D[隐患及证据]
  D --> E[清单与整改工单]
  E --> F[反馈与对照复核]
  F --> G{人工审核}
  G -->|退回| E
  G -->|通过| H[销项与案例归档]
  K[知识库] -->|候选与引用核对| D
  H --> K
  J[数字员工] -->|按权限检索| K
  J -->|读取业务事实| E
```

## 开发与验证

```powershell
.\.venv\Scripts\python.exe -m pip install -r requirements-dev.txt
.\.venv\Scripts\python.exe -m tools.lab unit
.\.venv\Scripts\python.exe -m tools.lab test
.\.venv\Scripts\python.exe -m tools.lab demo-check
.\.venv\Scripts\python.exe -m tools.release_check
```

集成测试和演示检查各自生成专用数据库。Windows 解压回归共 306 项，304 项通过、2 项按资料要求跳过、0 失败。未随仓库分发的规范资料有两项独立校验，默认跳过。公开包的实际执行范围、模拟边界及结果见[验证记录](docs/verification.md)。

## 继续阅读

- [从零安装](docs/setup.md) · [按领域阅读后端](backend/README.md) · [数据关系和业务边界](docs/architecture.md)
- [功能全景](docs/项目全景说明.md) · [技术实现](docs/项目介绍与技术实现.md) · [权限矩阵](docs/PERMISSIONS.md)
- [现场巡检](docs/设备巡检.md) · [整改与审核](docs/项目抽检与整改.md) · [离线评测方法](docs/evaluation.md)
- [知识库](docs/规范知识库.md) · [数字员工](docs/数字员工.md) · [智能体草稿](docs/智能体草稿.md) · [短信接入](docs/阿里云短信接入.md)
- [变更记录](CHANGELOG.md) · [贡献说明](CONTRIBUTING.md) · [安全与隐私](SECURITY.md) · [模型、资料与许可](docs/assets.md)

后续工作包括扩大人工核验样本、标定不同场景下的质量阈值、验证更多操作系统。项目源码的开放许可尚未选定，第三方组件保留各自许可。
