# Agent 评测集

- `public/`：可提交、可审阅的自然语言与数值事实回归案例。
- `private/`：本地或 CI Secret 注入的隐藏案例，只输出聚合指标，不在报告中暴露问题、答案或逐例错误。

两个集合必须在 YAML 中分别声明 `visibility: public` 与 `visibility: private`。评测器拒绝混用同一文件或错误的可见性声明。
