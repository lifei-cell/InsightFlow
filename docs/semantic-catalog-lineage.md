# 语义指标血缘与影响范围

> 本文由 `semantic/metrics.yaml` 与 `evals/golden_cases.yaml` 自动生成，请勿手工维护。

目录版本：`2`；目录哈希：`12d2bcb440f09ffe897b7a9c3f7182eb0914458d0c7b8a5541bbdb74c3264aad`。

共 3 个数据集、13 个指标；active 13 个，deprecated 0 个。

## 负责人

| ID | 团队 | 联系方式 |
| --- | --- | --- |
| `commerce_analytics` | 商业分析平台组 | `commerce-analytics@insightflow.local` |
| `growth_analytics` | 增长分析组 | `growth-analytics@insightflow.local` |

## 指标血缘

| 指标 | 版本/状态 | 负责人 | 执行关系 | 上游 | 下游指标 | Golden Cases | SQL 资产 |
| --- | --- | --- | --- | --- | --- | --- | --- |
| `gmv` GMV | `1.0.0` / `active` | `commerce_analytics` | `analytics.order_item_metrics` | `order_items`, `orders` | - | `Q01`, `Q13`, `Q17`, `Q20` | `01_monthly_sales.sql`, `23_profit_driver_decomposition.sql` |
| `order_count` Order Count | `1.0.0` / `active` | `commerce_analytics` | `analytics.order_item_metrics` | `orders` | `aov` | `Q03`, `Q16` | `03_monthly_orders_aov.sql`, `10_user_value.sql`, `11_new_vs_existing_users.sql` |
| `revenue` Revenue | `1.0.0` / `active` | `commerce_analytics` | `analytics.order_item_metrics` | `order_items`, `orders`, `refunds` | `aov`, `gross_margin` | `Q02`, `Q15`, `Q20`, `Q24` | `01_monthly_sales.sql`, `02_monthly_profit.sql`, `03_monthly_orders_aov.sql`, `04_month_over_month.sql`, `05_year_over_year.sql`, `09_product_ranking.sql`, `10_user_value.sql`, `11_new_vs_existing_users.sql`, `24_root_cause_path.sql` |
| `gross_profit` Gross Profit | `1.0.0` / `active` | `commerce_analytics` | `analytics.order_item_metrics` | `order_items`, `orders`, `refunds` | `gross_margin` | `Q04`, `Q14`, `Q20`, `Q21`, `Q22`, `Q23`, `Q28`, `Q29`, `Q30` | `02_monthly_profit.sql`, `04_month_over_month.sql`, `06_region_profit_decline.sql`, `07_category_profit_decline.sql`, `08_channel_profit_decline.sql`, `09_product_ranking.sql`, `10_user_value.sql`, `23_profit_driver_decomposition.sql`, `24_root_cause_path.sql` |
| `gross_margin` Gross Margin | `1.0.0` / `active` | `commerce_analytics` | `analytics.order_item_metrics` | `metric:gross_profit`, `metric:revenue` | - | `Q05`, `Q25` | `02_monthly_profit.sql`, `24_root_cause_path.sql` |
| `discount_rate` Discount Rate | `1.0.0` / `active` | `commerce_analytics` | `analytics.order_item_metrics` | `order_items`, `orders` | - | `Q31` | - |
| `aov` AOV | `1.0.0` / `active` | `commerce_analytics` | `analytics.order_item_metrics` | `metric:order_count`, `metric:revenue` | - | `Q06` | `03_monthly_orders_aov.sql` |
| `refund_rate` Refund Rate | `1.0.0` / `active` | `commerce_analytics` | `analytics.order_item_metrics` | `orders`, `refunds` | - | `Q07` | `19_refund_rate.sql` |
| `refund_amount_rate` Refund Amount Rate | `1.0.0` / `active` | `commerce_analytics` | `analytics.order_item_metrics` | `order_items`, `orders`, `refunds` | - | `Q08` | - |
| `cac` CAC | `1.0.0` / `active` | `growth_analytics` | `marketing_daily` | `marketing_daily` | - | `Q09`, `Q18`, `Q26` | `15_marketing_cac.sql` |
| `cvr` CVR | `1.0.0` / `active` | `growth_analytics` | `traffic_daily` | `traffic_daily` | - | `Q12`, `Q19`, `Q27` | `13_cvr_by_channel.sql`, `14_cvr_by_device.sql` |
| `roas` ROAS | `1.0.0` / `active` | `growth_analytics` | `marketing_daily` | `marketing_daily` | - | `Q10` | `16_marketing_roas.sql` |
| `roi` ROI | `1.0.0` / `active` | `growth_analytics` | `marketing_daily` | `marketing_daily` | - | `Q11` | `17_marketing_roi.sql` |

## 治理结论

- 所有 active 指标均有 Golden Case 覆盖。
- 影响分析以数据集、上游表/指标、下游指标、Golden Case 和 SQL 资产为边界。
