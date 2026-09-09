# 异步分析任务验收报告

验收日期：2026-09-09

## 交付范围

- 新增提交、进度查询、取消和重试四类异步任务 API，提交立即返回 `202 Accepted`。
- 根因分析在有界后台线程中执行，不再占用原始 HTTP 请求生命周期。
- 任务记录完整计划步骤、活动步骤、完成比例、步骤耗时和最终分析运行 ID。
- 每次任务限制 1～8 个步骤和 1～900 秒总执行时间；超限停止后续查询并返回稳定错误码。
- 取消覆盖排队和运行中任务；重试生成新任务并保留前序任务及尝试次数。
- V004 将脱敏请求、预算、步骤状态和结果关联持久化到 PostgreSQL，并按租户及用户过滤全部操作。

## 验收结果

- Ruff、Mypy：通过，55 个源码文件无类型错误。
- Pytest：150 passed，数据库用例零跳过。
- 分支覆盖率：88.64%，高于 80% 门禁。
- V001～V004 迁移、数据装载与 PostgreSQL 对账：通过。
- 异步任务 PostgreSQL 完成、取消、重试和步骤持久化：通过。
- Semantic Golden Cases：30/30。
- Agent 公开/私有评测：220/220；关键数值事实：38/38。

验收命令：

```powershell
./scripts/verify.ps1 `
  -Dsn "postgresql://insightflow:insightflow@127.0.0.1:54329/insightflow" `
  -PrivateAgentCases "evals/private/agent_nl.yaml" `
  -RequireDatabase
```

## 边界

本阶段保证任务跨 HTTP 请求持续执行、状态持久化以及应用正常关闭时安全取消。当前 Worker 属于单应用实例内线程池；进程崩溃自动恢复和多实例抢占需要后续接入带租约的外部队列。
