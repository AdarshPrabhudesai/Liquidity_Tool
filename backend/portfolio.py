"""
Portfolio liquidation: how long it takes and what it costs to unwind a set of positions.

Positions are signed share quantities (long > 0 is sold, short < 0 is bought back) or
dollar amounts. For each name we use a light data load (daily bars only) to get price,
20-day ADV, 60-day volatility and a spread estimate; WRDS TAQ measurements are used
where extracted.

Two schedules
-------------
1. Participation-capped ("POV"): every name trades at most `pov` x ADV shares per day.
   Days_i = |X_i| / (pov x ADV_i). This is what a desk would run in practice.
   Cost per share = half spread + eta x pov (temporary) + gamma x |X|/ADV / 2 (permanent).

2. Portfolio Almgren-Chriss: the multi-asset version of Almgren & Chriss (2000) on daily
   buckets. Minimises
        sum_k sum_i eta'_i (x_ik - x_i,k+1)^2  +  lambda * sum_k x_k' C x_k
   where C is the daily $ covariance per share (correlations from ~60 days of returns,
   shrunk 20% toward the diagonal), subject to the same participation cap
   (0 <= shares traded per day <= cap x ADV). Solved by accelerated projected gradient
   (FISTA). It accounts for diversification and hedges (long/short pairs, index shorts).

Timing risk = standard deviation of the $ P&L of the positions still held while the
portfolio is being liquidated (sum over days of h' C h).
"""
from __future__ import annotations

import math
import re
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import date

import numpy as np

from . import real_data, wrds_store
from .market_data import _corwin_schultz, _spread_heuristic
from .models import Impact, Market, URGENCY_KAPPA_T

SHRINK = 0.20
MAX_AC_UNKNOWNS = 4000
_CACHE: dict[str, tuple[float, dict]] = {}
_TTL = 30 * 60


# ---------------------------------------------------------------------------
# inputs
# ---------------------------------------------------------------------------
def parse_positions(text: str) -> list[dict]:
    """Lines like 'AAPL 100000', 'MSFT,-25000', 'NVDA $2,000,000', 'TSLA 5m'.
    A header line (ticker,quantity) is ignored. Negative = short (buy to cover)."""
    out, seen = [], {}
    for raw in text.replace(";", "\n").splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        parts = [p for p in re.split(r"[\t ]+", line) if p]
        if len(parts) == 1 or (len(parts) > 2 and "," in line and "\t" not in line and parts[0].endswith(",")):
            import csv
            parts = [p.strip() for p in next(csv.reader([line])) if p.strip()]
        parts = [parts[0].rstrip(",")] + parts[1:]
        if len(parts) < 2:
            raise ValueError(f"Can't read line: '{raw}' (expected: TICKER QUANTITY)")
        tk = parts[0].upper()
        if not re.fullmatch(r"[A-Z][A-Z0-9.\-]{0,9}", tk):
            if not out and not seen:        # header row
                continue
            raise ValueError(f"Bad ticker in line: '{raw}'")
        q = parts[1].replace(",", "").lower()
        dollars = q.startswith("$") or q.startswith("-$")
        q = q.replace("$", "")
        mult = 1.0
        if q.endswith("k"):
            mult, q = 1e3, q[:-1]
        elif q.endswith("m"):
            mult, q = 1e6, q[:-1]
        elif q.endswith("b"):
            mult, q = 1e9, q[:-1]
        try:
            val = float(q) * mult
        except ValueError:
            if not out:
                continue                    # header row like "ticker quantity"
            raise ValueError(f"Bad quantity in line: '{raw}'")
        if val == 0:
            continue
        key = tk
        if key in seen:                     # merge duplicates
            out[seen[key]]["dollars" if dollars else "shares"] = (
                out[seen[key]].get("dollars" if dollars else "shares") or 0) + val
            continue
        seen[key] = len(out)
        out.append({"ticker": tk, "shares": None if dollars else val, "dollars": val if dollars else None})
    if not out:
        raise ValueError("No positions found.")
    return out


# ---------------------------------------------------------------------------
# market data (light: daily bars only)
# ---------------------------------------------------------------------------
def market_light(ticker: str) -> dict:
    hit = _CACHE.get(ticker)
    if hit and time.time() - hit[0] < _TTL:
        return hit[1]
    if real_data.alpaca_configured():
        bars = real_data.alpaca_daily_bars(ticker)
        if len(bars) < 25:
            raise RuntimeError(f"only {len(bars)} daily bars")
        dates = [real_data._parse_ts(b["t"]).astimezone(real_data.ET).date() for b in bars]
        c = np.array([float(b["c"]) for b in bars]); v = np.array([float(b["v"]) for b in bars])
        h = np.array([float(b["h"]) for b in bars]); lo = np.array([float(b["l"]) for b in bars])
        src = "Alpaca daily bars"
    else:
        import yfinance as yf
        hist = yf.Ticker(ticker).history(period="6mo", interval="1d", auto_adjust=True)
        if hist is None or len(hist) < 25:
            raise RuntimeError("no price history")
        dates = [x.date() for x in hist.index]
        c, v = hist["Close"].to_numpy(float), hist["Volume"].to_numpy(float)
        h, lo = hist["High"].to_numpy(float), hist["Low"].to_numpy(float)
        src = "Yahoo Finance"
    rets = np.diff(np.log(c))
    adv = float(v[-20:].mean())
    price = float(c[-1])
    heur = _spread_heuristic(adv * price)
    cs = _corwin_schultz(h[-21:], lo[-21:])
    spread = min(cs, heur * 3) if cs else heur
    full = real_data._CACHE.get(ticker)
    if full and full[1].get("spread_bps"):        # measured quotes from a recent single-order run
        spread = full[1]["spread_bps"]
    out = {"ticker": ticker, "price": price, "adv": adv, "daily_vol": float(np.std(rets[-60:], ddof=1)),
           "spread_bps": float(max(spread, 0.5)), "dates": dates, "closes": c, "source": src}
    _CACHE[ticker] = (time.time(), out)
    return out


def covariance(names: list[dict]) -> tuple[np.ndarray, int]:
    """Daily return covariance on common dates (last ~60), shrunk toward the diagonal."""
    common = set(names[0]["dates"])
    for m in names[1:]:
        common &= set(m["dates"])
    common = sorted(common)[-61:]
    n = len(names)
    if len(common) < 20 or n == 1:
        return np.diag([m["daily_vol"] ** 2 for m in names]), len(common)
    R = []
    for m in names:
        idx = {d: i for i, d in enumerate(m["dates"])}
        px = np.array([m["closes"][idx[d]] for d in common])
        R.append(np.diff(np.log(px)))
    R = np.array(R)
    S = np.cov(R)
    S = (1 - SHRINK) * S + SHRINK * np.diag(np.diag(S))
    return S, len(common)


# ---------------------------------------------------------------------------
# schedules
# ---------------------------------------------------------------------------
def _project(v: np.ndarray, upper: np.ndarray, total: np.ndarray) -> np.ndarray:
    """Project each column of v (K x N) onto {0 <= n <= upper_i, sum_k n = total_i} by bisection on a shift."""
    lo = (v - upper[None, :]).min(axis=0) - 1.0
    hi = v.max(axis=0) + 1.0
    for _ in range(60):
        mid = 0.5 * (lo + hi)
        s = np.clip(v - mid[None, :], 0, upper[None, :]).sum(axis=0)
        lo = np.where(s > total, mid, lo)
        hi = np.where(s > total, hi, mid)
    return np.clip(v - (0.5 * (lo + hi))[None, :], 0, upper[None, :])


def portfolio_ac(X: np.ndarray, eta_p: np.ndarray, C: np.ndarray, lam: float, K: int,
                 cap_shares: np.ndarray, iters: int = 4000, tol: float = 1e-9) -> np.ndarray:
    """Multi-asset Almgren-Chriss on K daily buckets WITH a participation cap.

    Variables: |shares| traded per day n[k, i] in [0, cap_i], sum_k n[:, i] = |X_i|.
    Objective: sum eta'_i n^2  +  lam * sum_{k=1}^{K-1} x_k' C x_k,  x_k = sign(X) * (|X| - cumsum(n)).
    Solved with FISTA (accelerated projected gradient) and backtracking. Returns holdings (K+1, N).
    """
    N = len(X)
    sgn, A = np.sign(X), np.abs(X)
    if K <= 1:
        return np.vstack([X, np.zeros(N)])
    upper = np.maximum(cap_shares, A / K * (1 + 1e-9))       # always feasible

    def holdings(n):
        return sgn[None, :] * (A[None, :] - np.cumsum(n, axis=0))   # after each day (K, N); last row = 0

    def f_grad(n):
        H = holdings(n)[:-1]                                   # x_1 .. x_{K-1}
        CH = H @ C
        f = float((eta_p[None, :] * n ** 2).sum() + lam * np.einsum("ij,ij->", H, CH))
        # d/dn_{k,i} of x_j' C x_j for j > k is -2 sgn_i (C x_j)_i
        tail = np.cumsum((CH * sgn[None, :])[::-1], axis=0)[::-1]     # sum_{j>=k+1} ... at row k
        g = 2 * eta_p[None, :] * n
        g[:-1] -= 2 * lam * tail
        return f, g

    # feasible start: trade at the cap until done
    n = np.zeros((K, N))
    left = A.copy()
    for k in range(K):
        n[k] = np.minimum(upper, left); left -= n[k]
    y, n_prev, t = n.copy(), n.copy(), 1.0
    L = 2 * float(eta_p.max()) + 1e-12
    f_prev = f_grad(n)[0]
    for _ in range(iters):
        fy, gy = f_grad(y)
        while True:
            cand = _project(y - gy / L, upper, A)
            d = cand - y
            fc = f_grad(cand)[0]
            if fc <= fy + (gy * d).sum() + 0.5 * L * (d * d).sum() + 1e-9 * abs(fy):
                break
            L *= 2.0
        t_new = 0.5 * (1 + math.sqrt(1 + 4 * t * t))
        y = cand + ((t - 1) / t_new) * (cand - n_prev)
        n_prev, t = cand, t_new
        if abs(f_prev - fc) <= tol * max(1.0, abs(fc)):
            break
        f_prev = fc
        L *= 0.9                                                # let the step grow again
    n = n_prev
    return np.vstack([X, holdings(n)])


def _risk(H_dollar: np.ndarray, cov: np.ndarray) -> float:
    """std of P&L given $ holdings per day (rows) and daily return covariance."""
    return float(math.sqrt(max(sum(h @ cov @ h for h in H_dollar), 0.0)))


def liquidate(positions: list[dict], pov: float = 0.10, urgency: str = "medium",
              horizon_days: float | None = None) -> dict:
    tickers = [p["ticker"] for p in positions]

    def load(tk):
        try:
            return tk, market_light(tk), None
        except Exception as e:  # noqa: BLE001
            return tk, None, str(e)

    with ThreadPoolExecutor(max_workers=4) as ex:
        loaded = {tk: (m, err) for tk, m, err in ex.map(load, tickers)}

    rows, mk, skipped = [], [], []
    for p in positions:
        m, err = loaded[p["ticker"]]
        if m is None:
            skipped.append({"ticker": p["ticker"], "error": err})
            continue
        shares = p["shares"] if p["shares"] is not None else p["dollars"] / m["price"]
        mkt = Market(price=m["price"], adv=m["adv"], daily_vol=m["daily_vol"], spread_bps=m["spread_bps"])
        imp = Impact.calibrate(mkt, p_ref=pov)
        src = "generic (Almgren et al. 2005)"
        if wrds_store.available(p["ticker"]):
            try:
                summ = wrds_store.summarize(p["ticker"])
                ov = wrds_store.impact_overrides(summ, {"eta": imp.eta, "gamma": imp.gamma}, mkt.daily_vol)["params"]
                for k in ("eps", "eta", "gamma"):
                    if ov.get(k) is not None:
                        setattr(imp, k, ov[k])
                src = "WRDS TAQ measured"
            except Exception:  # noqa: BLE001
                pass
        rows.append({"ticker": p["ticker"], "shares": float(shares), "mkt": mkt, "imp": imp, "impact_source": src,
                     "data_source": m["source"]})
        mk.append(m)
    if not rows:
        raise RuntimeError("No market data for any position: " + "; ".join(f"{s['ticker']}: {s['error']}" for s in skipped))

    N = len(rows)
    X = np.array([r["shares"] for r in rows])
    S = np.array([r["mkt"].price for r in rows])
    V = np.array([r["mkt"].adv for r in rows])
    eps = np.array([r["imp"].eps for r in rows])
    eta = np.array([r["imp"].eta for r in rows])
    gam = np.array([r["imp"].gamma for r in rows])
    cov, n_cov = covariance(mk)
    value = np.abs(X) * S
    gross = float(value.sum())
    net = float((X * S).sum())

    # ---------------- participation-capped schedule --------------------------
    rate = pov * V                                         # shares / day
    days = np.abs(X) / rate
    if horizon_days:                                       # fixed horizon: spread evenly, flag cap breaches
        days = np.full(N, float(horizon_days))
        rate = np.abs(X) / horizon_days
    part = rate / V
    D = int(math.ceil(days.max() - 1e-9))
    rem = np.array([np.clip(np.abs(X) - rate * d, 0, None) for d in range(D + 1)])   # (D+1, N) shares
    signed_rem = rem * np.sign(X)
    mid_dollar = 0.5 * (signed_rem[:-1] + signed_rem[1:]) * S                         # held during each day
    pov_risk = _risk(mid_dollar, cov)
    cost_frac = eps + eta * part + 0.5 * gam * np.abs(X) / V
    cost_usd = cost_frac * value
    risk_i = np.array([_risk(mid_dollar[:, [i]], cov[np.ix_([i], [i])]) for i in range(N)])

    # ---------------- portfolio Almgren-Chriss --------------------------------
    K = max(1, int(math.ceil(horizon_days if horizon_days else days.max() - 1e-9)))
    ac = None
    if N * max(K - 1, 1) <= MAX_AC_UNKNOWNS:
        eta_p = eta * S / V                                     # $ per share per (share/day)
        C = np.outer(S, S) * cov                                # daily $ covariance per share
        kT = URGENCY_KAPPA_T.get(urgency, 1.2)
        sig_d2 = np.diag(C)
        # urgency relative to each name's own natural horizon (days at the cap, at least 1)
        T_i = np.maximum(days, 1.0)
        lam = float(np.median((kT / T_i) ** 2 * eta_p / np.maximum(sig_d2, 1e-18)))
        Hs = portfolio_ac(X, eta_p, C, lam, K, rate)           # (K+1, N) shares, capped
        trades = -np.diff(Hs, axis=0)                            # shares per day (signed like X)
        temp_usd = (eta_p * trades ** 2).sum(axis=0)
        ac_cost_i = eps * S * np.abs(X) + temp_usd + 0.5 * gam * S / V * X ** 2
        ac_mid = 0.5 * (Hs[:-1] + Hs[1:]) * S
        ac_part = np.abs(trades) / V
        ac = {
            "days": K,
            "lambda": lam,
            "cost_usd": float(ac_cost_i.sum()),
            "cost_bps": float(ac_cost_i.sum() / gross * 1e4),
            "risk_usd": _risk(ac_mid, cov),
            "remaining_pct": [float((np.abs(h) * S).sum() / gross * 100) for h in Hs],
            "per_name_cost_usd": ac_cost_i.tolist(),
            "per_name_max_pov": ac_part.max(axis=0).tolist(),
            "per_name_day1_pct": (np.abs(trades[0]) / np.maximum(np.abs(X), 1e-9) * 100).tolist(),
            "breaches": [rows[i]["ticker"] for i in range(N) if ac_part[:, i].max() > max(pov, part[i]) * 1.001],
        }

    # ---------------- liquidity buckets & summary --------------------------------
    rem_value = (rem * S).sum(axis=1)
    pct_rem = rem_value / gross * 100

    def days_to(frac):
        target = gross * (1 - frac)
        for d in range(1, D + 1):
            if rem_value[d] <= target + 1e-6:
                lo_v, hi_v = rem_value[d - 1], rem_value[d]
                return d - 1 + (lo_v - target) / max(lo_v - hi_v, 1e-9)
        return float(D)

    buckets = []
    for lo_d, hi_d, label in ((0, 1, "≤ 1 day"), (1, 2, "1–2 days"), (2, 5, "2–5 days"), (5, 10, "5–10 days"),
                              (10, 20, "10–20 days"), (20, 1e9, "> 20 days")):
        sel = (days > lo_d) & (days <= hi_d) if lo_d > 0 else (days <= hi_d)
        buckets.append({"label": label, "value": float(value[sel].sum()), "pct": float(value[sel].sum() / gross * 100),
                        "names": int(sel.sum())})
    liq_by_day = [{"day": d, "pct_liquidated": float(100 - pct_rem[d])} for d in range(min(D, 60) + 1)]
    standalone = float(np.sqrt((risk_i ** 2).sum()))           # if uncorrelated
    perfect = float(risk_i.sum())                                # if perfectly correlated

    names_out = []
    for i, r in enumerate(rows):
        names_out.append({
            "ticker": r["ticker"], "side": "sell" if X[i] > 0 else "buy to cover", "shares": float(X[i]),
            "price": float(S[i]), "value": float(value[i]), "weight_pct": float(value[i] / gross * 100),
            "adv": float(V[i]), "pct_adv": float(abs(X[i]) / V[i] * 100), "daily_vol": r["mkt"].daily_vol,
            "spread_bps": r["mkt"].spread_bps, "days": float(days[i]), "participation": float(part[i]),
            "cost_bps": float(cost_frac[i] * 1e4), "cost_usd": float(cost_usd[i]),
            "spread_cost_bps": float(eps[i] * 1e4), "temp_cost_bps": float(eta[i] * part[i] * 1e4),
            "perm_cost_bps": float(0.5 * gam[i] * abs(X[i]) / V[i] * 1e4),
            "risk_usd": float(risk_i[i]), "impact_source": r["impact_source"], "data_source": r["data_source"],
            "ac_cost_usd": ac["per_name_cost_usd"][i] if ac else None,
            "ac_max_pov": ac["per_name_max_pov"][i] if ac else None,
            "ac_day1_pct": ac["per_name_day1_pct"][i] if ac else None,
        })
    names_out.sort(key=lambda x: -x["days"])

    return {
        "n_names": N, "skipped": skipped, "pov": pov, "urgency": urgency, "horizon_days": horizon_days,
        "gross_value": gross, "net_value": net, "long_value": float(value[X > 0].sum()), "short_value": float(value[X < 0].sum()),
        "covariance_days": n_cov,
        "pov_schedule": {
            "days_total": float(days.max()), "days_50": days_to(0.5), "days_90": days_to(0.9),
            "cost_usd": float(cost_usd.sum()), "cost_bps": float(cost_usd.sum() / gross * 1e4),
            "risk_usd": pov_risk, "risk_bps": pov_risk / gross * 1e4,
            "risk_if_uncorrelated_usd": standalone, "risk_if_perfectly_correlated_usd": perfect,
            "remaining_pct": [float(x) for x in pct_rem], "liquidated_by_day": liq_by_day,
            "day1_pct": float(100 - pct_rem[1]) if D >= 1 else 100.0,
        },
        "ac_schedule": ac,
        "buckets": buckets,
        "names": names_out,
        "as_of": str(date.today()),
    }
