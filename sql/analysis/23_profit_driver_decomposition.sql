WITH monthly AS (
  SELECT date_trunc('month', metric_date)::date AS month, SUM(gmv) gmv, SUM(discount_amount) discount,
         SUM(refund_amount) refunds, SUM(net_cogs) net_cogs, SUM(gross_profit) gross_profit
  FROM analytics.order_item_metrics WHERE metric_date >= DATE '2026-07-01' GROUP BY 1)
SELECT month, gmv, discount, refunds, net_cogs, gross_profit,
       gross_profit - LAG(gross_profit) OVER (ORDER BY month) AS profit_change
FROM monthly ORDER BY month;
