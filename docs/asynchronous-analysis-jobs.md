# 异步分析任务

异步任务层将长时间根因分析从 HTTP 请求生命周期中解耦。PostgreSQL 模式下 API 只负责校验身份、会话所有权和预算并写入队列，独立 `insightflow-worker` 进程执行现有 `ControlledAgentService`；分析仍然只能经过语义目录、参数化编译器和只读 PostgreSQL。

## API

| 方法 | 路径 | 说明 |
| --- | --- | --- |
| `POST` | `/api/v1/agent/jobs` | 提交任务，返回 `202` 和任务快照 |
| `GET` | `/api/v1/agent/jobs/{job_id}` | 查询状态、步骤进度、预算消耗和结果 ID |
| `POST` | `/api/v1/agent/jobs/{job_id}/cancel` | 请求协作取消；重复调用安全 |
| `POST` | `/api/v1/agent/jobs/{job_id}/retry` | 为失败、取消或超时任务创建新尝试 |

提交载荷沿用同步 Agent 的 `question`、`as_of` 和可选 `session_id`，并增加：

```json
{
  "question": "2026年8月毛利为什么下降",
  "budget": {
    "max_steps": 8,
    "timeout_seconds": 120
  }
}
```

- `max_steps` 范围 1～8。计划超过预算时不会执行任何查询，任务以 `step_budget_exceeded` 失败。
- `timeout_seconds` 范围 1～900，覆盖意图解析、计划和全部查询步骤。
- 重试会生成新的 `job_id`，并记录 `retry_of_job_id` 和递增的 `attempt`；成功任务不能重试。

## 状态与取消语义

任务状态依次为 `queued → running → completed`，取消中的任务为 `cancel_requested`，终态还包括 `failed`、`cancelled` 和 `timed_out`。每个计划步骤独立记录 `queued`、`running`、`completed`、`skipped` 或 `failed`，并携带开始时间、完成时间和耗时。

取消采用协作式检查点：在意图解析后、每个查询前后检查。已经发往 PostgreSQL 的查询不会被强制终止，但仍受 `statement_timeout` 约束；取消后不再启动后续步骤。Worker 正常关闭时停止领取新任务并等待已领取任务安全收口，不改变用户可见的取消状态。

## 多实例租约与恢复

- Worker 使用 `FOR UPDATE SKIP LOCKED` 原子领取最早可执行任务，多实例不会同时成功领取同一行。
- 每次领取生成随机 `lease_token`，所有步骤更新、重试和完成操作都必须携带该 token，并要求租约尚未过期。
- Worker 周期性更新 `heartbeat_at` 和 `lease_expires_at`；崩溃后其他 Worker 可领取过期任务，`recovery_count` 随之增加。
- 陈旧 Worker 的 fencing token 更新行数为零并停止执行，不能覆盖新 Worker 的状态。
- 进程关闭只停止领取并等待已领取任务收口，不会把部署关闭误记为用户取消。
- 分析运行使用唯一 `source_job_id` 幂等保存。系统语义是至少一次执行、结果至多写入一次，不宣称分布式 exactly-once。

临时 PostgreSQL 查询故障最多自动尝试 `INSIGHTFLOW_AGENT_JOB_MAX_ATTEMPTS` 次，使用 `available_at` 和指数退避重新入队；语义错误、鉴权错误和预算超限不自动重试。手动重试仍会创建带 `retry_of_job_id` 的新任务。

生产参数：

| 环境变量 | 默认值 | 说明 |
| --- | ---: | --- |
| `INSIGHTFLOW_AGENT_JOB_WORKERS` | 2 | 单进程并发数，范围 1～16 |
| `INSIGHTFLOW_AGENT_JOB_POLL_SECONDS` | 0.25 | 空队列轮询间隔 |
| `INSIGHTFLOW_AGENT_JOB_LEASE_SECONDS` | 60 | 租约时间 |
| `INSIGHTFLOW_AGENT_JOB_HEARTBEAT_SECONDS` | 10 | 心跳间隔，必须小于租约 |
| `INSIGHTFLOW_AGENT_JOB_MAX_ATTEMPTS` | 3 | 临时故障自动尝试上限 |
| `INSIGHTFLOW_AGENT_JOB_RETRY_BASE_SECONDS` | 1 | 指数退避基数 |
| `INSIGHTFLOW_AGENT_EMBEDDED_WORKER` | false | PostgreSQL API 是否内嵌 Worker，仅建议开发使用 |

## 持久化与安全

V004 在 `agent.analysis_jobs` 中保存脱敏请求、租户和用户、预算、步骤快照、重试关系、结果 `analysis_id` 与保留期限。读取、取消和重试都必须同时匹配当前 `tenant_id + user_id`，越权访问与资源不存在统一返回 404。

PostgreSQL 是任务状态和租约的唯一事实源；无数据库的测试/嵌入模式使用线程安全内存实现。当前方案适合经营分析类中低吞吐任务，避免额外引入 Redis/Celery 双写。若未来达到高频跨服务调度，可引入消息代理作为唤醒通道，但任务最终状态仍应以 PostgreSQL 为准。
