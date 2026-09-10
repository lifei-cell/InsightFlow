# InsightFlow

InsightFlow 是面向电商经营分析场景的 Business Analytics Agent 项目。当前发布版本为 v0.6.0，覆盖 Provider 治理、异步分析任务与 Worker 可观测性，并保持全部查询由语义编译器执行。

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
- 异步分析任务支持进度查询、步骤级状态、协作取消、失败重试，以及步骤数和总时长预算。
- Agent 会话、分析运行与反馈持久化；每次运行携带完整组件版本与证据快照。
- 公开/私有自然语言评测集物理隔离，门禁要求意图准确率不低于 90%、关键数值事实一致率为 100%。
- LLM 只能返回目录约束的类型化意图，不接收数据库连接、执行工具、查询轨迹或 SQL；输出不合规时自动降级到规则引擎。
- OpenAI Responses Provider 使用严格 JSON Schema、短超时和有界重试；每次响应记录实际选用的 Provider、模型、尝试次数和降级原因。
- 评测按查询、周期对比、根因分别统计，并对对抗、多轮场景建立独立 90% 门禁；澄清召回率单列，关键事实要求 100%。
- 所有 `/api/v1` 接口强制 Bearer 鉴权；会话、运行和反馈均绑定不可由请求体伪造的租户及用户身份。
- 跨租户、同租户跨用户访问统一按资源不存在拒绝；会话历史使用绑定身份的防篡改游标分页。
- 问题和反馈在进入外部 LLM、响应及持久化前执行敏感字段脱敏；内置服务关闭访问日志，记录默认保留 180 天并自动清理。
- 反馈要求 `Idempotency-Key`；相同载荷重放返回同一记录，不同载荷复用键返回冲突。
- 轻量分析工作台串联异步提问、多轮追问、证据验证、反馈、收藏、导出和限时分享。
- 跨会话分析历史、指标口径解释，以及可立即检查并在工作台自动检查到期项的异常订阅。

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
$env:INSIGHTFLOW_AUTH_TOKENS='[{"token":"replace-with-at-least-16-characters","tenant_id":"10000000-0000-0000-0000-000000000001","user_id":"20000000-0000-0000-0000-000000000001"}]'
$env:INSIGHTFLOW_CURSOR_SECRET="replace-with-at-least-32-characters"
$env:INSIGHTFLOW_AGENT_RETENTION_DAYS="180"
insightflow-api
```

API 文档启动后位于 `http://127.0.0.1:8000/docs`。示例查询：

面向业务用户的轻量工作台位于 `http://127.0.0.1:8000/workbench`，访问令牌只保存在当前浏览器会话中。分享链接使用 URL Fragment 携带令牌，服务端页面请求和代理日志不会直接看到分享凭据。完整说明见 [分析工作台](docs/analysis-workbench.md)。

```powershell
$body = @{
  metrics = @("gross_profit")
  dimensions = @("region")
  time_range = @{ start = "2026-08-01"; end = "2026-08-31" }
} | ConvertTo-Json -Depth 4
$headers = @{ Authorization = "Bearer replace-with-at-least-16-characters" }
Invoke-RestMethod -Method Post -Uri "http://127.0.0.1:8000/api/v1/analytics/query" -Headers $headers -ContentType "application/json" -Body $body
```

自然语言分析：

```powershell
$body = @{ question = "2026年8月毛利为什么下降" } | ConvertTo-Json
Invoke-RestMethod `
  -Method Post `
  -Uri "http://127.0.0.1:8000/api/v1/agent/analyze" `
  -Headers $headers `
  -ContentType "application/json" `
  -Body $body
```

回答包含类型化 `intent`、完整 `plan`、实际执行 `traces`、查询 `evidence` 和逐项 `claims`。若指标或时间不明确，接口返回 `needs_clarification`，且不会执行查询。

语义目录为每个指标声明负责人、语义版本和 active/deprecated 状态，并为每个执行数据集维护 Schema 契约。完整门禁会检查发布基线兼容性、PostgreSQL Schema Drift、active 指标 Golden Case 覆盖，以及生成指标血缘和影响范围报告，详见 [语义目录变更治理](docs/semantic-catalog-governance.md)。

根因分析等长任务使用异步接口，提交后立即返回 `202 Accepted`：

```powershell
$job = Invoke-RestMethod `
  -Method Post `
  -Uri "http://127.0.0.1:8000/api/v1/agent/jobs" `
  -Headers $headers `
  -ContentType "application/json" `
  -Body (@{
    question = "2026年8月毛利为什么下降"
    budget = @{ max_steps = 8; timeout_seconds = 120 }
  } | ConvertTo-Json -Depth 4)

Invoke-RestMethod -Headers $headers -Uri "http://127.0.0.1:8000/api/v1/agent/jobs/$($job.job_id)"
Invoke-RestMethod -Method Post -Headers $headers -Uri "http://127.0.0.1:8000/api/v1/agent/jobs/$($job.job_id)/cancel"
Invoke-RestMethod -Method Post -Headers $headers -Uri "http://127.0.0.1:8000/api/v1/agent/jobs/$($job.job_id)/retry"
```

任务进度包含全部计划步骤、当前活动步骤、完成比例、已用/剩余时间及最终 `analysis_id`。取消为协作式取消：当前只读 SQL 最多执行到语句超时，后续步骤不会启动。

PostgreSQL 模式下 API 默认只入队，需要单独启动可水平扩展的 Worker：

```powershell
# 终端一
insightflow-api

# 终端二；可启动多个实例
insightflow-worker
```

Worker 使用 `FOR UPDATE SKIP LOCKED`、有界租约、心跳和 fencing token 防止重复抢占及陈旧写入；进程崩溃后，其他 Worker 会回收过期租约。分析结果按 `source_job_id` 幂等保存，临时数据库查询故障按指数退避自动重试。单进程开发可设置 `INSIGHTFLOW_AGENT_EMBEDDED_WORKER=true`。详细契约见 [生产级异步分析](docs/asynchronous-analysis-jobs.md)。

独立 Worker 默认在 `127.0.0.1:9464/metrics` 暴露 Prometheus 指标；嵌入式 Worker 使用 API 的 `/metrics`。指标覆盖队列深度/最老等待、任务结果与耗时直方图、续租失败、崩溃恢复、自动重试/失败原因，以及 Provider、数据库和排队耗时。部署多个本机进程时应为每个实例分配不同端口；完整指标与 PromQL 见 [Worker 可观测性](docs/worker-observability.md)。

默认使用规则引擎。启用 OpenAI 意图 Provider：

```powershell
$env:INSIGHTFLOW_LLM_PROVIDER="openai"
$env:OPENAI_API_KEY="..."
$env:INSIGHTFLOW_LLM_API_KEY_SECRET_REF="env:OPENAI_API_KEY"
$env:INSIGHTFLOW_LLM_EGRESS_ENABLED="true"
$env:INSIGHTFLOW_LLM_VENDOR_ID="openai"
$env:INSIGHTFLOW_LLM_MODEL="gpt-5-mini"
$env:INSIGHTFLOW_LLM_BASE_URL="https://api.openai.com"
$env:INSIGHTFLOW_LLM_TIMEOUT_SECONDS="2"
$env:INSIGHTFLOW_LLM_MAX_ATTEMPTS="3"
insightflow-api
```

`INSIGHTFLOW_LLM_EGRESS_ENABLED` 默认关闭，未显式开启时不会访问供应商。密钥引用支持 `env:变量名` 和 `file:挂载文件路径`；生产环境建议由 Secret Manager 注入环境变量或只包含密钥值的只读挂载文件。OpenAI Responses 兼容服务通过 `INSIGHTFLOW_LLM_BASE_URL` 接入，基址末尾不要重复填写 `/v1`。

Provider 治理参数位于 [config/provider_governance.yaml](config/provider_governance.yaml)，可用同名 `INSIGHTFLOW_LLM_*` 环境变量覆盖。治理层在出境前执行令牌桶限流、熔断和窗口请求/成本预算；成本达到阈值时写告警日志及审计事件。审计默认写入 `artifacts/provider-audit.jsonl`，只保存请求 ID、哈希、用量、成本、耗时和限流响应头，不保存问题、Prompt、响应正文或密钥。凭据缺失、治理拒绝、超时、服务端错误、结构化输出无效或目录校验失败时自动使用规则引擎；`GET /health` 返回供应商与治理状态。

复用响应中的 `session_id` 可进行“那7月呢”“再按渠道看”等上下文追问。运行记录与反馈接口：

```text
GET  /api/v1/agent/runs/{analysis_id}
GET  /api/v1/agent/runs?limit=20&cursor=...       # 跨会话历史
GET  /api/v1/agent/sessions/{session_id}/runs?limit=20&cursor=...
POST /api/v1/agent/runs/{analysis_id}/feedback  # 需要 Idempotency-Key
PUT  /api/v1/agent/runs/{analysis_id}/favorite
GET  /api/v1/agent/runs/{analysis_id}/export?format=markdown
POST /api/v1/agent/runs/{analysis_id}/shares
POST /api/v1/anomaly-subscriptions
```

运行 Golden Case 评测：

```powershell
insightflow-eval --dsn "postgresql://insightflow:insightflow@127.0.0.1:54329/insightflow"
```

运行 Agent 自然语言质量门禁：

```powershell
insightflow-agent-eval `
  --dsn "postgresql://insightflow:insightflow@127.0.0.1:54329/insightflow" `
  --private-cases "evals/private/agent_nl.yaml" `
  --output artifacts/agent-eval-report.json
```

校验模型、Prompt 与价格快照的回归矩阵，或使用固定组合运行评测：

```powershell
insightflow-provider-matrix
insightflow-agent-eval `
  --matrix-profile "deepseek-v4-flash-0731" `
  --dsn "postgresql://insightflow:insightflow@127.0.0.1:54329/insightflow" `
  --private-cases "evals/private/agent_nl.yaml"
```

指定 `--provider openai` 或 `--matrix-profile` 时会自动要求全部案例由 LLM 命中；使用环境变量选择 Provider 时也可显式增加 `--require-llm`，禁止规则降级掩盖模型质量。评测报告的 `llm_metrics` 同时记录公开/私有集合及总体的降级率、平均/P95/最大调用时延、Token 用量和估算成本。成本使用 [config/llm_pricing.yaml](config/llm_pricing.yaml) 中带日期及来源的价格快照，矩阵位于 [config/provider_regression_matrix.yaml](config/provider_regression_matrix.yaml)；Prompt 或价格快照变化但未升级矩阵时，校验会失败。

Agent 质量闭环支持反馈样本化、双版本影子评测、回归结论与稳定灰度：

```powershell
insightflow-agent-quality promote-feedback --dsn $env:INSIGHTFLOW_DATABASE_DSN --tenant-id $tenantId --output evals/private/feedback.yaml
insightflow-agent-quality shadow --dsn $env:INSIGHTFLOW_DATABASE_DSN --baseline-profile rules --candidate-profile deepseek-v4-flash-0731 --private-cases evals/private/feedback.yaml --output artifacts/shadow.json
insightflow-agent-quality compare --baseline config/agent_quality_baseline.json --candidate artifacts/agent-eval-report.json --output artifacts/agent-regression-conclusion.json
```

运行时设置 `INSIGHTFLOW_LLM_CANARY_PROFILE`、`INSIGHTFLOW_LLM_CANARY_PERCENT`、固定的 `INSIGHTFLOW_LLM_CANARY_SALT` 和已通过的 `INSIGHTFLOW_LLM_CANARY_APPROVAL` 影子报告，可启用按会话稳定哈希的灰度路由；`GET /health` 会返回当前灰度策略。完整契约见 [Agent 质量闭环](docs/agent-quality-loop.md)。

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

# 完整门禁：额外执行迁移、PostgreSQL 集成测试、30 条语义案例和 Agent 质量门禁
./scripts/verify.ps1 `
  -Dsn "postgresql://insightflow:insightflow@127.0.0.1:54329/insightflow" `
  -PrivateAgentCases "evals/private/agent_nl.yaml" `
  -RequireDatabase
```

## 数据约定

- 统计周期：2025-09-01 至 2026-08-31。
- 业务时区：Asia/Shanghai；数据库时间字段使用 `TIMESTAMPTZ`。
- 内部金额使用整数分；CSV、Parquet 和 PostgreSQL 对外使用两位小数人民币金额。
- 有效订单状态：`PAID`、`SHIPPED`、`COMPLETED`。
- `data/generated/` 可随时重建且不进入 Git；`data/fixtures/ci/` 保存已验收的小型制品。
- Ground Truth 位于制品的 `ground_truth/`，仅供测试和评测，不加载到业务数据库。

更多信息见 [v0.6.0 发布证据索引](docs/v0.6.0-release-report.md)、[分析工作台](docs/analysis-workbench.md)、[语义目录变更治理](docs/semantic-catalog-governance.md)、[语义目录治理验收](docs/stage-9-semantic-catalog-governance-report.md)、[指标血缘与影响范围](docs/semantic-catalog-lineage.md)、[Worker 可观测性](docs/worker-observability.md)、[Worker 可观测性验收](docs/stage-8-worker-observability-report.md)、[Agent 质量闭环](docs/agent-quality-loop.md)、[生产级异步 Worker 验收](docs/stage-7-production-analysis-workers-report.md)、[异步任务验收](docs/stage-6-asynchronous-jobs-report.md)、[v0.5.0 安全会话验收](docs/stage-5-security-and-session-report.md)、[v0.4.1 评测扩充验收](docs/stage-4-evaluation-expansion-report.md)、[v0.4.0 验收](docs/stage-4-acceptance-report.md)、[LLM 意图适配](docs/llm-intent-provider.md)、[可控 Agent 核心](docs/controlled-agent.md)、[Agent 评测与会话治理](docs/agent-evaluation-and-sessions.md)、[工程基线](docs/engineering-baseline.md)、[Semantic Query Engine](docs/semantic-query-engine.md)、[数据模型](docs/data-model.md)、[指标口径](docs/metrics.md) 和 [Ground Truth](docs/ground-truth.md)。
