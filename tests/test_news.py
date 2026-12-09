"""News-surprise pipeline with mocked Alpaca (bars + news) and SEC EDGAR, and a planted shock."""
import json
import sys
from datetime import date, datetime, timedelta, timezone
from zoneinfo import ZoneInfo

import numpy as np
import pytest

from backend import news, real_data

ET = ZoneInfo("America/New_York")
SYM = "NEWSCO"


def _sessions(n=40):
    d, out = date(2026, 11, 20), []
    while len(out) < n:
        if d.weekday() < 5:
            out.append(d)
        d -= timedelta(days=1)
    return sorted(out)


SESS = _sessions()
SHOCK_DAY, SHOCK_MIN = SESS[25], 11 * 60 + 2 - 570          # 11:02 ET
QUIET_DAY = SESS[15]
AH_DAY = SESS[30]                                             # 8-K at 16:30 -> next session open
U = np.array([12, 8.4, 7, 6.2, 5.7, 5.4, 5.3, 5.5, 5.9, 6.5, 7.4, 9.3, 15.6]); U = U / U.sum()


def _bars(symbol, seed):
    rng = np.random.default_rng(seed)
    minute, daily, px = [], [], 100.0
    for d in SESS:
        vol_day = 1_000_000 * rng.lognormal(0, 0.15)
        dv = 0
        for m in range(390):
            v = vol_day * U[m // 30] / 30 * rng.lognormal(0, 0.25)
            px *= np.exp(rng.normal(0, 0.0004))
            if symbol == SYM and d == SHOCK_DAY:
                if m == SHOCK_MIN:
                    px *= 1.02                                 # +2% jump
                if SHOCK_MIN <= m < SHOCK_MIN + 60:
                    v *= 6                                     # 6x volume for an hour
            t = datetime(d.year, d.month, d.day, 9, 30, tzinfo=ET) + timedelta(minutes=m)
            minute.append({"t": t.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
                           "o": px, "h": px, "l": px, "c": px, "v": int(v), "vw": px})
            dv += int(v)
        daily.append({"t": datetime(d.year, d.month, d.day, tzinfo=ET).astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
                      "o": px, "h": px, "l": px, "c": px, "v": dv, "vw": px})
    return minute, daily


DATA = {SYM: _bars(SYM, 1), "SPY": _bars("SPY", 2)}


def _iso(d, hh, mm):
    return datetime(d.year, d.month, d.day, hh, mm, tzinfo=ET).astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


NEWS = [
    {"created_at": _iso(SHOCK_DAY, 11, 2), "headline": "NewsCo beats Q3 estimates, raises full-year guidance", "symbols": [SYM]},
    {"created_at": _iso(SHOCK_DAY, 11, 15), "headline": "NewsCo shares jump after earnings beat", "symbols": [SYM]},
    {"created_at": _iso(QUIET_DAY, 13, 0), "headline": "Analyst maintains Neutral on NewsCo, price target unchanged", "symbols": [SYM]},
    {"created_at": _iso(SESS[20], 12, 0), "headline": "Stocks to watch today", "symbols": [SYM, "A", "B", "C", "D", "E", "F"]},
]


class R:
    def __init__(self, js=None, status=200, text=None):
        self._js, self.status_code = js, status
        self.text = text if text is not None else json.dumps(js)

    def json(self):
        return self._js if self._js is not None else json.loads(self.text)


def fake_get(url, params=None, headers=None, timeout=None):
    if url.endswith("/stocks/bars"):
        minute, daily = DATA[params["symbols"]]
        rows = daily if params["timeframe"] == "1Day" else minute
        page = int(params.get("page_token") or 0); lim = params["limit"]
        nxt = str(page + 1) if (page + 1) * lim < len(rows) else None
        return R({"bars": {params["symbols"]: rows[page * lim:(page + 1) * lim]}, "next_page_token": nxt})
    if url == news.NEWS_URL:
        assert params["symbols"] == SYM and params["include_content"] == "false"
        items = [{"id": i, "headline": n["headline"], "created_at": n["created_at"], "symbols": n["symbols"],
                  "source": "benzinga", "url": f"https://example.com/{i}"} for i, n in enumerate(NEWS)]
        page = int(params.get("page_token") or 0)
        chunk = items[page * 2:(page + 1) * 2]                          # force pagination
        return R({"news": chunk, "next_page_token": str(page + 1) if (page + 1) * 2 < len(items) else None})
    if url == news.SEC_TICKERS_URL:
        assert "User-Agent" in headers
        return R({"0": {"cik_str": 1234567, "ticker": SYM, "title": "NewsCo Inc"}})
    if url.startswith("https://data.sec.gov/submissions/CIK0001234567"):
        acc = f"{AH_DAY.isoformat()}T16:30:00.000Z"                     # EDGAR: Eastern time labelled Z
        return R({"filings": {"recent": {
            "form": ["8-K", "4"], "acceptanceDateTime": [acc, acc], "items": ["2.02,9.01", ""],
            "accessionNumber": ["0001234567-26-000001", "x"], "primaryDocument": ["ex991.htm", "y"]}}})
    raise AssertionError(url)


@pytest.fixture(autouse=True)
def mocks(monkeypatch, tmp_path):
    monkeypatch.setenv("ALPACA_API_KEY_ID", "k"); monkeypatch.setenv("ALPACA_API_SECRET_KEY", "s")
    monkeypatch.setattr(real_data.requests, "get", fake_get)
    monkeypatch.setattr(news, "CACHE_DIR", tmp_path)
    real_data._CACHE.clear(); real_data._GRID_CACHE.clear(); news._CACHE.clear()


def test_classify():
    assert news.classify("Apple beats estimates, raises guidance") == ("earnings", 1)
    assert news.classify("Morgan Stanley downgrades XYZ to Underweight")[0] == "analyst"
    assert news.classify("XYZ to acquire ABC in $5B deal")[0] == "m&a"
    assert news.classify("Analyst upgrades XYZ to Buy")[0] == "analyst"            # not M&A ("to buy")
    assert news.classify("XYZ agrees to buy ABC for $2B")[0] == "m&a"
    assert news.classify("Goldman raises XYZ price target after earnings beat")[0] == "analyst"
    assert news.filing_type("8-K", "2.02,9.01") == ("earnings", "8-K: earnings release")


def test_session_mapping():
    s = SESS
    assert news.map_to_session(datetime(s[3].year, s[3].month, s[3].day, 10, 15, tzinfo=ET), s) == (3, 45, "intraday")
    assert news.map_to_session(datetime(s[3].year, s[3].month, s[3].day, 7, 0, tzinfo=ET), s) == (3, 0, "pre-market")
    assert news.map_to_session(datetime(s[3].year, s[3].month, s[3].day, 17, 0, tzinfo=ET), s) == (4, 0, "after-hours")


def test_surprise_detects_planted_shock():
    out = news.surprise(SYM)
    assert out["sources"]["alpaca_news"]["ok"] and out["sources"]["sec"]["ok"]
    ev = {e["date"]: e for e in out["events"]}
    shock = ev[str(SHOCK_DAY)]
    assert shock["n_items"] == 2 and shock["minute"] == SHOCK_MIN and shock["timing"] == "intraday"
    assert shock["type"] == "earnings" and shock["direction_hint"] == 1
    w60 = shock["windows"]["60m"]
    assert w60["volume_multiple"] == pytest.approx(6, rel=0.35) and w60["volume_z"] > 5
    assert w60["abnormal_return_bps"] == pytest.approx(200, abs=60) and w60["return_z"] > 4
    quiet = ev[str(QUIET_DAY)]["windows"]["60m"]
    assert abs(quiet["volume_z"]) < 3 and abs(quiet["return_z"]) < 3
    assert str(SESS[20]) not in ev                                   # 7-ticker round-up dropped
    ah = ev[str(SESS[31])]                                            # 8-K at 16:30 -> next open
    assert ah["timing"] == "after-hours" and ah["minute"] == 0 and "SEC EDGAR" in ah["sources"]
    assert len(out["daily"]) == len(SESS) and shock["path"]["minutes"][0] == SHOCK_MIN - 30


def test_api_endpoint():
    from fastapi.testclient import TestClient
    from backend.main import app
    r = TestClient(app).get(f"/api/news/{SYM}")
    assert r.status_code == 200 and len(r.json()["events"]) == 3


def test_news_every_day_still_has_a_baseline(monkeypatch):
    """Heavily covered names have news on almost every session; the surprise must still be measured."""
    daily_news = [{"created_at": _iso(d, 14, 0), "headline": f"Company announces product update {i}", "symbols": [SYM]}
                  for i, d in enumerate(SESS) if d != SHOCK_DAY]
    monkeypatch.setattr(sys.modules[__name__], "NEWS", NEWS + daily_news)
    out = news.surprise(SYM)
    assert out["baseline"].startswith("all sessions")
    shock = {e["date"]: e for e in out["events"]}[str(SHOCK_DAY)]
    w60 = shock["windows"]["60m"]
    assert w60 is not None and w60["volume_multiple"] == pytest.approx(6, rel=0.35)
    assert w60["abnormal_return_bps"] == pytest.approx(200, abs=60)
    other = {e["date"]: e for e in out["events"]}[str(SESS[10])]
    assert all(other["windows"][k] is not None for k in ("30m", "60m", "close"))
