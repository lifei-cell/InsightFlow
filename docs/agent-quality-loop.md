# Agent 质量闭环

## 闭环边界

质量闭环复用 `agent.analysis_runs` 的脱敏问题与版本快照、`agent.feedback` 的人工修正，以及现有公开/私有评测契约。线上接口仍不接受任意 SQL；样本生成是要求显式租户和输出路径的离线管理动作。

流程为：负向反馈及结构化修正 → 私有回归样本 → 基线/候选影子评测 → 版本与失败类型对比 → `promote` 或 `hold` 结论 → 按会话稳定灰度。

## 反馈转评测样本

只有 `rating=-1` 且 `correction.evaluation_case` 合法的未过期反馈会被选中。相同脱敏问题只保留最新一条，生成文件固定声明为 `visibility: private`，已有文件默认拒绝覆盖。

修正结构示例：

```json
{
  "rating": -1,
  "correction": {
    "evaluation_case": {
      "expected": {
        "status": "completed",
        "intent": {"kind": "query", "metric_ids": ["gmv"]}
      },
      "expected_facts": [
        {"metric_id": "gmv", "source_field": "gmv", "value": "698375.04"}
      ],
      "tags": ["production_failure"]
    }
  }
}
```

生成命令必须指定租户，避免跨租户汇总：

```powershell
insightflow-agent-quality promote-feedback `
  --dsn $env:INSIGHTFLOW_DATABASE_DSN `
  --tenant-id $tenantId `
  --output evals/private/feedback.yaml
```

## 影子评测与版本对比

`shadow` 在相同公开/私有套件和数据库快照上依次运行基线与候选，不接管线上响应。候选使用 `config/provider_regression_matrix.yaml` 中锁定的 Provider、模型、Prompt 和价格版本。指定模型评测要求全部案例由 LLM 命中，任何规则降级都会失败。

`compare` 对比模型、Prompt、Parser、Planner、Answer 和 Semantic Catalog 的版本或 SHA-256，同时计算意图准确率、事实一致率和失败归因增量。候选门禁失败、指标下降或任一失败类型增加时结论为 `hold`，否则为 `promote`。报告只公开私有集聚合归因，不输出私有问题或逐例错误。

统一验证会生成：

- `artifacts/agent-eval-report.json`：候选质量证据。
- `artifacts/agent-regression-conclusion.json`：相对 `config/agent_quality_baseline.json` 的自动结论。

接受新基线必须代码评审并更新基线指纹与已验证指标，禁止由候选运行自动覆盖。

## 灰度发布

设置以下环境变量启用候选模型：

- `INSIGHTFLOW_LLM_CANARY_PROFILE`：候选回归矩阵 Profile。
- `INSIGHTFLOW_LLM_CANARY_PERCENT`：0～100 的流量比例。
- `INSIGHTFLOW_LLM_CANARY_SALT`：同一发布周期保持固定，切换发布批次时变更。
- `INSIGHTFLOW_LLM_CANARY_APPROVAL`：本次 `shadow` 生成且结论为 `promote` 的报告路径。

启动时会校验审批报告中的候选 Profile、模型版本、Prompt 哈希和 `promote` 结论，防止未评测版本进入灰度。路由键优先使用服务端生成或客户端传入的 `session_id`，保证同一会话稳定落在基线或候选；健康检查返回策略、比例与两侧 Provider。灰度只决定意图解析器，查询仍经过语义目录、参数化编译和只读数据库边界。
