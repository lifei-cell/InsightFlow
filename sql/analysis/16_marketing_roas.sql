SELECT channel, SUM(attributed_revenue) / NULLIF(SUM(spend), 0) AS roas
FROM marketing_daily GROUP BY channel ORDER BY roas DESC;
