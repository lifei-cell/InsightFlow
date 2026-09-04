SELECT p.category, COUNT(DISTINCT r.order_id) refunded_orders, SUM(r.refund_amount) refund_amount
FROM refunds r JOIN order_items i USING(order_item_id) JOIN products p USING(product_id)
WHERE r.status = 'SUCCESS' GROUP BY p.category ORDER BY refund_amount DESC;
