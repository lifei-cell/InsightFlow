# 生产级异步分析 Worker 验收报告

验收日期：2026-09-09

## 交付范围

- API、任务执行器和 Worker 解耦；PostgreSQL 模式默认由独立 `insightflow-worker` 进程消费任务。
- 使用 `FOR UPDATE SKIP LOCKED` 与租约机制实现多 Worker 互斥抢占、心跳续租和进程崩溃后的任务恢复。
- 所有运行中写操作校验 fencing token，过期 Worker 无法覆盖新 Worker 的状态。
- 查询暂时性故障按指数退避自动重试；人工重试仍创建可追踪的新任务。
- 分析结果以 `source_job_id` 幂等落库，避免租约交接造成重复结果。
- 排队任务取消立即终止，运行中任务协作取消；Worker 关闭不再错误地取消持久化任务。
- 过期数据清理由 Worker 定时执行，不占用任务提交和查询热路径。

## 验收结果

- Ruff、Mypy：通过，69 个源码文件无类型错误。
- Pytest：172 passed，数据库用例零跳过。
- 分支覆盖率：86.31%，高于 80% 门禁。
- V001～V006 迁移、数据装载与 PostgreSQL 对账：通过。
- 多 Worker 互斥抢占、租约过期恢复、旧 token 隔离、自动重试、结果幂等和安全关闭：通过。
- Semantic Golden Cases：30/30。
- Agent 规则评测：220/220；关键数值事实：38/38；回归结论为 `promote`。

验收命令：

```powershell
./scripts/verify.ps1 `
  -Dsn "postgresql://insightflow:insightflow@127.0.0.1:54329/insightflow" `
  -PrivateAgentCases "evals/private/agent_nl.yaml" `
  -RequireDatabase
```

## 运行方式

API 与 Worker 使用同一数据库连接配置，分别启动：

```powershell
insightflow-api
insightflow-worker
```

Worker 并发数、轮询周期、租约、心跳和最大自动尝试次数均可通过 `.env.example` 中的 `INSIGHTFLOW_AGENT_JOB_*` 参数调整。

## 证据边界

以上结果来自当前本地工作区连接 PostgreSQL 的完整门禁。真实外部 LLM Provider 评测、远程 CI、推送、发布与生产部署不在本次验收证据内。
