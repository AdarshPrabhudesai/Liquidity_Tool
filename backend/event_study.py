"""
Pooled event study: how volume and price typically react to each kind of news.

Builds on news.surprise() for every ticker in a list, then aligns each event in
EVENT TIME (minutes after the news reached the market) and averages by event type.

Per type (and "all"):
  * volume path        geometric-mean multiple of normal at each 5-minute offset
                       (each stock vs its own normal for that time of day)
  * |CAR| path         mean absolute cumulative abnormal return (bps)
  * reaction-signed    CAR multiplied by the sign of the first-30-minute reaction:
    CAR path           rising after +30m = continuation, falling = reversal
  * half-life          minutes until excess volume falls to half its peak
  * continuation       signed CAR at the end of the day / signed CAR at +30m
                       (>1 drift continues, <1 partial reversal, <0 full reversal)
  * window stats       median volume x and mean |abnormal return| for 30m / 60m /
                       rest of day / next day, share of events with |z| >= 2

A path is cut where the next event for the same stock on the same day begins,
so overlapping news doesn't leak into an earlier event's average.
"""
from __future__ import annotations

import time
from concurrent.futures import ThreadPoolExecutor

import numpy as np

from . import news

OFFSETS = np.arange(-30, 390, 5)            # event-time grid, minutes
_CACHE: dict[tuple, tuple[float, dict]] = {}
_TTL = 30 * 60
WINDOW_KEYS = ("30m", "60m", "close", "next_day")


def _event_paths(ev: dict, next_minute: int | None) -> tuple[np.ndarray, np.ndarray]:
    """Volume multiple and CAR on the OFFSETS grid (NaN where unavailable)."""
    p = ev["path"]
    m0 = p["event_minute"]
    vol = np.full(len(OFFSETS), np.nan)
    car = np.full(len(OFFSETS), np.nan)
    for t, v, c in zip(p["minutes"], p["volume_vs_normal"], p["cum_abnormal_return_bps"]):
        off = int(round((t - m0) / 5.0) * 5)
        if next_minute is not None and t >= next_minute:
            break
        i = np.searchsorted(OFFSETS, off)
        if 0 <= i < len(OFFSETS) and OFFSETS[i] == off:
            vol[i] = v if v is not None else np.nan
            car[i] = c if c is not None else np.nan
    return vol, car


def _agg_path(mat: np.ndarray, how: str) -> dict:
    import warnings
    n = np.sum(np.isfinite(mat), axis=0)
    with np.errstate(all="ignore"), warnings.catch_warnings():
        warnings.simplefilter("ignore", RuntimeWarning)
        if how == "geo":
            lg = np.log(np.where(mat > 0, mat, np.nan))
            mean = np.exp(np.nanmean(lg, axis=0))
            sd = np.nanstd(lg, axis=0, ddof=1)
            lo = np.exp(np.nanmean(lg, axis=0) - 1.96 * sd / np.sqrt(np.maximum(n, 1)))
            hi = np.exp(np.nanmean(lg, axis=0) + 1.96 * sd / np.sqrt(np.maximum(n, 1)))
        else:
            mean = np.nanmean(mat, axis=0)
            se = np.nanstd(mat, axis=0, ddof=1) / np.sqrt(np.maximum(n, 1))
            lo, hi = mean - 1.96 * se, mean + 1.96 * se
    clean = lambda a: [None if not np.isfinite(x) else round(float(x), 4) for x in a]  # noqa: E731
    # only plot offsets most events reach - avoids jumps where later-in-the-day events run out of session
    ok = n >= max(2, int(np.ceil(0.6 * mat.shape[0])))
    return {"mean": clean(np.where(ok, mean, np.nan)), "lo": clean(np.where(ok & (n >= 3), lo, np.nan)),
            "hi": clean(np.where(ok & (n >= 3), hi, np.nan)), "n": n.astype(int).tolist()}


def _half_life(vol_mean: list) -> float | None:
    v = np.array([np.nan if x is None else x for x in vol_mean])
    post = OFFSETS >= 0
    excess = v[post] - 1.0
    offs = OFFSETS[post]
    if not np.any(np.isfinite(excess)):
        return None
    k = int(np.nanargmax(excess))
    peak = excess[k]
    if not np.isfinite(peak) or peak <= 0.2:       # no meaningful volume surge
        return None
    for j in range(k, len(excess)):
        if np.isfinite(excess[j]) and excess[j] <= peak / 2:
            return float(offs[j])
    return None                                     # still elevated at the close


def _summarize(events: list[dict], paths: list[tuple]) -> dict:
    V = np.array([p[0] for p in paths]) if paths else np.empty((0, len(OFFSETS)))
    C = np.array([p[1] for p in paths]) if paths else np.empty((0, len(OFFSETS)))
    i30 = int(np.searchsorted(OFFSETS, 25))          # bucket covering minutes 25-29 -> CAR at +30m
    sign = np.sign(C[:, i30]) if len(C) else np.array([])
    sign = np.where(sign == 0, np.nan, sign)
    S = C * sign[:, None] if len(C) else C
    # end-of-day signed CAR = last finite value per event
    eod = np.array([row[np.isfinite(row)][-1] if np.any(np.isfinite(row)) else np.nan for row in S]) if len(S) else np.array([])
    s30 = S[:, i30] if len(S) else np.array([])
    import warnings
    with np.errstate(all="ignore"), warnings.catch_warnings():
        warnings.simplefilter("ignore", RuntimeWarning)
        cont = float(np.nanmean(eod) / np.nanmean(s30)) if len(s30) and np.nanmean(s30) > 0 else None

    def wstat(key):
        ws = [e["windows"].get(key) for e in events if e["windows"].get(key)]
        if not ws:
            return None
        vm = [w["volume_multiple"] for w in ws if w.get("volume_multiple") is not None]
        ar = [abs(w["abnormal_return_bps"]) for w in ws if w.get("abnormal_return_bps") is not None]
        sig = [1.0 if (abs(w.get("volume_z") or 0) >= 2 or abs(w.get("return_z") or 0) >= 2) else 0.0 for w in ws]
        return {"n": len(ws), "median_volume_multiple": float(np.median(vm)) if vm else None,
                "mean_abs_return_bps": float(np.mean(ar)) if ar else None,
                "median_abs_return_bps": float(np.median(ar)) if ar else None,
                "share_significant": float(np.mean(sig)) if sig else None}

    vol_path = _agg_path(V, "geo")
    out = {
        "n_events": len(events),
        "n_tickers": len({e["ticker"] for e in events}),
        "thin": len(events) < 5,
        "windows": {k: wstat(k) for k in WINDOW_KEYS},
        "volume_path": vol_path,
        "abs_car_path": _agg_path(np.abs(C), "mean"),
        "signed_car_path": _agg_path(S, "mean"),
        "half_life_min": _half_life(vol_path["mean"]),
        "continuation": cont,
        "examples": [{k: e[k] for k in ("ticker", "date", "market_time", "timing", "headline", "max_abs_z")}
                     for e in sorted(events, key=lambda e: -(e.get("max_abs_z") or 0))[:6]],
    }
    return out


def run(tickers: list[str], days: int | None = None) -> dict:
    tickers = sorted({t.strip().upper() for t in tickers if t.strip()})
    key = (tuple(tickers), days)
    hit = _CACHE.get(key)
    if hit and time.time() - hit[0] < _TTL:
        return hit[1]

    def one(tk):
        try:
            return tk, news.surprise(tk, days), None
        except Exception as e:  # noqa: BLE001
            return tk, None, str(e)

    with ThreadPoolExecutor(max_workers=3) as ex:
        results = list(ex.map(one, tickers))

    events, paths, per_ticker = [], [], []
    for tk, res, err in results:
        if res is None:
            per_ticker.append({"ticker": tk, "ok": False, "error": err})
            continue
        evs = res["events"]
        per_ticker.append({"ticker": tk, "ok": True, "events": len(evs), "first": res["first"], "last": res["last"],
                           "beta": res["beta"], "sources": {k: v.get("ok") for k, v in res["sources"].items()}})
        for i, e in enumerate(evs):
            nxt = next((f["minute"] for f in evs[i + 1:] if f["date"] == e["date"] and f["minute"] > e["minute"]), None)
            events.append({"ticker": tk, "type": e["type"], "date": e["date"], "market_time": e["market_time"],
                           "timing": e["timing"], "windows": e["windows"], "max_abs_z": e.get("max_abs_z"),
                           "headline": e["items"][0]["headline"], "direction_hint": e["direction_hint"]})
            paths.append(_event_paths(e, nxt))

    types = sorted({e["type"] for e in events}, key=lambda t: news.TYPE_PRIORITY.index(t) if t in news.TYPE_PRIORITY else 99)
    by_type = {}
    for t in types:
        idx = [i for i, e in enumerate(events) if e["type"] == t]
        by_type[t] = _summarize([events[i] for i in idx], [paths[i] for i in idx])
    by_type["all"] = _summarize(events, paths)
    out = {"tickers": per_ticker, "offsets": OFFSETS.tolist(), "types": types + ["all"], "by_type": by_type,
           "n_events": len(events)}
    _CACHE[key] = (time.time(), out)
    return out


def latest_profile_source(etype: str, min_events: int = 3) -> dict | None:
    """Most recent cached event-study run that has at least `min_events` events of this type."""
    best = None
    for (tickers, _days), (ts, res) in _CACHE.items():
        b = res.get("by_type", {}).get(etype)
        if b and b.get("n_events", 0) >= min_events and (best is None or ts > best[0]):
            best = (ts, res, tickers)
    if best is None:
        return None
    return {"by_type": best[1]["by_type"], "offsets": best[1]["offsets"], "tickers": list(best[2])}
