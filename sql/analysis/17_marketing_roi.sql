SELECT channel, (SUM(attributed_gross_profit) - SUM(spend)) / NULLIF(SUM(spend), 0) AS roi
FROM marketing_daily GROUP BY channel ORDER BY roi DESC;
