SELECT reason, COUNT(*) refund_count, SUM(refund_amount) refund_amount
FROM refunds WHERE status = 'SUCCESS' GROUP BY reason ORDER BY refund_amount DESC;
