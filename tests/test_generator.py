from __future__ import annotations

import polars as pl

from insightflow_data.constants import TABLE_ORDER, VALID_ORDER_STATUSES
from insightflow_data.generator import generate


def test_expected_tables_and_scale(ci_bundle):
    assert tuple(ci_bundle.tables) == TABLE_ORDER
    assert ci_bundle.tables["orders"].height == 10000
    assert 11500 <= ci_bundle.tables["order_items"].height <= 12500
    assert ci_bundle.tables["users"].height == 2000
    assert ci_bundle.tables["products"].height == 500


def test_generation_is_deterministic(ci_profile, ci_bundle):
    second = generate(ci_profile)
    for table in TABLE_ORDER:
        assert ci_bundle.tables[table].equals(second.tables[table])
    assert ci_bundle.ground_truth == second.ground_truth


def test_referential_integrity_and_amount_invariants(ci_bundle):
    tables = ci_bundle.tables
    assert set(tables["orders"]["user_id"]) <= set(tables["users"]["user_id"])
    assert set(tables["order_items"]["order_id"]) <= set(tables["orders"]["order_id"])
    assert set(tables["order_items"]["product_id"]) <= set(tables["products"]["product_id"])
    assert set(tables["refunds"]["order_item_id"]) <= set(tables["order_items"]["order_item_id"])
    assert tables["orders"]["order_id"].n_unique() == tables["orders"].height
    assert tables["order_items"]["order_item_id"].n_unique() == tables["order_items"].height
    assert (
        tables["order_items"]
        .select(
            (pl.col("line_revenue_cents") == pl.col("line_gmv_cents") - pl.col("discount_amount_cents")).all()
        )
        .item()
    )
    assert tables["order_items"].select((pl.col("discount_amount_cents") >= 0).all()).item()


def test_all_events_are_inside_contract_period(ci_bundle, ci_profile):
    orders = ci_bundle.tables["orders"]
    refunds = ci_bundle.tables["refunds"]
    assert orders["order_time"].dt.date().min() >= ci_profile.start_date
    assert orders["order_time"].dt.date().max() <= ci_profile.end_date
    assert refunds["refund_time"].dt.date().min() >= ci_profile.start_date
    assert refunds["refund_time"].dt.date().max() <= ci_profile.end_date


def test_cancelled_orders_are_excluded_from_valid_statuses(ci_bundle):
    orders = ci_bundle.tables["orders"]
    assert orders.filter(pl.col("status") == "CANCELLED").height > 0
    assert set(orders["status"].unique()) == set(VALID_ORDER_STATUSES) | {"CANCELLED"}
