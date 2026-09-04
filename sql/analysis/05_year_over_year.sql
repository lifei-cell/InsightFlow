WITH monthly AS (SELECT date_trunc('month', metric_date)::date AS month, SUM(revenue) revenue
                 FROM analytics.order_item_metrics GROUP BY 1)
SELECT month, revenue, revenue / NULLIF(LAG(revenue, 12) OVER (ORDER BY month), 0) - 1 AS revenue_yoy
FROM monthly ORDER BY month;
