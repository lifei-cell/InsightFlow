# 指标口径

> 本文由 `semantic/metrics.yaml` 生成；YAML 是唯一指标真源，请勿直接维护本文口径。

业务时区：`Asia/Shanghai`。有效订单状态：`PAID, SHIPPED, COMPLETED`。

## GMV (`gmv`)

- 负责人：commerce_analytics
- 指标版本：1.0.0
- 状态：active
- 定义：有效订单商品标价乘购买数量的总和，折扣和退款前口径。
- 公式：SUM(order_items.line_gmv)
- 数据来源：orders, order_items
- 时间字段：orders.order_time
- 计算粒度：order_item
- 过滤条件：orders.status IN (PAID, SHIPPED, COMPLETED)
- 分析维度：date, region, channel, campaign, category, subcategory, brand, product, user
- 单位：CNY
- 除零规则：not_applicable
- 执行数据集：sales
- SQL 聚合表达式：SUM(gmv)

## Order Count (`order_count`)

- 负责人：commerce_analytics
- 指标版本：1.0.0
- 状态：active
- 定义：有效订单去重数。
- 公式：COUNT(DISTINCT orders.order_id)
- 数据来源：orders
- 时间字段：orders.order_time
- 计算粒度：order
- 过滤条件：orders.status IN (PAID, SHIPPED, COMPLETED)
- 分析维度：date, region, channel, campaign, user
- 单位：count
- 除零规则：not_applicable
- 执行数据集：sales
- SQL 聚合表达式：COUNT(DISTINCT order_id)

## Revenue (`revenue`)

- 负责人：commerce_analytics
- 指标版本：1.0.0
- 状态：active
- 定义：有效订单 GMV 减去折扣和成功退款金额后的实收收入。
- 公式：SUM(line_gmv - discount_amount - successful_refund_amount)
- 数据来源：orders, order_items, refunds
- 时间字段：orders.order_time
- 计算粒度：order_item
- 过滤条件：orders.status IN (PAID, SHIPPED, COMPLETED), refunds.status = SUCCESS
- 分析维度：date, region, channel, campaign, category, subcategory, brand, product, user
- 单位：CNY
- 除零规则：not_applicable
- 执行数据集：sales
- SQL 聚合表达式：SUM(revenue)

## Gross Profit (`gross_profit`)

- 负责人：commerce_analytics
- 指标版本：1.0.0
- 状态：active
- 定义：Revenue 减去成功退款数量调整后的商品成本，不扣营销费用。
- 公式：SUM(revenue - product_cost * (quantity - successful_refund_quantity) / quantity)
- 数据来源：orders, order_items, refunds
- 时间字段：orders.order_time
- 计算粒度：order_item
- 过滤条件：orders.status IN (PAID, SHIPPED, COMPLETED), refunds.status = SUCCESS
- 分析维度：date, region, channel, campaign, category, subcategory, brand, product, user
- 单位：CNY
- 除零规则：not_applicable
- 执行数据集：sales
- SQL 聚合表达式：SUM(gross_profit)

## Gross Margin (`gross_margin`)

- 负责人：commerce_analytics
- 指标版本：1.0.0
- 状态：active
- 定义：毛利占 Revenue 的比例。
- 公式：Gross Profit / Revenue
- 数据来源：gross_profit, revenue
- 时间字段：orders.order_time
- 计算粒度：aggregate
- 过滤条件：valid orders only
- 分析维度：date, region, channel, campaign, category, subcategory, brand, product, user
- 单位：ratio
- 除零规则：return_null
- 执行数据集：sales
- SQL 聚合表达式：SUM(gross_profit) / NULLIF(SUM(revenue), 0)

## Discount Rate (`discount_rate`)

- 负责人：commerce_analytics
- 指标版本：1.0.0
- 状态：active
- 定义：商品折扣金额占折扣前 GMV 的比例。
- 公式：SUM(discount_amount) / SUM(line_gmv)
- 数据来源：orders, order_items
- 时间字段：orders.order_time
- 计算粒度：aggregate
- 过滤条件：valid orders only
- 分析维度：date, region, channel, campaign, category, subcategory, brand, product, user
- 单位：ratio
- 除零规则：return_null
- 执行数据集：sales
- SQL 聚合表达式：SUM(discount_amount) / NULLIF(SUM(gmv), 0)

## AOV (`aov`)

- 负责人：commerce_analytics
- 指标版本：1.0.0
- 状态：active
- 定义：每个有效订单贡献的平均 Revenue。
- 公式：Revenue / Order Count
- 数据来源：revenue, order_count
- 时间字段：orders.order_time
- 计算粒度：aggregate
- 过滤条件：valid orders only
- 分析维度：date, region, channel, campaign
- 单位：CNY_per_order
- 除零规则：return_null
- 执行数据集：sales
- SQL 聚合表达式：SUM(revenue) / NULLIF(COUNT(DISTINCT order_id), 0)

## Refund Rate (`refund_rate`)

- 负责人：commerce_analytics
- 指标版本：1.0.0
- 状态：active
- 定义：存在成功退款记录的有效订单占比。
- 公式：COUNT(DISTINCT refunded_order_id) / Order Count
- 数据来源：orders, refunds
- 时间字段：orders.order_time
- 计算粒度：aggregate
- 过滤条件：orders.status IN (PAID, SHIPPED, COMPLETED), refunds.status = SUCCESS
- 分析维度：date, region, channel, category
- 单位：ratio
- 除零规则：return_null
- 执行数据集：sales
- SQL 聚合表达式：COUNT(DISTINCT order_id) FILTER (WHERE refund_amount > 0)::numeric / NULLIF(COUNT(DISTINCT order_id), 0)

## Refund Amount Rate (`refund_amount_rate`)

- 负责人：commerce_analytics
- 指标版本：1.0.0
- 状态：active
- 定义：成功退款金额占折扣后、退款前销售收入的比例。
- 公式：SUM(successful_refund_amount) / SUM(line_revenue)
- 数据来源：orders, order_items, refunds
- 时间字段：orders.order_time
- 计算粒度：aggregate
- 过滤条件：valid orders only, refunds.status = SUCCESS
- 分析维度：date, region, channel, category
- 单位：ratio
- 除零规则：return_null
- 执行数据集：sales
- SQL 聚合表达式：SUM(refund_amount) / NULLIF(SUM(revenue + refund_amount), 0)

## CAC (`cac`)

- 负责人：growth_analytics
- 指标版本：1.0.0
- 状态：active
- 定义：获得一个归因新增客户的营销成本。
- 公式：SUM(spend) / SUM(new_customers)
- 数据来源：marketing_daily
- 时间字段：marketing_daily.metric_date
- 计算粒度：aggregate
- 过滤条件：
- 分析维度：date, region, channel, campaign
- 单位：CNY_per_customer
- 除零规则：return_null
- 执行数据集：marketing
- SQL 聚合表达式：SUM(spend) / NULLIF(SUM(new_customers), 0)

## CVR (`cvr`)

- 负责人：growth_analytics
- 指标版本：1.0.0
- 状态：active
- 定义：流量会话转化为支付订单的比例。
- 公式：SUM(paid_orders) / SUM(sessions)
- 数据来源：traffic_daily
- 时间字段：traffic_daily.metric_date
- 计算粒度：aggregate
- 过滤条件：
- 分析维度：date, region, channel, device
- 单位：ratio
- 除零规则：return_null
- 执行数据集：traffic
- SQL 聚合表达式：SUM(paid_orders)::numeric / NULLIF(SUM(sessions), 0)

## ROAS (`roas`)

- 负责人：growth_analytics
- 指标版本：1.0.0
- 状态：active
- 定义：每单位营销花费带来的归因收入。
- 公式：SUM(attributed_revenue) / SUM(spend)
- 数据来源：marketing_daily
- 时间字段：marketing_daily.metric_date
- 计算粒度：aggregate
- 过滤条件：
- 分析维度：date, region, channel, campaign
- 单位：ratio
- 除零规则：return_null
- 执行数据集：marketing
- SQL 聚合表达式：SUM(attributed_revenue) / NULLIF(SUM(spend), 0)

## ROI (`roi`)

- 负责人：growth_analytics
- 指标版本：1.0.0
- 状态：active
- 定义：归因毛利扣除营销花费后，相对营销花费的回报率。
- 公式：(SUM(attributed_gross_profit) - SUM(spend)) / SUM(spend)
- 数据来源：marketing_daily
- 时间字段：marketing_daily.metric_date
- 计算粒度：aggregate
- 过滤条件：
- 分析维度：date, region, channel, campaign
- 单位：ratio
- 除零规则：return_null
- 执行数据集：marketing
- SQL 聚合表达式：(SUM(attributed_gross_profit) - SUM(spend)) / NULLIF(SUM(spend), 0)
