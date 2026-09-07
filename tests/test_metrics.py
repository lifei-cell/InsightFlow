from __future__ import annotations

import polars as pl

from insightflow_data.metrics import item_metrics, totals


def test_refund_reverses_revenue_and_cost():
    orders = pl.DataFrame(
        {
            "order_id": ["O1"],
            "order_time": ["2026-08-01T00:00:00+08:00"],
            "region": ["华东"],
            "channel": ["Douyin"],
            "campaign_id": ["C1"],
            "status": ["COMPLETED"],
        }
    ).with_columns(pl.col("order_time").str.to_datetime(time_zone="Asia/Shanghai"))
    products = pl.DataFrame(
        {"product_id": ["P1"], "category": ["美妆"], "subcategory": ["护肤"], "brand": ["B"]}
    )
    items = pl.DataFrame(
        {
            "order_item_id": ["I1"],
            "order_id": ["O1"],
            "product_id": ["P1"],
            "quantity": [2],
            "line_gmv_cents": [20000],
            "discount_amount_cents": [2000],
            "line_revenue_cents": [18000],
            "product_cost_cents": [10000],
        }
    )
    refunds = pl.DataFrame(
        {
            "order_item_id": ["I1"],
            "refund_amount_cents": [9000],
            "refund_quantity": [1],
            "status": ["SUCCESS"],
        }
    )
    result = totals(item_metrics(orders, items, products, refunds))
    assert result.gmv_cents == 20000
    assert result.revenue_cents == 9000
    assert result.gross_profit_cents == 4000
    assert result.refund_rate == 1.0


def test_zero_denominators_return_none():
    result = totals(pl.DataFrame())
    assert result.gross_margin is None
    assert result.aov_cents is None
    assert result.refund_rate is None
