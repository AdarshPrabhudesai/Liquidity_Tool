"""Market data: price, ADV, volatility and spread for a ticker via Yahoo Finance."""
from __future__ import annotations

import math
import time

import numpy as np

_CACHE: dict[str, tuple[float, dict]] = {}
_TTL = 600  # seconds


def _spread_heuristic(adv_dollars: float) -> float:
    """Fallback quoted spread (bps) by dollar liquidity, if no live bid/ask."""
    if adv_dollars > 2e9:
        return 1.0
    if adv_dollars > 5e8:
        return 2.0
    if adv_dollars > 1e8:
        return 4.0
    if adv_dollars > 2e7:
        return 10.0
    if adv_dollars > 5e6:
        return 25.0
    return 50.0


def _corwin_schultz(high: np.ndarray, low: np.ndarray) -> float | None:
    """Corwin-Schultz (2012) high-low spread estimator, returned in bps."""
    try:
        hl = np.log(high / low) ** 2
        beta = hl[1:] + hl[:-1]
        h2 = np.maximum(high[1:], high[:-1])
        l2 = np.minimum(low[1:], low[:-1])
        gamma = np.log(h2 / l2) ** 2
        k = 3 - 2 * math.sqrt(2)
        alpha = (np.sqrt(2 * beta) - np.sqrt(beta)) / k - np.sqrt(gamma / k)
        alpha = np.maximum(alpha, 0)
        s = 2 * (np.exp(alpha) - 1) / (1 + np.exp(alpha))
        val = float(np.nanmean(s)) * 1e4
        return val if np.isfinite(val) and val > 0 else None
    except Exception:
        return None


def fetch_market(ticker: str) -> dict:
    ticker = ticker.strip().upper()
    hit = _CACHE.get(ticker)
    if hit and time.time() - hit[0] < _TTL:
        return hit[1]

    import yfinance as yf  # imported lazily so the engine works without it

    t = yf.Ticker(ticker)
    hist = t.history(period="6mo", interval="1d", auto_adjust=False)
    if hist is None or hist.empty or len(hist) < 25:
        raise ValueError(f"No price history found for '{ticker}'.")

    close = hist["Close"].to_numpy(dtype=float)
    volume = hist["Volume"].to_numpy(dtype=float)
    high = hist["High"].to_numpy(dtype=float)
    low = hist["Low"].to_numpy(dtype=float)

    price = float(close[-1])
    adv20 = float(np.mean(volume[-20:]))
    adv60 = float(np.mean(volume[-60:]))
    rets = np.diff(np.log(close))
    vol20 = float(np.std(rets[-20:], ddof=1))
    vol60 = float(np.std(rets[-60:], ddof=1))

    info = {}
    try:
        info = t.info or {}
    except Exception:
        info = {}

    spread_bps, spread_src = None, None
    bid, ask = info.get("bid"), info.get("ask")
    if bid and ask and ask > bid > 0:
        q = (ask - bid) / ((ask + bid) / 2) * 1e4
        if 0 < q < 500:
            spread_bps, spread_src = q, "live bid/ask"
    if spread_bps is None:
        cs = _corwin_schultz(high[-21:], low[-21:])
        heur = _spread_heuristic(adv20 * price)
        # high-low estimator is noisy and biased upward; blend with heuristic
        if cs is not None:
            spread_bps, spread_src = min(cs, heur * 3), "Corwin-Schultz high-low estimate"
        else:
            spread_bps, spread_src = heur, "liquidity heuristic"
    spread_bps = max(spread_bps, 0.5)

    data = {
        "ticker": ticker,
        "name": info.get("shortName") or info.get("longName") or ticker,
        "currency": info.get("currency", "USD"),
        "price": price,
        "adv": adv20,
        "adv60": adv60,
        "daily_vol": vol60,       # 60-day vol is more stable than 20-day
        "daily_vol20": vol20,
        "annual_vol": vol60 * math.sqrt(252),
        "spread_bps": float(spread_bps),
        "spread_source": spread_src,
        "market_cap": info.get("marketCap"),
        "as_of": str(hist.index[-1].date()),
        "volume_history": [
            {"date": str(d.date()), "volume": float(v)}
            for d, v in zip(hist.index[-60:], volume[-60:])
        ],
    }
    _CACHE[ticker] = (time.time(), data)
    return data
