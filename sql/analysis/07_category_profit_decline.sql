SELECT category,
       SUM(gross_profit) FILTER (WHERE metric_date BETWEEN DATE '2026-07-01' AND DATE '2026-07-31')
       - SUM(gross_profit) FILTER (WHERE metric_date BETWEEN DATE '2026-08-01' AND DATE '2026-08-31') AS profit_decline
FROM analytics.order_item_metrics GROUP BY category ORDER BY profit_decline DESC;
