"""Pooled event study on synthetic stocks with planted reactions of known shape."""
import json
import math
from datetime import date, datetime, timedelta, timezone
from zoneinfo import ZoneInfo

import numpy as np
import pytest

from backend import event_study, news, real_data

ET = ZoneInfo("America/New_York")
TICKERS = ["AAA", "BBB", "CCC", "DDD", "EEE"]
U = np.array([12, 8.4, 7, 6.2, 5.7, 5.4, 5.3, 5.5, 5.9, 6.5, 7.4, 9.3, 15.6]); U = U / U.sum()
EARN_TAU, AN_TAU = 60.0, 15.0     # volume-excess decay constants (half-life = tau * ln 2)


def _sessions(n=45):
    d, out = date(2026, 11, 20), []
    while len(out) < n:
        if d.weekday() < 5:
            out.append(d)
        d -= timedelta(days=1)
    return sorted(out)


SESS = _sessions()


def _plan(k):
    """two earnings + two analyst events per ticker, alternating direction."""
    rng = np.random.default_rng(100 + k)
    days = rng.choice(np.arange(22, 44), 4, replace=False)
    mins = [45, 120, 210, 150]
    return [("earnings", SESS[days[0]], mins[0], +1), ("earnings", SESS[days[1]], mins[1], -1),
            ("analyst", SESS[days[2]], mins[2], +1), ("analyst", SESS[days[3]], mins[3], -1)]


PLANS = {t: _plan(i) for i, t in enumerate(TICKERS)}


def _bars(symbol, seed):
    rng = np.random.default_rng(seed)
    plan = {d: (typ, m0, s) for typ, d, m0, s in PLANS.get(symbol, [])}
    minute, daily, px = [], [], 50.0 + seed
    for d in SESS:
        vday = 800_000 * rng.lognormal(0, 0.12)
        dv = 0
        ev = plan.get(d)
        for m in range(390):
            mult, ret = 1.0, rng.normal(0, 0.0003)
            if ev:
                typ, m0, s = ev
                if m >= m0:
                    a, tau = (6.0, EARN_TAU) if typ == "earnings" else (3.0, AN_TAU)
                    mult = 1 + (a - 1) * math.exp(-(m - m0) / tau)
                if typ == "earnings":
                    if m == m0:
                        ret += s * 0.02
                    elif m > m0:
                        ret += s * 0.02 * 0.25 / (390 - m0)          # drift: +25% more by the close
                else:
                    if m == m0:
                        ret += s * 0.006
                    elif m0 < m <= m0 + 120:
                        ret -= s * 0.006 / 120                       # full reversal in 2 hours
            v = vday * U[m // 30] / 30 * rng.lognormal(0, 0.2) * mult
            px *= math.exp(ret)
            t = datetime(d.year, d.month, d.day, 9, 30, tzinfo=ET) + timedelta(minutes=m)
            minute.append({"t": t.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
                           "o": px, "h": px, "l": px, "c": px, "v": int(v), "vw": px})
            dv += int(v)
        daily.append({"t": datetime(d.year, d.month, d.day, tzinfo=ET).astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
                      "o": px, "h": px, "l": px, "c": px, "v": dv, "vw": px})
    return minute, daily


DATA = {t: _bars(t, i + 1) for i, t in enumerate(TICKERS + ["SPY"])}


def _news(symbol):
    out = []
    for typ, d, m0, s in PLANS[symbol]:
        t = datetime(d.year, d.month, d.day, 9, 30, tzinfo=ET) + timedelta(minutes=m0)
        h = (f"{symbol} beats estimates, raises guidance" if s > 0 else f"{symbol} misses estimates, cuts outlook") \
            if typ == "earnings" else (f"Analyst upgrades {symbol} to Buy" if s > 0 else f"Analyst downgrades {symbol} to Sell")
        out.append({"id": len(out), "headline": h, "symbols": [symbol], "source": "benzinga", "url": None,
                    "created_at": t.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")})
    return out


class R:
    def __init__(self, js, status=200):
        self._js, self.status_code, self.text = js, status, json.dumps(js)

    def json(self):
        return self._js


def fake_get(url, params=None, headers=None, timeout=None):
    if url.endswith("/stocks/bars"):
        minute, daily = DATA[params["symbols"]]
        rows = daily if params["timeframe"] == "1Day" else minute
        page = int(params.get("page_token") or 0); lim = params["limit"]
        nxt = str(page + 1) if (page + 1) * lim < len(rows) else None
        return R({"bars": {params["symbols"]: rows[page * lim:(page + 1) * lim]}, "next_page_token": nxt})
    if url == news.NEWS_URL:
        return R({"news": _news(params["symbols"]), "next_page_token": None})
    if "sec.gov" in url:
        return R({}, 404)                                   # EDGAR unavailable -> recorded, not fatal
    raise AssertionError(url)


@pytest.fixture(autouse=True)
def mocks(monkeypatch, tmp_path):
    monkeypatch.setenv("ALPACA_API_KEY_ID", "k"); monkeypatch.setenv("ALPACA_API_SECRET_KEY", "s")
    monkeypatch.setattr(real_data.requests, "get", fake_get)
    monkeypatch.setattr(news, "CACHE_DIR", tmp_path)
    real_data._CACHE.clear(); real_data._GRID_CACHE.clear(); news._CACHE.clear(); event_study._CACHE.clear()


def test_pooled_event_study_recovers_planted_shapes():
    out = event_study.run(TICKERS + ["NOPE"])
    bad = [t for t in out["tickers"] if not t["ok"]]
    assert [t["ticker"] for t in bad] == ["NOPE"]              # one failing ticker doesn't stop the study
    E, A = out["by_type"]["earnings"], out["by_type"]["analyst"]
    assert E["n_events"] == 10 and A["n_events"] == 10 and E["n_tickers"] == 5
    assert out["by_type"]["all"]["n_events"] == 20

    i0 = out["offsets"].index(0)
    assert E["volume_path"]["mean"][i0] == pytest.approx(5.0, rel=0.3)          # first 5 min of 6x decaying
    assert E["half_life_min"] == pytest.approx(EARN_TAU * math.log(2), abs=15)   # ~42 min
    assert A["half_life_min"] == pytest.approx(AN_TAU * math.log(2), abs=10)     # ~10 min
    assert E["continuation"] == pytest.approx(1.25, abs=0.3)                     # drift continues
    assert A["continuation"] < 0.5                                               # reverses
    assert E["windows"]["60m"]["mean_abs_return_bps"] == pytest.approx(200, abs=60)
    assert E["windows"]["60m"]["share_significant"] >= 0.9
    i_pre = out["offsets"].index(-30)
    assert E["volume_path"]["mean"][i_pre] == pytest.approx(1.0, abs=0.35)       # normal before the news


def test_api():
    from fastapi.testclient import TestClient
    from backend.main import app
    r = TestClient(app).post("/api/event_study", json={"tickers": "AAA, BBB ccc"})
    assert r.status_code == 200
    js = r.json()
    assert {t["ticker"] for t in js["tickers"]} == {"AAA", "BBB", "CCC"} and js["by_type"]["earnings"]["n_events"] == 6
