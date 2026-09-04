from insightflow_data.config import load_profile


def test_profiles_are_sized_for_ci_and_full():
    ci = load_profile("ci")
    full = load_profile("full")
    assert (ci.users, ci.products, ci.orders) == (2000, 500, 10000)
    assert (full.users, full.products, full.orders) == (100000, 5000, 1000000)
    assert ci.seed == full.seed == 20260904
    assert ci.start_date.isoformat() == "2025-09-01"
    assert ci.end_date.isoformat() == "2026-08-31"
