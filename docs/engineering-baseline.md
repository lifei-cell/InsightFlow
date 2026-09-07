# 工程基线

## 统一质量门禁

`scripts/verify.ps1` 是本地与 CI 共用的唯一验收入口，依次执行：

1. Ruff 代码检查。
2. Mypy 静态类型检查。
3. 固定种子 CI 数据生成与制品校验。
4. 可选的 PostgreSQL 迁移、装载和数据对账。
5. Pytest 单元/集成测试及不低于 80% 的分支覆盖率门禁。
6. 配置数据库时执行全部 30 条 Golden Cases。

快速门禁不要求本地数据库：

```powershell
./scripts/verify.ps1
```

完整门禁必须显式提供数据库；`-RequireDatabase` 防止 CI 因 DSN 缺失而静默跳过集成测试：

```powershell
docker compose up -d postgres
./scripts/verify.ps1 `
  -Dsn "postgresql://insightflow:insightflow@127.0.0.1:54329/insightflow" `
  -RequireDatabase
```

GitHub Actions 使用 PostgreSQL 17 服务容器执行相同的完整门禁。

## 数据库迁移规则

- 迁移位于 `sql/migrations/`，文件名格式为 `VNNN__description.sql`。
- 版本必须从 1 开始连续递增；已经应用的迁移禁止修改或删除。
- `public.insightflow_schema_history` 保存版本、描述、SHA-256 与执行时间。
- 启动时发现历史迁移校验和变化会立即失败，避免不同环境出现不可见的 Schema 漂移。
- `load` 会先自动应用待执行迁移；也可通过 `insightflow-data migrate --dsn ...` 独立迁移。
- 数据装载与迁移使用事务连接，失败时不会提交半成品数据。

## 依赖与版本

- `pyproject.toml` 声明直接依赖和最低兼容版本。
- `requirements.lock` 固定 CI 与本地验收使用的完整依赖版本。
- 修改依赖后必须同步两个文件，并重新运行完整质量门禁。
