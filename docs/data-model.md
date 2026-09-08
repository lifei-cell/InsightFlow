# 数据模型

## ER 图

```mermaid
erDiagram
    USERS ||--o{ ORDERS : places
    ORDERS ||--|{ ORDER_ITEMS : contains
    PRODUCTS ||--o{ ORDER_ITEMS : referenced_by
    ORDERS ||--o{ REFUNDS : has
    ORDER_ITEMS ||--o{ REFUNDS : refunded_by

    USERS {
      varchar user_id PK
      date signup_date
      varchar region
      varchar acquisition_channel
      varchar user_tier
    }
    PRODUCTS {
      varchar product_id PK
      varchar category
      varchar subcategory
      varchar brand
      numeric list_price
      numeric standard_cost
    }
    ORDERS {
      varchar order_id PK
      varchar user_id FK
      timestamptz order_time
      varchar region
      varchar channel
      varchar campaign_id
      varchar status
    }
    ORDER_ITEMS {
      varchar order_item_id PK
      varchar order_id FK
      integer line_number
      varchar product_id FK
      integer quantity
      numeric unit_list_price
      numeric line_gmv
      numeric discount_amount
      numeric line_revenue
      numeric product_cost
    }
    REFUNDS {
      varchar refund_id PK
      varchar order_id FK
      varchar order_item_id FK
      timestamptz refund_time
      integer refund_quantity
      numeric refund_amount
      varchar reason
      varchar status
    }
    MARKETING_DAILY {
      date metric_date PK
      varchar region PK
      varchar channel PK
      varchar campaign_id PK
      bigint impressions
      bigint clicks
      numeric spend
      bigint attributed_orders
      numeric attributed_revenue
      numeric attributed_gross_profit
      bigint new_customers
    }
    TRAFFIC_DAILY {
      date metric_date PK
      varchar region PK
      varchar channel PK
      varchar device PK
      bigint unique_visitors
      bigint sessions
      bigint product_views
      bigint add_to_cart_sessions
      bigint checkout_sessions
      bigint paid_orders
    }
```

## 粒度与事实表

| 表 | 粒度 | 时间字段 | 用途 |
|---|---|---|---|
| users | 每个用户一行 | signup_date | 用户属性与获客来源 |
| products | 每个商品一行 | 无 | 商品维度与标准价格成本 |
| orders | 每个订单一行 | order_time | 订单状态及下单维度快照 |
| order_items | 每个订单商品行一行 | 继承 order_time | 销售、折扣、成本分析 |
| refunds | 每笔退款一行 | refund_time | 退款金额、数量及原因 |
| marketing_daily | 日期×区域×渠道×活动 | metric_date | 营销效率和归因指标 |
| traffic_daily | 日期×区域×渠道×设备 | metric_date | 流量漏斗和转化率 |

## Agent 治理表

| 表 | 粒度 | 用途 |
|---|---|---|
| agent.sessions | 每个租户、用户的会话一行 | 所有权、创建/更新时间及过期时间 |
| agent.analysis_runs | 每次自然语言分析一行 | 所有权、轮次、脱敏响应、证据、版本快照及过期时间 |
| agent.feedback | 每个幂等反馈一行 | 所有权、幂等键、载荷哈希、脱敏反馈及过期时间 |

V003 使用复合外键把运行和反馈的 `tenant_id + user_id` 固定到所属会话/运行，并以唯一约束保证同一用户的反馈幂等键只写入一次。默认保留期为 180 天，可通过 `INSIGHTFLOW_AGENT_RETENTION_DAYS` 在 1～3650 天内配置；存储访问会自动清理过期数据。

`order_items.product_cost` 是成交时历史成本快照，不使用当前商品标准成本回算历史毛利。完整字段类型、约束和索引以 `sql/migrations/` 中按版本排列的迁移为准。
