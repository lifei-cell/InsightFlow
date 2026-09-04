SELECT o.user_id, COUNT(DISTINCT m.order_id) order_count, SUM(m.revenue) revenue, SUM(m.gross_profit) gross_profit
FROM analytics.order_item_metrics m JOIN orders o USING(order_id)
GROUP BY o.user_id ORDER BY revenue DESC LIMIT 20;
