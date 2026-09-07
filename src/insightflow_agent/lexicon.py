from __future__ import annotations

METRIC_ALIASES: dict[str, tuple[str, ...]] = {
    "refund_amount_rate": ("退款金额率", "refund amount rate"),
    "gross_margin": ("毛利率", "gross margin"),
    "discount_rate": ("促销折扣率", "折扣率", "discount rate"),
    "gross_profit": ("毛利润", "毛利", "利润", "gross profit"),
    "order_count": ("订单数量", "订单数", "订单量", "order count"),
    "refund_rate": ("退款率", "refund rate"),
    "revenue": ("实收收入", "营收", "收入", "revenue"),
    "aov": ("客单价", "aov"),
    "cac": ("获客成本", "cac"),
    "cvr": ("转化率", "cvr"),
    "roas": ("广告支出回报", "roas"),
    "roi": ("投资回报率", "roi"),
    "gmv": ("成交总额", "成交额", "销售额", "gmv"),
}

DIMENSION_ALIASES: dict[str, tuple[str, ...]] = {
    "region": ("区域", "地区", "region"),
    "category": ("商品类目", "品类", "类目", "category"),
    "channel": ("渠道", "channel"),
    "campaign": ("营销活动", "活动", "campaign"),
    "device": ("设备", "终端", "device"),
    "brand": ("品牌", "brand"),
    "product": ("商品", "产品", "product"),
    "user": ("用户", "客户", "user"),
    "month": ("月份", "月度", "month"),
    "date": ("日期", "每日", "天", "date"),
}

FILTER_VALUES: dict[str, dict[str, str]] = {
    "region": {value.casefold(): value for value in ("华东", "华北", "华南", "华中", "西南")},
    "category": {value.casefold(): value for value in ("美妆", "家电", "食品", "服饰", "数码", "家居")},
    "channel": {value.casefold(): value for value in ("Douyin", "SEM", "JD", "Organic", "Tmall")},
    "device": {value.casefold(): value for value in ("iOS", "Android", "Web")},
}

ROOT_CAUSE_DIMENSIONS: dict[str, tuple[str, ...]] = {
    "sales": ("region", "category", "channel"),
    "marketing": ("region", "channel", "campaign"),
    "traffic": ("region", "channel", "device"),
}

ROOT_CAUSE_DRIVERS: dict[str, tuple[str, ...]] = {
    "gross_profit": ("discount_rate", "gross_margin"),
}
