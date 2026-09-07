# InsightFlow

InsightFlow 是面向电商经营分析场景的 Business Analytics Agent 项目。当前完成阶段 2：在可复现数据、可执行语义层和工程基线之上，提供可控的自然语言意图解析、类型化计划、周期对比、自动根因下钻、澄清与可追溯答案。当前版本使用确定性解析器，尚不接入外部 LLM。

## 已交付

- 订单头/订单明细分离的 7 张业务表及 PostgreSQL 分析视图。
- GMV、Revenue、Gross Profit、Gross Margin、Discount Rate、AOV、Refund Rate、CAC、CVR、ROI、ROAS 等统一指标契约。
- 固定种子的 CI/百万级数据生成器，支持 CSV 和 Parquet。
- 可验证的 2026 年 8 月利润异常及私有 Ground Truth。
- 24 条基础分析 SQL、数据质量测试和 PostgreSQL 集成测试。
- 结构化 Semantic Query Engine，禁止客户端提交任意 SQL。
- 查询、周期对比和维度下钻 API，每次响应携带指标口径与证据哈希。
- 30 条 Golden Cases，覆盖销售、利润、退款、营销、流量和根因下钻。
- SQL 版本迁移、Ruff、Mypy、80% 分支覆盖率门禁及 PostgreSQL CI 全链路验收。
- 自然语言 Agent API；所有执行步骤只能调用语义查询服务，数值 Claim 必须绑定查询证据。
- 自动根因链支持销售、营销和流量数据集，并使用前序结果构造受控下钻过滤器。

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

自然语言分析：

```powershell
$body = @{ question = "2026年8月毛利为什么下降" } | ConvertTo-Json
Invoke-RestMethod `
  -Method Post `
  -Uri "http://127.0.0.1:8000/api/v1/agent/analyze" `
  -ContentType "application/json" `
  -Body $body
```

回答包含类型化 `intent`、完整 `plan`、实际执行 `traces`、查询 `evidence` 和逐项 `claims`。若指标或时间不明确，接口返回 `needs_clarification`，且不会执行查询。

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

更多信息见 [可控 Agent 核心](docs/controlled-agent.md)、[v0.2.0 验收](docs/stage-2-acceptance-report.md)、[工程基线](docs/engineering-baseline.md)、[v0.1.1 验收](docs/stage-1.1-acceptance-report.md)、[Semantic Query Engine](docs/semantic-query-engine.md)、[数据模型](docs/data-model.md)、[指标口径](docs/metrics.md)、[Ground Truth](docs/ground-truth.md)、[阶段 0 验收](docs/acceptance-report.md) 和 [阶段 1 验收](docs/stage-1-acceptance-report.md)。
