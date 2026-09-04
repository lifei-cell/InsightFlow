SELECT region, category, channel, SUM(discount_amount) discount, SUM(gross_profit) gross_profit,
       SUM(gross_profit) / NULLIF(SUM(revenue), 0) gross_margin
FROM analytics.order_item_metrics
WHERE metric_date BETWEEN DATE '2026-08-01' AND DATE '2026-08-31'
GROUP BY region, category, channel ORDER BY gross_profit ASC LIMIT 20;
