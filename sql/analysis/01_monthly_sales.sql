SELECT date_trunc('month', metric_date)::date AS month, SUM(gmv) AS gmv, SUM(revenue) AS revenue
FROM analytics.order_item_metrics GROUP BY 1 ORDER BY 1;
