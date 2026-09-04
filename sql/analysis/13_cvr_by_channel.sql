SELECT channel, SUM(paid_orders)::numeric / NULLIF(SUM(sessions), 0) AS cvr
FROM traffic_daily GROUP BY channel ORDER BY cvr DESC;
