# Agent 评测与会话治理

## 会话与运行记录

调用 `POST /api/v1/agent/analyze` 时可传入 `session_id`。首次不传时服务生成 UUID；后续请求复用该 ID，即可在指标或时间缺失时引用最近一次成功分析的类型化意图。

```json
{
  "question": "那7月呢",
  "session_id": "上一轮返回的 session_id"
}
```

每次请求（包括澄清）都会写入 `agent.analysis_runs`，保存轮次、问题、总耗时、完整响应、执行轨迹、证据和版本快照。`context.source_analysis_ids` 明确记录本轮继承了哪次分析，避免隐式上下文不可审计。

运行与反馈接口：

- `GET /api/v1/agent/runs/{analysis_id}`：读取单次完整运行。
- `GET /api/v1/agent/sessions/{session_id}/runs?limit=20`：按轮次读取会话。
- `POST /api/v1/agent/runs/{analysis_id}/feedback`：提交 `rating=-1/1`、备注和可选结构化纠正。

## 版本追踪

`config/agent_runtime.yaml` 是运行组件版本真源，`prompts/controlled-agent-v1.md` 是 Prompt 契约。每个 Agent 响应和数据库运行记录都包含：

- Prompt ID、版本及内容 SHA-256。
- 实际选用的 Provider、模型 ID 与版本；降级时记录请求 Provider、尝试次数和原因。
- Parser、Planner、Answer Builder 版本。
- Semantic Catalog 版本与内容哈希。

因此任意历史答案都能定位到当时使用的 Prompt、模型规则和指标目录。

## 公开集与私有集

- `evals/public/agent_nl.yaml`：仓库内公开案例，包含单轮、多轮、澄清、根因和关键数值事实。
- `evals/private/`：由本地或 CI Secret 注入，YAML/JSON 被 Git 忽略。

套件必须声明正确的 `visibility`。评测器拒绝将同一文件同时作为公开集和私有集；公开集报告包含逐例结果，私有集只输出案例数与聚合指标，不泄露问题、答案或错误详情。

## 质量门禁

```powershell
insightflow-agent-eval `
  --dsn "postgresql://insightflow:insightflow@127.0.0.1:54329/insightflow" `
  --private-cases "安全注入的私有集路径" `
  --output artifacts/agent-eval-report.json
```

默认硬门禁：

- 公开集和私有集各不少于 100 条，集合内部以及公开/私有之间禁止重复问题。
- `query`、`compare`、`root_cause` 三类核心意图分项准确率均 `>= 0.90`。
- 对抗案例和多轮案例中的三类核心意图分项准确率均 `>= 0.90`。
- 澄清召回率独立统计并要求 `>= 0.90`，同时报告澄清错误码准确率。
- 关键数值事实一致率 `= 1.00`。
- 上述门禁由公开集与私有集分别通过，汇总分数不能掩盖单个集合或场景退化。

LLM 发布验收使用 `--provider openai`（会自动启用 LLM 覆盖门禁）。只要任一案例发生规则降级，`llm_provider_coverage` 就失败，不能用降级结果冒充模型准确率；通过环境变量选择 Provider 时也可显式增加 `--require-llm`。

数值事实不是匹配答案字符串，而是按 `metric_id + source_field + selector` 定位 `NumericClaim`，再使用 Decimal 精确比较查询证据中的原始数值。任一关键事实不一致都会使命令返回非零退出码。
