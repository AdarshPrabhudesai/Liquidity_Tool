"""
News events and the volume / price surprise around them.

Sources
-------
* Alpaca News API (Benzinga headlines)          - your Alpaca key, free plan
* SEC EDGAR submissions API (8-K, 10-Q, 10-K...) - free, no key; set SEC_USER_AGENT in .env

Method
------
1. Pull headlines and filings for the ticker over the period covered by the
   1-minute bars (~60 sessions), classify them (earnings, analyst, M&A, ...),
   and map each to the trading minute it could first affect:
   intraday -> that minute; pre-market -> the open; after-hours / weekend -> next open.
2. Merge items that hit the same session within 30 minutes into one event.
3. For each event and window (30 min, 60 min, rest of day, next day):
   * abnormal volume  = window volume / trailing 20-day ADV, compared with the SAME
     window (same start minute, same length) on every other non-event session
     -> multiple of normal and z-score of log volume
   * abnormal return  = stock return - beta x SPY return over the window
     (from the last price before the event; prior close for overnight news),
     z-scored against the same window on the other sessions.

Headlines are Benzinga content licensed to you through Alpaca - shown locally only.
"""
from __future__ import annotations

import json
import math
import os
import re
import time
from datetime import date, datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

import numpy as np
import requests

from . import real_data

ET = ZoneInfo("America/New_York")
NEWS_URL = "https://data.alpaca.markets/v1beta1/news"
SEC_TICKERS_URL = "https://www.sec.gov/files/company_tickers.json"
SEC_SUBMISSIONS_URL = "https://data.sec.gov/submissions/CIK{cik:010d}.json"
CACHE_DIR = real_data.CACHE_DIR
TIMEOUT = 20
MARKET = "SPY"
CLUSTER_MIN = 30
WINDOWS = {"30m": 30, "60m": 60, "close": None, "next_day": None}

_CACHE: dict[str, tuple[float, dict]] = {}
_TTL = 30 * 60

# ---------------------------------------------------------------------------
# classification
# ---------------------------------------------------------------------------
TYPE_RULES = [  # (type, regex) - first match wins; analyst wording first, it is the most specific
    ("analyst", r"\b(upgrades?|upgraded|downgrades?|downgraded|price target|pt (raised|cut|to)|initiat\w* (coverage|at)|"
                r"maintains|reiterates?|overweight|underweight|outperform|underperform|(buy|sell|hold|neutral) rating|"
                r"to (buy|sell|hold|neutral|overweight|underweight|outperform|underperform) from)\b"),
    ("earnings", r"\b(earnings|eps|q[1-4]\b|quarter(ly)? results|revenue|guidance|outlook|beats?|miss(es|ed)?|results)\b"),
    ("m&a", r"\b(acquir\w*|merger|buyout|takeover|(agrees?|deal|offer|plans?) to (buy|acquire)|stake in|spin[- ]?off|divest\w*)\b"),
    ("legal/regulatory", r"\b(lawsuit|sues?|sued|settle\w*|sec\b|ftc|doj|antitrust|probe|investigation|fine[sd]?|regulat\w*|court|recall)\b"),
    ("management", r"\b(ceo|cfo|chief|resign\w*|appoint\w*|steps down|named|executive|board)\b"),
    ("product", r"\b(launch\w*|unveil\w*|announces? new|release[sd]?|product|partnership|contract|order)\b"),
]
POS = r"\b(upgrades?|raises?|raised|beats?|tops|record|surges?|jumps?|soars?|outperform|overweight|buy rating|approval|approved|wins?)\b"
NEG = r"\b(downgrades?|cuts?|lowers?|misses?|missed|falls?|drops?|plunges?|slumps?|underperform|underweight|sell rating|lawsuit|probe|recall|delay\w*|warns?)\b"

EIGHT_K_ITEMS = {
    "1.01": "material agreement", "1.02": "agreement terminated", "1.05": "cybersecurity incident",
    "2.01": "acquisition / disposition", "2.02": "earnings release", "2.03": "new debt obligation",
    "2.05": "restructuring costs", "2.06": "impairment", "3.01": "listing notice",
    "4.01": "auditor change", "4.02": "non-reliance on financials", "5.02": "director / officer change",
    "5.03": "bylaws change", "5.07": "shareholder vote", "7.01": "Reg FD disclosure", "8.01": "other event",
}
TYPE_PRIORITY = ["earnings", "m&a", "legal/regulatory", "analyst", "management", "filing", "product", "other"]


def classify(headline: str) -> tuple[str, int]:
    h = headline.lower()
    typ = next((t for t, rx in TYPE_RULES if re.search(rx, h)), "other")
    direction = (1 if re.search(POS, h) else 0) - (1 if re.search(NEG, h) else 0)
    return typ, direction


def filing_type(form: str, items: str) -> tuple[str, str]:
    its = [i.strip() for i in (items or "").split(",") if i.strip()]
    if form.startswith("8-K"):
        if "2.02" in its:
            typ = "earnings"
        elif "2.01" in its or "1.01" in its:
            typ = "m&a"
        elif "5.02" in its:
            typ = "management"
        else:
            typ = "filing"
        desc = ", ".join(EIGHT_K_ITEMS.get(i, f"item {i}") for i in its if i != "9.01") or "current report"
        return typ, f"{form}: {desc}"
    if form in ("10-Q", "10-K", "20-F", "40-F", "6-K"):
        return ("earnings" if form in ("10-Q", "10-K") else "filing"), f"{form} periodic report"
    return "filing", form


# ---------------------------------------------------------------------------
# sources
# ---------------------------------------------------------------------------
def alpaca_news(symbol: str, start: datetime, end: datetime, max_pages: int = 20) -> list[dict]:
    real_data.load_env()
    out, token = [], None
    for _ in range(max_pages):
        p = {"symbols": symbol, "start": start.strftime("%Y-%m-%dT%H:%M:%SZ"),
             "end": end.strftime("%Y-%m-%dT%H:%M:%SZ"), "limit": 50, "sort": "asc",
             "include_content": "false"}
        if token:
            p["page_token"] = token
        r = requests.get(NEWS_URL, params=p, headers=real_data._alpaca_headers(), timeout=TIMEOUT)
        if r.status_code == 429:
            time.sleep(2)
            continue
        if r.status_code != 200:
            raise RuntimeError(f"Alpaca news HTTP {r.status_code}: {r.text[:200]}")
        js = r.json()
        for a in js.get("news", []):
            syms = a.get("symbols") or []
            if symbol not in syms or len(syms) > 5:      # skip market round-ups
                continue
            typ, direc = classify(a.get("headline", ""))
            out.append({"time": a.get("created_at"), "source": a.get("source") or "benzinga",
                        "headline": a.get("headline", ""), "url": a.get("url"), "type": typ,
                        "direction": direc, "n_symbols": len(syms)})
        token = js.get("next_page_token")
        if not token:
            break
    return out


def _sec_headers() -> dict:
    real_data.load_env()
    ua = os.getenv("SEC_USER_AGENT") or "LiquidityTool research project (set SEC_USER_AGENT in .env)"
    return {"User-Agent": ua, "Accept-Encoding": "gzip, deflate"}


def sec_cik(symbol: str) -> int:
    CACHE_DIR.mkdir(exist_ok=True)
    f = CACHE_DIR / "sec_company_tickers.json"
    if not f.exists() or time.time() - f.stat().st_mtime > 7 * 86400:
        r = requests.get(SEC_TICKERS_URL, headers=_sec_headers(), timeout=TIMEOUT)
        if r.status_code != 200:
            raise RuntimeError(f"SEC ticker list HTTP {r.status_code} (set SEC_USER_AGENT='Your Name your@email' in .env)")
        f.write_text(r.text)
    data = json.loads(f.read_text())
    sym = symbol.upper().replace(".", "-")
    for row in data.values():
        if str(row.get("ticker", "")).upper() == sym:
            return int(row["cik_str"])
    raise RuntimeError(f"{symbol} not found in SEC ticker list")


def sec_filings(symbol: str, start: date, end: date) -> list[dict]:
    cik = sec_cik(symbol)
    r = requests.get(SEC_SUBMISSIONS_URL.format(cik=cik), headers=_sec_headers(), timeout=TIMEOUT)
    if r.status_code != 200:
        raise RuntimeError(f"SEC submissions HTTP {r.status_code}")
    rec = r.json().get("filings", {}).get("recent", {})
    out = []
    keep = ("8-K", "8-K/A", "10-Q", "10-K", "6-K", "20-F", "40-F")
    for i, form in enumerate(rec.get("form", [])):
        if form not in keep:
            continue
        acc = rec["acceptanceDateTime"][i]
        # EDGAR's acceptanceDateTime is Eastern time despite the trailing 'Z'
        try:
            dt = datetime.fromisoformat(acc.replace("Z", "")[:19]).replace(tzinfo=ET)
        except ValueError:
            continue
        if not (start <= dt.date() <= end):
            continue
        typ, desc = filing_type(form, rec.get("items", [""] * (i + 1))[i])
        accn = rec["accessionNumber"][i]
        url = (f"https://www.sec.gov/Archives/edgar/data/{cik}/{accn.replace('-', '')}/"
               f"{rec.get('primaryDocument', [''] * (i + 1))[i]}")
        out.append({"time": dt.isoformat(), "source": "SEC EDGAR", "headline": desc, "url": url,
                    "type": typ, "direction": 0, "form": form})
    return out


# ---------------------------------------------------------------------------
# event mapping & clustering
# ---------------------------------------------------------------------------
def _to_et(ts: str) -> datetime:
    dt = datetime.fromisoformat(ts.replace("Z", "+00:00"))
    return (dt if dt.tzinfo else dt.replace(tzinfo=ET)).astimezone(ET)


def map_to_session(dt: datetime, sessions: list[date]) -> tuple[int, int, str] | None:
    """-> (session index, minute index 0..389, timing label) or None if after the data."""
    m = dt.hour * 60 + dt.minute - 570
    d = dt.date()
    if d in sessions and 0 <= m < 390:
        return sessions.index(d), m, "intraday"
    if d in sessions and m < 0:
        return sessions.index(d), 0, "pre-market"
    nxt = next((i for i, s in enumerate(sessions) if s > d or (s == d and m < 0)), None)
    if nxt is None:
        return None
    return nxt, 0, "after-hours" if d in sessions else "non-trading day"


def cluster(items: list[dict], sessions: list[date]) -> list[dict]:
    mapped = []
    for it in items:
        try:
            dt = _to_et(it["time"])
        except (ValueError, TypeError):
            continue
        loc = map_to_session(dt, sessions)
        if loc is None:
            continue
        mapped.append((loc[0], loc[1], dt, loc[2], it))
    mapped.sort(key=lambda x: (x[0], x[1], x[2]))
    events: list[dict] = []
    for d, m, dt, timing, it in mapped:
        e = events[-1] if events else None
        if e and e["session"] == d and m - e["minute"] <= CLUSTER_MIN:
            e["items"].append({**it, "time_et": dt.strftime("%Y-%m-%d %H:%M")})
            continue
        events.append({"session": d, "minute": m, "first_time": dt, "timing": timing,
                       "items": [{**it, "time_et": dt.strftime("%Y-%m-%d %H:%M")}]})
    for e in events:
        types = [i["type"] for i in e["items"]]
        e["type"] = min(types, key=lambda t: TYPE_PRIORITY.index(t) if t in TYPE_PRIORITY else 99)
        e["direction_hint"] = int(np.sign(sum(i["direction"] for i in e["items"])))
        e["sources"] = sorted({i["source"] for i in e["items"]})
    return events


# ---------------------------------------------------------------------------
# surprise metrics
# ---------------------------------------------------------------------------
def _daily_series(daily: list[dict]) -> tuple[list[date], np.ndarray, np.ndarray]:
    d = [real_data._parse_ts(b["t"]).astimezone(ET).date() for b in daily]
    return d, np.array([float(b["v"]) for b in daily]), np.array([float(b["c"]) for b in daily])


def _beta(stock_daily, mkt_daily) -> float:
    ds, _, cs = _daily_series(stock_daily)
    dm, _, cm = _daily_series(mkt_daily)
    common = sorted(set(ds) & set(dm))[-61:]
    if len(common) < 20:
        return 1.0
    s = np.array([cs[ds.index(x)] for x in common]); m = np.array([cm[dm.index(x)] for x in common])
    rs, rm = np.diff(np.log(s)), np.diff(np.log(m))
    v = np.var(rm)
    return float(np.cov(rs, rm)[0, 1] / v) if v > 0 else 1.0


def _trailing_adv(sessions: list[date], daily) -> np.ndarray:
    ds, vs, _ = _daily_series(daily)
    out = []
    for s in sessions:
        prior = [v for d, v in zip(ds, vs) if d < s][-20:]
        out.append(np.mean(prior) if prior else np.nan)
    return np.array(out)


def _window(grid_vol, grid_close, prev_close, d: int, m0: int, L: int):
    """volume and log return of minutes [m0, m0+L) on session d (return from last price before m0)."""
    m1 = min(390, m0 + L)
    v = grid_vol[d, m0:m1].sum()
    p0 = grid_close[d, m0 - 1] if m0 > 0 else prev_close[d]
    p1 = grid_close[d, m1 - 1]
    return v, (math.log(p1 / p0) if p0 and p0 > 0 and p1 > 0 else np.nan)


def surprise(ticker: str, days: int | None = None) -> dict:
    ticker = ticker.upper()
    hit = _CACHE.get(ticker)
    if hit and time.time() - hit[0] < _TTL:
        return hit[1]
    if not real_data.alpaca_configured():
        raise RuntimeError("News surprise needs Alpaca keys (minute bars + news).")
    sources = {}
    st = real_data.minute_grid(ticker)
    mk = real_data.minute_grid(MARKET)
    g, gm = st["grid"], mk["grid"]
    sessions = [date.fromisoformat(x) for x in g["dates"]]
    if days:
        sessions = sessions[-days:]
    if len(sessions) < 10:
        raise RuntimeError("not enough intraday history")
    idx = [g["dates"].index(str(s)) for s in sessions]
    midx = {x: i for i, x in enumerate(gm["dates"])}
    keep = [i for i, s in zip(idx, sessions) if str(s) in midx]
    sessions = [date.fromisoformat(g["dates"][i]) for i in keep]
    V, C = g["vol_min"][keep], g["close_min"][keep]
    VM, CM = gm["vol_min"][[midx[str(s)] for s in sessions]], gm["close_min"][[midx[str(s)] for s in sessions]]
    D = len(sessions)
    # previous session close (first session: its own open)
    prevC = np.r_[g["open"][keep[0]], C[:-1, -1]]
    prevCM = np.r_[gm["open"][midx[str(sessions[0])]], CM[:-1, -1]]
    adv = _trailing_adv(sessions, st["daily"])
    beta = _beta(st["daily"], mk["daily"])

    # ---- events ------------------------------------------------------------------
    start = datetime.combine(sessions[0] - timedelta(days=4), datetime.min.time(), ET)
    end = datetime.combine(sessions[-1], datetime.max.time().replace(microsecond=0), ET)
    items = []
    try:
        a = alpaca_news(ticker, start.astimezone(ZoneInfo("UTC")), end.astimezone(ZoneInfo("UTC")))
        items += a
        sources["alpaca_news"] = {"ok": True, "source": "Alpaca News (Benzinga)", "n": len(a)}
    except Exception as e:  # noqa: BLE001
        sources["alpaca_news"] = {"ok": False, "error": str(e)}
    try:
        f = sec_filings(ticker, start.date(), end.date())
        items += f
        sources["sec"] = {"ok": True, "source": "SEC EDGAR", "n": len(f)}
    except Exception as e:  # noqa: BLE001
        sources["sec"] = {"ok": False, "error": str(e)}
    events = cluster(items, sessions)
    event_days = {e["session"] for e in events}
    # Baseline = news-free sessions. Heavily covered names (AAPL, NVDA...) have a Benzinga story
    # almost every day, which would leave no baseline at all; then fall back to every other
    # session and let the median-based measures absorb the contamination.
    MIN_QUIET = 15
    quiet = D - len(event_days)
    excluded = event_days if quiet >= MIN_QUIET else set()
    baseline_note = ("news-free sessions" if excluded else
                     f"all sessions (only {quiet} of {D} sessions had no news)")

    # ---- surprise per event / window ---------------------------------------------------
    def stats(d, m0, L, next_day=False):
        def one(j):
            if next_day:
                if j + 1 >= D:
                    return np.nan, np.nan
                v = V[j + 1].sum()
                r = math.log(C[j + 1, -1] / C[j, -1]); rm = math.log(CM[j + 1, -1] / CM[j, -1])
                return math.log(max(v, 1) / adv[j]), r - beta * rm
            v, r = _window(V, C, prevC, j, m0, L)
            _, rm = _window(VM, CM, prevCM, j, m0, L)
            return math.log(max(v, 1) / adv[j]) if adv[j] > 0 else np.nan, r - beta * rm
        x_d, a_d = one(d)
        base = [one(j) for j in range(D) if j != d and j not in excluded and (j + 1 not in excluded or not next_day)]
        base = [b for b in base if np.isfinite(b[0]) and np.isfinite(b[1])]
        if len(base) < 5 or not np.isfinite(x_d):
            return None
        bx = np.array([b[0] for b in base]); ba = np.array([b[1] for b in base])
        sx, sa = bx.std(ddof=1), ba.std(ddof=1)
        return {
            "volume_multiple": float(math.exp(x_d - np.median(bx))),
            "volume_z": float((x_d - bx.mean()) / sx) if sx > 0 else None,
            "abnormal_return_bps": float(a_d * 1e4) if np.isfinite(a_d) else None,
            "return_z": float(a_d / sa) if sa > 0 and np.isfinite(a_d) else None,
            "n_baseline": len(base),
        }

    out_events = []
    for e in events:
        d, m0 = e["session"], e["minute"]
        w = {"30m": stats(d, m0, 30), "60m": stats(d, m0, 60), "close": stats(d, m0, 390 - m0),
             "next_day": stats(d, m0, 0, next_day=True)}
        zs = [abs(x[k]) for x in w.values() if x for k in ("volume_z", "return_z") if x.get(k) is not None]
        # 5-minute path: volume vs normal for that time of day, cumulative abnormal return
        lo = max(0, m0 - 30)
        norm = np.array([np.median([V[j, t:t + 5].sum() / adv[j] for j in range(D) if j != d and j not in excluded and adv[j] > 0])
                         for t in range(lo, 390, 5)])
        act = np.array([V[d, t:t + 5].sum() / adv[d] for t in range(lo, 390, 5)]) if adv[d] > 0 else norm * np.nan
        p0 = C[d, m0 - 1] if m0 > 0 else prevC[d]
        p0m = CM[d, m0 - 1] if m0 > 0 else prevCM[d]
        car = [(math.log(C[d, min(t + 4, 389)] / p0) - beta * math.log(CM[d, min(t + 4, 389)] / p0m)) * 1e4
               for t in range(lo, 390, 5)]
        out_events.append({
            "date": str(sessions[d]), "minute": m0,
            "time_et": e["first_time"].strftime("%Y-%m-%d %H:%M"),
            "market_time": f"{(570 + m0) // 60:02d}:{(570 + m0) % 60:02d}",
            "timing": e["timing"], "type": e["type"], "direction_hint": e["direction_hint"],
            "sources": e["sources"], "n_items": len(e["items"]),
            "items": e["items"][:12],
            "windows": w,
            "max_abs_z": max(zs) if zs else None,
            "path": {"minutes": list(range(lo, 390, 5)), "event_minute": m0,
                     "volume_vs_normal": [float(a / n) if n > 0 else None for a, n in zip(act, norm)],
                     "cum_abnormal_return_bps": [float(x) if np.isfinite(x) else None for x in car]},
        })

    # ---- daily series --------------------------------------------------------------
    daily = []
    for j, s in enumerate(sessions):
        r = math.log(C[j, -1] / prevC[j]) if prevC[j] else np.nan
        rm = math.log(CM[j, -1] / prevCM[j]) if prevCM[j] else np.nan
        daily.append({"date": str(s), "volume": float(V[j].sum()), "expected": float(adv[j]) if np.isfinite(adv[j]) else None,
                      "abnormal_return_bps": float((r - beta * rm) * 1e4) if np.isfinite(r) and np.isfinite(rm) else None,
                      "events": [k for k, e in enumerate(out_events) if e["date"] == str(s)]})

    out = {"ticker": ticker, "market": MARKET, "beta": beta, "first": str(sessions[0]), "last": str(sessions[-1]),
           "sessions": D, "baseline": baseline_note, "events": out_events, "daily": daily, "sources": sources,
           "note": "Volume excludes the closing auction prints after 16:00. Headlines (c) Benzinga via Alpaca - local use only."}
    _CACHE[ticker] = (time.time(), out)
    return out
