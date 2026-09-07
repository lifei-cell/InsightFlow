# v0.3.0 Agent 评测与会话治理验收报告

## 交付门禁

- [x] 公开自然语言评测集覆盖查询、对比、根因、澄清与两组多轮上下文。
- [x] 私有评测目录默认忽略案例文件，评测报告只暴露私有集聚合数据。
- [x] 意图准确率硬门禁不低于 90%，关键数值事实一致率硬门禁为 100%。
- [x] 会话、分析运行和反馈通过 V002 迁移持久化到 PostgreSQL。
- [x] 每次运行记录完整响应、上下文来源、证据以及 Prompt/模型/Parser/Planner/Answer/Catalog 版本。
- [x] 单次运行、会话运行列表和反馈接口完成成功与不存在路径测试。

## 本地自动化验收

验收日期为 2026-09-07，环境为 Windows、Python 3.14.3、Docker PostgreSQL 17 Alpine，数据来自固定种子 CI Profile。

| 项目 | 结果 |
|---|---|
| Ruff | 零问题 |
| Mypy | 32 个源码文件零问题 |
| PostgreSQL 完整门禁 | 79 passed，零跳过 |
| 完整门禁覆盖率 | 88.37% branch coverage |
| 公开自然语言意图 | 24/24，准确率 100% |
| 公开关键数值事实 | 8/8，精确一致率 100% |
| 公开/私有隔离测试 | 25 个案例聚合通过；私有逐例结果未输出 |
| Semantic Golden Cases | 30/30 passed |
| Semantic Golden Case 延迟 | 平均 26.267 ms，最大 66.401 ms |
| PostgreSQL 会话闭环 | 两轮上下文、运行回放、正向反馈写入通过 |

统一 `scripts/verify.ps1 -RequireDatabase` 会顺序执行静态检查、数据与数据库校验、Pytest、Semantic Golden Cases 和 Agent 自然语言质量门禁。任一准确率或事实一致率低于阈值都会失败。

本报告只证明上述本地环境的功能验收结果；远端 CI 结果需在推送后单独确认。
