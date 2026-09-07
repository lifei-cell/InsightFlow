def test_root_cause_is_ranked_and_explained(ci_bundle):
    truth = ci_bundle.ground_truth
    assert (
        truth["monthly_metrics"]["2026-08"]["gross_profit"]
        < truth["monthly_metrics"]["2026-07"]["gross_profit"]
    )
    assert truth["rankings"]["region"][0]["value"] == "华东"
    assert truth["rankings"]["category"][0]["value"] == "美妆"
    assert truth["rankings"]["channel"][0]["value"] == "Douyin"
    assert truth["root_cause"]["primary_contribution_share"] >= 0.60
    assert truth["root_cause"]["path"] == [
        "2026-08",
        "华东",
        "美妆",
        "Douyin",
        "促销折扣率上升",
        "毛利率下降",
    ]


def test_driver_decomposition_is_exact_to_rounding(ci_bundle):
    truth = ci_bundle.ground_truth
    drivers = sum(float(value) for value in truth["driver_contributions"].values())
    assert abs(drivers - float(truth["profit_decline"])) <= 0.01
