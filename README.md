# Liquidity Tool: Execution Cost Estimator

Enter a stock and a quantity. The tool estimates:

- **Execution cost** using the **Almgren-Chriss** model: closed-form optimal trajectory, expected cost, risk, and efficient frontier.
- **Days to complete** the order at your participation rate, with a table from 5% to 30% POV.
- **How TWAP, VWAP, %POV, Liquidity-Seeking and the AC-optimal (IS) schedule would execute**, and what each would cost (expected bps / $, risk, 95th percentile, average and peak participation).
- **Which algorithm to use**, ranked by the Almgren-Chriss objective `E[cost] + λ·Var[cost]`, with an explanation.

## Portfolio liquidation

The **Portfolio liquidation** tab (top right) estimates how long a book takes to unwind and what it costs.

**Input:** paste positions or upload a CSV, one per line: `AAPL 250000`, `MSFT,120000`, `NVDA $40m`, `TSLA -50000`. Negative means short (bought back). `k`/`m`/`b` suffixes and `$` amounts are accepted, duplicates are merged, and a header row is skipped. Up to 60 names.

**Data:** daily bars per name (Alpaca, or Yahoo without keys) for price, 20-day ADV and 60-day volatility, plus a high-low spread estimate. If the same ticker was just run on the single-order tab, its measured quote spread is used. WRDS TAQ impact is used where extracted. Correlations come from about 60 days of common daily returns, shrunk 20% toward the diagonal.

| | Capped schedule | Portfolio Almgren-Chriss |
|---|---|---|
| Rule | each name trades cap × ADV per day until done | minimise cost + λ × variance across all names, daily steps, same cap |
| Days | per name: \|shares\| ÷ (cap × ADV); portfolio = slowest name | same horizon |
| Cost per share | half spread + η × participation + ½ γ × size/ADV | spread + Σ η′ n² + permanent |
| Strength | simple, what a desk runs | uses correlations: sells risky undiversified names first, keeps hedges (pairs, index shorts) until the longs they hedge are gone, spreads liquid names to cut impact |

Outputs:
- gross, long and short value
- days to liquidate 50%, 90% and 100%
- day-1 liquidity
- expected cost in $ and bps
- correlation-aware timing risk, shown next to the uncorrelated and perfectly correlated cases
- a liquidation timeline for both schedules
- liquidity buckets (≤1, 1–2, 2–5, 5–10, 10–20, >20 days)
- a sortable per-position table

A **fixed horizon** spreads every name evenly over N days, and any name that would exceed the cap is flagged.

The optimizer uses FISTA (projected gradient) with an exact projection onto each name's "0 ≤ daily trade ≤ cap, trades sum to the position" set. Urgency sets λ so the typical name's κ·T matches the single-order urgency levels, with T = that name's own days at the cap.

## Real data: Alpaca + FINRA

With free API keys, the tool calibrates every input from the real tape and **replays the algorithms over real past trading days**:

| Input | Source | Without keys |
|---|---|---|
| Price, 20-day ADV, 60-day volatility, daily volume variability | Alpaca daily bars (SIP) | Yahoo Finance |
| Intraday volume curve (13 × 30 min) and bucket volume variability | Alpaca 1-minute bars, last 20 complete sessions | generic U-curve |
| Quoted spread overall and by time of day | Alpaca NBBO quotes, sampled across the last 3 sessions | Yahoo bid/ask or high-low estimate, flat through the day |
| Dark-pool (ATS) share of volume | FINRA weekly ATS volume ÷ Alpaca weekly volume | 10% assumption |
| **Historical replay** | ~60 sessions of Alpaca 1-minute bars: each algo is run from each start day on real 30-min volumes and VWAPs | not available |

When at least 10 replay start days fit the order horizon, the recommendation is ranked on the replay. Otherwise it's ranked on the calibrated Monte Carlo. The **Data sources** panel shows which inputs were measured and which were assumed.

### Setup (about 5 minutes)

1. **Alpaca:** sign up free at <https://alpaca.markets>. In the Paper Trading dashboard, generate API keys. No funding is needed.
2. **FINRA (optional):** create an Individual account at <https://developer.finra.org>, open the API Console, and create a **Public** credential. It's free.
3. Copy `.env.example` to `.env` and paste your keys in.
4. Restart the app. The ticket shows "● Alpaca keys found" when the keys are picked up.

Notes:
- Free Alpaca SIP data can't include the most recent 15 minutes, so the tool always stops 20 minutes before now.
- FINRA publishes ATS data weekly with a 2–4 week delay, so the dark-pool share is a recent average, not today's value.
- In the replay, **impact cost** is the part your trading causes. **Realized** cost also includes the market's own move over those days, which dominates long orders. The rankings use impact cost plus λ × the variance of realized cost.
- Real data is cached in memory for 30 minutes per ticker.

Any value can still be overridden manually in the "Market overrides" panel.

## Run it

```bash
cd Liquidity_Tool
./run.sh            # creates .venv, installs requirements, starts the server
```
Then open **http://localhost:8000**.

Manual alternative:
```bash
python3 -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
uvicorn backend.main:app --reload
```

## News: volume and price surprise

The **News · volume & price surprise** card loads after each analysis. It needs your Alpaca keys.

**Events** come from:
- **Alpaca News** (Benzinga headlines). Articles tagged with more than 5 tickers (market round-ups) are dropped.
- **SEC EDGAR** filings (8-K with item codes, 10-Q, 10-K and others). Set `SEC_USER_AGENT="Your Name your@email"` in `.env`, as the SEC asks.

Each item is classified by keywords (earnings, analyst, M&A, legal/regulatory, management, product, filing) and given an up/down hint. Items hitting the same session within 30 minutes are merged into one event. Each event is mapped to the first trading minute it could affect: intraday news to that minute, pre-market news to the open, after-hours and weekend news to the next open.

**Surprise for each event,** over 30 minutes, 60 minutes, the rest of the day and the next day:
- **Volume ×**: window volume ÷ trailing 20-day ADV, compared with the median of the *same window* (same start minute, same length) on the other non-news sessions, plus a z-score of log volume.
- **Abnormal return**: stock return − β × SPY return, measured from the last price before the news (the prior close for overnight news), with a z-score against the same window on non-news sessions. β comes from about 60 days of daily returns.
- Clicking an event shows its 5-minute path: volume vs normal and the cumulative abnormal return, starting 30 minutes before the news.

Caveats:
- Coverage is the ~60 sessions of 1-minute bars.
- Event types are keyword-based.
- Volume excludes the closing-auction prints after 16:00.
- Headlines are Benzinga content licensed to you through Alpaca, so they're for local use only and not saved to disk.

### Event study (pooled across tickers)

Below the news card, list several tickers (the current one plus peers) and click **Run event study**. Every event is lined up by minutes after the news and averaged by type, with each stock measured against its own normal.

For each type it shows:
- the **volume path** (geometric mean × normal) and its **half-life**: minutes until excess volume falls to half its peak
- the **|CAR| path** (size of the move) and the **signed CAR path**, which follows the direction of the first 30 minutes
- **continuation**: end-of-day move ÷ 30-minute move. Above 1 the move keeps going; 0–1 it reverses partly; below 0 it fully reverses
- median volume multiples and mean absolute moves for each window, and the share of events with |z| ≥ 2

Paths are cut where the stock's next event that day begins. An offset is only drawn if at least 60% of that type's events reach it. Types with fewer than 5 events are marked *thin*.

### Event-aware execution

In the order ticket, open **News event during the order**:
- Choose the event type.
- Choose either **expected during the order** (day of the order + time in ET; the order starts at the 09:30 open of day 1) or **already out**.
- Choose the reaction profile: the latest **event study** that includes this type (at least 3 events), or the built-in defaults.

How the event changes the model:

| | Effect |
|---|---|
| Volume | each 30-min bucket is multiplied by the profile's reaction (peak, decay, rest of session, next session). POV and Liquidity-Seeking follow it; VWAP and TWAP keep their fixed schedules |
| Volatility | variance is proportional to volume ("volume time"), so the surge also raises volatility |
| Price jump | random ±jump at the news, s.d. = typical 30-min \|CAR\| × √(π/2) from the event study, or a multiple of daily vol by default. No jump if the news is already out |
| Spread | × (1 + 0.1 × (volume multiple − 1)), capped at 2× |
| Almgren-Chriss | solved numerically (tridiagonal system) with event-adjusted volume time and the jump's variance counted against the shares still unfilled at the news. It front-loads ahead of the news |

The **Event impact** card shows:
- plain-language advice
- the schedules around the news: event-aware vs standard AC, VWAP and POV, plus the volume multiple
- a with/without table for each algorithm (cost, risk, days, unfilled at the news)

Default profiles (peak multiple / half-life / jump in daily-vol units) are round, assumed numbers, e.g. earnings 5× / 42 min / 2.5σ. Run an event study to replace them with measured ones.

## WRDS TAQ: measured spread, depth and price impact (optional)

If you have WRDS access to Daily TAQ (`taqmsec`), the tool can replace the generic impact constants with values measured for each stock.

**What it measures**, per 5-minute interval, aggregated to 30-minute buckets, following Holden & Jacobsen (2014):
- quoted spread and NBBO depth (time-weighted)
- effective spread, realized spread and price impact at 5 minutes (each trade matched to the prior NBBO; direction from Lee-Ready)
- signed volume and **Kyle's lambda**: the midpoint move per unit of net signed volume, pooled over all 30-minute intervals
- trade size, odd-lot share, and volume by exchange (all venues, including FINRA off-exchange)

**How the model uses it** (toggle: "Use WRDS TAQ calibration"):

| Almgren-Chriss input | Source |
|---|---|
| ε (half spread) | half the volume-weighted effective spread |
| intraday spread profile | effective spread by 30-minute bucket |
| η and γ (temporary and permanent impact) | generic Almgren et al. (2005) values, both multiplied by one factor, Y ÷ 1, capped at 0.25×–4×. Y is the square-root-law coefficient fitted to 30-minute midpoint moves on net signed volume: move = Y·σ·√(net flow / ADV). Used only if positive with t ≥ 2 |

Kyle's lambda is still shown, but it isn't fed into the model directly. The 30-minute price response is total impact (temporary and permanent together), and a straight line fitted to small 30-minute flows overstates the impact of larger orders, because real impact grows roughly with the square root of size. Fitting the square-root law and scaling both impact terms by one factor avoids double counting. Treat Y as approximate: Lee-Ready-signed flow includes everyone's trading, and prices and order flow move at the same time.

The "Market microstructure · WRDS TAQ" card shows each generic value, the value used, and where it came from.

### Extracting data

```bash
source .venv/bin/activate
pip install -r requirements-wrds.txt          # once
# put WRDS_USERNAME=yourname in .env
python -m wrds_tools.extract_taq --tickers AAPL --days 5 --dry-run   # checks tables and column names only
python -m wrds_tools.extract_taq --tickers AAPL MSFT NVDA --days 60
```

- Approve the **Duo push** on your phone. You get one per run. The first run offers to save your password to `~/.pgpass`.
- For each ticker and day it downloads only that stock's regular-session trades and NBBO, computes the measures in memory, and writes about **15–20 KB** to `data/wrds/<TICKER>/`. Raw TAQ is never saved.
- Re-running skips completed days, so an interrupted run can just be restarted. Failures are listed in `data/wrds/errors.log`.
- A liquid large cap takes roughly 10–60 s per day, mostly download time. A mid-cap is much faster. For long histories, run the same command on WRDS Cloud (`ssh you@wrds-cloud.wharton.upenn.edu`), which needs no Duo push for the database, then copy `data/wrds/` back.
- Column names are read from WRDS at runtime. If WRDS renames a column, the script stops and lists the columns it found.
- **Quote sizes:** TAQ NBBO sizes are in round lots. They are multiplied by 100 unless the column name says "shares" (override with `--size-unit`). Since the SEC's round-lot changes, high-priced stocks can have round lots smaller than 100, so NBBO depth for those names may be overstated. Spreads and impact are unaffected.
- TAQ on WRDS can lag by weeks. Alpaca still supplies the most recent data.

**License:** WRDS data is for academic, non-commercial use. `data/` is in `.gitignore`. Don't commit or publish the extracts. The code and the method are fine to share.

## Project layout

```
backend/
  models.py       Almgren-Chriss engine, Monte Carlo algo simulator, recommendation
  real_data.py    Alpaca (daily/minute bars, quotes) + FINRA ATS loader, calibration, replay grid
  news.py         Alpaca news + SEC EDGAR events, volume / price surprise around each event
  event_study.py  pooled event study: average reaction paths by news type
  events.py       event spec for event-aware execution (timing, volume/jump profile)
  portfolio.py    portfolio liquidation: capped schedule, multi-asset Almgren-Chriss, risk
  market_data.py  yfinance fallback: price, ADV, volatility, spread (bid/ask, Corwin-Schultz or heuristic)
  main.py         FastAPI app: POST /api/analyze, GET /api/market/{ticker}, serves frontend
frontend/
  index.html, styles.css, app.js   single-page UI (Chart.js bundled in vendor/)
tests/test_models.py               engine sanity tests (pytest)
tests/test_real_data.py            Alpaca/FINRA pipeline against mocked API responses
tests/test_portfolio.py            portfolio parsing, schedule arithmetic, hedging, API
tests/test_events.py              event-aware execution (timing, profiles, numeric AC, API)
tests/test_event_study.py          event study on synthetic stocks with planted reaction shapes
tests/test_news.py                 news pipeline with a planted volume/price shock
tests/test_wrds.py                 WRDS pipeline against a fake WRDS connection with synthetic TAQ
wrds_tools/extract_taq.py          WRDS TAQ extractor (CLI)
wrds_tools/taq_metrics.py          spread / impact / depth / lambda computation
backend/wrds_store.py              summarises extracts into model calibration
.env.example                       template for your API keys
```

## The model

**Notation:** X = shares, S = price, V = ADV, σ = daily volatility, s = spread.

| Component | Formula | Calibration |
|---|---|---|
| Fixed cost ε | half spread | live bid/ask, or Corwin-Schultz high-low estimate |
| Temporary impact | ε + η·(child order / market volume in bucket) | η linearised from Almgren et al. (2005): 0.142·σ·POV^0.6 at your target POV |
| Permanent impact | γ·(shares traded / V) | γ = 0.314·σ (Almgren et al. 2005) |
| Risk | σ²S²·Σ τ_k x_k² | volume time: variance proportional to the intraday volume curve |

**AC optimal trajectory:** `x(t) = X·sinh(κ(T−t))/sinh(κT)`, with κ² = λσ²/η.
Urgency sets κT: Low = 0.3 (≈ VWAP), Medium = 1.2, High = 3.0.

**Simulation:** 2,000 paths, 13 × 30-minute buckets per day, U-shaped intraday volume curve. Daily volume shocks have a lognormal sd of 30% and bucket shocks 35%. Every algorithm sees the same price and volume paths.

| Algo | Simulated behaviour |
|---|---|
| TWAP | equal shares per 30-min bucket over the horizon |
| VWAP | shares ∝ historical volume curve (fixed in advance) |
| %POV | trades target % of *actual* volume; finish time is random |
| Liquidity Seeking | dark/hidden fills at mid with adverse selection; speeds up on volume spikes and favourable prices; +25% permanent impact for signalling |
| AC Optimal | the Almgren-Chriss schedule at your urgency |

Expected cost uses only the impact and spread components, because the market random walk has zero mean for any non-anticipating strategy. Risk comes from the full simulated P&L.

## Tuning

Edit the defaults in `backend/models.py`:
- impact coefficients: `Impact.calibrate(eta_coef=0.142, gamma_coef=0.314)`
- simulation and dark-pool assumptions: `SimConfig`
- urgency mapping: `URGENCY_KAPPA_T`
- intraday volume curve: `INTRADAY_PROFILE`

## Limitations

These are pre-trade model estimates. They are not broker TCA or investment advice. They exclude commissions, fees, news and alpha decay. The default intraday profile is for US equities.

## References

- Almgren & Chriss (2000), *Optimal Execution of Portfolio Transactions*
- Almgren, Thum, Hauptmann & Li (2005), *Direct Estimation of Equity Market Impact*
- Corwin & Schultz (2012), *A Simple Way to Estimate Bid-Ask Spreads from Daily High and Low Prices*

## Deploying (Render, free)

The hosted copy uses the same WRDS calibrations as your Mac, but **not** the raw TAQ extracts:
only a small summary file (per-ticker spread/depth profiles by 30-minute bucket, the
square-root impact fit, Kyle's lambda and venue shares) goes to the server, as a Render
*Secret File*, never through git.

1. On your Mac: `python -m wrds_tools.export_summary`  →  `data/wrds_summary.json` (gitignored).
2. Push the repo to GitHub. On render.com: **New → Blueprint** → pick the repo (reads `render.yaml`).
3. In the service's **Environment** tab, fill in the secrets (`APP_PASSWORD`, Alpaca, FINRA,
   `SEC_USER_AGENT`) and under **Secret Files** add `wrds_summary.json` with the contents of
   your local file. The app finds it at `/etc/secrets/wrds_summary.json`.
4. Open the URL and log in with user `admin` and your `APP_PASSWORD`.

Free instances sleep after 15 idle minutes and take about a minute to wake: open the page a
few minutes before presenting. After re-running the WRDS extractor, re-export and re-upload
the summary file.
