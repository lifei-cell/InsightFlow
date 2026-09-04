SELECT channel, SUM(spend) / NULLIF(SUM(new_customers), 0) AS cac
FROM marketing_daily GROUP BY channel ORDER BY cac DESC;
