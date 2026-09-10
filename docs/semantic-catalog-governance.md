# 语义目录变更治理

`semantic/metrics.yaml` 仍是运行时唯一真源；`semantic/catalog-baseline.yaml` 是最近一次已批准发布的精简契约，用于识别候选目录变化。两者职责不同，日常修改指标时不能同步覆盖发布基线。

## 目录契约

每个指标必须声明：

- `owner`：引用顶层 `owners` 注册表，负责人必须有团队名称和联系方式。
- `version`：`MAJOR.MINOR.PATCH` 语义版本；任何元数据或语义变更都必须递增。
- `status`：`active` 或 `deprecated`。
- deprecated 指标必须同时声明 `deprecated_since` 目录版本和有效的 `replacement_metric_id`；active 指标禁止携带废弃字段。

每个数据集必须用 `schema` 固化编译器实际查询关系的列名和 PostgreSQL 类型。检查采用精确契约：缺列、多列、类型变化都会报告 Drift，避免视图悄然变化后 Agent 仍按旧口径生成 SQL。

## 兼容性规则

治理工具比较当前目录与发布基线：

- 删除指标、改变数据集契约、公式、来源、执行表达式、单位、粒度、过滤规则或缩减维度，记为 breaking。
- 名称、定义、负责人、废弃状态或新增维度属于兼容元数据演进，但必须递增指标版本。
- 新增指标兼容，但必须递增目录版本，并在补齐可执行 Golden Case 前保持门禁失败。
- breaking 报告始终返回非零；版本升级用于表达变更，不会把破坏性变更自动伪装成兼容。

发布负责人批准变更后，审查 `artifacts/catalog-baseline-candidate.yaml` 和影响报告，再在独立发布变更中更新 `semantic/catalog-baseline.yaml`。该动作代表接受新的外部契约，不应作为通过 CI 的快捷方式。

## 自动化输出

```powershell
python -m insightflow_data.catalog_governance `
  --dsn $env:INSIGHTFLOW_TEST_DSN `
  --require-schema `
  --report-output artifacts/catalog-governance-report.json `
  --lineage-output artifacts/semantic-catalog-lineage.md `
  --golden-template-output artifacts/semantic-golden-templates.yaml `
  --release-contract-output artifacts/catalog-baseline-candidate.yaml `
  --check-lineage docs/semantic-catalog-lineage.md
```

输出包括：

- 机器可读的兼容性、Schema Drift、Golden 覆盖、指标血缘和影响范围报告。
- 新增且尚未覆盖指标的 Golden Case YAML 模板；模板必须替换日期并补充确定性断言后再合入正式套件。
- 候选发布契约，供批准发布时审查。
- 基于数据集、上游表/指标、下游指标、Golden Case 和 SQL 资产生成的血缘文档。

`scripts/verify.ps1` 已执行该门禁；配置 DSN 时 Schema Drift 必须通过，无 DSN 的快速本地检查会明确记录为 `skipped`。已提交的血缘文档与当前目录不一致时同样失败。

## 新指标流程

1. 在目录注册负责人、`1.0.0` 版本、active 状态、执行数据集和完整口径。
2. 运行治理命令，查看影响报告和自动生成模板。
3. 将模板完善为真实、可重复的 Golden Case，加入 `evals/golden_cases.yaml`。
4. 重新生成并提交 `docs/metrics.md` 与 `docs/semantic-catalog-lineage.md`。
5. 通过 PostgreSQL Schema Drift、Semantic Golden Cases、Agent 评测和全量质量门禁。
