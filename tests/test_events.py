"""Event-aware execution: event timing, profiles, numeric AC, simulation overlay, API."""
import time

import numpy as np
import pytest

from backend import event_study, events
from backend.models import (Calibration, Impact, Market, ac_trajectory, ac_trajectory_numeric, analyze,
                            bucket_weights, kappa_from_urgency, risk_aversion_lambda)

MKT = Market(price=100, adv=5e6, daily_vol=0.02, spread_bps=3)


def test_event_minute_mapping():
    assert events.event_minute(1, "09:30") == 0
    assert events.event_minute(1, "14:00") == 270
    assert events.event_minute(2, "08:00") == 390            # pre-market -> day 2 open
    assert events.event_minute(1, "16:30") == 390            # after-hours -> next open


def test_bucket_multipliers_shape():
    ev = events.build("earnings", 1, "14:00", False, 0.02)
    m = ev.bucket_multipliers(26)
    assert np.allclose(m[:9], 1.0)                           # before 14:00
    assert m[9] > 3.5                                        # 14:00-14:30 bucket
    assert m[9] > m[10] > m[12] >= ev.rest_mult - 1e-9       # decays
    assert np.allclose(m[13:26], 1.5)                        # next session
    assert ev.jump_bucket() == 9 and ev.jump_bps_sd == pytest.approx(500)
    out = events.build("earnings", 1, None, True, 0.02)
    assert out.jump_bucket() is None and out.bucket_multipliers(13)[0] > 3


def test_numeric_ac_matches_closed_form_and_avoids_jump():
    imp = Impact.calibrate(MKT); K, T, X = 26, 2.0, 1e6
    tau = bucket_weights(K); tau = tau * (T / tau.sum())
    kap = kappa_from_urgency("medium", T); lam = risk_aversion_lambda(kap, MKT, imp)
    eta_d, sig_d = imp.eta * MKT.price / MKT.adv, MKT.daily_vol * MKT.price
    xn = ac_trajectory_numeric(X, tau, eta_d, lam, sig_d)
    assert np.max(np.abs(xn - ac_trajectory(X, T, kap, K))) / X < 0.005
    xj = ac_trajectory_numeric(X, tau, eta_d, lam, sig_d, (0.05 * MKT.price) ** 2, 9)
    assert xj[9] < 0.75 * xn[9] and xj[0] == X and xj[-1] == 0


def test_analyze_with_event():
    base = analyze(1_000_000, "buy", MKT, 0.10, "medium", n_paths=1500)
    cal = Calibration(); cal.event = events.build("earnings", 1, "14:00", False, 0.02)
    r = analyze(1_000_000, "buy", MKT, 0.10, "medium", n_paths=1500, cal=cal)
    e, A, B = r["event"], r["algorithms"], base["algorithms"]
    assert e["ac_pct_remaining_at_event"] < e["ac_plain_pct_remaining_at_event"] - 10
    assert A["AC_OPTIMAL"]["pct_remaining_at_event"] < A["VWAP"]["pct_remaining_at_event"]
    assert A["VWAP"]["std_cost_bps"] > 1.5 * B["VWAP"]["std_cost_bps"]          # jump risk
    assert A["POV"]["days_mean"] < B["POV"]["days_mean"]                         # follows the volume surge
    assert A["AC_OPTIMAL"]["std_cost_bps"] < A["VWAP"]["std_cost_bps"]


def test_profile_from_event_study_and_api():
    offs = list(range(-30, 390, 5))
    vol = [1.0] * 6 + [round(1 + 7 * np.exp(-o / 30), 3) for o in range(0, 390, 5)]
    fake = {"by_type": {"earnings": {"n_events": 12, "n_tickers": 6, "volume_path": {"mean": vol},
                                     "windows": {"30m": {"mean_abs_return_bps": 300}, "close": {"median_volume_multiple": 1.8},
                                                 "next_day": {"median_volume_multiple": 1.3}}}},
            "offsets": offs}
    prof = events.profile_from_study(fake["by_type"]["earnings"], offs)
    assert prof["vol_mult"][0] == pytest.approx(8.0) and prof["jump_bps_sd"] == pytest.approx(300 * np.sqrt(np.pi / 2))
    event_study._CACHE[(("AAA", "BBB"), None)] = (time.time(), fake)
    try:
        from fastapi.testclient import TestClient
        from backend.main import app
        c = TestClient(app)
        body = {"ticker": "XYZ", "quantity": 1_000_000, "use_real_data": False,
                "overrides": {"price": 100, "adv": 5e6, "daily_vol": 0.02, "spread_bps": 3},
                "event": {"type": "earnings", "day": 1, "time": "11:00"}}
        d = c.post("/api/analyze", json=body).json()
        assert d["event"]["source"].startswith("event study (12 events")
        assert d["event"]["study_tickers"] == ["AAA", "BBB"]
        assert d["event_baseline"]["algorithms"]["VWAP"]["std_cost_bps"] < d["algorithms"]["VWAP"]["std_cost_bps"]
        assert any("Unfilled when the news hits" in x for x in d["event_advice"])
        d2 = c.post("/api/analyze", json={**body, "event": {"type": "earnings", "profile": "default", "already_out": True}}).json()
        assert d2["event"]["source"].startswith("default") and d2["event"]["jump_bps_sd"] == 0
        assert "already out" in d2["event_advice"][0]
        d3 = c.post("/api/analyze", json={k: v for k, v in body.items() if k != "event"}).json()
        assert d3["event"] is None and "event_advice" not in d3
    finally:
        event_study._CACHE.clear()
