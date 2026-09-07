# v0.1.1 工程基线验收报告

## 交付门禁

- [x] Ruff 代码检查零问题。
- [x] Mypy 检查 21 个源码文件零问题。
- [x] Pytest 配置 80% 分支覆盖率硬门禁。
- [x] PostgreSQL Schema 改为连续版本迁移，并校验已执行迁移的 SHA-256。
- [x] 数据迁移与 CI 数据装载在事务连接中执行。
- [x] 本地与 GitHub Actions 共用 `scripts/verify.ps1`。
- [x] CI 缺少数据库 DSN 时由 `-RequireDatabase` 直接失败，不允许静默降级。
- [x] 增加 CLI、迁移、执行器、评测和 API 错误路径测试。

## 本地自动化验收

验收日期为 2026-09-07，环境为 Windows、Python 3.14.3、Docker PostgreSQL 17 Alpine，数据来自固定种子 CI Profile。

| 项目 | 结果 |
|---|---|
| 快速门禁 | 46 passed，9 个 PostgreSQL 用例按配置跳过 |
| 快速门禁覆盖率 | 82.78% branch coverage |
| PostgreSQL 完整门禁 | 55 passed，零跳过 |
| 完整门禁覆盖率 | 88.25% branch coverage |
| Golden Cases | 30/30 passed |
| Golden Case 延迟 | 平均 26.333 ms，最大 69.143 ms |
| 迁移幂等性 | V001 已记录；重复执行返回无待执行迁移 |

本报告只证明上述本地环境的功能验收结果。GitHub Actions 工作流已经加入仓库，但远端 CI 结果需在推送后单独确认。
