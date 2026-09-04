# 阶段 1 验收报告

## 功能门禁

- [x] 指标 YAML 可执行且通过启动时完整性校验。
- [x] Query、Compare、Drill-down、Metrics、Health API 完成。
- [x] 未知指标、跨数据集指标、不支持维度和非法排序被拒绝。
- [x] 过滤值参数化，数据库事务强制只读并设置 5 秒超时。
- [x] 响应返回指标口径、SQL、参数、数据源、耗时和证据哈希。
- [x] 30 条 Golden Cases 全部编译并在 PostgreSQL 实际执行。
- [x] 8 月利润根因三级下钻依次命中华东、美妆、Douyin。
- [x] 百万订单全量评测最大查询延迟低于 5 秒超时门禁。
- [x] 提交并创建 Git Tag `v0.1-semantic-query`。

## 自动化验收

| 项目 | 结果 |
|---|---|
| 无数据库单元/API 测试 | 27 passed，8 个数据库用例按配置跳过 |
| PostgreSQL 完整测试 | 36 passed，零跳过、零警告 |
| Golden Cases | 30/30 执行成功 |
| CI Ground Truth 对账 | 8 月 GMV 与 Gross Profit 精确一致 |
| 安全测试 | SQL 注入值不进入 SQL；范围、行数、维度、数据集边界生效 |

验收数据库为 Docker PostgreSQL 17 Alpine，数据来自阶段 0 固定种子 CI 制品。

百万订单全量数据额外执行 30 条 Golden Cases：30/30 通过，平均查询延迟 372.857 ms，最大查询延迟 1,892.972 ms，未触发 5 秒超时。
