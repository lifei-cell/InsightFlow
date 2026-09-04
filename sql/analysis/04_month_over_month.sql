WITH monthly AS (SELECT date_trunc('month', metric_date)::date AS month, SUM(revenue) revenue,
                 SUM(gross_profit) gross_profit FROM analytics.order_item_metrics GROUP BY 1)
SELECT month, revenue, gross_profit,
       revenue / NULLIF(LAG(revenue) OVER (ORDER BY month), 0) - 1 AS revenue_mom,
       gross_profit / NULLIF(LAG(gross_profit) OVER (ORDER BY month), 0) - 1 AS profit_mom
FROM monthly ORDER BY month;
