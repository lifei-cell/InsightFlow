SELECT CASE WHEN u.signup_date >= m.metric_date - 30 THEN 'new' ELSE 'existing' END AS user_type,
       COUNT(DISTINCT m.order_id) order_count, SUM(m.revenue) revenue
FROM analytics.order_item_metrics m JOIN users u ON u.user_id = m.user_id
GROUP BY 1 ORDER BY 1;
