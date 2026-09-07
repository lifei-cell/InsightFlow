from __future__ import annotations

import calendar
from dataclasses import dataclass
from datetime import date, datetime
from zoneinfo import ZoneInfo

import numpy as np
import polars as pl

from .config import DataProfile
from .constants import CATEGORIES, CHANNELS, DEVICES, REGIONS, TABLE_ORDER, USER_TIERS, VALID_ORDER_STATUSES
from .ground_truth import build_ground_truth
from .metrics import item_metrics


@dataclass
class DataBundle:
    tables: dict[str, pl.DataFrame]
    ground_truth: dict[str, object]


def _month_starts(start: date, end: date) -> list[date]:
    months: list[date] = []
    current = start.replace(day=1)
    while current <= end:
        months.append(current)
        current = date(current.year + (current.month == 12), current.month % 12 + 1, 1)
    return months


def _ids(prefix: str, count: int, width: int) -> pl.Series:
    return pl.Series([f"{prefix}{value:0{width}d}" for value in range(1, count + 1)])


def _generate_users(profile: DataProfile, rng: np.random.Generator) -> pl.DataFrame:
    regions = rng.choice(REGIONS, profile.users, p=(0.31, 0.22, 0.18, 0.16, 0.13))
    acquisition = rng.choice(CHANNELS, profile.users, p=(0.27, 0.22, 0.18, 0.17, 0.16))
    tiers = rng.choice(USER_TIERS, profile.users, p=(0.64, 0.21, 0.11, 0.04))
    signup_offsets = rng.integers(1, 731, profile.users)
    signup_dates = np.datetime64(profile.start_date) - signup_offsets.astype("timedelta64[D]")
    return pl.DataFrame(
        {
            "user_id": _ids("U", profile.users, 7),
            "signup_date": signup_dates,
            "region": regions,
            "acquisition_channel": acquisition,
            "user_tier": tiers,
        }
    )


def _generate_products(profile: DataProfile, rng: np.random.Generator) -> pl.DataFrame:
    categories = tuple(CATEGORIES)
    category = rng.choice(categories, profile.products, p=(0.27, 0.16, 0.18, 0.14, 0.13, 0.12))
    subcategory = np.array([rng.choice(CATEGORIES[value]) for value in category])
    brands = np.array([f"品牌{value:03d}" for value in rng.integers(1, 151, profile.products)])
    price_cents = rng.integers(3000, 120001, profile.products, dtype=np.int64)
    cost_bps = rng.integers(4300, 7001, profile.products, dtype=np.int64)
    cost_cents = price_cents * cost_bps // 10000
    return pl.DataFrame(
        {
            "product_id": _ids("P", profile.products, 6),
            "category": category,
            "subcategory": subcategory,
            "brand": brands,
            "list_price_cents": price_cents,
            "standard_cost_cents": cost_cents,
        }
    )


def _template_channels(regions: np.ndarray, draws: np.ndarray) -> np.ndarray:
    result = np.empty(len(regions), dtype="U8")
    east = regions == "华东"
    east_edges = np.array((0.43, 0.63, 0.77, 0.89, 1.0))
    other_edges = np.array((0.22, 0.45, 0.66, 0.83, 1.0))
    result[east] = np.array(CHANNELS)[np.searchsorted(east_edges, draws[east], side="right")]
    result[~east] = np.array(CHANNELS)[np.searchsorted(other_edges, draws[~east], side="right")]
    return result


def _generate_orders(
    profile: DataProfile, users: pl.DataFrame, rng: np.random.Generator
) -> tuple[pl.DataFrame, np.ndarray]:
    months = _month_starts(profile.start_date, profile.end_date)
    base_count, remainder = divmod(profile.orders, len(months))
    month_counts = [base_count + (index < remainder) for index in range(len(months))]
    max_count = max(month_counts)

    template_user = rng.integers(0, profile.users, max_count)
    user_regions = users["region"].to_numpy()
    template_region = user_regions[template_user]
    template_channel = _template_channels(template_region, rng.random(max_count))
    template_status = rng.choice(
        ("PAID", "SHIPPED", "COMPLETED", "CANCELLED"),
        max_count,
        p=(0.18, 0.25, 0.54, 0.03),
    )
    template_line_count = 1 + (rng.random(max_count) < 0.20).astype(np.int8)
    template_second = rng.integers(0, 86400, max_count)

    frames: list[pl.DataFrame] = []
    order_offset = 0
    for _month_index, (month, count) in enumerate(zip(months, month_counts, strict=True)):
        days = calendar.monthrange(month.year, month.month)[1]
        slot = np.arange(count, dtype=np.int64)
        day_offset = (slot * 17 + 3) % days
        timestamps = (
            np.datetime64(month)
            + day_offset.astype("timedelta64[D]")
            + template_second[:count].astype("timedelta64[s]")
        ).astype("datetime64[us]")
        frame = pl.DataFrame(
            {
                "order_num": np.arange(order_offset + 1, order_offset + count + 1, dtype=np.int64),
                "user_num": template_user[:count] + 1,
                "order_time": timestamps,
                "region": template_region[:count],
                "channel": template_channel[:count],
                "campaign_id": np.where(template_channel[:count] == "Douyin", "douyin_growth", "always_on"),
                "status": template_status[:count],
                "template_slot": slot,
                "line_count": template_line_count[:count],
                "month": f"{month.year:04d}-{month.month:02d}",
            }
        ).with_columns(
            pl.concat_str(pl.lit("O"), pl.col("order_num").cast(pl.String).str.pad_start(9, "0")).alias(
                "order_id"
            ),
            pl.concat_str(pl.lit("U"), pl.col("user_num").cast(pl.String).str.pad_start(7, "0")).alias(
                "user_id"
            ),
            pl.col("order_time").dt.replace_time_zone(profile.timezone),
        )
        frames.append(frame)
        order_offset += count
    orders = pl.concat(frames, rechunk=True).with_columns(pl.col("status").alias("_base_status"))
    return orders, template_line_count


def _generate_items(
    profile: DataProfile, orders: pl.DataFrame, products: pl.DataFrame
) -> tuple[pl.DataFrame, set[str]]:
    items = (
        orders.select("order_id", "template_slot", "line_count", "month", "region", "channel", "status")
        .with_columns(pl.int_ranges(1, pl.col("line_count") + 1).alias("line_number"))
        .explode("line_number", empty_as_null=True)
        .with_columns(
            (
                (pl.col("template_slot") * 1103515245 + pl.col("line_number") * 12345 + profile.seed)
                % profile.products
                + 1
            ).alias("product_num"),
            (pl.col("template_slot") * 2654435761 + pl.col("line_number") * 97).alias("item_hash"),
        )
        .with_columns(
            pl.concat_str(pl.lit("P"), pl.col("product_num").cast(pl.String).str.pad_start(6, "0")).alias(
                "product_id"
            ),
            (
                1
                + (pl.col("item_hash") % 10 == 0).cast(pl.Int64)
                + (pl.col("item_hash") % 25 == 0).cast(pl.Int64)
            ).alias("quantity"),
            pl.concat_str(("order_id", pl.lit("-"), pl.col("line_number"))).alias("order_item_id"),
        )
        .join(
            products.select("product_id", "category", "list_price_cents", "standard_cost_cents"),
            on="product_id",
        )
        .with_columns(
            pl.when(pl.col("channel") == "Douyin")
            .then(900)
            .when(pl.col("channel") == "Tmall")
            .then(700)
            .when(pl.col("channel") == "JD")
            .then(600)
            .when(pl.col("channel") == "SEM")
            .then(500)
            .otherwise(300)
            .add(pl.col("item_hash") % 301)
            .alias("base_discount_bps"),
            (pl.col("list_price_cents") * pl.col("quantity")).alias("line_gmv_cents"),
            (pl.col("standard_cost_cents") * pl.col("quantity")).alias("product_cost_cents"),
        )
        .with_columns(
            (pl.col("line_gmv_cents") * pl.col("base_discount_bps") // 10000).alias("_base_discount_cents"),
            (
                (pl.col("month") == profile.anomaly_month)
                & (pl.col("region") == "华东")
                & (pl.col("category") == "美妆")
                & (pl.col("channel") == "Douyin")
                & pl.col("status").is_in(VALID_ORDER_STATUSES)
            ).alias("_primary_anomaly"),
        )
        .with_columns(
            pl.when(pl.col("_primary_anomaly"))
            .then(pl.min_horizontal(pl.col("base_discount_bps") + 4500, pl.lit(6200)))
            .otherwise(pl.col("base_discount_bps"))
            .alias("discount_bps")
        )
        .with_columns(
            (pl.col("line_gmv_cents") * pl.col("discount_bps") // 10000).alias("discount_amount_cents")
        )
        .with_columns(
            (pl.col("line_gmv_cents") - pl.col("discount_amount_cents")).alias("line_revenue_cents")
        )
    )

    primary_orders = items.filter(pl.col("_primary_anomaly")).select("order_id").unique()
    august = items.join(primary_orders, on="order_id", how="anti").filter(
        (pl.col("month") == profile.anomaly_month)
        & (pl.col("category") == "家电")
        & pl.col("status").is_in(VALID_ORDER_STATUSES)
    )
    candidates = august.select("order_id").unique().sort("order_id")["order_id"].to_list()
    cancel_count = max(1, round(len(candidates) * 0.06)) if candidates else 0
    cancelled = set(candidates[:cancel_count])
    return items, cancelled


def _apply_appliance_cancellations(orders: pl.DataFrame, cancelled: set[str]) -> pl.DataFrame:
    return orders.with_columns(
        pl.when(pl.col("order_id").is_in(cancelled))
        .then(pl.lit("CANCELLED"))
        .otherwise(pl.col("status"))
        .alias("status")
    )


def _generate_refunds(profile: DataProfile, orders: pl.DataFrame, items: pl.DataFrame) -> pl.DataFrame:
    status = orders.select("order_id", "status", "_base_status")
    candidates = items.drop("status").join(status, on="order_id")
    same_segment = (
        (pl.col("region") == "华东") & (pl.col("category") == "美妆") & (pl.col("channel") == "Douyin")
    )
    valid = pl.col("status").is_in(VALID_ORDER_STATUSES)
    baseline_valid = pl.col("_base_status").is_in(VALID_ORDER_STATUSES)
    base_mask = baseline_valid & (~same_segment) & (pl.col("item_hash") % 1000 < 24)
    extra_mask = (
        valid
        & (pl.col("month") == profile.anomaly_month)
        & (~same_segment)
        & (~base_mask)
        & (pl.col("item_hash") % 1000 >= 24)
        & (pl.col("item_hash") % 1000 < 29)
    )
    selected = candidates.filter(base_mask | extra_mask).with_columns(
        pl.when(extra_mask)
        .then(pl.lit("refund_rate_noise"))
        .otherwise(pl.lit("baseline"))
        .alias("_intervention")
    )
    if selected.is_empty():
        return pl.DataFrame(
            schema={
                "refund_id": pl.String,
                "order_id": pl.String,
                "order_item_id": pl.String,
                "refund_time": pl.Datetime("us", profile.timezone),
                "refund_quantity": pl.Int64,
                "refund_amount_cents": pl.Int64,
                "reason": pl.String,
                "status": pl.String,
                "_intervention": pl.String,
            }
        )
    max_refund_time = datetime(
        profile.end_date.year,
        profile.end_date.month,
        profile.end_date.day,
        23,
        59,
        59,
        tzinfo=ZoneInfo(profile.timezone),
    )
    return (
        selected.with_row_index("refund_num", 1)
        .join(orders.select("order_id", "order_time"), on="order_id")
        .with_columns(
            pl.concat_str(pl.lit("R"), pl.col("refund_num").cast(pl.String).str.pad_start(9, "0")).alias(
                "refund_id"
            ),
            pl.min_horizontal(
                pl.col("order_time") + pl.duration(days=(pl.col("item_hash") % 7 + 1)),
                pl.lit(max_refund_time),
            ).alias("refund_time"),
            pl.col("quantity").alias("refund_quantity"),
            pl.col("line_revenue_cents").alias("refund_amount_cents"),
            pl.when(pl.col("item_hash") % 3 == 0)
            .then(pl.lit("质量问题"))
            .otherwise(pl.lit("七天无理由"))
            .alias("reason"),
            pl.lit("SUCCESS").alias("status"),
        )
        .select(
            "refund_id",
            "order_id",
            "order_item_id",
            "refund_time",
            "refund_quantity",
            "refund_amount_cents",
            "reason",
            "status",
            "_intervention",
        )
    )


def _generate_daily_facts(profile: DataProfile, metrics: pl.DataFrame) -> tuple[pl.DataFrame, pl.DataFrame]:
    daily = (
        metrics.with_columns(pl.col("order_time").dt.date().alias("metric_date"))
        .group_by("metric_date", "region", "channel", "campaign_id")
        .agg(
            pl.col("order_id").n_unique().alias("attributed_orders"),
            pl.col("revenue_cents").sum().alias("attributed_revenue_cents"),
            pl.col("gross_profit_cents").sum().alias("attributed_gross_profit_cents"),
        )
        .with_columns(
            pl.max_horizontal((pl.col("attributed_orders") * 18), pl.lit(120)).alias("clicks"),
        )
        .with_columns(
            (pl.col("clicks") * 24).alias("impressions"),
            pl.max_horizontal((pl.col("attributed_orders") * 27 // 100), pl.lit(1)).alias("new_customers"),
            (pl.col("clicks") * 185).alias("spend_cents"),
        )
        .with_columns(
            pl.when(
                (pl.col("metric_date").dt.strftime("%Y-%m") == profile.anomaly_month)
                & (pl.col("channel") == "SEM")
            )
            .then(pl.col("spend_cents") * 110 // 100)
            .otherwise(pl.col("spend_cents"))
            .alias("spend_cents")
        )
        .sort("metric_date", "region", "channel")
    )
    marketing = daily.select(
        "metric_date",
        "region",
        "channel",
        "campaign_id",
        "impressions",
        "clicks",
        "spend_cents",
        "attributed_orders",
        "attributed_revenue_cents",
        "attributed_gross_profit_cents",
        "new_customers",
    )

    traffic = (
        daily.select("metric_date", "region", "channel", "attributed_orders")
        .with_columns(pl.lit(list(DEVICES)).alias("device"))
        .explode("device", empty_as_null=True)
        .with_columns(
            pl.when(pl.col("device") == "Android")
            .then(45)
            .when(pl.col("device") == "iOS")
            .then(35)
            .otherwise(20)
            .alias("share")
        )
        .with_columns(
            pl.max_horizontal((pl.col("attributed_orders") * 24 * pl.col("share") // 100), pl.lit(20)).alias(
                "sessions"
            )
        )
        .with_columns(
            pl.when(
                (pl.col("metric_date").dt.strftime("%Y-%m") == profile.anomaly_month)
                & (pl.col("region") == "华南")
            )
            .then(pl.col("sessions") * 96 // 100)
            .otherwise(pl.col("sessions"))
            .alias("sessions")
        )
        .with_columns(
            (pl.col("sessions") * 82 // 100).alias("unique_visitors"),
            (pl.col("sessions") * 4).alias("product_views"),
            (pl.col("sessions") * 23 // 100).alias("add_to_cart_sessions"),
            (pl.col("sessions") * 10 // 100).alias("checkout_sessions"),
            (pl.col("attributed_orders") * pl.col("share") // 100).alias("paid_orders"),
        )
        .select(
            "metric_date",
            "region",
            "channel",
            "device",
            "unique_visitors",
            "sessions",
            "product_views",
            "add_to_cart_sessions",
            "checkout_sessions",
            "paid_orders",
        )
        .sort("metric_date", "region", "channel", "device")
    )
    return marketing, traffic


def generate(profile: DataProfile) -> DataBundle:
    rng = np.random.default_rng(profile.seed)
    users = _generate_users(profile, rng)
    products = _generate_products(profile, rng)
    orders_internal, _ = _generate_orders(profile, users, rng)
    items_internal, cancelled = _generate_items(profile, orders_internal, products)
    orders_internal = _apply_appliance_cancellations(orders_internal, cancelled)
    refunds_internal = _generate_refunds(profile, orders_internal, items_internal)
    metrics = item_metrics(orders_internal, items_internal, products, refunds_internal.drop("_intervention"))
    marketing, traffic = _generate_daily_facts(profile, metrics)
    ground_truth = build_ground_truth(
        profile, orders_internal, items_internal, products, refunds_internal, cancelled
    )

    tables = {
        "users": users,
        "products": products,
        "orders": orders_internal.select(
            "order_id", "user_id", "order_time", "region", "channel", "campaign_id", "status"
        ),
        "order_items": items_internal.select(
            "order_item_id",
            "order_id",
            "line_number",
            "product_id",
            "quantity",
            "list_price_cents",
            "line_gmv_cents",
            "discount_amount_cents",
            "line_revenue_cents",
            "product_cost_cents",
        ).rename({"list_price_cents": "unit_list_price_cents"}),
        "refunds": refunds_internal.drop("_intervention"),
        "marketing_daily": marketing,
        "traffic_daily": traffic,
    }
    assert tuple(tables) == TABLE_ORDER
    return DataBundle(tables=tables, ground_truth=ground_truth)
