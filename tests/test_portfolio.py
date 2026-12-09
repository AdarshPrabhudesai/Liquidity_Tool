"""Portfolio liquidation: parsing, capped schedule arithmetic, multi-asset AC, API."""
from datetime import date, timedelta

import zlib

import numpy as np
import pytest

from backend import portfolio as P

DATES = [date(2026, 6, 1) + timedelta(days=i) for i in range(120)]


def _mk(tk, price, adv, beta, idio, f):
    rng = np.random.default_rng(zlib.crc32(tk.encode()))
    r = beta * f + rng.normal(0, idio, 119)
    c = price * np.exp(np.r_[0, np.cumsum(r)])
    return {"ticker": tk, "price": float(c[-1]), "adv": adv, "daily_vol": float(np.std(r[-60:], ddof=1)),
            "spread_bps": 2.0, "dates": DATES, "closes": c, "source": "synthetic"}


F = np.random.default_rng(7).normal(0, 0.015, 119)
MARKET = {
    "LONGA": _mk("LONGA", 100, 4e6, 1.0, 0.003, F),
    "SHORTB": _mk("SHORTB", 100, 4e6, 1.0, 0.003, F),     # near-perfect hedge for LONGA
    "ILLIQ": _mk("ILLIQ", 30, 2e5, 0.8, 0.02, F),
    "BIG": _mk("BIG", 200, 2e7, 1.1, 0.008, F),
}


@pytest.fixture(autouse=True)
def fake_market(monkeypatch):
    def light(tk):
        if tk not in MARKET:
            raise RuntimeError("no price history")
        return MARKET[tk]
    monkeypatch.setattr(P, "market_light", light)


def test_parse():
    pos = P.parse_positions("ticker,quantity\nAAPL,100000\nMSFT -25,000\nNVDA $2m\nTSLA\t-$5m\nAAPL 500")
    assert [(p["ticker"], p["shares"], p["dollars"]) for p in pos] == [
        ("AAPL", 100500.0, None), ("MSFT", -25000.0, None), ("NVDA", None, 2e6), ("TSLA", None, -5e6)]
    with pytest.raises(ValueError):
        P.parse_positions("AAPL")


def test_capped_schedule_arithmetic():
    pos = P.parse_positions("ILLIQ 300000\nBIG $50m\nNOPE 100")
    r = P.liquidate(pos, pov=0.10)
    assert [s["ticker"] for s in r["skipped"]] == ["NOPE"]
    by = {n["ticker"]: n for n in r["names"]}
    assert by["ILLIQ"]["days"] == pytest.approx(300000 / (0.10 * 2e5))                 # 15 days
    assert r["pov_schedule"]["days_total"] == pytest.approx(15)
    n = by["ILLIQ"]
    assert n["cost_bps"] == pytest.approx(n["spread_cost_bps"] + n["temp_cost_bps"] + n["perm_cost_bps"])
    assert n["cost_usd"] == pytest.approx(n["cost_bps"] / 1e4 * n["value"])
    rem = r["pov_schedule"]["remaining_pct"]
    assert rem[0] == pytest.approx(100) and rem[-1] == pytest.approx(0, abs=1e-9) and all(np.diff(rem) <= 1e-9)
    assert sum(b["pct"] for b in r["buckets"]) == pytest.approx(100)
    # BIG ($50M of a ~$61M book) clears on day 1; ILLIQ needs 15 days
    assert r["pov_schedule"]["day1_pct"] > 80


def test_portfolio_ac_keeps_hedge_together():
    pos = P.parse_positions("LONGA 3000000\nSHORTB -3000000\nILLIQ 200000")
    r = P.liquidate(pos, pov=0.10, urgency="medium")
    ac, ps = r["ac_schedule"], r["pov_schedule"]
    lam = ac["lambda"]
    # AC is the optimum of cost + lambda * variance: it must beat the capped schedule on that objective
    assert ac["cost_usd"] + lam * ac["risk_usd"] ** 2 <= ps["cost_usd"] + lam * ps["risk_usd"] ** 2 + 1e-6
    # and with high urgency it buys risk reduction
    hi = P.liquidate(pos, pov=0.10, urgency="high")["ac_schedule"]
    assert hi["risk_usd"] < ac["risk_usd"] and hi["cost_usd"] > ac["cost_usd"]
    by = {n["ticker"]: n for n in r["names"]}
    # the hedged legs are unwound at the same pace, not one before the other
    assert by["LONGA"]["ac_day1_pct"] == pytest.approx(by["SHORTB"]["ac_day1_pct"], rel=0.15)
    # hedged risk is far below the sum of standalone risks
    assert ps["risk_usd"] < 0.6 * ps["risk_if_perfectly_correlated_usd"]


def test_fixed_horizon_flags_cap():
    r = P.liquidate(P.parse_positions("ILLIQ 300000\nBIG 100000"), pov=0.10, horizon_days=5)
    by = {n["ticker"]: n for n in r["names"]}
    assert by["ILLIQ"]["participation"] == pytest.approx(0.30) and by["ILLIQ"]["days"] == 5
    assert r["pov_schedule"]["days_total"] == pytest.approx(5)


def test_api():
    from fastapi.testclient import TestClient
    from backend.main import app
    c = TestClient(app)
    r = c.post("/api/portfolio", json={"positions": "LONGA 1m\nBIG $10m", "pov": 0.2})
    assert r.status_code == 200 and r.json()["n_names"] == 2
    assert c.post("/api/portfolio", json={"positions": "?? !!"}).status_code == 400
