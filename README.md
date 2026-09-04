# InsightFlow

InsightFlow 是面向电商经营分析场景的 Business Analytics Agent 项目。本版本完成阶段 0：建立可复现、可查询、可验证的数据与指标基础，不包含 LLM 或 Agent 实现。

## 已交付

- 订单头/订单明细分离的 7 张业务表及 PostgreSQL 分析视图。
- GMV、Revenue、Gross Profit、Gross Margin、AOV、Refund Rate、CAC、CVR、ROI、ROAS 统一指标契约。
- 固定种子的 CI/百万级数据生成器，支持 CSV 和 Parquet。
- 可验证的 2026 年 8 月利润异常及私有 Ground Truth。
- 24 条基础分析 SQL、数据质量测试和 PostgreSQL 集成测试。

## 快速开始

要求 Python 3.12+、Docker Desktop。

```powershell
python -m pip install -e ".[dev]"
python -m insightflow_data generate --profile ci --format csv,parquet
docker compose up -d postgres
python -m insightflow_data load --profile ci --dsn "postgresql://insightflow:insightflow@127.0.0.1:54329/insightflow"
python -m insightflow_data validate --profile ci --dsn "postgresql://insightflow:insightflow@127.0.0.1:54329/insightflow"
python -m pytest
```

百万级数据生成到 Git 忽略目录：

```powershell
python -m insightflow_data generate --profile full --format csv,parquet
```

兼容计划约定的脚本入口：

```powershell
python scripts/generate_demo_data.py --profile ci --format csv,parquet
```

## 数据约定

- 统计周期：2025-09-01 至 2026-08-31。
- 业务时区：Asia/Shanghai；数据库时间字段使用 `TIMESTAMPTZ`。
- 内部金额使用整数分；CSV、Parquet 和 PostgreSQL 对外使用两位小数人民币金额。
- 有效订单状态：`PAID`、`SHIPPED`、`COMPLETED`。
- `data/generated/` 可随时重建且不进入 Git；`data/fixtures/ci/` 保存已验收的小型制品。
- Ground Truth 位于制品的 `ground_truth/`，仅供测试和评测，不加载到业务数据库。

更多信息见 [数据模型](docs/data-model.md)、[指标口径](docs/metrics.md)、[Ground Truth](docs/ground-truth.md) 和 [验收报告](docs/acceptance-report.md)。
