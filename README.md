# InsightFlow

InsightFlow 是面向电商经营分析场景的 Business Analytics Agent 项目。当前完成阶段 1 及 v0.1.1 工程基线：在可复现数据基础上提供可执行语义层、安全查询 API、周期对比、维度下钻和证据链；尚不包含 LLM 或 Agent Planner。

## 已交付

- 订单头/订单明细分离的 7 张业务表及 PostgreSQL 分析视图。
- GMV、Revenue、Gross Profit、Gross Margin、AOV、Refund Rate、CAC、CVR、ROI、ROAS 统一指标契约。
- 固定种子的 CI/百万级数据生成器，支持 CSV 和 Parquet。
- 可验证的 2026 年 8 月利润异常及私有 Ground Truth。
- 24 条基础分析 SQL、数据质量测试和 PostgreSQL 集成测试。
- 结构化 Semantic Query Engine，禁止客户端提交任意 SQL。
- 查询、周期对比和维度下钻 API，每次响应携带指标口径与证据哈希。
- 30 条 Golden Cases，覆盖销售、利润、退款、营销、流量和根因下钻。
- SQL 版本迁移、Ruff、Mypy、80% 分支覆盖率门禁及 PostgreSQL CI 全链路验收。

## 快速开始

要求 Python 3.12+、Docker Desktop。

```powershell
python -m pip install -r requirements.lock
python -m pip install --no-deps -e .
python -m insightflow_data generate --profile ci --format csv,parquet
docker compose up -d postgres
python -m insightflow_data load --profile ci --dsn "postgresql://insightflow:insightflow@127.0.0.1:54329/insightflow"
python -m insightflow_data validate --profile ci --dsn "postgresql://insightflow:insightflow@127.0.0.1:54329/insightflow"
python -m pytest
```

独立执行数据库迁移：

```powershell
insightflow-data migrate --dsn "postgresql://insightflow:insightflow@127.0.0.1:54329/insightflow"
```

启动查询 API：

```powershell
$env:INSIGHTFLOW_DATABASE_DSN="postgresql://insightflow:insightflow@127.0.0.1:54329/insightflow"
insightflow-api
```

API 文档启动后位于 `http://127.0.0.1:8000/docs`。示例查询：

```powershell
$body = @{
  metrics = @("gross_profit")
  dimensions = @("region")
  time_range = @{ start = "2026-08-01"; end = "2026-08-31" }
} | ConvertTo-Json -Depth 4
Invoke-RestMethod -Method Post -Uri "http://127.0.0.1:8000/api/v1/analytics/query" -ContentType "application/json" -Body $body
```

运行 Golden Case 评测：

```powershell
insightflow-eval --dsn "postgresql://insightflow:insightflow@127.0.0.1:54329/insightflow"
```

百万级数据生成到 Git 忽略目录：

```powershell
python -m insightflow_data generate --profile full --format csv,parquet
```

兼容计划约定的脚本入口：

```powershell
python scripts/generate_demo_data.py --profile ci --format csv,parquet
```

运行统一工程质量门禁：

```powershell
# 快速门禁：静态检查、制品校验、单元测试和覆盖率
./scripts/verify.ps1

# 完整门禁：额外执行迁移、PostgreSQL 集成测试和 30 条 Golden Cases
./scripts/verify.ps1 `
  -Dsn "postgresql://insightflow:insightflow@127.0.0.1:54329/insightflow" `
  -RequireDatabase
```

## 数据约定

- 统计周期：2025-09-01 至 2026-08-31。
- 业务时区：Asia/Shanghai；数据库时间字段使用 `TIMESTAMPTZ`。
- 内部金额使用整数分；CSV、Parquet 和 PostgreSQL 对外使用两位小数人民币金额。
- 有效订单状态：`PAID`、`SHIPPED`、`COMPLETED`。
- `data/generated/` 可随时重建且不进入 Git；`data/fixtures/ci/` 保存已验收的小型制品。
- Ground Truth 位于制品的 `ground_truth/`，仅供测试和评测，不加载到业务数据库。

更多信息见 [工程基线](docs/engineering-baseline.md)、[v0.1.1 验收](docs/stage-1.1-acceptance-report.md)、[Semantic Query Engine](docs/semantic-query-engine.md)、[数据模型](docs/data-model.md)、[指标口径](docs/metrics.md)、[Ground Truth](docs/ground-truth.md)、[阶段 0 验收](docs/acceptance-report.md) 和 [阶段 1 验收](docs/stage-1-acceptance-report.md)。
