# 从零运行与独立部署

先确认需要哪种环境。演示和集成测试都不需要启动原有 Windows 计划任务，不从既有业务库复制结构或数据。

| 入口 | 数据 | 适用范围 |
| --- | --- | --- |
| `preview.html` | 只读静态示例 | 解压后直接浏览，不需要 Python、Docker 和网络 |
| `python -m tools.lab demo` | 临时 MySQL、虚构项目 | 完整本地演示，应用默认 18081，数据库使用随机回环端口 |
| `python -m tools.serve` | 独立 MySQL 数据卷 | 个人开发与实际接入，默认应用 18080、数据库 13306 |
| `python -m tools.lab test` | 新建 `inspection_test_*` 库 | 集成回归，运行完清理独立容器 |

## 1. 准备环境

Windows x64 使用 Python 3.15 验证。应用直接提供前端文件，无需构建前端。测试、录像和摄像头抓拍使用 FFmpeg，请确保 `ffmpeg -version` 可用。Windows 的本机凭据和 OCR 功能依赖相应系统组件。PDF 报表依赖中文 TrueType 字体，可通过 `INSPECTION_REPORT_FONT` 指定。

默认演示与集成测试使用本地 Docker 引擎、Linux 容器和 `mysql:8.4` 镜像。首次联网安装后可以使用已缓存的依赖和镜像。所有命令在项目根目录执行。

```powershell
py -3.15 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe -m pip check
docker info --format '{{.ServerVersion}}'
```

若要复现本次 Windows 依赖组合，可在安装时附加 `-c constraints-windows-py315.txt`。每天开发和回归使用 `requirements-dev.txt`，它包含运行依赖、测试客户端和短信 SDK。仅接入短信可单独安装 `requirements-sms.txt`。

## 2. 运行演示

```powershell
.\.venv\Scripts\python.exe -B -m tools.lab demo
```

也可以在尚未创建虚拟环境的项目根目录直接运行根目录的 `.\start-demo.ps1`。如果 Windows 限制脚本运行，使用上面的手动命令即可，无需降低系统的执行策略。

浏览器访问 [http://127.0.0.1:18081/](http://127.0.0.1:18081/)。不自动打开浏览器。临时数据库仅监听本机回环地址。应用会检查空库、生成演示人员与设备，再执行两次本地样例巡检。正常退出请在启动终端按 `Ctrl+C`。需要换端口可用 `--port 18082`。

演示入口通过 POST 签发临时角色会话，同一角色重新进入可能使其他标签的旧会话失效。普通部署不加载演示路由。演示使用合成照片、自编清单、预设模型输出和本地工具，不发送真实短信，不连接真实摄像头。请勿向演示上传业务原件。

应用进程被强制结束、机器重启或 Docker 引擎退出时，清理逻辑可能来不及运行。可用 `docker ps -a --filter name=safety-` 核对启动时的随机后缀，只处理自己创建的对应临时容器。不要清理其他应用的库或卷。

### Windows 可选的便携数据库模式

从 [MySQL 官方下载页](https://dev.mysql.com/downloads/mysql/8.4.html?os=3) 选择 Windows x64 的 8.4 ZIP 版，校验并解压后传入包含 `bin/mysqld.exe` 的目录。下面的路径只是例子。

```powershell
.\start-demo.ps1 -MySQLHome 'D:\Tools\mysql-8.4-winx64'
.\.venv\Scripts\python.exe -m tools.lab demo-check --mysql-home 'D:\Tools\mysql-8.4-winx64'
.\.venv\Scripts\python.exe -m tools.lab test --mysql-home 'D:\Tools\mysql-8.4-winx64'
```

程序仅调用指定的服务端可执行文件，不使用既有配置或数据目录。它创建一次性数据目录与账号，监听随机本地端口，不注册服务。按 Ctrl+C 正常结束时清理。演示不需要后两条检查命令。数据库程序本身不随仓库分发。

## 3. 创建独立的持久环境

只需要演示时可跳过本节。以下命令会新建数据库和私有配置，不能把旧业务库配置混入。使用新终端，先确认没有继承其他应用的 `HAZARD_DB_*` 环境变量，进程环境优先于文件。安装脚本不会覆盖已有 `.env`。

```powershell
.\.venv\Scripts\python.exe -m tools.bootstrap env
docker compose up -d --wait
.\.venv\Scripts\python.exe -m tools.serve --check
.\.venv\Scripts\python.exe -m tools.bootstrap admin
.\.venv\Scripts\python.exe -m tools.serve
```

- `tools.bootstrap env` 从 [配置模板](../.env.example) 生成两份独立随机密码。`.env` 只留在本机，切勿分享。修改端口时一并更新连接配置。
- Compose 只运行数据库。它使用自己的项目和数据卷，应用留在本机，便于使用 Windows OCR 与本机文件权限。初次启动空卷时，依次执行 [schema.sql](../sql/schema.sql) 和 [seed.sql](../sql/seed.sql)。再次启动复用数据卷。改写环境文件不会重设已有库的密码。
- `tools.bootstrap admin` 仅创建第一个管理员。默认用户名 `platform_admin`，可通过 `--username` 修改。密码在终端隐藏输入两次，长度 12 至 128 个字符。已有管理员时拒绝覆盖。
- 在[工作台](http://127.0.0.1:18080/)登录。业务主账号先到注册页申请，平台管理员从「单位与人员」审核。单位主账号给下级分配项目岗位。新建未设密码的人员需从详情签发激活码，再到登录页选择「首次激活」。有效期 24 小时，重发废止旧码，成功后不能再次使用。
- 结束时先按 `Ctrl+C` 停止应用，再执行 `docker compose stop`。再次启动使用 `docker compose up -d --wait`。数据卷与上传目录需要单独备份。
- 旧版 Windows 守护与个人令牌工具是可选功能。不要在已有服务的电脑上直接安装第二个守护任务。命令行守护脚本不自动加载 `.env`，确需启用时应通过进程环境提供独立配置。

如果已经有独立 MySQL 8.4 实例，可自行创建新 UTF-8 数据库，选择该空库后按顺序导入两份 SQL。为应用用户仅授予该库所需权限，按实际情况设置连接参数。`sql/migrations/` 是历史升级脚本与授权参考，**新库不要再执行**。旧环境升级前先在副本核对表结构，特别是激活字段 [activation.sql](../sql/migrations/activation.sql)。新版本不会自动修改已有账号的历史密码。

## 4. 配置项

| 配置 | 含义 |
| --- | --- |
| `HAZARD_DB_HOST / PORT / NAME / USER / PASSWORD` | 具体名称均以 `HAZARD_DB_` 开头，默认 `127.0.0.1`、`13306`、`safety_workbench`。不自动访问旧 Windows 数据库凭据。 |
| `WORKBENCH_PORT` | 常规本地服务端口，默认 18080 |
| `EQUIPMENT_MEDIA_ROOT` | 媒体根目录，图片和录像分别放入其下的 `image` 与 `video` 子目录 |
| `INSPECTION_WORKER` 与 `INSPECTION_CONCURRENCY` | 调度开关与并发数。只读调试时可设置 `INSPECTION_WORKER=0` |
| `DASHSCOPE_API_KEY` 与 `DEEPSEEK_API_KEY` | 真实服务按需填写。空值不会调用手工保存在 Windows 的密钥。密钥不可放入前端、源码或截图。 |
| `SMS_WORKER` 与 `SMS_ENABLED` | 模板默认关闭。接入真实短信前核对目标号码、权限、模板和计费 |
| `WORKBENCH_STANDARDS` | 自行保管并获准使用的规范目录。演示无需配置 |

`tools.serve` 仅绑定本机。不要在未完成鉴权、TLS、访问控制和数据合规检查的情况下公开到互联网。演示端口不得作为生产入口。
