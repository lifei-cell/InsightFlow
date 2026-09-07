# v0.2.0 可控 Agent 验收报告

## 交付门禁

- [x] 自然语言解析结果为严格类型化意图，缺少指标、时间或出现不支持维度时进入澄清状态。
- [x] 查询、周期对比和根因下钻均编译为有界的类型化计划，单次最多执行 8 个步骤。
- [x] Agent 只依赖 `SemanticQueryPort`，所有查询均经过现有语义编译器与只读执行器。
- [x] 根因下钻使用前序结果生成受控过滤器，不接受模型或客户端提供的任意 SQL。
- [x] 每条数值结论绑定查询 ID、证据哈希、行号和字段选择器；响应模型会拒绝篡改或失联 Claim。
- [x] 澄清响应不执行查询，也不返回计划、执行轨迹或数值证据。
- [x] HTTP 接口 `POST /api/v1/agent/analyze` 覆盖成功、澄清和执行失败路径。

## 本地自动化验收

验收日期为 2026-09-07，环境为 Windows、Python 3.14.3、Docker PostgreSQL 17 Alpine，数据来自固定种子 CI Profile。

| 项目 | 结果 |
|---|---|
| Ruff | 零问题 |
| Mypy | 29 个源码文件零问题 |
| PostgreSQL 完整门禁 | 73 passed，零跳过 |
| 完整门禁覆盖率 | 88.56% branch coverage |
| Agent 意图 Golden Cases | 12/12 passed |
| Semantic Golden Cases | 30/30 passed |
| Semantic Golden Case 延迟 | 平均 25.182 ms，最大 55.131 ms |
| 根因 Ground Truth | `2026-08 -> 华东 -> 美妆 -> Douyin -> 促销折扣率上升 -> 毛利率下降`，完全命中 |
| 证据约束 | 6 次执行、6 份证据、15 条数值 Claim；全部 Query ID 可追溯 |

真实 PostgreSQL 验收问题为“2026年8月毛利为什么下降”。Agent 先执行整体环比，再按 `region -> category -> channel` 逐层下钻，并在命中切片中验证折扣率上升和毛利率下降；每一步只执行语义编译器生成的 `SELECT/WITH` 查询，最终路径与私有 Ground Truth 一致。

本报告只证明上述本地环境的功能验收结果。GitHub Actions 工作流沿用统一 `scripts/verify.ps1` 门禁，远端结果需在推送后单独确认。
