"""
Market-microstructure measures from one stock-day of TAQ trades + NBBO.

Pure pandas/numpy (no database code) so it can be unit-tested and run
anywhere: on your Mac, or on the WRDS Cloud.

Method follows Holden & Jacobsen (2014, Journal of Finance):
  * NBBO cleaned: positive prices, ask > bid, spread < 10% of the midpoint
    (drops crossed / locked / stale quotes)
  * each trade matched to the NBBO in force just before it (merge_asof, strictly prior)
  * trade direction by Lee-Ready: quote rule, tick test for midpoint trades
  * effective spread    = 2 * q * (P - M) / M
  * realized spread 5m  = 2 * q * (P - M_5) / M
  * price impact 5m     = 2 * q * (M_5 - M) / M
  * quoted spread / depth are time-weighted over the NBBO path

Output: one row per 5-minute interval of the regular session (78 rows) with
SUMS (not averages) so intervals can be re-aggregated exactly into 30-minute
buckets, days or whole periods later.
"""
from __future__ import annotations

import numpy as np
import pandas as pd

OPEN_S = 9 * 3600 + 30 * 60          # 09:30:00 in seconds after midnight
CLOSE_S = 16 * 3600                  # 16:00:00
STEP_S = 300                         # 5-minute intervals
N_INTERVALS = (CLOSE_S - OPEN_S) // STEP_S   # 78

# Sale-condition codes (TAQ tr_scond)
AUCTION_CODES = set("OQ6M")          # opening/closing prints and official open/close
EXCLUDE_CODES = set("TUZ")           # extended hours / out of sequence

EXCHANGES = {
    "A": "NYSE American", "B": "Nasdaq BX", "C": "NYSE National", "D": "FINRA (off-exchange)",
    "H": "MIAX Pearl", "I": "Nasdaq ISE", "J": "Cboe EDGA", "K": "Cboe EDGX", "L": "LTSE",
    "M": "NYSE Chicago", "N": "NYSE", "P": "NYSE Arca", "Q": "Nasdaq", "S": "Consolidated Tape",
    "T": "Nasdaq (T)", "U": "MEMX", "V": "IEX", "W": "Cboe (CBSX)", "X": "Nasdaq PSX",
    "Y": "Cboe BYX", "Z": "Cboe BZX",
}


def to_seconds(t) -> np.ndarray:
    """Convert a TAQ time column (time, timedelta, or 'HH:MM:SS.ffffff' text) to float seconds."""
    s = pd.Series(t)
    if pd.api.types.is_timedelta64_dtype(s):
        return s.dt.total_seconds().to_numpy()
    if pd.api.types.is_numeric_dtype(s):
        return s.astype(float).to_numpy()
    td = pd.to_timedelta(s.astype(str), errors="coerce")
    return td.dt.total_seconds().to_numpy()


def clean_nbbo(nbbo: pd.DataFrame) -> pd.DataFrame:
    """nbbo columns: t (seconds), bid, ask, bidsz, asksz (sizes already in shares)."""
    q = nbbo.dropna(subset=["t", "bid", "ask"]).copy()
    q = q[(q.bid > 0) & (q.ask > q.bid)]
    mid = (q.bid + q.ask) / 2
    q = q[(q.ask - q.bid) / mid < 0.10]
    q = q.sort_values("t", kind="stable").drop_duplicates("t", keep="last")
    q["mid"] = (q.bid + q.ask) / 2
    return q.reset_index(drop=True)


def clean_trades(trades: pd.DataFrame) -> pd.DataFrame:
    """trades columns: t (seconds), price, size, ex, cond (sale condition string)."""
    tr = trades.dropna(subset=["t", "price", "size"]).copy()
    tr = tr[(tr.price > 0) & (tr["size"] > 0) & (tr.t >= OPEN_S) & (tr.t < CLOSE_S)]
    cond = tr["cond"].fillna("").astype(str)
    tr = tr[~cond.apply(lambda c: any(ch in EXCLUDE_CODES for ch in c))]
    tr["auction"] = tr["cond"].fillna("").astype(str).apply(lambda c: any(ch in AUCTION_CODES for ch in c))
    return tr.sort_values("t", kind="stable").reset_index(drop=True)


def _lee_ready(price: np.ndarray, mid: np.ndarray) -> np.ndarray:
    """Quote rule (above mid = buy, below = sell); tick test for midpoint or unmatched trades."""
    q = np.sign(price - mid)
    d = np.sign(np.diff(price, prepend=price[0])) if len(price) else np.array([])
    d = np.where(d == 0, np.nan, d)
    tick = pd.Series(d).ffill().fillna(0.0).to_numpy()
    return np.where((q == 0) | np.isnan(q), tick, q)


def interval_metrics(trades: pd.DataFrame, nbbo: pd.DataFrame) -> tuple[pd.DataFrame, pd.DataFrame]:
    """Return (78-row 5-minute interval table, per-exchange volume table) for one stock-day."""
    q = clean_nbbo(nbbo)
    tr = clean_trades(trades)
    grid = OPEN_S + STEP_S * np.arange(N_INTERVALS + 1)

    # ---------- time-weighted quoted spread / depth -----------------------------------
    qs = q[(q.t < CLOSE_S)]
    pts = pd.concat([qs[["t", "bid", "ask", "bidsz", "asksz", "mid"]],
                     pd.DataFrame({"t": grid.astype(float)})]).sort_values("t", kind="stable")
    pts[["bid", "ask", "bidsz", "asksz", "mid"]] = pts[["bid", "ask", "bidsz", "asksz", "mid"]].ffill()
    pts = pts[(pts.t >= OPEN_S) & (pts.t <= CLOSE_S)].drop_duplicates("t", keep="last")
    pts["dur"] = pts.t.shift(-1).fillna(CLOSE_S) - pts.t
    pts = pts[(pts.dur > 0) & pts.mid.notna()]
    pts["k"] = ((pts.t - OPEN_S) // STEP_S).clip(0, N_INTERVALS - 1).astype(int)
    pts["qs_bps"] = (pts.ask - pts.bid) / pts.mid * 1e4
    pts["depth_sh"] = pts.bidsz + pts.asksz
    pts["depth_usd"] = pts.bidsz * pts.bid + pts.asksz * pts.ask
    tw = pts.assign(qs_w=pts.qs_bps * pts.dur, dsh_w=pts.depth_sh * pts.dur, dusd_w=pts.depth_usd * pts.dur) \
        .groupby("k")[["dur", "qs_w", "dsh_w", "dusd_w"]].sum()

    # midpoint at each interval boundary (for interval returns)
    gm = pd.merge_asof(pd.DataFrame({"t": grid.astype(float)}), q[["t", "mid"]], on="t", direction="backward")
    mid_grid = gm["mid"].to_numpy()

    # ---------- trade-level measures --------------------------------------------------
    out = pd.DataFrame({"k": np.arange(N_INTERVALS)})
    if len(tr):
        m = pd.merge_asof(tr, q[["t", "bid", "ask", "mid"]], on="t", direction="backward",
                          allow_exact_matches=False)
        m5 = pd.merge_asof(tr.assign(t5=tr.t + STEP_S)[["t5"]].rename(columns={"t5": "t"}),
                           q[["t", "mid"]].rename(columns={"mid": "mid5"}), on="t", direction="backward")
        m["mid5"] = m5["mid5"].to_numpy()
        m["q"] = _lee_ready(m.price.to_numpy(), m.mid.to_numpy())
        m["k"] = ((m.t - OPEN_S) // STEP_S).clip(0, N_INTERVALS - 1).astype(int)
        m["dv"] = m.price * m["size"]
        ok = (~m.auction) & m.mid.notna()
        ok5 = ok & m.mid5.notna()
        m["es_w"] = np.where(ok, 2 * m.q * (m.price - m.mid) / m.mid * 1e4 * m["size"], 0.0)
        m["es_vol"] = np.where(ok, m["size"], 0.0)
        m["rs_w"] = np.where(ok5, 2 * m.q * (m.price - m.mid5) / m.mid * 1e4 * m["size"], 0.0)
        m["pi_w"] = np.where(ok5, 2 * m.q * (m.mid5 - m.mid) / m.mid * 1e4 * m["size"], 0.0)
        m["s5_vol"] = np.where(ok5, m["size"], 0.0)
        m["signed_vol"] = np.where(m.auction, 0.0, m.q * m["size"])
        m["odd_vol"] = np.where(m["size"] < 100, m["size"], 0.0)
        m["auction_vol"] = np.where(m.auction, m["size"], 0.0)
        m["n"] = 1
        g = m.groupby("k").agg(
            n_trades=("n", "sum"), volume=("size", "sum"), dollar_volume=("dv", "sum"),
            es_w=("es_w", "sum"), es_vol=("es_vol", "sum"), rs_w=("rs_w", "sum"), pi_w=("pi_w", "sum"),
            s5_vol=("s5_vol", "sum"), signed_vol=("signed_vol", "sum"), odd_vol=("odd_vol", "sum"),
            auction_vol=("auction_vol", "sum"))
        out = out.merge(g, left_on="k", right_index=True, how="left")
        ven = m.groupby("ex").agg(volume=("size", "sum"), n_trades=("n", "sum")).reset_index()
        ven["venue"] = ven["ex"].map(EXCHANGES).fillna(ven["ex"])
    else:
        ven = pd.DataFrame(columns=["ex", "volume", "n_trades", "venue"])
    out = out.merge(tw, left_on="k", right_index=True, how="left")
    out = out.fillna(0.0)
    out["mid_start"] = mid_grid[:-1]
    out["mid_end"] = mid_grid[1:]
    out["ret_bps"] = np.log(out.mid_end / out.mid_start) * 1e4
    out["time"] = [f"{(OPEN_S + STEP_S * k) // 3600:02d}:{((OPEN_S + STEP_S * k) % 3600) // 60:02d}" for k in out.k]
    cols = ["k", "time", "n_trades", "volume", "dollar_volume", "auction_vol", "odd_vol", "signed_vol",
            "es_w", "es_vol", "rs_w", "pi_w", "s5_vol", "dur", "qs_w", "dsh_w", "dusd_w",
            "mid_start", "mid_end", "ret_bps"]
    return out[cols], ven[["ex", "venue", "volume", "n_trades"]]
