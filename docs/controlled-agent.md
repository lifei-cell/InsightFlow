# 可控 Agent 核心

## 执行架构

```text
AgentRequest
  → HybridIntentResolver
      → StructuredIntentProvider（可选）
      → 结构校验 + SemanticCatalog 校验
      → NaturalLanguageIntentParser（默认或降级）
  → AnalysisIntent 或 Clarification
  → ControlledAnalysisPlanner
  → AnalysisPlan（最多 8 步）
  → ControlledAgentService
  → SemanticQueryService
  → SemanticSqlCompiler
  → PostgreSQL READ ONLY
  → GroundedAnswerBuilder
  → AgentResponse
  → AgentRunStore（会话、运行、反馈）
```

Agent 不接收、不生成也不执行 SQL。`query`、`compare`、`drill_down` 三类计划步骤会转换成现有语义查询请求，仍然受指标、数据集、维度、过滤器、时间、行数和只读事务边界约束。

## 公共接口

`POST /api/v1/agent/analyze`

```json
{
  "question": "2026年8月毛利为什么下降",
  "as_of": null
}
```

支持三类意图：

- `query`：单周期指标查询和维度排名。
- `compare`：当前期与基准期对比；环比、同比可自动推导基准期。
- `root_cause`：总体变化确认后，按数据集的安全维度顺序自动下钻。

销售指标默认根因路径为 `region → category → channel`；营销指标为 `region → channel → campaign`；流量指标为 `region → channel → device`。毛利根因还会在命中的业务切片内验证折扣率与毛利率的变化方向。每个后续步骤通过 `FilterBinding` 引用前序结果，不允许拼接任意字段或 SQL。

## 澄清机制

以下情况返回 HTTP 200 和 `status=needs_clarification`，且 `traces`、`evidence` 为空：

- 未识别到指标。
- 根因或周期对比同时包含多个主指标。
- 缺少时间，或省略年份但没有提供 `as_of`。
- 出现两个时间但没有说明对比或连续趋势。
- 请求了指标不支持的维度。

LLM Provider 只能返回严格的意图候选结构。候选经过指标、数据集、维度、过滤器和周期校验后才能转换为 `AnalysisIntent`；模型无法获得数据库、查询服务、执行工具、SQL 或查询证据。任何 Provider 故障或候选越界都会降级到版本化规则解析器。

## 数值可追溯契约

每个 `NumericClaim` 必须包含：

- 指标 ID、原始数值、单位和查询结果字段。
- 用于定位结果行的维度选择器。
- 指向 `EvidenceReference` 的 `evidence_id`。

`AgentResponse` 在输出前再次校验 Claim 数值与实际查询结果一致、证据与执行步骤的 `query_id/evidence_hash` 一致，并确保答案文字引用了全部 Claim。任何不一致都会使响应构造失败。

## 评测

`evals/public/agent_nl.yaml` 保存可公开的自然语言意图、会话与数值事实案例；隐藏案例从 `evals/private/` 安全注入且不进入 Git。PostgreSQL 集成测试使用私有 Ground Truth 验证：

```text
2026年8月毛利为什么下降
  → 华东
  → 美妆
  → Douyin
```
