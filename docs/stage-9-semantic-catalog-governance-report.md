# 语义目录变更治理验收报告

验收日期：2026-09-10

## 交付范围

- 指标负责人、语义版本、active/deprecated 状态及废弃替代关系校验。
- 数据集精确 Schema 契约和 PostgreSQL Schema Drift 检测。
- 发布基线兼容性门禁，识别删改指标、数据集变化和版本遗漏。
- 新指标 Golden Case 覆盖门禁与 YAML 模板自动生成。
- 上游表/指标、下游指标、Golden Case 和 SQL 资产的血缘与影响报告。
- 本地与 CI 共用的 `scripts/verify.ps1` 全链路门禁。

## 本地验收结果

- Ruff、Mypy：通过，74 个源码文件无类型错误。
- Pytest：189 passed；PostgreSQL 用例零跳过。
- 分支覆盖率：86.53%，高于 80% 门禁。
- 目录版本 2，目录 SHA-256 为 `12d2bcb440f09ffe897b7a9c3f7182eb0914458d0c7b8a5541bbdb74c3264aad`。
- 发布基线兼容性通过；3 个数据集均无缺列、多列或类型漂移。
- 13 个 active 指标全部有 Golden Case；Semantic Golden Cases：31/31。
- Agent 公开/私有规则评测：220/220；关键数值事实：38/38；回归结论为 `promote`。
- 破坏性口径变更、版本遗漏、新指标缺少 Golden Case、血缘文档过期和 Schema 类型漂移均有自动化失败用例。

验收命令：

```powershell
./scripts/verify.ps1 `
  -Dsn "postgresql://insightflow:insightflow@127.0.0.1:54329/insightflow" `
  -PrivateAgentCases "evals/private/agent_nl.yaml" `
  -RequireDatabase
```

## 证据边界

以上只证明当前工作区连接本地 PostgreSQL 的代码、契约与集成验证。远程 CI、真实外部 LLM、发布审批、生产数据源和生产部署不在本次证据内；`semantic/catalog-baseline.yaml` 仍需由发布负责人在审查影响报告后更新。
