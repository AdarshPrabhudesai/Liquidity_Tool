"""
Summarise the per-day WRDS TAQ extracts (data/wrds/<TICKER>/YYYYMMDD_5min.csv) into
the numbers the app uses: spread / depth / impact profiles by 30-minute bucket,
pooled Kyle's lambda, and the lit venue breakdown.

Nothing here talks to WRDS - it only reads the small files written by
wrds_tools/extract_taq.py.
"""
from __future__ import annotations

import json
import math
import os
import time
from pathlib import Path

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parent.parent
WRDS_DIR = ROOT / "data" / "wrds"
BUCKETS = 13
_CACHE: dict[str, tuple[float, float, dict]] = {}


# ---- summary file: per-ticker aggregates only, for running the app where the raw extracts aren't ----
# Looked for, in order: $WRDS_SUMMARY_FILE, /etc/secrets/wrds_summary.json (a Render "Secret File"),
# data/wrds_summary.json. Written by `python -m wrds_tools.export_summary`.
SUMMARY_DROP = ("daily",)          # per-day series are not needed by the app, so they never leave the Mac
_BUNDLE: dict | None = None


def summary_file() -> Path | None:
    for c in (os.getenv("WRDS_SUMMARY_FILE"), "/etc/secrets/wrds_summary.json", str(ROOT / "data" / "wrds_summary.json")):
        if c and Path(c).is_file():
            return Path(c)
    return None


def _bundle() -> dict:
    global _BUNDLE
    if _BUNDLE is None:
        f = summary_file()
        try:
            _BUNDLE = json.loads(f.read_text()).get("tickers", {}) if f else {}
        except Exception:  # noqa: BLE001
            _BUNDLE = {}
    return _BUNDLE


def _has_extracts(tk: str) -> bool:
    d = WRDS_DIR / tk
    return d.is_dir() and any(d.glob("*_5min.csv"))


def available(ticker: str) -> bool:
    tk = ticker.upper()
    return _has_extracts(tk) or tk in _bundle()


def tickers() -> list[str]:
    local = [p.name for p in WRDS_DIR.iterdir() if p.is_dir() and _has_extracts(p.name)] if WRDS_DIR.is_dir() else []
    return sorted(set(local) | set(_bundle()))


def _clean(o):
    if isinstance(o, dict):
        return {str(k): _clean(v) for k, v in o.items()}
    if isinstance(o, (list, tuple)):
        return [_clean(v) for v in o]
    if isinstance(o, (np.integer,)):
        return int(o)
    if isinstance(o, (float, np.floating)):
        return float(o) if math.isfinite(o) else None
    return o


def export_summaries(path: Path | None = None) -> dict:
    """Summarise every extracted ticker into one small JSON (aggregates only)."""
    path = Path(path or ROOT / "data" / "wrds_summary.json")
    out, errors = {}, {}
    for tk in sorted(p.name for p in WRDS_DIR.iterdir() if p.is_dir() and _has_extracts(p.name)):
        try:
            s = summarize(tk)
            out[tk] = {k: v for k, v in s.items() if k not in SUMMARY_DROP}
        except Exception as e:  # noqa: BLE001
            errors[tk] = str(e)
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = {"created": time.strftime("%Y-%m-%d %H:%M"), "source": "WRDS Daily TAQ (summary statistics)",
               "tickers": out}
    path.write_text(json.dumps(_clean(payload), separators=(",", ":"), allow_nan=False))
    return {"path": str(path), "tickers": len(out), "bytes": path.stat().st_size, "errors": errors}


def _ols(x: np.ndarray, y: np.ndarray) -> dict | None:
    m = np.isfinite(x) & np.isfinite(y)
    x, y = x[m], y[m]
    if len(x) < 30 or np.std(x) == 0:
        return None
    # winsorise both sides at 0.5% / 99.5% to tame outliers
    lo, hi = np.percentile(x, [0.5, 99.5]); x = np.clip(x, lo, hi)
    lo, hi = np.percentile(y, [0.5, 99.5]); y = np.clip(y, lo, hi)
    X = np.column_stack([np.ones_like(x), x])
    beta, *_ = np.linalg.lstsq(X, y, rcond=None)
    resid = y - X @ beta
    s2 = resid @ resid / (len(y) - 2)
    cov = s2 * np.linalg.inv(X.T @ X)
    se = math.sqrt(cov[1, 1])
    r2 = 1 - (resid @ resid) / np.sum((y - y.mean()) ** 2)
    return {"slope": float(beta[1]), "se": float(se), "t": float(beta[1] / se) if se else None,
            "r2": float(r2), "n": int(len(y))}


def summarize(ticker: str) -> dict:
    tk = ticker.upper()
    d = WRDS_DIR / tk
    files = sorted(d.glob("*_5min.csv"))
    if not files and tk in _bundle():
        return _bundle()[tk]
    if not files:
        raise FileNotFoundError(f"no WRDS extracts for {tk} in {d}")
    stamp = max(f.stat().st_mtime for f in files)
    hit = _CACHE.get(tk)
    if hit and hit[0] == stamp:
        return hit[2]

    iv = pd.concat([pd.read_csv(f).assign(day=f.name[:8]) for f in files], ignore_index=True)
    ven_files = sorted(d.glob("*_venues.csv"))
    ven = pd.concat([pd.read_csv(f) for f in ven_files], ignore_index=True) if ven_files else pd.DataFrame()
    meta = json.loads((d / "meta.json").read_text()) if (d / "meta.json").exists() else {}
    days = sorted(iv.day.unique())

    iv["b"] = (iv.k // 6).clip(0, BUCKETS - 1)

    def agg(g: pd.DataFrame) -> dict:
        s = g[["n_trades", "volume", "dollar_volume", "odd_vol", "signed_vol", "es_w", "es_vol",
               "rs_w", "pi_w", "s5_vol", "dur", "qs_w", "dsh_w", "dusd_w"]].sum()
        div = lambda a, b: float(a / b) if b else None  # noqa: E731
        return {
            "quoted_spread_bps": div(s.qs_w, s.dur),
            "effective_spread_bps": div(s.es_w, s.es_vol),
            "realized_spread_bps": div(s.rs_w, s.s5_vol),
            "price_impact_bps": div(s.pi_w, s.s5_vol),
            "depth_shares": div(s.dsh_w, s.dur),
            "depth_usd": div(s.dusd_w, s.dur),
            "odd_lot_share": div(s.odd_vol, s.volume),
            "avg_trade_size": div(s.volume, s.n_trades),
            "volume": float(s.volume),
            "order_imbalance": div(s.signed_vol, s.volume),
        }

    overall = agg(iv)
    buckets = [agg(iv[iv.b == b]) for b in range(BUCKETS)]
    tot_vol = sum(x["volume"] for x in buckets) or 1.0
    for x in buckets:
        x["volume_share"] = x["volume"] / tot_vol
    daily = []
    for day, g in iv.groupby("day"):
        a = agg(g)
        daily.append({"date": f"{day[:4]}-{day[4:6]}-{day[6:]}", **{k: a[k] for k in (
            "volume", "quoted_spread_bps", "effective_spread_bps", "price_impact_bps", "depth_usd", "order_imbalance")}})

    # ---- Kyle's lambda: interval mid return (bps) on signed volume as a fraction of ADV ----
    adv = iv.groupby("day").volume.sum().mean()
    iv["x"] = iv.signed_vol / adv
    lam5 = _ols(iv.x.to_numpy(), iv.ret_bps.to_numpy())
    g30 = iv.groupby(["day", "b"]).agg(x=("x", "sum"), r=("ret_bps", "sum")).reset_index()
    lam30 = _ols(g30.x.to_numpy(), g30.r.to_numpy())
    # square-root law fit: r = Y * sigma * sign(x) * sqrt(|x|)   (Y dimensionless, ~1 in the literature)
    sig_d = float(iv.groupby("day").ret_bps.apply(lambda r: math.sqrt(np.sum(r ** 2))).mean())   # daily vol, bps
    z = sig_d * np.sign(g30.x.to_numpy()) * np.sqrt(np.abs(g30.x.to_numpy()))
    sqrt_fit = _ols(z, g30.r.to_numpy())
    # daily close-to-close style volatility from interval returns (for the generic comparison)
    day_ret = iv.groupby("day").ret_bps.sum()
    sigma_intraday = float(iv.groupby("day").ret_bps.apply(lambda r: math.sqrt(np.sum(r ** 2))).mean()) / 1e4

    venues = []
    if not ven.empty:
        v = ven.groupby(["ex", "venue"]).agg(volume=("volume", "sum"), n_trades=("n_trades", "sum")).reset_index()
        tv = v.volume.sum()
        v["share"] = v.volume / tv
        v["avg_trade_size"] = v.volume / v.n_trades.replace(0, np.nan)
        v["kind"] = np.where(v.ex == "D", "Off-exchange (FINRA TRF/ADF)", "Exchange (lit)")
        venues = v.sort_values("volume", ascending=False).replace({np.nan: None}).to_dict("records")

    out = {
        "ticker": tk,
        "days": len(days),
        "first": f"{days[0][:4]}-{days[0][4:6]}-{days[0][6:]}",
        "last": f"{days[-1][:4]}-{days[-1][4:6]}-{days[-1][6:]}",
        "adv_continuous": float(adv),
        "overall": overall,
        "buckets": buckets,
        "daily": daily,
        "lambda_5min": lam5,
        "lambda_30min": lam30,
        "sqrt_impact": sqrt_fit,
        "sigma_intraday": sigma_intraday,
        "mean_daily_return_bps": float(day_ret.mean()),
        "venues": venues,
        "meta": meta,
    }
    _CACHE[tk] = (stamp, time.time(), out)
    return out


Y_REF = 1.0   # square-root-law coefficient the generic Almgren et al. (2005) calibration is consistent with


def impact_overrides(summary: dict, generic: dict, daily_vol: float) -> dict:
    """Turn a WRDS summary into Almgren-Chriss parameter overrides.

    eps        <- half the volume-weighted EFFECTIVE spread
    spread_rel <- intraday profile of the effective spread
    eta, gamma <- generic Almgren et al. (2005) values, BOTH scaled by one factor
                  k = Y_measured / Y_ref (clipped to 0.25x-4x), where Y_measured is the
                  square-root-law coefficient fitted to 30-minute midpoint moves on net
                  signed volume (r = Y * sigma * sign(x) * sqrt(|x|/ADV)).

    Why not use Kyle's lambda directly: the 30-minute price response is TOTAL impact
    (temporary + permanent), and a straight line fitted to small 30-minute flows
    overstates the impact of larger orders because real impact is concave in size.
    Scaling eta and gamma together by one factor avoids double counting.
    """
    out, src = {}, {}
    es = summary["overall"].get("effective_spread_bps")
    if es and es > 0:
        out["eps"] = es / 2 / 1e4
        src["eps"] = f"measured: effective spread {es:.2f} bps (WRDS TAQ, {summary['days']} days)"
    fit = summary.get("sqrt_impact")
    if fit and fit["slope"] > 0 and (fit["t"] or 0) >= 2:
        raw = fit["slope"] / Y_REF
        k = float(np.clip(raw, 0.25, 4.0))
        out["eta"] = generic["eta"] * k
        out["gamma"] = generic["gamma"] * k
        capped = "" if k == raw else f"; capped (raw {raw:.2f}x)"
        note = (f"generic Almgren et al. (2005) x{k:.2f}: measured square-root impact Y = {fit['slope']:.2f} "
                f"(t = {fit['t']:.1f}, R² = {fit['r2']:.2f}) vs Y = {Y_REF:g}{capped}")
        src["eta"] = src["gamma"] = "measured: " + note
    else:
        why = "not estimated" if not fit else f"Y = {fit['slope']:.2f}, t = {fit['t'] or 0:.1f} (not significant)"
        src["eta"] = src["gamma"] = f"generic Almgren et al. (2005) (WRDS square-root fit {why})"
    prof = [b.get("effective_spread_bps") for b in summary["buckets"]]
    if all(p and p > 0 for p in prof):
        out["spread_profile_bps"] = prof
        src["spread_profile"] = "measured: effective spread by 30-min bucket (WRDS TAQ)"
    return {"params": out, "source": src}
