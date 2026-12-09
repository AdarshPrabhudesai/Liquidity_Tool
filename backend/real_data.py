"""
Real market data from Alpaca (bars + quotes) and FINRA (ATS / dark-pool volume).

What it produces for a ticker
-----------------------------
* price, 20-day ADV, 60-day daily volatility            (Alpaca daily bars, SIP)
* intraday volume profile, 13 x 30-min buckets          (Alpaca 1-minute bars)
* volume noise: daily and per-bucket lognormal sd       (Alpaca daily + 1-minute bars)
* quoted spread overall and by 30-min bucket            (Alpaca NBBO quotes, sampled)
* dark-pool share of volume                             (FINRA weekly ATS data / Alpaca volume)
* per-day bucket volumes and VWAPs for historical replay (Alpaca 1-minute bars)

Credentials are read from environment variables or a .env file in the project root:
    ALPACA_API_KEY_ID, ALPACA_API_SECRET_KEY          (required for Alpaca)
    ALPACA_FEED=sip                                   (optional: sip or iex)
    FINRA_CLIENT_ID, FINRA_CLIENT_SECRET              (optional; FINRA "Public" credential)

Every source is optional: anything that fails is reported in `sources` and the
engine falls back to its defaults.
"""
from __future__ import annotations

import math
import os
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

import numpy as np
import pandas as pd
import requests

ET = ZoneInfo("America/New_York")
ROOT = Path(__file__).resolve().parent.parent
ALPACA_DATA = "https://data.alpaca.markets/v2"
FINRA_TOKEN_URL = "https://ews.fip.finra.org/fip/rest/ews/oauth2/access_token?grant_type=client_credentials"
FINRA_WEEKLY_URL = "https://api.finra.org/data/group/otcMarket/name/weeklySummary"
# Daily consolidated Reg SHO file: every trade reported to a FINRA facility (all off-exchange volume)
REGSHO_URL = "https://cdn.finra.org/equity/regsho/daily/CNMSshvol{yyyymmdd}.txt"
CACHE_DIR = ROOT / "data_cache"
BUCKETS = 13
SESSION_OPEN_MIN = 9 * 60 + 30
TIMEOUT = 20

_CACHE: dict[str, tuple[float, dict]] = {}
_TTL = 30 * 60
_finra_token: tuple[float, str] | None = None


# ---------------------------------------------------------------------------
# config
# ---------------------------------------------------------------------------
def load_env() -> None:
    """Minimal .env loader (KEY=VALUE lines); real environment variables win."""
    f = ROOT / ".env"
    if not f.exists():
        return
    for line in f.read_text().splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        os.environ.setdefault(k.strip(), v.strip().strip('"').strip("'"))


def alpaca_configured() -> bool:
    load_env()
    return bool(os.getenv("ALPACA_API_KEY_ID") and os.getenv("ALPACA_API_SECRET_KEY"))


def _clean_key(name: str) -> str:
    # tolerate keys pasted with spaces, newlines or surrounding quotes (common when copying from .env)
    return os.getenv(name, "").strip().strip('"').strip("'").strip()


def _alpaca_headers() -> dict:
    return {
        "APCA-API-KEY-ID": _clean_key("ALPACA_API_KEY_ID"),
        "APCA-API-SECRET-KEY": _clean_key("ALPACA_API_SECRET_KEY"),
        "Accept": "application/json",
    }


def _http_error(what: str, r) -> str:
    if r.status_code in (401, 403) and "<html" in r.text[:200].lower():
        return (f"{what} HTTP {r.status_code}: the API keys were rejected - check "
                "ALPACA_API_KEY_ID / ALPACA_API_SECRET_KEY (no quotes or spaces, key and secret from the same pair)")
    return f"{what} HTTP {r.status_code}: {r.text[:200]}"


_FEED_FALLBACK: str | None = None   # set to "iex" if the account is refused SIP data


def _feed() -> str:
    return _FEED_FALLBACK or os.getenv("ALPACA_FEED", "sip").lower()


# ---------------------------------------------------------------------------
# Alpaca
# ---------------------------------------------------------------------------
def _alpaca_get(path: str, params: dict, key: str, symbol: str, max_pages: int = 50) -> list:
    """GET a paginated multi-symbol Alpaca endpoint; returns the records for `symbol`."""
    global _FEED_FALLBACK
    out, token = [], None
    for _ in range(max_pages):
        p = dict(params)
        p["feed"] = _feed()
        if token:
            p["page_token"] = token
        r = requests.get(f"{ALPACA_DATA}{path}", params=p, headers=_alpaca_headers(), timeout=TIMEOUT)
        if r.status_code == 429:
            time.sleep(2)
            continue
        if r.status_code == 403 and p["feed"] == "sip" and not out:
            # Paper-only accounts may be limited to IEX data: retry on IEX.
            _FEED_FALLBACK = "iex"
            continue
        if r.status_code != 200:
            raise RuntimeError(_http_error(f"Alpaca {path}", r))
        js = r.json()
        block = js.get(key) or {}
        recs = block.get(symbol, []) if isinstance(block, dict) else block
        out.extend(recs or [])
        token = js.get("next_page_token")
        if not token:
            break
    return out


def _end_ts() -> str:
    # Free plan cannot query the most recent 15 minutes of SIP data.
    return (datetime.now(timezone.utc) - timedelta(minutes=20)).strftime("%Y-%m-%dT%H:%M:%SZ")


def alpaca_daily_bars(symbol: str, days: int = 130) -> list:
    start = (date.today() - timedelta(days=int(days * 1.5) + 10)).isoformat()
    return _alpaca_get("/stocks/bars", {
        "symbols": symbol, "timeframe": "1Day", "start": start, "end": _end_ts(),
        "adjustment": "all", "feed": _feed(), "limit": 10000,
    }, "bars", symbol)


def alpaca_minute_bars(symbol: str, trading_days: int = 60) -> list:
    start = (date.today() - timedelta(days=int(trading_days * 1.5) + 5)).isoformat()
    return _alpaca_get("/stocks/bars", {
        "symbols": symbol, "timeframe": "1Min", "start": start, "end": _end_ts(),
        "adjustment": "all", "feed": _feed(), "limit": 10000,
    }, "bars", symbol, max_pages=40)


def _parse_ts(s: str) -> datetime:
    return datetime.fromisoformat(s.replace("Z", "+00:00"))


def build_session_grid(minute_bars: list) -> dict:
    """Aggregate 1-minute bars into complete regular sessions.

    Returns per session: 13 thirty-minute buckets (vol, vwap) for the replay, plus the
    full 390-minute volume and close paths (vol_min, close_min) for news-event windows."""
    days: dict[date, dict] = {}
    for b in minute_bars:
        t = _parse_ts(b["t"]).astimezone(ET)
        m = t.hour * 60 + t.minute - SESSION_OPEN_MIN
        if m < 0 or m >= BUCKETS * 30:
            continue
        k = m // 30
        d = days.setdefault(t.date(), {"vol": np.zeros(BUCKETS), "pv": np.zeros(BUCKETS),
                                       "first_open": None, "last_close": np.full(BUCKETS, np.nan),
                                       "last_min": -1, "vmin": np.zeros(390), "cmin": np.full(390, np.nan)})
        v = float(b.get("v", 0) or 0)
        px = float(b.get("vw") or b.get("c"))
        d["vol"][k] += v
        d["pv"][k] += v * px
        d["vmin"][m] += v
        d["cmin"][m] = float(b["c"])
        if d["first_open"] is None:
            d["first_open"] = float(b.get("o") or b.get("c"))
        d["last_close"][k] = float(b["c"])
        d["last_min"] = max(d["last_min"], m)
    # keep only complete sessions (drops half-days / missing data)
    full = {}
    for dt, d in sorted(days.items()):
        if d["last_min"] < BUCKETS * 30 - 30 or np.count_nonzero(d["vol"]) < BUCKETS:
            continue
        vwap = np.where(d["vol"] > 0, d["pv"] / np.maximum(d["vol"], 1), np.nan)
        vwap = np.where(np.isnan(vwap), d["last_close"], vwap)
        cmin = pd.Series(d["cmin"]).ffill().fillna(d["first_open"]).to_numpy()
        full[dt] = {"vol": d["vol"], "vwap": vwap, "open": d["first_open"], "vmin": d["vmin"], "cmin": cmin}
    dates = sorted(full)
    return {
        "dates": [str(x) for x in dates],
        "vol": np.array([full[x]["vol"] for x in dates]),        # (D, 13)
        "vwap": np.array([full[x]["vwap"] for x in dates]),      # (D, 13)
        "open": np.array([full[x]["open"] for x in dates]),      # (D,)
        "vol_min": np.array([full[x]["vmin"] for x in dates]),   # (D, 390)
        "close_min": np.array([full[x]["cmin"] for x in dates]), # (D, 390)
    }


_GRID_CACHE: dict[str, tuple[float, dict]] = {}


def minute_grid(symbol: str) -> dict:
    """Light helper (no quotes / FINRA): daily bars + session grid, cached 30 min.
    Used for the market proxy (SPY) in news-surprise calculations."""
    symbol = symbol.upper()
    hit = _GRID_CACHE.get(symbol)
    if hit and time.time() - hit[0] < _TTL:
        return hit[1]
    full = _CACHE.get(symbol)
    if full and time.time() - full[0] < _TTL and full[1].get("replay") is not None:
        out = {"daily": full[1]["daily_bars"], "grid": full[1]["replay"]}
    else:
        out = {"daily": alpaca_daily_bars(symbol), "grid": build_session_grid(alpaca_minute_bars(symbol))}
    _GRID_CACHE[symbol] = (time.time(), out)
    return out


def _sample_quotes(symbol: str, start_utc: datetime, n: int = 100) -> list:
    for attempt in range(3):
        r = requests.get(f"{ALPACA_DATA}/stocks/quotes", params={
            "symbols": symbol, "start": start_utc.strftime("%Y-%m-%dT%H:%M:%SZ"),
            "limit": n, "feed": _feed(),
        }, headers=_alpaca_headers(), timeout=TIMEOUT)
        if r.status_code != 429:
            break
        time.sleep(3 * (attempt + 1))
    if r.status_code != 200:
        raise RuntimeError(_http_error("Alpaca quotes", r))
    block = r.json().get("quotes") or {}
    return block.get(symbol, []) if isinstance(block, dict) else block


def spread_profile(symbol: str, session_dates: list[str], n_days: int = 3) -> dict:
    """Median quoted spread (bps) in each 30-min bucket, sampled at 2 points per bucket
    over the last `n_days` complete sessions (~80 requests, inside the free 200/min limit)."""
    jobs = []
    for ds in session_dates[-n_days:]:
        d = date.fromisoformat(ds)
        for k in range(BUCKETS):
            for off in (5, 20):     # minutes into the bucket
                m = SESSION_OPEN_MIN + k * 30 + off
                t = datetime(d.year, d.month, d.day, m // 60, m % 60, tzinfo=ET).astimezone(timezone.utc)
                jobs.append((k, t))

    def run(job):
        k, t = job
        try:
            qs = _sample_quotes(symbol, t, 100)
        except Exception as e:  # noqa: BLE001
            return k, None, str(e)
        sp = []
        for q in qs:
            bp, ap = float(q.get("bp") or 0), float(q.get("ap") or 0)
            if bp > 0 and ap > bp:
                s = (ap - bp) / ((ap + bp) / 2) * 1e4
                if s < 1000:
                    sp.append(s)
        return k, (float(np.median(sp)) if sp else None), None

    by_bucket: list[list[float]] = [[] for _ in range(BUCKETS)]
    errors = []
    with ThreadPoolExecutor(max_workers=4) as ex:
        for k, s, err in ex.map(run, jobs):
            if s is not None:
                by_bucket[k].append(s)
            if err:
                errors.append(err)
    if sum(len(b) for b in by_bucket) < BUCKETS:
        raise RuntimeError("not enough quote samples" + (f": {errors[0]}" if errors else ""))
    prof = np.array([np.median(b) if b else np.nan for b in by_bucket])
    prof = np.where(np.isnan(prof), np.nanmedian(prof), prof)
    return {"spread_bps_by_bucket": prof, "samples": int(sum(len(b) for b in by_bucket))}


# ---------------------------------------------------------------------------
# FINRA ATS (dark pool) weekly volume
# ---------------------------------------------------------------------------
def _finra_headers() -> dict:
    global _finra_token
    h = {"Content-Type": "application/json", "Accept": "application/json"}
    cid, sec = os.getenv("FINRA_CLIENT_ID"), os.getenv("FINRA_CLIENT_SECRET")
    if cid and sec:
        if not _finra_token or time.time() > _finra_token[0]:
            r = requests.post(FINRA_TOKEN_URL, auth=(cid, sec), timeout=TIMEOUT)
            r.raise_for_status()
            js = r.json()
            _finra_token = (time.time() + int(js.get("expires_in", 1800)) - 60, js["access_token"])
        h["Authorization"] = f"Bearer {_finra_token[1]}"
    return h


def _lc(row: dict) -> dict:
    """FINRA returns field names in either camelCase or lowercase; normalise."""
    return {str(k).lower(): v for k, v in row.items()}


def finra_weekly(symbol: str, summary_type: str, weeks: int = 12) -> list[dict]:
    """Rows from FINRA OTC Transparency weeklySummary for one symbol and summary type,
    covering roughly the last `weeks` + 6 weeks (FINRA publishes with a 2-4 week lag).
    weekStartDate is the partition key, so we filter on a date range and sort locally."""
    start = (date.today() - timedelta(weeks=weeks + 6)).isoformat()
    body = {
        "compareFilters": [
            {"compareType": "EQUAL", "fieldName": "issueSymbolIdentifier", "fieldValue": symbol},
            {"compareType": "EQUAL", "fieldName": "summaryTypeCode", "fieldValue": summary_type},
        ],
        "dateRangeFilters": [
            {"fieldName": "weekStartDate", "startDate": start, "endDate": date.today().isoformat()},
        ],
        "limit": 5000,
    }
    r = requests.post(FINRA_WEEKLY_URL, json=body, headers=_finra_headers(), timeout=TIMEOUT)
    if r.status_code != 200:
        raise RuntimeError(f"FINRA HTTP {r.status_code}: {r.text[:200]}")
    rows = [_lc(x) for x in (r.json() if r.text.strip() else [])]
    return [x for x in rows if str(x.get("issuesymbolidentifier", symbol)).upper() == symbol.upper()]


def finra_ats_weekly(symbol: str, weeks: int = 12) -> list[dict]:
    """Weekly ATS (dark-pool) share volume for one symbol, most recent `weeks` weeks."""
    by_week: dict[str, float] = {}
    for row in finra_weekly(symbol, "ATS_W_SMBL", weeks):
        ws = row.get("weekstartdate") or row.get("summarystartdate")
        q = row.get("totalweeklysharequantity")
        if ws and q is not None:
            by_week[ws[:10]] = max(by_week.get(ws[:10], 0.0), float(q))
    out = [{"week_start": w, "ats_shares": q} for w, q in sorted(by_week.items())]
    if not out:
        raise RuntimeError(f"FINRA returned no ATS rows for {symbol}")
    return out[-weeks:]


def _monday(d: date) -> date:
    return d - timedelta(days=d.weekday())


def finra_top_venues(symbol: str, daily: list[dict], n_weeks: int = 4, top: int = 10,
                     history_weeks: int = 14) -> dict:
    """Off-exchange venues for a symbol from FINRA per-firm weekly data: dark pools
    (ATS_W_SMBL_FIRM) and non-ATS OTC firms such as wholesalers (OTC_W_SMBL_FIRM).

    * `top`    - largest venues over each type's latest `n_weeks` published weeks
    * `weekly` - week-by-venue matrix over ~`history_weeks` weeks for the top venues
                 (ranked over the whole window), plus weekly ATS / OTC totals
    """
    vol_by_day = {_parse_ts(b["t"]).astimezone(ET).date(): float(b["v"]) for b in daily}
    rows_by_kind = {}
    for code, kind in (("ATS_W_SMBL_FIRM", "ATS (dark pool)"), ("OTC_W_SMBL_FIRM", "Non-ATS OTC")):
        try:
            rows_by_kind[kind] = finra_weekly(symbol, code, weeks=history_weeks)
        except Exception:  # noqa: BLE001
            rows_by_kind[kind] = []
    if not any(rows_by_kind.values()):
        raise RuntimeError("FINRA returned no per-venue rows")

    def key(r):
        return r.get("marketparticipantname") or r.get("marketparticipantidentifier") or "Unknown"

    # --- latest-n-weeks ranking ---------------------------------------------------
    venues: dict[tuple, dict] = {}
    totals, weeks_used = {}, {}
    for kind, rows in rows_by_kind.items():
        wk = sorted({(r.get("weekstartdate") or "")[:10] for r in rows if r.get("weekstartdate")})[-n_weeks:]
        weeks_used[kind] = wk
        tot = 0.0
        for r in rows:
            if (r.get("weekstartdate") or "")[:10] not in wk:
                continue
            q = float(r.get("totalweeklysharequantity") or 0)
            t = float(r.get("totalweeklytradecount") or r.get("totaltradecountsum") or 0)
            v = venues.setdefault((kind, key(r)), {"venue": key(r), "mpid": r.get("marketparticipantidentifier") or "",
                                                   "type": kind, "shares": 0.0, "trades": 0.0})
            v["shares"] += q
            v["trades"] += t
            tot += q
        totals[kind] = tot
    all_weeks = sorted({w for ws in weeks_used.values() for w in ws})
    cons = sum(v for d, v in vol_by_day.items()
               if any(date.fromisoformat(w) <= d < date.fromisoformat(w) + timedelta(days=7) for w in all_weeks))
    off_total = sum(totals.values())
    ranked = sorted(venues.values(), key=lambda v: -v["shares"])
    for v in ranked:
        v["pct_offex"] = v["shares"] / off_total if off_total else None
        v["pct_total"] = v["shares"] / cons if cons else None
        v["avg_trade_size"] = v["shares"] / v["trades"] if v["trades"] else None

    # --- weekly matrix --------------------------------------------------------------
    hist_weeks = sorted({(r.get("weekstartdate") or "")[:10] for rows in rows_by_kind.values()
                         for r in rows if r.get("weekstartdate")})
    widx = {w: i for i, w in enumerate(hist_weeks)}
    per_venue: dict[tuple, dict] = {}
    kind_week = {k: [0.0] * len(hist_weeks) for k in rows_by_kind}
    published = {k: set() for k in rows_by_kind}
    for kind, rows in rows_by_kind.items():
        for r in rows:
            w = (r.get("weekstartdate") or "")[:10]
            if w not in widx:
                continue
            q = float(r.get("totalweeklysharequantity") or 0)
            v = per_venue.setdefault((kind, key(r)), {"venue": key(r), "type": kind,
                                                      "mpid": r.get("marketparticipantidentifier") or "",
                                                      "by_week": [0.0] * len(hist_weeks)})
            v["by_week"][widx[w]] += q
            kind_week[kind][widx[w]] += q
            published[kind].add(w)
    top_hist = sorted(per_venue.values(), key=lambda v: -sum(v["by_week"]))[:top]
    top_keys = {(v["type"], v["venue"]) for v in top_hist}
    other = [sum(v["by_week"][i] for k, v in per_venue.items() if k not in top_keys) for i in range(len(hist_weeks))]
    return {
        "top": ranked[:top],
        "n_venues": len(ranked),
        "weeks": weeks_used,
        "ats_shares": totals.get("ATS (dark pool)", 0.0),
        "otc_shares": totals.get("Non-ATS OTC", 0.0),
        "consolidated_shares": cons,
        "weekly": {
            "weeks": hist_weeks,
            "venues": top_hist,
            "other": other,
            "ats_by_week": kind_week.get("ATS (dark pool)", []),
            "otc_by_week": kind_week.get("Non-ATS OTC", []),
            "ats_published": sorted(published.get("ATS (dark pool)", [])),
            "otc_published": sorted(published.get("Non-ATS OTC", [])),
        },
    }


def weekly_composition(daily: list[dict], lit_dark: list[dict] | None, venues: dict | None,
                       ats_weeks: list[dict] | None) -> list[dict]:
    """Everything on one weekly scale (week = Monday start):
    consolidated volume (Alpaca), off-exchange (sum of FINRA Reg SHO daily),
    dark pools (FINRA ATS weekly), wholesalers / other OTC (FINRA non-ATS weekly),
    other off-exchange = off-exchange - ATS - OTC, lit = consolidated - off-exchange."""
    # trading days per week (Alpaca) - to flag partial weeks
    sessions: dict[date, int] = {}
    for b in daily:
        d = _parse_ts(b["t"]).astimezone(ET).date()
        sessions[_monday(d)] = sessions.get(_monday(d), 0) + 1
    # totals built only from days that have BOTH consolidated and off-exchange volume
    weeks: dict[date, dict] = {}
    for r in lit_dark or []:
        w = weeks.setdefault(_monday(date.fromisoformat(r["date"])), {"total": 0.0, "offex": 0.0, "days": 0})
        w["total"] += r["total"]
        w["offex"] += r["dark"]
        w["days"] += 1
    ats = {x["week_start"]: x["ats_shares"] for x in (ats_weeks or [])}
    otc = {}
    if venues and venues.get("weekly"):
        W = venues["weekly"]
        for i, wk in enumerate(W["weeks"]):
            if wk in W["otc_published"]:
                otc[wk] = W["otc_by_week"][i]
            if wk not in ats and wk in W["ats_published"]:
                ats[wk] = W["ats_by_week"][i]
    out = []
    for wk in sorted(weeks):
        w = weeks[wk]
        k = wk.isoformat()
        a, o = ats.get(k), otc.get(k)
        row = {"week_start": k, "days": w["days"], "sessions": sessions.get(wk, w["days"]),
               "partial": w["days"] < sessions.get(wk, w["days"]) or w["days"] < 4,
               "total": w["total"], "offex": w["offex"], "lit": max(w["total"] - w["offex"], 0.0),
               "ats": a, "otc": o}
        row["other_offex"] = max(w["offex"] - (a or 0) - (o or 0), 0.0) if (a is not None or o is not None) else None
        row["breakdown"] = "full" if (a is not None and o is not None) else \
            ("ats_only" if a is not None else ("otc_only" if o is not None else "pending"))
        out.append(row)
    return out


def _regsho_file(d: date) -> str | None:
    """Download (or read from disk cache) FINRA's consolidated daily Reg SHO file."""
    CACHE_DIR.mkdir(exist_ok=True)
    f = CACHE_DIR / f"CNMSshvol{d:%Y%m%d}.txt"
    if f.exists():
        return f.read_text()
    r = requests.get(REGSHO_URL.format(yyyymmdd=f"{d:%Y%m%d}"), timeout=TIMEOUT)
    if r.status_code != 200 or "|" not in r.text[:200]:
        return None             # holiday or not yet published (files appear ~6pm ET)
    f.write_text(r.text)
    return r.text


def finra_daily_offexchange(symbol: str, days: list[date]) -> list[dict]:
    """Daily off-exchange volume for `symbol` from FINRA Reg SHO files
    (Date|Symbol|ShortVolume|ShortExemptVolume|TotalVolume|Market)."""
    def one(d):
        try:
            txt = _regsho_file(d)
        except Exception:  # noqa: BLE001
            return None
        if not txt:
            return None
        for line in txt.splitlines():
            parts = line.split("|")
            if len(parts) >= 5 and parts[1] == symbol:
                try:
                    return {"date": str(d), "offex": float(parts[4]), "short": float(parts[2])}
                except ValueError:
                    return None
        return {"date": str(d), "offex": 0.0, "short": 0.0}
    with ThreadPoolExecutor(max_workers=6) as ex:
        out = [x for x in ex.map(one, days) if x is not None]
    if not out:
        raise RuntimeError("no FINRA Reg SHO daily files could be read")
    return out


def lit_dark_daily(symbol: str, daily: list[dict], n_days: int = 60) -> list[dict]:
    """Per day: consolidated volume (Alpaca SIP), off-exchange volume (FINRA), lit = rest."""
    rows = [(_parse_ts(b["t"]).astimezone(ET).date(), float(b["v"])) for b in daily][-n_days:]
    off = {x["date"]: x for x in finra_daily_offexchange(symbol, [d for d, _ in rows])}
    out = []
    for d, tot in rows:
        x = off.get(str(d))
        if x is None or tot <= 0:
            continue
        dark = min(x["offex"], tot)
        out.append({"date": str(d), "total": tot, "dark": dark, "lit": tot - dark,
                    "dark_pct": dark / tot})
    return out


def ats_share(ats_weeks: list[dict], daily: list[dict]) -> dict:  # noqa: D401
    """Dark-pool share = FINRA weekly ATS shares / consolidated weekly volume (Alpaca)."""
    vol_by_day = {_parse_ts(b["t"]).astimezone(ET).date(): float(b["v"]) for b in daily}
    rows = []
    for w in ats_weeks:
        ws = date.fromisoformat(w["week_start"])
        tot = sum(v for d, v in vol_by_day.items() if ws <= d < ws + timedelta(days=7))
        if tot > 0:
            rows.append({**w, "total_shares": tot, "share": w["ats_shares"] / tot})
    if not rows:
        raise RuntimeError("no overlapping weeks between FINRA and price history")
    shares = [r["share"] for r in rows[-8:]]
    return {"dark_share": float(np.median(shares)), "weeks": rows}


# ---------------------------------------------------------------------------
# Calibration bundle
# ---------------------------------------------------------------------------
def calibrate(symbol: str, include_quotes: bool = True) -> dict:
    """Pull everything for a symbol. Raises only if Alpaca is not configured or the
    core daily bars fail; partial failures are recorded in `sources`."""
    symbol = symbol.strip().upper()
    hit = _CACHE.get(symbol)
    if hit and time.time() - hit[0] < _TTL:
        return hit[1]
    if not alpaca_configured():
        raise RuntimeError("Alpaca keys not set (ALPACA_API_KEY_ID / ALPACA_API_SECRET_KEY in .env)")

    sources = {}
    daily = alpaca_daily_bars(symbol)
    if len(daily) < 25:
        raise RuntimeError(f"Alpaca returned only {len(daily)} daily bars for {symbol}")
    close = np.array([float(b["c"]) for b in daily])
    vol = np.array([float(b["v"]) for b in daily])
    rets = np.diff(np.log(close))
    out = {
        "ticker": symbol,
        "price": float(close[-1]),
        "adv": float(vol[-20:].mean()),
        "adv60": float(vol[-60:].mean()),
        "daily_vol": float(np.std(rets[-60:], ddof=1)),
        "daily_vol20": float(np.std(rets[-20:], ddof=1)),
        "as_of": str(_parse_ts(daily[-1]["t"]).astimezone(ET).date()),
        "volume_history": [{"date": str(_parse_ts(b["t"]).astimezone(ET).date()), "volume": float(b["v"])}
                           for b in daily[-60:]],
    }
    out["annual_vol"] = out["daily_vol"] * math.sqrt(252)
    out["daily_bars"] = daily
    # daily volume noise: log deviation from trailing 20-day mean
    lv = np.log(np.maximum(vol, 1))
    dev = [lv[i] - np.log(vol[i - 20:i].mean()) for i in range(20, len(vol))]
    out["daily_volume_noise"] = float(np.std(dev)) if len(dev) > 10 else None
    sources["daily_bars"] = {"ok": True, "source": f"Alpaca ({_feed().upper()})", "n": len(daily)}

    # --- intraday -------------------------------------------------------------
    try:
        mb = alpaca_minute_bars(symbol)
        grid = build_session_grid(mb)
        D = len(grid["dates"])
        if D < 5:
            raise RuntimeError(f"only {D} complete sessions in minute data")
        shares = grid["vol"] / grid["vol"].sum(axis=1, keepdims=True)
        profile = shares[-20:].mean(axis=0)
        profile = profile / profile.sum()
        bucket_noise = float(np.std(np.log(np.maximum(shares[-20:], 1e-6) / profile)))
        out["intraday_profile"] = profile.tolist()
        out["bucket_volume_noise"] = bucket_noise
        out["replay"] = grid
        sources["minute_bars"] = {"ok": True, "source": f"Alpaca 1-min ({_feed().upper()})",
                                  "sessions": D, "first": grid["dates"][0], "last": grid["dates"][-1]}
    except Exception as e:  # noqa: BLE001
        sources["minute_bars"] = {"ok": False, "error": str(e)}
        grid = None

    # --- spreads --------------------------------------------------------------
    if include_quotes and grid is not None:
        try:
            sp = spread_profile(symbol, grid["dates"])
            prof = sp["spread_bps_by_bucket"]
            w = np.array(out["intraday_profile"])
            out["spread_bps"] = float(np.sum(prof * w))       # volume-weighted
            out["spread_bps_by_bucket"] = prof.tolist()
            out["spread_source"] = f"Alpaca NBBO quotes ({sp['samples']} samples, last 3 sessions)"
            sources["quotes"] = {"ok": True, "source": "Alpaca NBBO", "samples": sp["samples"]}
        except Exception as e:  # noqa: BLE001
            sources["quotes"] = {"ok": False, "error": str(e)}

    # --- FINRA dark pool share --------------------------------------------------
    try:
        weeks = finra_ats_weekly(symbol, weeks=14)
        ats = ats_share(weeks, daily)
        out["dark_share"] = ats["dark_share"]
        out["ats_weeks"] = ats["weeks"]
        sources["finra_ats"] = {"ok": True, "source": "FINRA OTC Transparency (ATS weekly)",
                                "weeks": len(ats["weeks"]),
                                "latest_week": ats["weeks"][-1]["week_start"]}
    except Exception as e:  # noqa: BLE001
        sources["finra_ats"] = {"ok": False, "error": str(e)}

    # --- FINRA daily off-exchange (lit vs dark) ----------------------------------
    try:
        ld = lit_dark_daily(symbol, daily)
        if not ld:
            raise RuntimeError("no overlapping days")
        out["lit_dark_daily"] = ld
        sources["finra_daily"] = {"ok": True, "source": "FINRA Reg SHO daily files (off-exchange volume)",
                                  "days": len(ld), "first": ld[0]["date"], "last": ld[-1]["date"]}
    except Exception as e:  # noqa: BLE001
        sources["finra_daily"] = {"ok": False, "error": str(e)}

    # --- FINRA top venues -----------------------------------------------------------
    try:
        out["venues"] = finra_top_venues(symbol, daily)
        sources["finra_venues"] = {"ok": True, "source": "FINRA OTC Transparency (per-firm weekly)",
                                   "n": out["venues"]["n_venues"]}
    except Exception as e:  # noqa: BLE001
        sources["finra_venues"] = {"ok": False, "error": str(e)}

    # --- weekly composition on one scale ---------------------------------------------
    try:
        out["weekly"] = weekly_composition(daily, out.get("lit_dark_daily"), out.get("venues"), out.get("ats_weeks"))
    except Exception as e:  # noqa: BLE001
        sources["weekly"] = {"ok": False, "error": str(e)}

    out["sources"] = sources
    _CACHE[symbol] = (time.time(), out)
    return out
