REGIONS = ("华东", "华南", "华北", "华中", "西南")
CHANNELS = ("Douyin", "Tmall", "JD", "SEM", "Organic")
DEVICES = ("iOS", "Android", "Web")
USER_TIERS = ("普通", "银卡", "金卡", "黑金")
ORDER_STATUSES = ("PAID", "SHIPPED", "COMPLETED", "CANCELLED")
VALID_ORDER_STATUSES = ("PAID", "SHIPPED", "COMPLETED")
CATEGORIES = {
    "美妆": ("护肤", "彩妆", "香水"),
    "家电": ("厨房电器", "生活电器", "大家电"),
    "服饰": ("女装", "男装", "鞋包"),
    "食品": ("零食", "饮料", "生鲜"),
    "数码": ("手机配件", "智能设备", "电脑办公"),
    "家居": ("床品", "收纳", "清洁"),
}
MONEY_COLUMNS = {
    "products": ("list_price", "standard_cost"),
    "order_items": ("unit_list_price", "line_gmv", "discount_amount", "line_revenue", "product_cost"),
    "refunds": ("refund_amount",),
    "marketing_daily": ("spend", "attributed_revenue", "attributed_gross_profit"),
}
TABLE_ORDER = (
    "users",
    "products",
    "orders",
    "order_items",
    "refunds",
    "marketing_daily",
    "traffic_daily",
)
