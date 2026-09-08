# Agent 评测集

- `public/`：可提交、可审阅的自然语言与数值事实回归案例。
- `private/`：本地或 CI Secret 注入的隐藏案例，只输出聚合指标，不在报告中暴露问题、答案或逐例错误。

两个集合必须在 YAML 中分别声明 `visibility: public` 与 `visibility: private`。评测器拒绝混用同一文件或错误的可见性声明。

发布门禁要求每个集合至少 100 条，且问题文本在集合内唯一、公开集与私有集之间无重复。每条案例通过 `tags` 标记 `adversarial`、`multi_turn`、`context_anchor`、`context_followup` 或 `clarification`。

当前公开集 110 条：48 条查询、27 条对比、24 条根因、11 条澄清；包含 22 条对抗案例、48 条多轮案例和 19 项关键事实。私有集使用相同覆盖矩阵，但采用独立问法并保存在 Git 忽略目录。
