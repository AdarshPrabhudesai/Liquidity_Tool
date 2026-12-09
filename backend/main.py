"""FastAPI app: serves the frontend and the /api endpoints.

Data priority for each input:  manual override  >  Alpaca/FINRA (real)  >  Yahoo Finance  >  model default
"""
from __future__ import annotations

from pathlib import Path
from typing import Literal, Optional

import numpy as np
from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from . import event_study, events, news, portfolio, real_data, wrds_store
from .market_data import fetch_market
from .models import Calibration, Impact, Market, analyze, INTRADAY_PROFILE

FRONTEND = Path(__file__).resolve().parent.parent / "frontend"

app = FastAPI(title="Liquidity Tool - Execution Cost Estimator")


# ---- optional password gate: set APP_PASSWORD (and optionally APP_USER) on the server ----
@app.middleware("http")
async def _password_gate(request, call_next):
    import base64, hmac, os
    from fastapi.responses import Response
    pw = os.getenv("APP_PASSWORD")
    if pw and request.url.path != "/healthz":
        user = os.getenv("APP_USER", "admin")
        ok = False
        h = request.headers.get("authorization", "")
        if h.lower().startswith("basic "):
            try:
                u, _, p = base64.b64decode(h[6:]).decode().partition(":")
                ok = hmac.compare_digest(u, user) and hmac.compare_digest(p, pw)
            except Exception:  # noqa: BLE001
                ok = False
        if not ok:
            return Response("Login required", status_code=401,
                            headers={"WWW-Authenticate": 'Basic realm="Liquidity Tool"'})
    return await call_next(request)


@app.get("/healthz")
def healthz():
    return {"ok": True}


class Overrides(BaseModel):
    price: Optional[float] = Field(None, gt=0)
    adv: Optional[float] = Field(None, gt=0)
    daily_vol: Optional[float] = Field(None, gt=0, description="daily vol as fraction, e.g. 0.02")
    spread_bps: Optional[float] = Field(None, gt=0)


class EventIn(BaseModel):
    type: Literal["earnings", "m&a", "analyst", "legal/regulatory", "management", "product", "filing", "other"]
    day: int = Field(1, ge=1, le=60)
    time: Optional[str] = Field(None, pattern=r"^\d{1,2}:\d{2}$")
    already_out: bool = False
    profile: Literal["auto", "default"] = "auto"     # auto = latest event study if it has this type


class AnalyzeRequest(BaseModel):
    ticker: str = Field(..., min_length=1, max_length=15)
    quantity: float = Field(..., gt=0)
    side: Literal["buy", "sell"] = "buy"
    target_pov: float = Field(0.10, gt=0, le=0.5)
    urgency: Literal["low", "medium", "high"] = "medium"
    horizon_days: Optional[float] = Field(None, gt=0, le=60)
    n_paths: int = Field(2000, ge=200, le=10000)
    use_real_data: bool = True
    use_wrds: bool = True
    event: Optional[EventIn] = None
    overrides: Overrides = Overrides()


def load_market(ticker: str, use_real: bool) -> tuple[dict, dict]:
    """Return (market data dict, sources status)."""
    sources = {}
    if use_real and real_data.alpaca_configured():
        try:
            md = real_data.calibrate(ticker)
            md.setdefault("name", ticker.upper())
            sources = md["sources"]
            if "spread_bps" not in md:   # quotes failed -> Yahoo/heuristic spread
                try:
                    y = fetch_market(ticker)
                    md["spread_bps"], md["spread_source"] = y["spread_bps"], y["spread_source"]
                    md["name"] = y.get("name", md["name"])
                except Exception:  # noqa: BLE001
                    md["spread_bps"], md["spread_source"] = 5.0, "default (no quote data)"
            return md, sources
        except Exception as e:  # noqa: BLE001
            sources["alpaca"] = {"ok": False, "error": str(e)}
    elif use_real:
        sources["alpaca"] = {"ok": False, "error": "Alpaca keys not configured - see README / .env.example"}
    md = fetch_market(ticker)
    sources["daily_bars"] = {"ok": True, "source": "Yahoo Finance"}
    return md, sources


@app.get("/api/status")
def status():
    real_data.load_env()
    import os
    return {
        "alpaca_configured": real_data.alpaca_configured(),
        "alpaca_feed": real_data._feed(),
        "finra_credentials": bool(os.getenv("FINRA_CLIENT_ID") and os.getenv("FINRA_CLIENT_SECRET")),
        "wrds_tickers": wrds_store.tickers(),
    }


@app.get("/api/market/{ticker}")
def market(ticker: str):
    try:
        md, src = load_market(ticker, True)
        md = {k: v for k, v in md.items() if k not in ("replay", "daily_bars")}
        md["sources"] = src
        return md
    except Exception as e:
        raise HTTPException(status_code=404, detail=f"Could not load market data for {ticker}: {e}")


@app.get("/api/news/{ticker}")
def news_surprise(ticker: str, days: int | None = None):
    try:
        return news.surprise(ticker, days)
    except Exception as e:  # noqa: BLE001
        raise HTTPException(status_code=400, detail=f"News surprise unavailable for {ticker.upper()}: {e}")


class PortfolioRequest(BaseModel):
    positions: str = Field(..., min_length=2, max_length=20000)
    pov: float = Field(0.10, gt=0, le=0.5)
    urgency: Literal["low", "medium", "high"] = "medium"
    horizon_days: Optional[float] = Field(None, gt=0, le=120)


@app.post("/api/portfolio")
def portfolio_liquidation(req: PortfolioRequest):
    try:
        pos = portfolio.parse_positions(req.positions)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    if len(pos) > 60:
        raise HTTPException(status_code=400, detail=f"{len(pos)} positions - the tool handles up to 60.")
    try:
        return portfolio.liquidate(pos, req.pov, req.urgency, req.horizon_days)
    except Exception as e:  # noqa: BLE001
        raise HTTPException(status_code=400, detail=f"Portfolio liquidation failed: {e}")


class EventStudyRequest(BaseModel):
    tickers: str | list[str]
    days: Optional[int] = Field(None, ge=10, le=250)


@app.post("/api/event_study")
def run_event_study(req: EventStudyRequest):
    import re
    raw = req.tickers if isinstance(req.tickers, list) else [req.tickers]
    tickers = [t for x in raw for t in re.split(r"[\s,;]+", x) if t][:25]
    if not tickers:
        raise HTTPException(status_code=400, detail="Give at least one ticker.")
    try:
        return event_study.run(tickers, req.days)
    except Exception as e:  # noqa: BLE001
        raise HTTPException(status_code=400, detail=f"Event study failed: {e}")


@app.post("/api/analyze")
def analyze_order(req: AnalyzeRequest):
    o = req.overrides
    md, sources = None, {}
    need_fetch = req.use_real_data or not all([o.price, o.adv, o.daily_vol, o.spread_bps])
    if need_fetch:
        try:
            md, sources = load_market(req.ticker, req.use_real_data)
        except Exception as e:
            if not all([o.price, o.adv, o.daily_vol, o.spread_bps]):
                raise HTTPException(
                    status_code=404,
                    detail=f"Could not load market data for {req.ticker.upper()} ({e}). "
                           "Enter price, ADV, volatility and spread manually under 'Market overrides'.",
                )
            sources["error"] = {"ok": False, "error": str(e)}
    md = md or {}
    mkt = Market(
        price=o.price or md["price"],
        adv=o.adv or md["adv"],
        daily_vol=o.daily_vol or md["daily_vol"],
        spread_bps=o.spread_bps or md["spread_bps"],
    )

    # ---- calibration: measured where available, defaults otherwise -----------
    cal = Calibration()
    src = {"profile": "default U-curve", "spread_by_bucket": "flat (no intraday quotes)",
           "volume_noise": "default", "dark_share": "default 10% assumption"}
    if md.get("intraday_profile"):
        cal.profile = np.array(md["intraday_profile"])
        src["profile"] = f"measured: last 20 sessions of 1-min bars"
    if md.get("spread_bps_by_bucket"):
        prof = np.array(md["spread_bps_by_bucket"])
        cal.spread_rel = prof / max(np.sum(prof * cal.profile), 1e-9)
        src["spread_by_bucket"] = "measured: Alpaca NBBO quotes"
    if md.get("daily_volume_noise"):
        cal.daily_volume_noise = float(np.clip(md["daily_volume_noise"], 0.05, 1.0))
    if md.get("bucket_volume_noise"):
        cal.bucket_volume_noise = float(np.clip(md["bucket_volume_noise"], 0.05, 1.0))
        src["volume_noise"] = "measured: Alpaca daily + 1-min bars"
    if md.get("dark_share") is not None:
        cal.dark_share = float(np.clip(md["dark_share"], 0.0, 0.6))
        src["dark_share"] = "measured: FINRA ATS weekly volume"
    # ---- WRDS TAQ: measured spread / impact for this stock, if extracted ----------
    impact_override, wrds_summary = None, None
    if req.use_wrds and wrds_store.available(req.ticker):
        try:
            wrds_summary = wrds_store.summarize(req.ticker)
            generic = Impact.calibrate(mkt, p_ref=req.target_pov)
            ov = wrds_store.impact_overrides(wrds_summary, {"eta": generic.eta, "gamma": generic.gamma}, mkt.daily_vol)
            impact_override = ov["params"]
            if "spread_profile_bps" in impact_override:
                prof = np.array(impact_override["spread_profile_bps"])
                cal.spread_rel = prof / max(np.sum(prof * cal.profile), 1e-9)
                src["spread_by_bucket"] = ov["source"]["spread_profile"]
            src.update({f"impact_{k}": v for k, v in ov["source"].items() if k != "spread_profile"})
            sources["wrds"] = {"ok": True, "source": "WRDS Daily TAQ" + ("" if wrds_store._has_extracts(req.ticker.upper()) else " (summary file)"),
                               "days": wrds_summary["days"], "first": wrds_summary["first"], "last": wrds_summary["last"]}
        except Exception as e:  # noqa: BLE001
            sources["wrds"] = {"ok": False, "error": f"WRDS extracts unreadable: {e}"}
    cal.source = src

    days = req.quantity / (req.target_pov * mkt.adv)
    if req.horizon_days is None and days > 60:
        raise HTTPException(
            status_code=400,
            detail=f"At {req.target_pov:.0%} participation this order needs {days:.0f} trading days "
                   f"({req.quantity / mkt.adv:.0%} of ADV). Raise the participation rate or reduce size.",
        )
    spec = None
    if req.event is not None:
        study = event_study.latest_profile_source(req.event.type) if req.event.profile == "auto" else None
        spec = events.build(req.event.type, req.event.day, req.event.time, req.event.already_out,
                            mkt.daily_vol, study)
        if study:
            spec.meta["study_tickers"] = study["tickers"]
    base_result = None
    if spec is not None:
        base_result = analyze(req.quantity, req.side, mkt, req.target_pov, req.urgency,
                              req.horizon_days, req.n_paths, cal=cal, replay_grid=None,
                              impact_override=impact_override)
        cal.event = spec
    result = analyze(req.quantity, req.side, mkt, req.target_pov, req.urgency,
                     req.horizon_days, req.n_paths, cal=cal,
                     replay_grid=md.get("replay") if req.use_real_data else None,
                     impact_override=impact_override)
    if spec is not None:
        result["event"]["study_tickers"] = spec.meta.get("study_tickers")
        result["event_baseline"] = {
            "almgren_chriss": {k: base_result["almgren_chriss"][k] for k in ("expected_cost_bps", "std_bps")},
            "algorithms": {k: {f: a[f] for f in ("mean_cost_bps", "std_cost_bps", "p95_cost_bps", "days_mean", "max_pov")}
                           for k, a in base_result["algorithms"].items()},
            "best": base_result["recommendation"]["best"],
            "ac_remaining_pct": base_result["almgren_chriss"]["trajectory"]["remaining_pct"],
        }
        result["event_advice"] = events_advice(result)
    result["wrds"] = wrds_summary
    result["market_data"] = {k: v for k, v in md.items() if k not in ("replay", "daily_bars")} if md else \
        {"ticker": req.ticker.upper(), "name": req.ticker.upper(), "spread_source": "manual"}
    result["market_data"].setdefault("ticker", req.ticker.upper())
    result["market_data"].setdefault("name", req.ticker.upper())
    result["sources"] = sources
    if md.get("replay") and result["replay"] is None:
        result["replay_note"] = ("Order horizon is too long for the available history "
                                 f"({len(md['replay']['dates'])} sessions) - replay skipped.")
    result["overridden"] = {k: v is not None for k, v in o.model_dump().items()}
    return result


def events_advice(r: dict) -> list[str]:
    """Plain-language advice about trading around the event."""
    ev, base, A = r["event"], r["event_baseline"], r["algorithms"]
    best = r["recommendation"]["best"]
    out = []
    peak = ev["peak_mult"]
    if ev["already_out"]:
        out.append(f"The {ev['type']} news is already out: volume is expected to start near {peak:.1f}x normal and fade, "
                   f"with {ev['next_mult']:.1f}x on the next session. No jump is left, but volatility and spreads stay elevated.")
        pov, vw = A["POV"], A["VWAP"]
        out.append(f"Volume-following algos speed up: POV is expected to finish in {pov['days_mean']:.2f} days "
                   f"(vs {base['algorithms']['POV']['days_mean']:.2f} without the news), while VWAP keeps its fixed "
                   f"{vw['days_mean']:.2f}-day schedule and carries {vw['std_cost_bps']:.0f} bps of risk "
                   f"(vs {base['algorithms']['VWAP']['std_cost_bps']:.0f}).")
    elif not ev["in_horizon"]:
        out.append(f"The {ev['type']} news ({ev['label']}) falls after the planned horizon, so it only matters if the order "
                   "runs late - for example POV on a quiet day. Finishing on schedule avoids it.")
    else:
        out.append(f"The {ev['type']} news ({ev['label']}) is expected to move the price by about "
                   f"±{ev['jump_bps_sd']:.0f} bps (1 s.d.) and lift volume to about {peak:.1f}x normal.")
        rows = sorted(((k, a.get("pct_remaining_at_event")) for k, a in A.items() if a.get("pct_remaining_at_event") is not None),
                      key=lambda x: x[1])
        if rows:
            lo, hi = rows[0], rows[-1]
            out.append(f"Unfilled when the news hits: {A[lo[0]]['name']} {lo[1]:.0f}% vs {A[hi[0]]['name']} {hi[1]:.0f}%. "
                       "Every unfilled share is exposed to the jump.")
        ac, acb = r["almgren_chriss"], base["almgren_chriss"]
        out.append(f"The event-aware Almgren-Chriss schedule leaves {ev['ac_pct_remaining_at_event']:.0f}% unfilled at the news "
                   f"(vs {ev['ac_plain_pct_remaining_at_event']:.0f}% for the standard schedule): expected cost "
                   f"{ac['expected_cost_bps']:.1f} bps, risk ±{ac['std_bps']:.0f} bps.")
        if ev["minute"] < 60:
            out.append("The news lands early in the order - consider starting after it, once the first volume burst has "
                       "faded and spreads have normalised.")
    b = A[best]
    bb = base["algorithms"][best]
    out.append(f"Recommendation with the event: {b['name']} ({b['mean_cost_bps']:.1f} bps ± {b['std_cost_bps']:.0f}); "
               f"without it the model would pick {A[base['best']]['name']}. "
               f"Event effect on {b['name']}: {b['mean_cost_bps'] - bb['mean_cost_bps']:+.1f} bps expected, "
               f"{b['std_cost_bps'] - bb['std_cost_bps']:+.0f} bps risk.")
    out.append(f"Reaction profile: {ev['source']}.")
    return out


@app.get("/")
def index():
    return FileResponse(FRONTEND / "index.html")


app.mount("/static", StaticFiles(directory=FRONTEND), name="static")
