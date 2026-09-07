from __future__ import annotations

import polars as pl

from .config import DataProfile
from .metrics import item_metrics, totals


def _money(cents: int | float) -> str:
    return f"{cents / 100:.2f}"


def _ranked_declines(metrics: pl.DataFrame, dimension: str) -> list[dict[str, object]]:
    grouped = (
        metrics.filter(pl.col("order_time").dt.strftime("%Y-%m").is_in(("2026-07", "2026-08")))
        .with_columns(pl.col("order_time").dt.strftime("%Y-%m").alias("month_key"))
        .group_by(dimension, "month_key")
        .agg(pl.col("gross_profit_cents").sum())
        .pivot(on="month_key", index=dimension, values="gross_profit_cents")
        .fill_null(0)
        .with_columns((pl.col("2026-07") - pl.col("2026-08")).alias("decline_cents"))
        .sort("decline_cents", descending=True)
    )
    return [
        {
            "value": row[dimension],
            "decline": _money(row["decline_cents"]),
            "decline_cents": row["decline_cents"],
        }
        for row in grouped.to_dicts()
    ]


def build_ground_truth(
    profile: DataProfile,
    orders: pl.DataFrame,
    items: pl.DataFrame,
    products: pl.DataFrame,
    refunds: pl.DataFrame,
    cancelled: set[str],
) -> dict[str, object]:
    public_refunds = refunds.drop("_intervention")
    observed = item_metrics(orders, items, products, public_refunds)
    monthly: dict[str, dict[str, object]] = {}
    for month in ("2026-07", "2026-08"):
        value = totals(observed.filter(pl.col("order_time").dt.strftime("%Y-%m") == month))
        monthly[month] = {
            "gmv": _money(value.gmv_cents),
            "revenue": _money(value.revenue_cents),
            "order_count": value.order_count,
            "gross_profit": _money(value.gross_profit_cents),
            "gross_margin": value.gross_margin,
            "refund_rate": value.refund_rate,
        }

    july_profit = int(round(float(str(monthly["2026-07"]["gross_profit"])) * 100))
    august_profit = int(round(float(str(monthly["2026-08"]["gross_profit"])) * 100))
    total_decline = july_profit - august_profit
    primary_contribution = int(
        items.filter(pl.col("_primary_anomaly"))
        .select((pl.col("discount_amount_cents") - pl.col("_base_discount_cents")).sum())
        .item()
        or 0
    )

    baseline_orders = orders.with_columns(pl.col("_base_status").alias("status"))
    baseline_items = items.with_columns(
        pl.col("_base_discount_cents").alias("discount_amount_cents"),
        (pl.col("line_gmv_cents") - pl.col("_base_discount_cents")).alias("line_revenue_cents"),
    )
    baseline_refunds = refunds.filter(pl.col("_intervention") == "baseline").drop("_intervention")
    baseline_metrics = item_metrics(baseline_orders, baseline_items, products, baseline_refunds)
    volume_contribution = int(
        baseline_metrics.filter(pl.col("order_id").is_in(cancelled))
        .select(pl.col("gross_profit_cents").sum())
        .item()
        or 0
    )
    extra_refunds = refunds.filter(pl.col("_intervention") == "refund_rate_noise")
    refund_contribution = int(
        extra_refunds.join(items.select("order_item_id", "product_cost_cents"), on="order_item_id")
        .select((pl.col("refund_amount_cents") - pl.col("product_cost_cents")).sum())
        .item()
        or 0
    )
    driver_sum = primary_contribution + volume_contribution + refund_contribution
    baseline_august_profit = totals(
        baseline_metrics.filter(pl.col("order_time").dt.strftime("%Y-%m") == "2026-08")
    ).gross_profit_cents
    contribution_share = primary_contribution / total_decline if total_decline else 0.0
    rankings = {
        dimension: _ranked_declines(observed, dimension) for dimension in ("region", "category", "channel")
    }

    expected = {"region": "华东", "category": "美妆", "channel": "Douyin"}
    for dimension, expected_value in expected.items():
        actual = rankings[dimension][0]["value"]
        if actual != expected_value:
            raise AssertionError(
                f"Ground truth calibration failed for {dimension}: {actual} != {expected_value}"
            )
    if total_decline <= 0:
        raise AssertionError("August gross profit must be lower than July")
    if contribution_share < 0.60:
        raise AssertionError(f"Primary contribution share {contribution_share:.3f} is below 0.60")
    if abs(driver_sum - total_decline) > max(10, total_decline * 0.002):
        raise AssertionError(
            "Driver decomposition mismatch: "
            f"discount={primary_contribution}, volume={volume_contribution}, "
            f"refund={refund_contribution}, drivers={driver_sum}, decline={total_decline}, "
            f"baseline_august={baseline_august_profit}, july={july_profit}"
        )

    return {
        "schema_version": 1,
        "profile": profile.name,
        "seed": profile.seed,
        "period": {"start": profile.start_date.isoformat(), "end": profile.end_date.isoformat()},
        "monthly_metrics": monthly,
        "profit_decline": _money(total_decline),
        "root_cause": {
            "path": ["2026-08", "华东", "美妆", "Douyin", "促销折扣率上升", "毛利率下降"],
            "primary_contribution": _money(primary_contribution),
            "primary_contribution_share": contribution_share,
        },
        "driver_contributions": {
            "discount": _money(primary_contribution),
            "sales_volume": _money(volume_contribution),
            "cost": "0.00",
            "refund": _money(refund_contribution),
        },
        "rankings": rankings,
        "distractors": {
            "south_china_traffic_change": -0.04,
            "appliance_sales_change": -0.06,
            "refund_rate_change": "slight_increase",
            "sem_cac_change": 0.10,
        },
        "checks": {
            "august_profit_below_july": True,
            "primary_ranked_first_at_each_level": True,
            "primary_contribution_at_least_60_percent": True,
            "driver_decomposition_difference": _money(driver_sum - total_decline),
        },
    }
