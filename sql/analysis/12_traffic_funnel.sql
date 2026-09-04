SELECT date_trunc('month', metric_date)::date AS month, SUM(sessions) sessions, SUM(product_views) product_views,
       SUM(add_to_cart_sessions) add_to_cart, SUM(checkout_sessions) checkout, SUM(paid_orders) paid_orders
FROM traffic_daily GROUP BY 1 ORDER BY 1;
