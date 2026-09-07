from __future__ import annotations

from dataclasses import dataclass

import polars as pl

from .constants import VALID_ORDER_STATUSES


@dataclass(frozen=True)
class MetricTotals:
    gmv_cents: int
    revenue_cents: int
    order_count: int
    gross_profit_cents: int
    refunded_order_count: int

    @property
    def gross_margin(self) -> float | None:
        return self.gross_profit_cents / self.revenue_cents if self.revenue_cents else None

    @property
    def aov_cents(self) -> float | None:
        return self.revenue_cents / self.order_count if self.order_count else None

    @property
    def refund_rate(self) -> float | None:
        return self.refunded_order_count / self.order_count if self.order_count else None


def item_metrics(
    orders: pl.DataFrame,
    items: pl.DataFrame,
    products: pl.DataFrame,
    refunds: pl.DataFrame,
) -> pl.DataFrame:
    # Internal generation frames carry denormalized dimensions for intervention
    # logic. The order header remains authoritative for order state and slicing.
    item_input = items.drop(
        [
            name
            for name in ("order_time", "region", "channel", "campaign_id", "status")
            if name in items.columns
        ]
    )
    if refunds.is_empty():
        refund_agg = pl.DataFrame(
            schema={
                "order_item_id": pl.String,
                "refund_amount_cents": pl.Int64,
                "refund_quantity": pl.Int64,
            }
        )
    else:
        refund_agg = (
            refunds.filter(pl.col("status") == "SUCCESS")
            .group_by("order_item_id")
            .agg(
                pl.col("refund_amount_cents").sum(),
                pl.col("refund_quantity").sum(),
            )
        )
    return (
        item_input.join(
            orders.select("order_id", "order_time", "region", "channel", "campaign_id", "status"),
            on="order_id",
        )
        .join(products.select("product_id", "category", "subcategory", "brand"), on="product_id")
        .join(refund_agg, on="order_item_id", how="left")
        .with_columns(
            pl.col("refund_amount_cents").fill_null(0),
            pl.col("refund_quantity").fill_null(0),
        )
        .with_columns(
            (
                pl.col("product_cost_cents")
                * (pl.col("quantity") - pl.col("refund_quantity"))
                // pl.col("quantity")
            ).alias("net_cogs_cents"),
            (pl.col("line_revenue_cents") - pl.col("refund_amount_cents")).alias("revenue_cents"),
        )
        .with_columns((pl.col("revenue_cents") - pl.col("net_cogs_cents")).alias("gross_profit_cents"))
        .filter(pl.col("status").is_in(VALID_ORDER_STATUSES))
    )


def totals(metrics: pl.DataFrame) -> MetricTotals:
    if metrics.is_empty():
        return MetricTotals(0, 0, 0, 0, 0)
    row = metrics.select(
        pl.col("line_gmv_cents").sum().alias("gmv"),
        pl.col("revenue_cents").sum().alias("revenue"),
        pl.col("order_id").n_unique().alias("orders"),
        pl.col("gross_profit_cents").sum().alias("profit"),
        pl.col("order_id").filter(pl.col("refund_amount_cents") > 0).n_unique().alias("refunded_orders"),
    ).row(0)
    return MetricTotals(*(int(value) for value in row))
