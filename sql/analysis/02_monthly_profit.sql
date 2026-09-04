SELECT date_trunc('month', metric_date)::date AS month, SUM(gross_profit) AS gross_profit,
       SUM(gross_profit) / NULLIF(SUM(revenue), 0) AS gross_margin
FROM analytics.order_item_metrics GROUP BY 1 ORDER BY 1;
