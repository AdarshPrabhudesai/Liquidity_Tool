"""Exercise the Alpaca/FINRA pipeline end-to-end against mocked HTTP responses
in the providers' documented formats (no network or API keys needed)."""
from datetime import date, datetime, timedelta, timezone
from zoneinfo import ZoneInfo

import numpy as np
import pytest

from backend import real_data

ET = ZoneInfo("America/New_York")
SYM = "TEST"


def _sessions(n=70):
    d, out = date.today() - timedelta(days=1), []
    while len(out) < n:
        if d.weekday() < 5:
            out.append(d)
        d -= timedelta(days=1)
    return sorted(out)


SESSIONS = _sessions()
HALF_DAY = SESSIONS[10]          # early close -> must be dropped
RNG = np.random.default_rng(0)
U = np.array([12, 8.4, 7, 6.2, 5.7, 5.4, 5.3, 5.5, 5.9, 6.5, 7.4, 9.3, 15.6])
U = U / U.sum()


def _minute_bars():
    bars, px = [], 100.0
    for d in SESSIONS:
        day_vol = 1_000_000 * RNG.lognormal(0, 0.25)
        start = datetime(d.year, d.month, d.day, 8, 0, tzinfo=ET)       # includes pre-market
        end_min = 13 * 60 if d == HALF_DAY else 18 * 60                  # includes after-hours
        t = start
        while t.hour * 60 + t.minute < end_min:
            m = t.hour * 60 + t.minute - 570
            in_rth = 0 <= m < 390
            k = min(max(m // 30, 0), 12)
            v = day_vol * U[k] / 30 * RNG.lognormal(0, 0.3) if in_rth else 200
            px *= np.exp(RNG.normal(0, 0.0008))
            bars.append({"t": t.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
                         "o": px, "h": px * 1.0005, "l": px * 0.9995, "c": px,
                         "v": int(v), "n": 10, "vw": px})
            t += timedelta(minutes=1)
    return bars


MINUTE = _minute_bars()


def _daily():
    out, px = [], 100.0
    d = date.today() - timedelta(days=200)
    while d < date.today():
        if d.weekday() < 5:
            px *= np.exp(RNG.normal(0, 0.015))
            ts = datetime(d.year, d.month, d.day, tzinfo=ET).astimezone(timezone.utc)   # midnight ET, like Alpaca
            out.append({"t": ts.strftime("%Y-%m-%dT%H:%M:%SZ"), "o": px, "h": px, "l": px, "c": px,
                        "v": int(1_000_000 * RNG.lognormal(0, 0.25)), "n": 1, "vw": px})
        d += timedelta(days=1)
    return out


DAILY = _daily()


class Resp:
    def __init__(self, js, status=200):
        self._js, self.status_code, self.text = js, status, "x"

    def json(self):
        return self._js

    def raise_for_status(self):
        pass


def fake_get(url, params=None, headers=None, timeout=None):
    if "cdn.finra.org" in url:                       # FINRA Reg SHO daily file
        ymd = url.rsplit("CNMSshvol", 1)[1][:8]
        d = date(int(ymd[:4]), int(ymd[4:6]), int(ymd[6:]))
        if d.weekday() >= 5:
            return Resp(None, 403)
        txt = ("Date|Symbol|ShortVolume|ShortExemptVolume|TotalVolume|Market\n"
               f"{ymd}|AAA|10|0|20|B,Q,N\n"
               f"{ymd}|{SYM}|200000|1000|{int(450000 + 50000 * (d.day % 5))}|B,Q,N\n")
        r = Resp(None); r.text = txt
        return r
    assert headers["APCA-API-KEY-ID"] == "k"
    if url.endswith("/stocks/bars"):
        data = DAILY if params["timeframe"] == "1Day" else MINUTE
        page = int(params.get("page_token") or 0)
        lim = params["limit"]
        chunk = data[page * lim:(page + 1) * lim]
        nxt = str(page + 1) if (page + 1) * lim < len(data) else None
        return Resp({"bars": {SYM: chunk}, "next_page_token": nxt})
    if url.endswith("/stocks/quotes"):
        mid = 100.0
        t = datetime.fromisoformat(params["start"].replace("Z", "+00:00")).astimezone(ET)
        k = (t.hour * 60 + t.minute - 570) // 30
        half = mid * (4 if k == 0 else 1.5) / 2 / 1e4   # wide at the open
        q = [{"t": params["start"], "bp": mid - half, "ap": mid + half, "bs": 1, "as": 1,
              "bx": "Q", "ax": "Q", "c": ["R"], "z": "C"} for _ in range(params["limit"])]
        return Resp({"quotes": {SYM: q}, "next_page_token": None})
    raise AssertionError(url)


def fake_post(url, json=None, headers=None, timeout=None, auth=None):
    assert "weeklySummary" in url
    assert "sortFields" not in json and json["dateRangeFilters"][0]["fieldName"] == "weekStartDate"
    sym = json["compareFilters"][0]["fieldValue"]
    code = json["compareFilters"][1]["fieldValue"]
    rows = []
    for i in range(1, 9):
        ws = date.today() - timedelta(days=date.today().weekday() + 7 * (i + 2))
        if code == "ATS_W_SMBL":   # camelCase keys
            rows.append({"issueSymbolIdentifier": sym, "summaryTypeCode": code,
                         "weekStartDate": ws.isoformat(), "totalWeeklyShareQuantity": 600_000})
        else:                      # lowercase keys, as in FINRA's JSON examples
            firms = ([("UBS ATS", "UBSA"), ("INTELLIGENT CROSS LLC", "INCR"), ("CROSSFINDER", "CROS"),
                      ("JPM-X", "JPMX"), ("LEVEL ATS", "EBXL"), ("SIGMA X2", "SGMT")]
                     if code.startswith("ATS") else
                     [("CITADEL SECURITIES LLC", "CDRG"), ("VIRTU AMERICAS LLC", "NITE"), ("JANE STREET CAPITAL", "JNST"),
                      ("G1 EXECUTION SERVICES", "ETMM"), ("TWO SIGMA SECURITIES", "SOHO")])
            for j, (nm, mp) in enumerate(firms):
                rows.append({"issuesymbolidentifier": sym, "summarytypecode": code, "weekstartdate": ws.isoformat(),
                             "marketparticipantname": nm, "marketparticipantidentifier": mp,
                             "totalweeklysharequantity": (300_000 if code.startswith("OTC") else 150_000) // (j + 1),
                             "totalweeklytradecount": 1000 // (j + 1)})
    return Resp(rows)


@pytest.fixture(autouse=True)
def mock_http(monkeypatch):
    monkeypatch.setenv("ALPACA_API_KEY_ID", "k")
    monkeypatch.setenv("ALPACA_API_SECRET_KEY", "s")
    monkeypatch.setattr(real_data.requests, "get", fake_get)
    monkeypatch.setattr(real_data.requests, "post", fake_post)
    monkeypatch.setattr(real_data, "CACHE_DIR", __import__("pathlib").Path(__import__("tempfile").mkdtemp()))
    real_data._CACHE.clear()


def test_calibrate():
    c = real_data.calibrate(SYM)
    assert all(v["ok"] for v in c["sources"].values()), c["sources"]
    g = c["replay"]
    assert str(HALF_DAY) not in g["dates"]                       # half-day dropped
    assert len(g["dates"]) >= 60
    prof = np.array(c["intraday_profile"])
    assert abs(prof.sum() - 1) < 1e-9 and np.allclose(prof, U, atol=0.01)   # recovers U-shape
    sp = c["spread_bps_by_bucket"]
    assert sp[0] == pytest.approx(4, rel=0.01) and sp[6] == pytest.approx(1.5, rel=0.01)
    assert 0.05 < c["dark_share"] < 0.25                          # 600k / ~5M a week
    assert 0.03 < c["bucket_volume_noise"] < 0.1
    ld = c["lit_dark_daily"]
    assert len(ld) >= 50 and all(abs(r["lit"] + r["dark"] - r["total"]) < 1e-6 for r in ld)
    assert 0.2 < np.mean([r["dark_pct"] for r in ld]) < 0.8
    v = c["venues"]
    assert len(v["top"]) == 10 and v["top"][0]["venue"] == "CITADEL SECURITIES LLC"
    assert v["top"][0]["shares"] >= v["top"][-1]["shares"]
    assert {"ATS (dark pool)", "Non-ATS OTC"} == {x["type"] for x in v["top"]}
    W = c["weekly"]
    assert len(W) >= 10
    for r in W:
        assert abs(r["lit"] + r["offex"] - r["total"]) < 1e-6
        if r["breakdown"] == "full":
            assert r["ats"] == 600_000 and r["other_offex"] is not None
    assert any(r["breakdown"] == "pending" for r in W)       # recent weeks not yet published
    vw = c["venues"]["weekly"]
    assert len(vw["venues"]) == 10 and all(len(x["by_week"]) == len(vw["weeks"]) for x in vw["venues"])   # 0.3/sqrt(30) per-minute noise averaged


def test_api_end_to_end():
    from fastapi.testclient import TestClient
    from backend.main import app
    r = TestClient(app).post("/api/analyze", json={"ticker": SYM, "quantity": 300_000, "urgency": "medium"})
    assert r.status_code == 200, r.text
    d = r.json()
    assert d["replay"] is not None
    assert d["recommendation"]["basis"] == "historical replay"
    a = d["replay"]["VWAP"]
    assert a["n_paths"] >= 10 and len(a["per_day"]) == a["n_paths"]
    assert d["calibration"]["source"]["dark_share"].startswith("measured")
