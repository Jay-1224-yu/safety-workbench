# AI 验证与离线评测

本地回归检查图像质量门槛、缺陷类别映射、引用匹配、建议来源、审批隔离和业务状态。**通过这些检查不能推导出真实工地的识别准确率。**

| 可复现检查 | 本地演示的预期结果 |
| --- | --- |
| 视觉样例 | 同一项目两台设备生成两条独立隐患，原图与标注图可分别读取 |
| 依据核对 | 临边与洞口分别匹配清单中的对应条款，切换到范围外项目后不返回这份清单 |
| 数字讲解员 | 提问临边防护时返回相关原文，不混入洞口盖板内容，会话可恢复 |
| 整改 | 不同工单可分别处理。批量证据数量不一致时不写入，旧轮次不得替代新轮次审批 |

以上可通过 `python -m tools.lab demo-check` 重新执行。视觉与文字云服务未被调用。模型触发、网络错误、短信异常等分支由测试替身覆盖。

## 真实场景如何评测

只在获得授权的独立环境评测。先由人工核对样本，记录正确、误报、漏报和已核验无隐患画面。按项目切分开发与评估集，避免同一场景跨集合。候选输出需包含评估分区的所有画面，即使未检测到对象也要提供空数组。

```powershell
.\.venv\Scripts\python.exe hazard_evaluation.py prepare output/reviewed.json -o output/dataset.json
.\.venv\Scripts\python.exe hazard_evaluation.py score output/dataset.json --split evaluation
.\.venv\Scripts\python.exe hazard_evaluation.py score output/dataset.json --candidate output/candidate.json --split evaluation
```

命令中的文件由有权限的评测人员在本地准备，`output/` 不随仓库提交。分类统计包含已标注目标召回率、已核实预测中的误报比例与未核实预测数量。未核实项不能直接视为误报。另记录样本数量、图像质量、重复事件、请求耗时和账单成本，按场景复查。当前发布版不提供未经实测的模型精度、端到端延迟或成本承诺。
