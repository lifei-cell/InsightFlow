SELECT date_trunc('month', o.order_time AT TIME ZONE 'Asia/Shanghai')::date AS month,
       COUNT(DISTINCT r.order_id) FILTER (WHERE r.status = 'SUCCESS')::numeric
       / NULLIF(COUNT(DISTINCT o.order_id), 0) AS refund_rate
FROM orders o LEFT JOIN refunds r USING(order_id)
WHERE o.status IN ('PAID','SHIPPED','COMPLETED') GROUP BY 1 ORDER BY 1;
