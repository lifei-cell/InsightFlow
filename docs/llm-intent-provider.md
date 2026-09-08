# LLM 意图适配

## 安全边界

`StructuredIntentProvider` 只接收用户问题、`as_of`、可选的上一轮类型化意图，以及经过裁剪的指标目录。发送给模型的目录仅包含指标 ID、名称、定义、单位和允许维度，不包含数据表、物理字段、表达式、连接信息、查询轨迹或执行能力。

模型响应必须满足根对象 JSON Schema，且所有字段必填、未知字段禁止。输出只有两种状态：类型化意图候选，或固定错误码澄清。澄清文案由本地代码生成，模型不能生成答案或任意执行语句。

候选随后经过 `SemanticCatalog` 二次校验，确认指标存在、同属一个数据集、维度受支持、周期不重叠。只有校验通过后，才转换为既有 `AnalysisIntent`；后续仍只能走 `SemanticQueryService → SemanticSqlCompiler → READ ONLY PostgreSQL`。

## 可用性策略

- 单次调用默认超时 2 秒，可配置范围 0.1–30 秒。
- 最多尝试 3 次，可配置范围 1–5 次，退避上限 0.5 秒。
- 网络错误、超时、HTTP 429、HTTP 5xx 和无效结构化输出执行有界重试。
- 鉴权及其他 HTTP 4xx 不重试。
- 凭据缺失、重试耗尽或语义目录拒绝候选时，自动回退规则引擎。
- OpenAI-Compatible Adapter 统一 Responses 请求、供应商请求 ID、客户端请求 ID、限流响应头与 `/v1/models` 健康检查。
- 治理层按调用顺序执行出境开关、熔断器、令牌桶限流、请求数/成本预算；所有拒绝发生在网络调用之前。

每个响应的 `intent_resolution` 包含请求 Provider、实际路径、模型版本、尝试次数、耗时、供应商请求 ID、客户端请求 ID、限流快照和稳定错误码。运行记录保存完整响应，因此可按会话和分析 ID 审计。`GET /health` 暴露供应商可达性、目标模型可用性、熔断状态和当前预算窗口；健康结果默认缓存 30 秒。

## 密钥、出境与审计

`INSIGHTFLOW_LLM_EGRESS_ENABLED` 默认是 `false`。只有显式设置为 `true` 才允许外部调用。密钥由 `INSIGHTFLOW_LLM_API_KEY_SECRET_REF` 引用，不进入业务配置：

```powershell
# 由 Secret Manager 注入进程环境
$env:INSIGHTFLOW_LLM_API_KEY_SECRET_REF="env:OPENAI_API_KEY"

# 或读取只包含密钥值的容器挂载文件
$env:INSIGHTFLOW_LLM_API_KEY_SECRET_REF="file:C:\run\secrets\llm_api_key"
```

审计默认写入 `artifacts/provider-audit.jsonl`。事件只包含 Provider/模型版本、时间、请求 ID、载荷/Prompt/目录 SHA-256、响应状态、Token、估算成本、延迟和限流响应头，不写问题、Prompt 正文、响应正文或密钥。成本达到预算比例阈值时，同时产生 `cost_alert` 审计事件和告警日志。生产环境可实现 `SecretManager` 与 `ProviderAuditSink` 协议，接入云 Secret Manager 和集中审计系统。

治理默认值在 `config/provider_governance.yaml`，可通过以下环境变量覆盖：`INSIGHTFLOW_LLM_MAX_OUTPUT_TOKENS`、`INSIGHTFLOW_LLM_REQUESTS_PER_MINUTE`、`INSIGHTFLOW_LLM_RATE_LIMIT_BURST`、`INSIGHTFLOW_LLM_CIRCUIT_FAILURE_THRESHOLD`、`INSIGHTFLOW_LLM_CIRCUIT_RECOVERY_SECONDS`、`INSIGHTFLOW_LLM_BUDGET_WINDOW_SECONDS`、`INSIGHTFLOW_LLM_BUDGET_MAX_REQUESTS`、`INSIGHTFLOW_LLM_BUDGET_MAX_COST_USD`、`INSIGHTFLOW_LLM_BUDGET_RESERVATION_USD`、`INSIGHTFLOW_LLM_COST_ALERT_RATIO`、`INSIGHTFLOW_LLM_HEALTH_TTL_SECONDS`、`INSIGHTFLOW_LLM_AUDIT_PATH`。

## 质量门禁

评测器分别计算公开集与私有集的三类核心意图准确率、对抗/多轮分项准确率、澄清召回率、关键数值事实一致率、LLM 命中数和降级数。每个集合至少 100 条；全部意图分项与澄清召回不低于 90%，关键事实保持 100%。`--require-llm` 还要求每个案例都由 LLM 成功解析。

评测器从 Responses API 的 `usage` 读取输入、缓存输入、输出和总 Token，并汇总平均、P95、最大调用时延与降级率。估算成本使用 `config/llm_pricing.yaml` 的版本化价格快照；未知模型不会猜测价格，而是在报告中将金额标记为空。

兼容服务可通过 `INSIGHTFLOW_LLM_BASE_URL` 配置。类型化契约为 Pydantic 生成的联合类型补充显式 `type`，并用对象内的可空起止日期表达缺失时间范围，以兼容 DeepSeek Responses 的 JSON Schema 子集；模型输出仍必须通过本地 Pydantic、目录白名单和语义约束校验。价格条目可以覆盖全局的 `as_of`、`source` 和 `pricing_tier`，用于记录供应商及峰谷计价口径。

`config/provider_regression_matrix.yaml` 将 Provider、模型 ID/快照、Prompt ID/版本/SHA-256 与价格版本/日期绑定。以下命令会验证引用完整性；Prompt 内容或价格快照改变但矩阵未同步升级时直接失败：

```powershell
insightflow-provider-matrix
insightflow-provider-matrix --profile deepseek-v4-flash-0731
```

评测使用 `--matrix-profile` 后，报告会固化完整的 `regression_profile`，避免模型别名、Prompt 和价格口径漂移。
