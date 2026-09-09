# 异步分析任务

异步任务层将长时间根因分析从 HTTP 请求生命周期中解耦。提交接口只负责校验身份、会话所有权和预算，然后由有界后台工作线程执行现有 `ControlledAgentService`；分析仍然只能经过语义目录、参数化编译器和只读 PostgreSQL。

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

取消采用协作式检查点：在意图解析后、每个查询前后检查。已经发往 PostgreSQL 的查询不会被强制终止，但仍受 `statement_timeout` 约束；取消后不再启动后续步骤。应用正常关闭时会向本实例中的活动任务发出取消信号并等待安全收口。

## 持久化与安全

V004 在 `agent.analysis_jobs` 中保存脱敏请求、租户和用户、预算、步骤快照、重试关系、结果 `analysis_id` 与保留期限。读取、取消和重试都必须同时匹配当前 `tenant_id + user_id`，越权访问与资源不存在统一返回 404。

PostgreSQL 模式用于跨 HTTP 请求保存状态；无数据库的测试/嵌入模式使用线程安全内存实现。当前执行器是单应用实例内的有界线程池，不提供进程崩溃后的自动续跑；多实例部署需要在后续将 `AnalysisJobStore` 和调度层替换为具备租约的外部队列/Worker，API 与步骤契约无需改变。
