"""
Extract market-microstructure measures from WRDS Daily TAQ (taqmsec) for a few tickers.

For every ticker and trading day it:
  1. pulls ONLY that stock's regular-session trades (ctm_YYYYMMDD) and NBBO
     (complete_nbbo_YYYYMMDD, falling back to nbbom_YYYYMMDD) - a few MB to a few hundred MB
  2. computes 5-minute measures in memory (wrds_tools.taq_metrics)
  3. writes ~15 KB of results to data/wrds/<TICKER>/ and throws the raw data away

Raw TAQ never touches the disk. Re-running skips days that are already done.

Usage (from the project folder, inside .venv):
    pip install -r requirements-wrds.txt
    python -m wrds_tools.extract_taq --tickers AAPL MSFT --days 60
    python -m wrds_tools.extract_taq --tickers AAPL --start 2026-08-01 --end 2026-09-30
    python -m wrds_tools.extract_taq --tickers AAPL --days 5 --dry-run      # check tables/columns only

Login: WRDS username from WRDS_USERNAME in .env (or you are prompted). The password
is taken from ~/.pgpass (the script offers to create it on first run). Approve the
Duo push on your phone - one push per run.

WRDS data is licensed for academic, non-commercial use: keep data/wrds/ out of any
public repository (it is in .gitignore).
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sys
import time
from datetime import date, datetime
from pathlib import Path

import pandas as pd

from .taq_metrics import interval_metrics, to_seconds

ROOT = Path(__file__).resolve().parent.parent
OUT = ROOT / "data" / "wrds"
LIB = "taqmsec"

# Candidate column names (WRDS has used several spellings over the years).
CANDIDATES = {
    "trades": {
        "time": ["time_m", "time"],
        "price": ["price"],
        "size": ["size"],
        "ex": ["ex"],
        "cond": ["tr_scond", "cond"],
        "corr": ["tr_corr", "corr"],
        "sym": ["sym_root", "symbol"],
        "suffix": ["sym_suffix"],
    },
    "nbbo": {
        "time": ["time_m", "time"],
        "bid": ["best_bid", "nbb", "bid"],
        "ask": ["best_ask", "nbo", "ask"],
        "bidsz": ["best_bidsizeshares", "best_bidsiz", "best_bidsize", "best_bidsz", "bidsiz"],
        "asksz": ["best_asksizeshares", "best_asksiz", "best_asksize", "best_asksz", "asksiz"],
        "sym": ["sym_root", "symbol"],
        "suffix": ["sym_suffix"],
    },
}


def load_env() -> None:
    f = ROOT / ".env"
    if f.exists():
        for line in f.read_text().splitlines():
            line = line.strip()
            if line and not line.startswith("#") and "=" in line:
                k, v = line.split("=", 1)
                os.environ.setdefault(k.strip(), v.strip().strip('"').strip("'"))


def log(msg: str) -> None:
    print(f"[{datetime.now():%H:%M:%S}] {msg}", flush=True)


# ---------------------------------------------------------------------------
# database helpers (thin, so tests can substitute a fake connection)
# ---------------------------------------------------------------------------
def available_days(db, start: date | None, end: date | None, n_days: int | None) -> list[str]:
    tables = db.list_tables(library=LIB)
    days = sorted({m.group(1) for t in tables if (m := re.fullmatch(r"ctm_(\d{8})", t))})
    if start:
        days = [d for d in days if d >= f"{start:%Y%m%d}"]
    if end:
        days = [d for d in days if d <= f"{end:%Y%m%d}"]
    if n_days:
        days = days[-n_days:]
    nbbo = {m.group(2) for t in tables if (m := re.fullmatch(r"(complete_nbbo|nbbom)_(\d{8})", t))}
    return [d for d in days if d in nbbo]


def nbbo_table(db_tables: set[str], day: str) -> str:
    for name in (f"complete_nbbo_{day}", f"nbbom_{day}"):
        if name in db_tables:
            return name
    raise RuntimeError(f"no NBBO table for {day}")


def map_columns(db, table: str, kind: str) -> dict:
    desc = db.describe_table(library=LIB, table=table)
    cols = {str(c).lower() for c in desc["name"]}
    out = {}
    for key, cands in CANDIDATES[kind].items():
        hit = next((c for c in cands if c in cols), None)
        if hit is None and key not in ("suffix", "cond", "corr"):
            raise RuntimeError(f"{LIB}.{table}: no column for '{key}' (tried {cands}). "
                               f"Available: {sorted(cols)}")
        out[key] = hit
    return out


def split_symbol(ticker: str) -> tuple[str, str | None]:
    t = ticker.upper().replace("/", ".")
    if "." in t:
        root, suf = t.split(".", 1)
        return root, suf
    return t, None


def taq_alternative(ticker: str) -> str | None:
    """TAQ keeps some 5-letter Nasdaq share-class tickers as a 4-letter root plus a suffix
    (e.g. GOOGL -> root GOOG, suffix L). Returns that spelling to retry with, or None."""
    t = ticker.upper()
    return f"{t[:4]}.{t[4]}" if "." not in t and "/" not in t and len(t) == 5 and t.isalpha() else None


def _sym_filter(cm: dict, suffix: str | None) -> str:
    if not cm.get("suffix"):
        return f"{cm['sym']} = %(root)s"
    if suffix:
        return f"{cm['sym']} = %(root)s and {cm['suffix']} = %(suffix)s"
    return f"{cm['sym']} = %(root)s and ({cm['suffix']} is null or {cm['suffix']} = '')"


def fetch_day(db, day: str, ticker: str, tcols: dict, qcols: dict, qtable: str,
              size_mult: float) -> tuple[pd.DataFrame, pd.DataFrame]:
    root, suffix = split_symbol(ticker)
    params = {"root": root, "suffix": suffix, "t0": "09:25:00", "t1": "16:06:00", "tt0": "09:30:00", "tt1": "16:00:00"}
    tc = tcols
    corr = f" and {tc['corr']} = '00'" if tc.get("corr") else ""
    cond = f", {tc['cond']} as cond" if tc.get("cond") else ", '' as cond"
    trades = db.raw_sql(
        f"select {tc['time']} as t, {tc['price']} as price, {tc['size']} as size, {tc['ex']} as ex{cond} "
        f"from {LIB}.ctm_{day} where {_sym_filter(tc, suffix)} "
        f"and {tc['time']} between %(tt0)s and %(tt1)s{corr}", params=params)
    qc = qcols
    nbbo = db.raw_sql(
        f"select {qc['time']} as t, {qc['bid']} as bid, {qc['ask']} as ask, "
        f"{qc['bidsz']} as bidsz, {qc['asksz']} as asksz "
        f"from {LIB}.{qtable} where {_sym_filter(qc, suffix)} "
        f"and {qc['time']} between %(t0)s and %(t1)s", params=params)
    trades["t"] = to_seconds(trades["t"])
    nbbo["t"] = to_seconds(nbbo["t"])
    for c in ("price", "size"):
        trades[c] = pd.to_numeric(trades[c], errors="coerce")
    for c in ("bid", "ask", "bidsz", "asksz"):
        nbbo[c] = pd.to_numeric(nbbo[c], errors="coerce")
    nbbo["bidsz"] *= size_mult
    nbbo["asksz"] *= size_mult
    return trades, nbbo


# ---------------------------------------------------------------------------
# main
# ---------------------------------------------------------------------------
def run(db, tickers: list[str], days: list[str], out_dir: Path = OUT, size_unit: str = "auto",
        dry_run: bool = False) -> dict:
    tables = set(db.list_tables(library=LIB))
    summary = {"done": 0, "skipped": 0, "failed": 0, "empty": 0}
    colmap_cache: dict[str, tuple] = {}
    for day in days:
        qtable = nbbo_table(tables, day)
        key = f"{qtable.split('_')[0]}"
        if key not in colmap_cache:   # column names are stable within a table family
            tcols = map_columns(db, f"ctm_{day}", "trades")
            qcols = map_columns(db, qtable, "nbbo")
            if size_unit == "shares" or (size_unit == "auto" and "shares" in (qcols["bidsz"] or "")):
                mult = 1.0
            else:
                mult = 100.0          # TAQ quote sizes are in round lots of 100 shares
            colmap_cache[key] = (tcols, qcols, mult)
            log(f"columns: trades={tcols}")
            log(f"columns: {qtable.rsplit('_', 1)[0]}={qcols}  (quote size multiplier x{mult:g})")
        tcols, qcols, mult = colmap_cache[key]
        if dry_run:
            continue
        for tk in tickers:
            d = out_dir / tk.upper()
            f5, fv = d / f"{day}_5min.csv", d / f"{day}_venues.csv"
            if f5.exists() and fv.exists():
                summary["skipped"] += 1
                continue
            t0 = time.time()
            try:
                trades, nbbo = fetch_day(db, day, tk, tcols, qcols, qtable, mult)
                alt = taq_alternative(tk)
                if (trades.empty or nbbo.empty) and alt:
                    trades, nbbo = fetch_day(db, day, alt, tcols, qcols, qtable, mult)
                    if not trades.empty:
                        log(f"{tk} {day}: found in TAQ as {alt.replace('.', ' ')}")
                if trades.empty or nbbo.empty:
                    log(f"{tk} {day}: no data (trades={len(trades)}, nbbo={len(nbbo)})")
                    summary["empty"] += 1
                    continue
                iv, ven = interval_metrics(trades, nbbo)
                d.mkdir(parents=True, exist_ok=True)
                iv.to_csv(f5, index=False)
                ven.to_csv(fv, index=False)
                (d / "meta.json").write_text(json.dumps({
                    "ticker": tk.upper(), "nbbo_table": qtable.rsplit("_", 1)[0], "columns": {"trades": tcols, "nbbo": qcols},
                    "quote_size_multiplier": mult, "updated": datetime.now().isoformat(timespec="seconds")}, indent=1))
                summary["done"] += 1
                log(f"{tk} {day}: {len(trades):,} trades, {len(nbbo):,} quotes -> "
                    f"{f5.stat().st_size // 1024 + fv.stat().st_size // 1024} KB saved ({time.time() - t0:.1f}s)")
                del trades, nbbo
            except Exception as e:  # noqa: BLE001
                summary["failed"] += 1
                log(f"{tk} {day}: FAILED - {e}")
                with open(out_dir / "errors.log", "a") as fh:
                    fh.write(f"{datetime.now().isoformat()} {tk} {day} {e}\n")
    return summary


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="Extract microstructure measures from WRDS TAQ")
    ap.add_argument("--tickers", nargs="+", required=True)
    ap.add_argument("--days", type=int, help="most recent N available trading days")
    ap.add_argument("--start", type=date.fromisoformat)
    ap.add_argument("--end", type=date.fromisoformat)
    ap.add_argument("--size-unit", choices=["auto", "lots", "shares"], default="auto",
                    help="unit of NBBO quote sizes (default: shares if the column says so, else round lots)")
    ap.add_argument("--dry-run", action="store_true", help="list days and column mapping only")
    a = ap.parse_args(argv)
    if not (a.days or a.start):
        ap.error("give --days N or --start/--end")
    a.tickers = [t for x in a.tickers for t in re.split(r"[\s,]+", x) if t]

    load_env()
    try:
        import wrds  # noqa: WPS433
    except ImportError:
        print("The 'wrds' package is missing. Run:  pip install -r requirements-wrds.txt")
        return 1
    log("Connecting to WRDS - approve the Duo push on your phone...")
    user = os.getenv("WRDS_USERNAME") or None
    db = wrds.Connection(wrds_username=user) if user else wrds.Connection()
    try:
        days = available_days(db, a.start, a.end, a.days)
        if not days:
            log("No TAQ days found for that range (WRDS TAQ can lag by weeks or months).")
            return 1
        log(f"{len(days)} trading days: {days[0]} -> {days[-1]};  tickers: {' '.join(t.upper() for t in a.tickers)}")
        OUT.mkdir(parents=True, exist_ok=True)
        s = run(db, a.tickers, days, OUT, a.size_unit, a.dry_run)
        log(f"finished: {s}  ->  {OUT}")
    finally:
        db.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
