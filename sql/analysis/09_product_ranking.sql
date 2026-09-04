SELECT product_id, brand, category, SUM(revenue) revenue, SUM(gross_profit) gross_profit
FROM analytics.order_item_metrics GROUP BY product_id, brand, category ORDER BY gross_profit DESC LIMIT 20;
