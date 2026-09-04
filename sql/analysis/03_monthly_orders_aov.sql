SELECT date_trunc('month', metric_date)::date AS month, COUNT(DISTINCT order_id) AS order_count,
       SUM(revenue) / NULLIF(COUNT(DISTINCT order_id), 0) AS aov
FROM analytics.order_item_metrics GROUP BY 1 ORDER BY 1;
