SELECT region, category, channel,
       SUM(discount_amount) FILTER (WHERE metric_date BETWEEN DATE '2026-08-01' AND DATE '2026-08-31')
       - SUM(discount_amount) FILTER (WHERE metric_date BETWEEN DATE '2026-07-01' AND DATE '2026-07-31') AS added_discount
FROM analytics.order_item_metrics GROUP BY region, category, channel ORDER BY added_discount DESC LIMIT 20;
