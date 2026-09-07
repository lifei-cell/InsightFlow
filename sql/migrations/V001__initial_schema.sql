-- Initial InsightFlow data foundation and semantic-query schema.
CREATE SCHEMA IF NOT EXISTS analytics;

CREATE TABLE IF NOT EXISTS users (
    user_id VARCHAR(16) PRIMARY KEY,
    signup_date DATE NOT NULL,
    region VARCHAR(16) NOT NULL,
    acquisition_channel VARCHAR(32) NOT NULL,
    user_tier VARCHAR(16) NOT NULL
);

CREATE TABLE IF NOT EXISTS products (
    product_id VARCHAR(16) PRIMARY KEY,
    category VARCHAR(32) NOT NULL,
    subcategory VARCHAR(32) NOT NULL,
    brand VARCHAR(64) NOT NULL,
    list_price NUMERIC(18,2) NOT NULL CHECK (list_price >= 0),
    standard_cost NUMERIC(18,2) NOT NULL CHECK (standard_cost >= 0 AND standard_cost <= list_price)
);

CREATE TABLE IF NOT EXISTS orders (
    order_id VARCHAR(16) PRIMARY KEY,
    user_id VARCHAR(16) NOT NULL REFERENCES users(user_id),
    order_time TIMESTAMPTZ NOT NULL,
    region VARCHAR(16) NOT NULL,
    channel VARCHAR(32) NOT NULL,
    campaign_id VARCHAR(64) NOT NULL,
    status VARCHAR(16) NOT NULL CHECK (status IN ('PAID','SHIPPED','COMPLETED','CANCELLED'))
);

CREATE TABLE IF NOT EXISTS order_items (
    order_item_id VARCHAR(24) PRIMARY KEY,
    order_id VARCHAR(16) NOT NULL REFERENCES orders(order_id),
    line_number INTEGER NOT NULL CHECK (line_number > 0),
    product_id VARCHAR(16) NOT NULL REFERENCES products(product_id),
    quantity INTEGER NOT NULL CHECK (quantity > 0),
    unit_list_price NUMERIC(18,2) NOT NULL CHECK (unit_list_price >= 0),
    line_gmv NUMERIC(18,2) NOT NULL CHECK (line_gmv >= 0),
    discount_amount NUMERIC(18,2) NOT NULL CHECK (discount_amount >= 0 AND discount_amount <= line_gmv),
    line_revenue NUMERIC(18,2) NOT NULL CHECK (line_revenue = line_gmv - discount_amount),
    product_cost NUMERIC(18,2) NOT NULL CHECK (product_cost >= 0),
    UNIQUE (order_id, line_number)
);

CREATE TABLE IF NOT EXISTS refunds (
    refund_id VARCHAR(16) PRIMARY KEY,
    order_id VARCHAR(16) NOT NULL REFERENCES orders(order_id),
    order_item_id VARCHAR(24) NOT NULL REFERENCES order_items(order_item_id),
    refund_time TIMESTAMPTZ NOT NULL,
    refund_quantity INTEGER NOT NULL CHECK (refund_quantity > 0),
    refund_amount NUMERIC(18,2) NOT NULL CHECK (refund_amount >= 0),
    reason VARCHAR(32) NOT NULL,
    status VARCHAR(16) NOT NULL CHECK (status IN ('PENDING','SUCCESS','REJECTED'))
);

CREATE TABLE IF NOT EXISTS marketing_daily (
    metric_date DATE NOT NULL,
    region VARCHAR(16) NOT NULL,
    channel VARCHAR(32) NOT NULL,
    campaign_id VARCHAR(64) NOT NULL,
    impressions BIGINT NOT NULL CHECK (impressions >= 0),
    clicks BIGINT NOT NULL CHECK (clicks >= 0 AND clicks <= impressions),
    spend NUMERIC(18,2) NOT NULL CHECK (spend >= 0),
    attributed_orders BIGINT NOT NULL CHECK (attributed_orders >= 0),
    attributed_revenue NUMERIC(18,2) NOT NULL CHECK (attributed_revenue >= 0),
    attributed_gross_profit NUMERIC(18,2) NOT NULL,
    new_customers BIGINT NOT NULL CHECK (new_customers >= 0),
    PRIMARY KEY (metric_date, region, channel, campaign_id)
);

CREATE TABLE IF NOT EXISTS traffic_daily (
    metric_date DATE NOT NULL,
    region VARCHAR(16) NOT NULL,
    channel VARCHAR(32) NOT NULL,
    device VARCHAR(16) NOT NULL,
    unique_visitors BIGINT NOT NULL CHECK (unique_visitors >= 0),
    sessions BIGINT NOT NULL CHECK (sessions >= 0),
    product_views BIGINT NOT NULL CHECK (product_views >= 0),
    add_to_cart_sessions BIGINT NOT NULL CHECK (add_to_cart_sessions >= 0),
    checkout_sessions BIGINT NOT NULL CHECK (checkout_sessions >= 0),
    paid_orders BIGINT NOT NULL CHECK (paid_orders >= 0),
    PRIMARY KEY (metric_date, region, channel, device)
);

CREATE INDEX IF NOT EXISTS idx_orders_time ON orders(order_time);
CREATE INDEX IF NOT EXISTS idx_orders_dimensions ON orders(region, channel, order_time);
CREATE INDEX IF NOT EXISTS idx_order_items_order ON order_items(order_id);
CREATE INDEX IF NOT EXISTS idx_order_items_product ON order_items(product_id);
CREATE INDEX IF NOT EXISTS idx_products_category ON products(category, subcategory);
CREATE INDEX IF NOT EXISTS idx_refunds_item_status ON refunds(order_item_id, status);
CREATE INDEX IF NOT EXISTS idx_marketing_dimensions ON marketing_daily(metric_date, region, channel);
CREATE INDEX IF NOT EXISTS idx_traffic_dimensions ON traffic_daily(metric_date, region, channel);

CREATE OR REPLACE VIEW analytics.order_item_metrics AS
WITH refund_totals AS (
    SELECT order_item_id,
           SUM(refund_amount) FILTER (WHERE status = 'SUCCESS') AS refund_amount,
           SUM(refund_quantity) FILTER (WHERE status = 'SUCCESS') AS refund_quantity
    FROM refunds
    GROUP BY order_item_id
)
SELECT o.order_id,
       i.order_item_id,
       o.user_id,
       o.order_time,
       (o.order_time AT TIME ZONE 'Asia/Shanghai')::date AS metric_date,
       o.region,
       o.channel,
       o.campaign_id,
       p.product_id,
       p.category,
       p.subcategory,
       p.brand,
       i.quantity,
       i.line_gmv AS gmv,
       i.discount_amount,
       i.line_revenue - COALESCE(r.refund_amount, 0) AS revenue,
       i.product_cost * (i.quantity - COALESCE(r.refund_quantity, 0)) / i.quantity AS net_cogs,
       i.line_revenue - COALESCE(r.refund_amount, 0)
         - i.product_cost * (i.quantity - COALESCE(r.refund_quantity, 0)) / i.quantity AS gross_profit,
       COALESCE(r.refund_amount, 0) AS refund_amount
FROM orders o
JOIN order_items i ON i.order_id = o.order_id
JOIN products p ON p.product_id = i.product_id
LEFT JOIN refund_totals r ON r.order_item_id = i.order_item_id
WHERE o.status IN ('PAID','SHIPPED','COMPLETED');

CREATE OR REPLACE VIEW analytics.daily_business_metrics AS
SELECT metric_date,
       region,
       channel,
       SUM(gmv) AS gmv,
       SUM(revenue) AS revenue,
       COUNT(DISTINCT order_id) AS order_count,
       SUM(gross_profit) AS gross_profit,
       CASE WHEN SUM(revenue) = 0 THEN NULL ELSE SUM(gross_profit) / SUM(revenue) END AS gross_margin,
       CASE WHEN COUNT(DISTINCT order_id) = 0 THEN NULL ELSE SUM(revenue) / COUNT(DISTINCT order_id) END AS aov
FROM analytics.order_item_metrics
GROUP BY metric_date, region, channel;

DO $$
BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'insightflow_reader') THEN
        CREATE ROLE insightflow_reader NOLOGIN;
    END IF;
END
$$;

GRANT USAGE ON SCHEMA public, analytics TO insightflow_reader;
GRANT SELECT ON ALL TABLES IN SCHEMA public, analytics TO insightflow_reader;
ALTER DEFAULT PRIVILEGES IN SCHEMA public GRANT SELECT ON TABLES TO insightflow_reader;
ALTER DEFAULT PRIVILEGES IN SCHEMA analytics GRANT SELECT ON TABLES TO insightflow_reader;
