import numpy as np

from backend.models import Market, Impact, ac_trajectory, analyze, bucket_weights, ac_cost

MKT = Market(price=100.0, adv=10_000_000, daily_vol=0.02, spread_bps=2.0)


def test_trajectory_endpoints():
    x = ac_trajectory(1e6, 2.0, 1.0, 26)
    assert x[0] == 1e6 and x[-1] == 0
    assert np.all(np.diff(x) <= 1e-9)


def test_low_urgency_is_linear_in_volume_time():
    x = ac_trajectory(1e6, 1.0, 0.0, 13)
    tau = bucket_weights(13)
    n = -np.diff(x)
    assert np.allclose(n / n.sum(), tau / tau.sum())


def test_urgency_trades_off_cost_and_risk():
    imp = Impact.calibrate(MKT)
    tau = bucket_weights(26)
    tau = tau * 2 / tau.sum()
    slow = ac_cost(ac_trajectory(1e6, 2, 0.1, 26), tau, MKT, imp)
    fast = ac_cost(ac_trajectory(1e6, 2, 3.0, 26), tau, MKT, imp)
    assert fast["expected_cost"] > slow["expected_cost"]
    assert fast["std"] < slow["std"]


def test_cost_grows_with_size():
    small = analyze(100_000, "buy", MKT, n_paths=300)
    big = analyze(3_000_000, "buy", MKT, n_paths=300)
    assert big["almgren_chriss"]["expected_cost_bps"] > small["almgren_chriss"]["expected_cost_bps"]
    for k in big["algorithms"]:
        assert big["algorithms"][k]["mean_cost_bps"] > small["algorithms"][k]["mean_cost_bps"]


def test_days_to_complete():
    r = analyze(2_000_000, "sell", MKT, target_pov=0.10, n_paths=300)
    assert abs(r["summary"]["days_at_target_pov"] - 2.0) < 1e-9
    assert r["recommendation"]["best"] in r["algorithms"]
