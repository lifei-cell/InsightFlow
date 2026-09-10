# Semantic Query Engine

## 架构

```text
HTTP API
  → Pydantic 请求边界
  → SemanticCatalog 指标/维度白名单
  → SemanticSqlCompiler 参数化 SQL
  → PostgresExecutor 只读事务与超时
  → QueryResponse 数据、口径、SQL、参数、证据哈希
```

客户端不能提交 SQL、表名、字段名或表达式。所有可执行表达式来自版本化的 `semantic/metrics.yaml`，请求只引用稳定的指标和维度 ID。

## 公共接口

| 接口 | 用途 |
|---|---|
| `GET /health` | 进程、语义目录和数据库状态 |
| `GET /api/v1/semantic/metrics` | 查询可用指标、维度、单位和目录版本 |
| `POST /api/v1/analytics/query` | 单周期聚合查询 |
| `POST /api/v1/analytics/compare` | 当前周期与基准周期对比 |
| `POST /api/v1/analytics/drill-down` | 按一个维度下钻，可选周期对比 |

基础查询请求：

```json
{
  "metrics": ["gmv", "gross_profit"],
  "dimensions": ["region"],
  "time_range": {"start": "2026-08-01", "end": "2026-08-31"},
  "filters": [{"dimension": "channel", "operator": "eq", "value": "Douyin"}],
  "order_by": [{"field": "gross_profit", "direction": "desc"}],
  "limit": 20
}
```

周期对比请求：

```json
{
  "metric": "gross_profit",
  "dimensions": ["region"],
  "current": {"start": "2026-08-01", "end": "2026-08-31"},
  "baseline": {"start": "2026-07-01", "end": "2026-07-31"},
  "limit": 20
}
```

对比结果包含 `baseline_value`、`current_value`、`change`、`absolute_change` 和 `change_rate`，默认按变化绝对值降序。

## 安全约束

- 一次请求最多 5 个指标、5 个维度、10 个过滤条件和 1000 行结果。
- 查询时间范围最多 367 个自然日；对比周期禁止重叠。
- 指标必须属于同一数据集，所有维度必须被每个指标显式支持。
- 过滤值始终作为 Psycopg 参数传递，不进入 SQL 文本。
- 执行器仅接受编译器生成的单条 `SELECT/WITH`，事务强制 `READ ONLY`，默认超时 5 秒。
- Schema 创建 `insightflow_reader` 只读角色；生产服务账号应继承该角色，不应使用数据装载账号。
- 服务输出不含结果明细的结构化审计日志；超时可通过 `INSIGHTFLOW_STATEMENT_TIMEOUT_MS` 调整，范围为 100～30000 毫秒。

## Evidence Grounding

每次响应包含：

- 语义目录 SHA-256。
- 实际执行 SQL 与参数。
- 数据源关系、结果行数、执行耗时。
- 指标名称、定义、公式、单位和维度范围。
- 由目录、SQL、参数和结果共同计算的证据 SHA-256。

相同目录、SQL、参数和结果会产生相同证据哈希；`query_id` 只用于单次请求追踪。

## Golden Case 评测

```powershell
insightflow-eval --dsn "postgresql://insightflow:insightflow@127.0.0.1:54329/insightflow"
```

评测器执行 `evals/golden_cases.yaml` 中的 31 个结构化案例，校验非空结果、行数限制和根因下钻首行，并汇总平均/最大查询延迟及每个案例的证据哈希。使用 `--output artifacts/eval-report.json` 可保存报告。
