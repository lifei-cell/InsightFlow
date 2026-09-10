# Changelog

本项目的重要变更记录在此文件中。

## [Unreleased]

## [0.6.0] - 2026-09-10

### Added

- OpenAI-Compatible Provider Adapter，统一 Responses 调用、追踪 ID、限流响应头和供应商健康检查。
- Provider 治理层：显式出境开关、令牌桶限流、熔断、窗口请求/成本预算、成本告警与隐私安全审计。
- `env:`/`file:` Secret Manager 引用，以及可替换的密钥和审计协议。
- Provider/模型快照/Prompt 哈希/价格版本回归矩阵，并接入 Agent 评测报告。
- 异步分析任务 API、持久化步骤进度、协作取消、失败重试和总执行预算。
- V004 异步任务迁移，任务状态和所有操作继续按租户与用户隔离。
- Agent 质量闭环：反馈样本化、影子评测、版本回归、失败归因和评测前置灰度。
- 轻量分析工作台、跨会话历史、收藏、JSON/CSV/Markdown 导出、限时可撤销分享和指标解释。
- 租户隔离的指标异常订阅、到期检查与站内异常事件，以及 V005 工作台持久化迁移。
- 独立分析 Worker、PostgreSQL 租约队列、心跳续租、崩溃恢复与 fencing token 陈旧写保护。
- `source_job_id` 幂等结果持久化、临时查询故障指数退避，以及不会误取消业务任务的安全停机语义。
- Worker Prometheus 指标与独立暴露端口，覆盖队列、终态成功/失败、执行 P95、续租失败、崩溃恢复、自动重试/失败原因及 Provider/数据库/排队耗时分解。
- 语义目录负责人/版本/废弃契约、PostgreSQL Schema Drift、发布基线兼容性门禁、新指标 Golden 模板及指标血缘/影响报告。

## [0.5.0] - 2026-09-08

### Added

- 受控自然语言分析 Agent，支持查询、周期对比、根因下钻、澄清和多轮上下文。
- OpenAI Responses 类型化意图 Provider，具备严格 JSON Schema、短超时、有界重试和规则降级。
- Responses Provider 兼容 DeepSeek 对联合类型与可空时间范围的 Schema 约束。
- 公开与私有自然语言评测集，覆盖 220 条查询、对比、根因、澄清、对抗和多轮案例。
- Agent 会话、分析运行和反馈的 PostgreSQL 持久化、版本快照与证据回放。
- LLM 发布评测的调用时延、降级率、Token 用量和按版本定价的成本估算。

### Security

- 所有 `/api/v1` 接口强制 Bearer 鉴权，会话及运行绑定租户与用户。
- 跨租户和同租户跨用户访问按资源不存在拒绝，历史游标使用 HMAC 签名并绑定身份。
- 外部 LLM、API 响应和持久化前统一执行敏感信息脱敏。
- 反馈支持幂等键与载荷摘要校验；会话数据支持限期保留和自动清理。

### Quality

- 统一 Ruff、Mypy、80% 分支覆盖率、PostgreSQL 集成测试及语义/Agent 评测门禁。
- PostgreSQL 基线验收：125 tests、89.79% 分支覆盖率、Semantic Golden Cases 30/30。
- 规则引擎公开/私有评测：意图 220/220、关键数值事实 38/38。
- DeepSeek 真实 Provider 单请求冒烟通过；220 条完整真实评测由发布负责人中止并豁免，不记为通过。

[0.6.0]: https://github.com/lifei-cell/InsightFlow/releases/tag/v0.6.0
[0.5.0]: https://github.com/lifei-cell/InsightFlow/releases/tag/v0.5.0
