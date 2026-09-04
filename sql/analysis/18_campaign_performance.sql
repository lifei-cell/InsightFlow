SELECT campaign_id, SUM(spend) spend, SUM(attributed_orders) attributed_orders,
       SUM(attributed_revenue) attributed_revenue
FROM marketing_daily GROUP BY campaign_id ORDER BY attributed_revenue DESC;
