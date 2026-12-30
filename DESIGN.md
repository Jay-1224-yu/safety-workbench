---
name: "安全监管"
description: "以现场画面、任务状态和设备进度为主的巡检工作台"
colors:
  bg: "#f5f6fa"
  paper: "#fff"
  ink: "#191c24"
  muted: "#596172"
  line: "#e7e9ef"
  soft: "#edf0f5"
  blue: "#0066d6"
  fill: "#0671e9"
  green: "#098358"
  amber: "#b35400"
  red: "#c92e35"
  rail: "rgba(233,239,249,.78)"
  glass: "rgba(255,255,255,.86)"
  active: "#fff"
  on-fill: "#fff"
  fill-hover: "#005cc6"
typography:
  headline:
    fontFamily: "-apple-system, BlinkMacSystemFont, \"Inter\", \"Segoe UI\", \"PingFang SC\", \"Microsoft YaHei UI\", \"Microsoft YaHei\", sans-serif"
    fontSize: "32px"
    fontWeight: 700
    lineHeight: 1.3
    letterSpacing: "-0.015em"
  title:
    fontFamily: "-apple-system, BlinkMacSystemFont, \"Inter\", \"Segoe UI\", \"PingFang SC\", \"Microsoft YaHei UI\", \"Microsoft YaHei\", sans-serif"
    fontSize: "20px"
    fontWeight: 650
    lineHeight: 1.3
    letterSpacing: "-0.015em"
  subtitle:
    fontFamily: "-apple-system, BlinkMacSystemFont, \"Inter\", \"Segoe UI\", \"PingFang SC\", \"Microsoft YaHei UI\", \"Microsoft YaHei\", sans-serif"
    fontSize: "16px"
    fontWeight: 600
    lineHeight: 1.3
    letterSpacing: "-0.015em"
  metric:
    fontFamily: "-apple-system, BlinkMacSystemFont, \"Inter\", \"Segoe UI\", \"PingFang SC\", \"Microsoft YaHei UI\", \"Microsoft YaHei\", sans-serif"
    fontSize: "32px"
    fontWeight: 600
    lineHeight: 1.2
  body:
    fontFamily: "-apple-system, BlinkMacSystemFont, \"Inter\", \"Segoe UI\", \"PingFang SC\", \"Microsoft YaHei UI\", \"Microsoft YaHei\", sans-serif"
    fontSize: "15px"
    fontWeight: 400
    lineHeight: 1.55
  action:
    fontFamily: "-apple-system, BlinkMacSystemFont, \"Inter\", \"Segoe UI\", \"PingFang SC\", \"Microsoft YaHei UI\", \"Microsoft YaHei\", sans-serif"
    fontSize: "15px"
    fontWeight: 600
    lineHeight: 1.55
  label:
    fontFamily: "-apple-system, BlinkMacSystemFont, \"Inter\", \"Segoe UI\", \"PingFang SC\", \"Microsoft YaHei UI\", \"Microsoft YaHei\", sans-serif"
    fontSize: "14px"
    fontWeight: 500
    lineHeight: 1.55
  caption:
    fontFamily: "-apple-system, BlinkMacSystemFont, \"Inter\", \"Segoe UI\", \"PingFang SC\", \"Microsoft YaHei UI\", \"Microsoft YaHei\", sans-serif"
    fontSize: "13px"
    fontWeight: 400
    lineHeight: 1.55
  fine-print:
    fontFamily: "-apple-system, BlinkMacSystemFont, \"Inter\", \"Segoe UI\", \"PingFang SC\", \"Microsoft YaHei UI\", \"Microsoft YaHei\", sans-serif"
    fontSize: "12px"
    fontWeight: 400
    lineHeight: 1.45
    letterSpacing: "0"
rounded:
  segment: "9px"
  thumbnail: "10px"
  field: "11px"
  group: "12px"
  nav: "13px"
  panel: "18px"
  pill: "24px"
  circle: "50%"
spacing:
  xs: "4px"
  sm: "8px"
  md: "12px"
  lg: "16px"
  xl: "24px"
  xxl: "32px"
components:
  button-primary:
    backgroundColor: "{colors.fill}"
    textColor: "{colors.on-fill}"
    typography: "{typography.action}"
    rounded: "{rounded.pill}"
    padding: "7px 19px"
  button-primary-hover:
    backgroundColor: "{colors.fill-hover}"
  button-secondary:
    backgroundColor: "{colors.soft}"
    textColor: "{colors.ink}"
    typography: "{typography.label}"
    rounded: "{rounded.pill}"
    padding: "7px 16px"
  button-tool:
    backgroundColor: "{colors.glass}"
    textColor: "{colors.ink}"
    rounded: "{rounded.circle}"
    padding: "0px"
    size: "42px"
  button-link:
    textColor: "{colors.blue}"
    typography: "{typography.label}"
    rounded: "{rounded.pill}"
    padding: "4px"
  button-danger:
    textColor: "{colors.red}"
    typography: "{typography.label}"
    rounded: "{rounded.pill}"
    padding: "4px"
  field:
    backgroundColor: "{colors.bg}"
    textColor: "{colors.ink}"
    typography: "{typography.body}"
    rounded: "{rounded.field}"
    padding: "10px 12px"
  search:
    backgroundColor: "{colors.paper}"
    textColor: "{colors.ink}"
    rounded: "{rounded.pill}"
    padding: "0 14px"
    width: "252px"
  nav-current:
    backgroundColor: "{colors.active}"
    textColor: "{colors.blue}"
    typography: "{typography.action}"
    rounded: "{rounded.nav}"
    padding: "11px 14px"
  segment:
    textColor: "{colors.muted}"
    typography: "{typography.label}"
    rounded: "{rounded.segment}"
    padding: "4px 18px"
  segment-selected:
    backgroundColor: "{colors.active}"
    textColor: "{colors.ink}"
    rounded: "{rounded.segment}"
    padding: "4px 18px"
  panel:
    backgroundColor: "{colors.paper}"
    textColor: "{colors.ink}"
    typography: "{typography.body}"
    rounded: "{rounded.panel}"
    padding: "24px 28px"
  completion:
    width: "92px"
    textColor: "{colors.ink}"
---

# Design System: 安全监管

## Overview

**Creative North Star: "巡检记录簿"**

工作台沿用 Apple Design 的操作习惯，参考 Awesome DESIGN.md 的 Apple 条目。雾蓝侧栏标明当前位置，白色面板按组承载记录。现场缩略图与设备名称相邻，方便对照。

数字与单位分开排版，进度图旁保留计数。列表把颜色留给操作和状态，分隔线帮助视线沿同一行移动。

**Key Characteristics:**

- 系统字体搭配等宽数字。
- 蓝色主操作与圆形工具按钮。
- 状态图标和文字成对出现。

## Colors

- **Primary** 交互蓝用于链接、当前导航与焦点。进度蓝填充主按钮、进度条与完成环，主按钮悬停时转深蓝。
- **Secondary** 绿色表示成功，橙色标识隐患或部分失败，红色用于失败、危险操作和未读计数。
- **Neutral** 雾灰衬托白色面板，墨黑用于正文，灰蓝用于时间、单位和辅助说明。系统深色模式下，背景与面板转为深灰，文字和交互蓝提亮，主按钮保留蓝底白字。

**The Status Rule.** 任务状态同时显示图标和文字，颜色只作辅助。

## Typography

标题、正文与控件沿用同一套系统字体，中文回退到苹方或微软雅黑系列。标题略收字距，正文段落最大宽度为 72ch。统计数字采用等宽数字，单位跟随辅助文字的字号与颜色。页面标题在宽度降至 820、720、369px 时依次缩至 27、24、21px。

## Layout

安全监管大屏采用按行对齐的三列面板，1300px 以下转双列，900px 以下转单列。标题与范围说明并排，主指标使用分隔线组织。工程分布、监管区域、趋势为首行，项目状态、工单、排名为第二行，安责险、巡检和设备为第三行。手机优先显示监管区域。区县自动轮播间隔为 4 秒，统计刷新间隔为 30 秒。大屏工单显示项目名称、隐患与已销项数量、逾期和截止时间，批次流程通过文字入口查看。

桌面侧栏固定在左侧（244px），标题和内容共用居中容器（最大 1280px）。主区两侧留白随视口变化（24–76px）。标准面板内边距为上下 24px、左右 28px，表格由单元格控制留白。

桌面导航收放按钮位于侧栏右边缘，与顶部标志水平对齐。展开时箭头朝左，收起时朝右，圆形按钮随侧栏移动。菜单可独立滚动，标志、收放按钮和底部账号入口固定。收起后保留 76px 图标窄栏，菜单名称通过悬停提示和无障碍名称呈现，当前页面保持高亮。收放状态保存在当前浏览器，切换页面和刷新后沿用；存储不可用时仍可正常收放。≤820px 在标题左侧提供菜单按钮，保持文字完整的抽屉导航，支持关闭按钮、遮罩和 Escape 关闭，关闭后焦点返回菜单按钮。

桌面主动收起用 220ms，文字在前 70ms 淡出。展开用 260ms，文字等 70ms 再淡入。侧栏宽度、图标位置和正文左边距同步变化。首次加载、切换到手机布局或开启减少动态效果时直接呈现目标状态。

| 视口宽度 | 布局变化 |
| --- | --- |
| ≤1180px | 侧栏收至 210px，缩小缩略图和完成环。 |
| ≤1000px | 报告改为单列，表内进度保留计数、隐藏进度条。 |
| ≤820px | 导航转为抽屉，按钮最小高度增至 44px。 |
| ≤720px | 主区两侧各留 16px。表格按记录重排，进度条恢复。表单单列，对话框贴底。 |
| ≤369px | 隐藏新建按钮和统计项中的图标，保留文字。 |

## Elevation & Depth

面板和搜索框使用轻阴影，记录之间用 1px 细线分隔。侧栏叠加两处淡色光晕和背景模糊（28px），对话框使用更深的投影与模糊遮罩。开启减少透明度时，侧栏和浮层基底改用实色。开启减少动态效果时，关闭动画和过渡。

## Shapes

面板在手机上收至 16px 圆角。搜索框和操作按钮为胶囊形，刷新按钮与进度环为圆形。现场缩略图裁切铺满，报告中的图片按原比例缩放。线性图标使用圆端点和圆角连接。

## Components

- **按钮** 主操作配白字，次操作用浅灰底。按下缩至 97%，禁用时透明度为 48%。行内操作悬停时显示下划线。
- **输入** 普通字段使用浅底细边，键盘焦点外圈宽 3px、偏移 3px。搜索框将放大镜和输入区包在一起，聚焦时显示 2px 蓝色轮廓。
- **项目归属** 项目页按“市 → 区 → 项目”三级目录组织。市、区使用原生可折叠分组，逐级缩进并显示项目计数；支持全部展开、全部收起和键盘操作，返回列表时保留本次会话的展开状态。项目作为第三级保留原有表格操作，手机沿用带字段名的纵向记录。项目详情同时显示归属和负责单位；任务列表在项目名称下展示市区，跨项目批次保留全部归属，项目进度分别列出各项目的市、区。
- **导航与筛选** 当前导航以蓝字、实底和轻阴影标示。分段筛选的选中项用实底、加粗文字和短阴影。
- **安全监管大屏** 深蓝区域顶部显示自动刷新和轮播间隔，暂停键同时控制两项。相同筛选范围内，主指标显示相比上次刷新的增减，只有次要数据变化时在该项旁标注“已更新”。图表和表格在标题旁标注变化。区县切换时，选中行和页码立即同步，仅变化的区名或数值沿切换方向移动 8px，持续 240ms。系统开启减少动态效果时保留数据刷新、文字提示和手动切换，停止自动轮播。
- **完成环** 圆头蓝色弧线表示已处理台次占比，圆心显示百分比。已处理台次包含成功和失败，无设备时圆心显示破折号。
- **整改流程** 用进度条显示已完成节点及计数。桌面横排、窄屏纵排，绿色表示节点已处理，蓝色表示当前节点。AI 复核有结论时，节点显示“查看结果”。选择后在流程下方逐项展示本轮结论、仅供参考提示、模型、时间和可用的复核理由。未通过或需人工核实时，橙色提示图标与结论一起显示。切换节点后显示新选中步骤的内容。
- **隐患清单** 每条隐患在现场描述后展示规范要求、条款及需核实的条件。补充匹配的条款标为参考，检查标准保留检查用途。巡检照片用红框标出当前条目的 AI 定位，旁边有文字提示。放大后可切换原图。没有可靠坐标时显示原图和缺少定位的提示，整改后照片与设备抓拍保持原样。
- **整改工单与审核** 按项目编号和工单编号归组，每条工单独立展示完整项目名称、隐患总数、完成或待审核数量、最近未完成期限和节点分布。同一项目的不同工单分开呈现；展开时仅显示本工单的隐患。工单勾选与明细勾选联动，批量操作沿用每次最多 20 项的限制。
- **批量整改照片** 复核模型下方并排显示“批量选择照片”和已选张数。每条隐患展示项目名称、工单编号和对应的照片。点缩略图可放大核对，旁边显示可换行的文件名、更换和移除操作。批量补图只填空位。更换时先检查新照片，读取失败时在原缩略图旁提示，保留已选照片和说明。提交按钮固定在弹窗底部，检查完成前暂时禁用。
- **整改项目名称** 清单列表、清单详情、工单、审核、进度、共享流程和消息统一显示当前项目档案名称。历史清单在档案名称缺失时使用巡检快照，编号仅作为最后回退。名称与跳转权限分开处理；无项目详情权限时仍显示名称。有项目详情权限时显示可换行的名称链接，长名称在手机上完整展示。项目与工单编号继续用于身份和权限判断。
- **全工作台项目显示** 账号岗位、项目目录、巡检批次与每台设备的归属、网络计划、日志意见、人员授权、总览和导出均显示具体项目名称，统一使用 `projectName` 显示规则。多项目批次列出全部项目名称。名称未登记时明确提示，不使用裸编号顶替；项目档案中的独立编号栏和编辑字段保留编号。巡检 CSV 同时提供名称与编号列，网络计划名称不依赖摄像头是否可用。
- **数字员工对话** 第一屏用一张白色面板承载七个岗位的统一输入。岗位标题、快捷问题、输入和语音/朗读按层排列，消息区保持可滚动，长结果留在面板内，完整依据和人工判断打开原结果弹窗。项目不唯一时显示行内项目按钮；缺少隐患类别时显示分组选择器；巡检写入前先显示“执行巡检”和“取消”，不自动创建任务。手机首屏收起面板内的重复说明并缩短空白消息区，让输入区尽早出现。
- **数字员工历史会话** 历史栏位于对话面板左侧，桌面约 260px，可收起；可用宽度不足 1024px 时改为由聊天顶部的“历史会话”按钮打开抽屉。栏内从新建会话、搜索、日期分组（今天、昨天、更早）和会话项依次排列，当前项使用实底和白底细边高亮，更多菜单提供重命名和删除。聊天顶部显示当前标题和保存状态（正在发送、正在处理、已自动保存、结果未确认或处理失败）；旧消息只显示历史正文，当前待选项目和待确认操作由服务端最新上下文重新生成，历史控件不再执行。未发送草稿只在本次页面内按会话保留，新建入口另有独立草稿，刷新不恢复。搜索命中后加载命中前后的消息并高亮，可继续向上或向下补载并回到最新。
- **对话框** 宽度取 526px 与 94vw 的较小值，高度最多 90dvh。标题和操作栏滚动时保持可见。

## Do's and Don'ts

- Do 让进度图与具体计数同时可读。
- Do 为键盘操作保留清晰的焦点轮廓。
- Don't 把完成率当成成功率。
- Don't 为每条表格记录单独添加阴影。
