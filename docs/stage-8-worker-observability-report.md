# Worker 可观测性验收报告

验收日期：2026-09-10

## 交付范围

- 无额外运行时依赖的 Prometheus 文本指标注册表。
- 独立 Worker 指标端口与嵌入式 API `/metrics`。
- Store 级队列深度、最老等待与崩溃恢复识别。
- Runner 级终态、执行耗时、续租失败、自动重试与失败原因。
- Worker 专用 Provider、数据库和可调度排队耗时直方图。
- 低基数标签约束、PromQL 成功率/失败率/P95 查询及告警建议。

## 本地验收结果

- Ruff、Mypy：通过，70 个源码文件无类型错误。
- Pytest：177 passed；PostgreSQL 用例零跳过。
- 分支覆盖率：86.35%，高于 80% 门禁。
- 独立 HTTP 指标端口、API `/metrics`、直方图、自动重试、失败原因、续租失败、租约恢复和内存/PostgreSQL 队列快照均有自动化覆盖。
- Semantic Golden Cases：30/30。
- Agent 公开/私有规则评测：220/220；关键数值事实：38/38；回归结论为 `promote`。

验收命令：

```powershell
./scripts/verify.ps1 `
  -Dsn "postgresql://insightflow:insightflow@127.0.0.1:54329/insightflow" `
  -PrivateAgentCases "evals/private/agent_nl.yaml" `
  -RequireDatabase
```

## 证据边界

以上为当前工作区和本地 PostgreSQL 的代码与集成验证。尚未接入真实生产 Prometheus/Grafana，也未用生产流量校准 SLO 和告警阈值；真实外部 LLM、远程 CI、发布和生产部署不在本次证据内。
