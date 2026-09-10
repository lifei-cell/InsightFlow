# Worker 可观测性

## 暴露方式

- 独立 `insightflow-worker`：默认 `http://127.0.0.1:9464/metrics`。
- 嵌入式 Worker：API 进程的 `GET /metrics`。
- `INSIGHTFLOW_WORKER_METRICS_HOST` 控制监听地址；生产容器可设为 `0.0.0.0`，并由网络策略限制仅允许监控系统访问。
- `INSIGHTFLOW_WORKER_METRICS_PORT=0` 可关闭独立指标端口；同一主机启动多个 Worker 时需使用不同端口。
- 队列 Gauge 默认每 5 秒查询一次 Store，可通过 `INSIGHTFLOW_WORKER_METRICS_REFRESH_SECONDS` 调整，避免把轮询频率直接放大到数据库。

指标不包含 `job_id`、租户、用户、问题或 SQL，标签只使用有界结果、调用点和错误码，避免隐私泄露与高基数。

## 指标契约

| 指标 | 类型 | 说明 |
| --- | --- | --- |
| `insightflow_worker_queue_jobs` | Gauge | 所有未过期 `queued` 任务数，包含退避等待中的任务 |
| `insightflow_worker_queue_oldest_wait_seconds` | Gauge | 最老排队任务自创建以来的等待时间 |
| `insightflow_worker_jobs_total{outcome}` | Counter | `completed/failed/cancelled/timed_out` 终态数 |
| `insightflow_worker_job_duration_seconds{outcome}` | Histogram | 单次任务从领取到持久化终态的执行耗时 |
| `insightflow_worker_lease_renewal_failures_total{source}` | Counter | `heartbeat/checkpoint/completion` 续租失败数 |
| `insightflow_worker_crash_recoveries_total` | Counter | 领取过期运行租约的次数 |
| `insightflow_worker_automatic_retries_total{reason}` | Counter | 自动重试次数及有界原因 |
| `insightflow_worker_failures_total{reason}` | Counter | 最终失败/超时任务的错误原因分布 |
| `insightflow_worker_queue_duration_seconds` | Histogram | 每次尝试从 `available_at` 到领取的可调度排队耗时，不包含退避时间 |
| `insightflow_worker_provider_call_duration_seconds{outcome}` | Histogram | Provider 成功、规则降级或异常的解析耗时；纯规则请求不计入 |
| `insightflow_worker_database_query_duration_seconds{outcome}` | Histogram | 每次受控数据库查询成功或异常的实际调用耗时 |

Counter 与 Histogram 在进程重启后归零；跨实例汇总时使用 `sum`，不要对单实例累计值做永久总量解释。

## 推荐 PromQL

以下窗口可按任务量调整；低流量环境建议使用 15–30 分钟窗口。

```promql
# 排队任务与最老等待
sum(insightflow_worker_queue_jobs)
max(insightflow_worker_queue_oldest_wait_seconds)

# 5 分钟成功率与失败率
sum(rate(insightflow_worker_jobs_total{outcome="completed"}[5m]))
/
clamp_min(sum(rate(insightflow_worker_jobs_total[5m])), 1e-9)

sum(rate(insightflow_worker_jobs_total{outcome=~"failed|timed_out"}[5m]))
/
clamp_min(sum(rate(insightflow_worker_jobs_total[5m])), 1e-9)

# P95 执行时长
histogram_quantile(
  0.95,
  sum by (le) (rate(insightflow_worker_job_duration_seconds_bucket[5m]))
)

# 自动重试与最终失败原因
sum by (reason) (rate(insightflow_worker_automatic_retries_total[5m]))
sum by (reason) (rate(insightflow_worker_failures_total[5m]))

# Provider、数据库、可调度排队 P95 分解
histogram_quantile(0.95, sum by (le) (rate(insightflow_worker_provider_call_duration_seconds_bucket[5m])))
histogram_quantile(0.95, sum by (le) (rate(insightflow_worker_database_query_duration_seconds_bucket[5m])))
histogram_quantile(0.95, sum by (le) (rate(insightflow_worker_queue_duration_seconds_bucket[5m])))
```

## 建议告警

- 最老任务等待时间持续高于业务 SLO，同时队列深度增长。
- 失败率或超时率连续两个窗口超阈值；按 `reason` 定位控制面拒绝、数据库故障或预算超时。
- `lease_renewal_failures_total` 增长；优先检查数据库连通性、Worker 停顿和租约/心跳比例。
- `crash_recoveries_total` 增长；结合进程重启、OOM 和节点驱逐事件判断是否为真实崩溃。
- 自动重试率突增，即使最终成功率尚未下降，也应视为依赖退化的先行信号。

阈值应基于生产基线与任务预算设定；仓库只提供指标和查询口径，不把本地测试数值冒充生产 SLO。
