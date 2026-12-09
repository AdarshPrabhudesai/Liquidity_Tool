"""WRDS TAQ pipeline against a fake WRDS connection serving synthetic TAQ days
(no WRDS account or network needed)."""
import re

import numpy as np
import pandas as pd
import pytest

from tests.wrds_synth import synth_day
from wrds_tools import extract_taq
from wrds_tools.taq_metrics import interval_metrics
from backend import wrds_store

DAYS = [f"202609{d:02d}" for d in (1, 2, 3, 4, 8, 9, 10, 11, 14, 15, 16, 17)]
LAM = 2e-7   # true permanent impact per signed share in the synthetic data


def _hms(sec):
    return pd.to_timedelta(sec, unit="s").astype(str).str.replace("0 days ", "", regex=False)


class FakeWRDS:
    def __init__(self, nbbo_family="complete_nbbo", size_col="best_bidsiz"):
        self.fam, self.size_col, self.queries = nbbo_family, size_col, []
        self.data = {d: synth_day(seed=i, lam=LAM, n_q=20000, n_t=10000) for i, d in enumerate(DAYS)}

    def list_tables(self, library):
        assert library == "taqmsec"
        return [f"ctm_{d}" for d in DAYS] + [f"{self.fam}_{d}" for d in DAYS] + ["cqm_20260901", "wrds_iid_2026"]

    def describe_table(self, library, table):
        if table.startswith("ctm_"):
            cols = ["date", "time_m", "ex", "sym_root", "sym_suffix", "tr_scond", "size", "price", "tr_corr"]
        else:
            cols = ["date", "time_m", "sym_root", "sym_suffix", "best_bid", self.size_col, "best_ask",
                    self.size_col.replace("bid", "ask")]
        return pd.DataFrame({"name": cols, "type": ["x"] * len(cols)})

    def raw_sql(self, sql, params=None):
        self.queries.append(sql)
        day = re.search(r"taqmsec\.(?:ctm|complete_nbbo|nbbom)_(\d{8})", sql).group(1)
        assert params["root"] == "TEST"
        tr, nb, _ = self.data[day]
        if "from taqmsec.ctm_" in sql:
            assert "tr_corr = '00'" in sql and "sym_suffix is null" in sql
            return pd.DataFrame({"t": _hms(tr.t), "price": tr.price, "size": tr["size"], "ex": tr.ex, "cond": tr.cond})
        f = 100.0 if "siz" in self.size_col and "shares" not in self.size_col else 1.0
        return pd.DataFrame({"t": _hms(nb.t), "bid": nb.bid, "ask": nb.ask, "bidsz": nb.bidsz / f, "asksz": nb.asksz / f})

    def close(self):
        pass


@pytest.fixture
def wrds_dir(tmp_path, monkeypatch):
    monkeypatch.setattr(wrds_store, "WRDS_DIR", tmp_path)
    wrds_store._CACHE.clear()
    return tmp_path


def test_metrics_on_known_answer():
    tr, nb, side = synth_day(seed=1, spread=0.02)
    iv, ven = interval_metrics(tr, nb)
    assert len(iv) == 78
    qs = iv.qs_w.sum() / iv.dur.sum()
    es = iv.es_w.sum() / iv.es_vol.sum()
    assert qs == pytest.approx(2.0, abs=0.15) and es == pytest.approx(2.0, abs=0.15)   # 2c on $100
    pi, rs = iv.pi_w.sum() / iv.s5_vol.sum(), iv.rs_w.sum() / iv.s5_vol.sum()
    assert es == pytest.approx(pi + rs, abs=1e-6)                                       # ES = PI + RS
    assert iv.volume.sum() + iv.auction_vol.sum() >= tr["size"].sum() - 1
    assert set(ven.ex) <= set("NQPZKVD") and ven.volume.sum() == pytest.approx(tr["size"].sum())


def test_extract_resume_and_summarize(wrds_dir):
    db = FakeWRDS()
    days = extract_taq.available_days(db, None, None, 10)
    assert days == DAYS[-10:]
    s = extract_taq.run(db, ["TEST"], days, wrds_dir)
    assert s["done"] == 10 and s["failed"] == 0
    files = list((wrds_dir / "TEST").glob("*"))
    assert sum(f.stat().st_size for f in files) < 10 * 40_000           # tiny outputs only
    s2 = extract_taq.run(db, ["TEST"], days, wrds_dir)                   # resume
    assert s2["skipped"] == 10 and s2["done"] == 0

    summ = wrds_store.summarize("TEST")
    assert summ["days"] == 10 and len(summ["buckets"]) == 13
    assert summ["overall"]["effective_spread_bps"] == pytest.approx(2.0, abs=0.2)
    assert summ["overall"]["depth_shares"] == pytest.approx(2000, rel=0.1)   # lots x100 -> shares
    lam = summ["lambda_30min"]
    # true permanent impact: LAM per share -> LAM * ADV per 1x ADV, in bps
    true_bps = LAM * summ["adv_continuous"] * 1e4
    assert lam["t"] > 5 and lam["slope"] == pytest.approx(true_bps, rel=0.35)
    fit = summ["sqrt_impact"]
    assert fit["slope"] > 0 and fit["t"] > 2
    ov = wrds_store.impact_overrides(summ, {"eta": 1e-3, "gamma": 5e-3}, 0.02)
    k = min(max(fit["slope"], 0.25), 4.0)
    assert ov["params"]["eta"] == pytest.approx(1e-3 * k) and ov["params"]["gamma"] == pytest.approx(5e-3 * k)
    assert ov["params"]["eta"] / 1e-3 == pytest.approx(ov["params"]["gamma"] / 5e-3)    # one common factor
    assert "eta" in ov["params"] and len(ov["params"]["spread_profile_bps"]) == 13
    assert summ["venues"][0]["ex"] == "D"


def test_shares_column_not_multiplied(wrds_dir):
    db = FakeWRDS(size_col="best_bidsizeshares")
    extract_taq.run(db, ["TEST"], DAYS[:2], wrds_dir)
    summ = wrds_store.summarize("TEST")
    assert summ["overall"]["depth_shares"] == pytest.approx(2000, rel=0.1)
    assert summ["meta"]["quote_size_multiplier"] == 1.0


def test_missing_column_is_explained(wrds_dir):
    db = FakeWRDS()
    db.describe_table = lambda library, table: pd.DataFrame({"name": ["date", "time_m"], "type": ["x", "x"]})
    with pytest.raises(RuntimeError, match="no column for 'price'"):
        extract_taq.run(db, ["TEST"], DAYS[:1], wrds_dir)


def test_api_uses_wrds_calibration(wrds_dir, monkeypatch):
    extract_taq.run(FakeWRDS(), ["TEST"], DAYS, wrds_dir)
    from fastapi.testclient import TestClient
    from backend.main import app
    for k in ("ALPACA_API_KEY_ID", "ALPACA_API_SECRET_KEY"):
        monkeypatch.delenv(k, raising=False)
    c = TestClient(app)
    body = {"ticker": "TEST", "quantity": 200_000, "use_real_data": False,
            "overrides": {"price": 100, "adv": 2_000_000, "daily_vol": 0.02, "spread_bps": 3}}
    d = c.post("/api/analyze", json=body).json()
    assert d["wrds"]["days"] == len(DAYS)
    assert d["impact_params"]["eps"] == pytest.approx(d["wrds"]["overall"]["effective_spread_bps"] / 2e4)
    assert d["impact_params"]["gamma"] != d["impact_generic"]["gamma"]
    assert d["calibration"]["source"]["impact_gamma"].startswith("measured")
    assert d["impact_params"]["eta"] / d["impact_generic"]["eta"] == pytest.approx(
        d["impact_params"]["gamma"] / d["impact_generic"]["gamma"])
    off = c.post("/api/analyze", json={**body, "use_wrds": False}).json()
    assert off["wrds"] is None and off["impact_params"] == off["impact_generic"]
    assert "TEST" in c.get("/api/status").json()["wrds_tickers"]


def test_summary_file_roundtrip(wrds_dir, tmp_path, monkeypatch):
    """export -> load from the summary file alone gives the same overrides, with no per-day data."""
    extract_taq.run(FakeWRDS(), ["TEST"], DAYS, wrds_dir)
    full = wrds_store.summarize("TEST")
    out = tmp_path / "bundle" / "wrds_summary.json"
    r = wrds_store.export_summaries(out)
    assert r["tickers"] == 1 and not r["errors"]
    assert '"daily":' not in out.read_text()

    # now pretend the raw extracts don't exist (as on the server)
    monkeypatch.setattr(wrds_store, "WRDS_DIR", tmp_path / "nothing_here")
    monkeypatch.setenv("WRDS_SUMMARY_FILE", str(out))
    monkeypatch.setattr(wrds_store, "_BUNDLE", None)
    wrds_store._CACHE.clear()
    assert wrds_store.available("test") and wrds_store.tickers() == ["TEST"]
    g = {"eta": 1e-6, "gamma": 2e-7}
    a = wrds_store.impact_overrides(full, g, 0.02)["params"]
    b = wrds_store.impact_overrides(wrds_store.summarize("TEST"), g, 0.02)["params"]
    assert a["eta"] == pytest.approx(b["eta"]) and a["eps"] == pytest.approx(b["eps"])
    monkeypatch.setattr(wrds_store, "_BUNDLE", None)


def test_password_gate(monkeypatch):
    import base64
    from fastapi.testclient import TestClient
    from backend.main import app
    c = TestClient(app)
    monkeypatch.setenv("APP_PASSWORD", "s3cret")
    assert c.get("/api/status").status_code == 401
    assert c.get("/healthz").status_code == 200
    good = base64.b64encode(b"admin:s3cret").decode()
    assert c.get("/api/status", headers={"Authorization": f"Basic {good}"}).status_code == 200
    bad = base64.b64encode(b"admin:nope").decode()
    assert c.get("/api/status", headers={"Authorization": f"Basic {bad}"}).status_code == 401
    monkeypatch.delenv("APP_PASSWORD")
    assert c.get("/api/status").status_code == 200
