"""
Execution cost engine.

1. Almgren-Chriss (2000) optimal execution: closed-form trajectory, expected
   cost E[x], variance V[x] and the efficient frontier, computed in
   *volume time* (each 30-minute bucket's length = its share of daily volume).
2. A Monte Carlo simulator that runs TWAP, VWAP, %POV, Liquidity-Seeking and
   the AC-optimal schedule through the same impact model with stochastic
   prices and stochastic volume, so the algorithms are compared like-for-like.

Impact calibration follows Almgren, Thum, Hauptmann & Li (2005),
"Direct Estimation of Equity Market Impact":
    temporary impact  ~ 0.142 * sigma * (participation)^0.6
    permanent impact  ~ 0.314 * sigma * (X / ADV)
The temporary term is linearised at a reference participation rate so that it
fits the linear Almgren-Chriss framework.

All prices are expressed as fractions of the arrival price S0 internally;
dollar figures are produced at the end.
"""
from __future__ import annotations

import math
from dataclasses import dataclass, field, asdict

import numpy as np

BUCKETS_PER_DAY = 13  # 30-minute buckets, 9:30-16:00 US session

# Typical U-shaped US equity intraday volume profile (30-min buckets).
_RAW_PROFILE = np.array(
    [0.118, 0.084, 0.070, 0.062, 0.057, 0.054, 0.053,
     0.055, 0.059, 0.065, 0.074, 0.093, 0.156]
)
INTRADAY_PROFILE = _RAW_PROFILE / _RAW_PROFILE.sum()

URGENCY_KAPPA_T = {"low": 0.3, "medium": 1.2, "high": 3.0}


# ---------------------------------------------------------------------------
# Inputs
# ---------------------------------------------------------------------------
@dataclass
class Market:
    price: float          # arrival price S0 ($)
    adv: float            # average daily volume (shares)
    daily_vol: float      # daily return volatility (fraction, e.g. 0.02)
    spread_bps: float     # quoted bid-ask spread (bps)


@dataclass
class Impact:
    eps: float    # fixed cost per share = half spread (fraction of S0)
    eta: float    # temporary impact per unit participation (fraction of S0)
    gamma: float  # permanent impact per unit of ADV traded (fraction of S0)
    p_ref: float  # participation at which eta was linearised

    @classmethod
    def calibrate(cls, mkt: Market, p_ref: float = 0.10,
                  eta_coef: float = 0.142, gamma_coef: float = 0.314) -> "Impact":
        s = mkt.daily_vol
        temp_at_ref = eta_coef * s * p_ref ** 0.6
        return cls(
            eps=mkt.spread_bps / 2 / 1e4,
            eta=temp_at_ref / p_ref,
            gamma=gamma_coef * s,
            p_ref=p_ref,
        )


# ---------------------------------------------------------------------------
# Almgren-Chriss closed form (volume time)
# ---------------------------------------------------------------------------
@dataclass
class Calibration:
    """Market microstructure inputs. Defaults are generic US-equity assumptions;
    real_data.calibrate() replaces them with stock-specific measurements."""
    profile: np.ndarray = field(default_factory=lambda: INTRADAY_PROFILE.copy())
    spread_rel: np.ndarray = field(default_factory=lambda: np.ones(BUCKETS_PER_DAY))
    daily_volume_noise: float = 0.30
    bucket_volume_noise: float = 0.35
    dark_share: float = 0.10
    source: dict = field(default_factory=dict)   # which fields are measured vs default
    event: object = None                         # events.EventSpec, or None


_CAL = Calibration()


def bucket_weights(n_buckets: int, profile: np.ndarray | None = None) -> np.ndarray:
    """Expected share of daily volume in each bucket (= bucket length in volume-days)."""
    prof = INTRADAY_PROFILE if profile is None else profile
    reps = math.ceil(n_buckets / BUCKETS_PER_DAY)
    return np.tile(prof, reps)[:n_buckets]


def ac_trajectory(X: float, T: float, kappa: float, n_buckets: int,
                  profile: np.ndarray | None = None) -> np.ndarray:
    """Remaining holdings x_k at bucket boundaries (length n_buckets + 1)."""
    tau = bucket_weights(n_buckets, profile)
    tau = tau * (T / tau.sum())
    t = np.concatenate([[0.0], np.cumsum(tau)])
    if kappa * T < 1e-6:
        x = X * (1 - t / T)
    else:
        x = X * np.sinh(kappa * (T - t)) / np.sinh(kappa * T)
    x[-1] = 0.0
    return x


def ac_cost(x: np.ndarray, tau: np.ndarray, mkt: Market, imp: Impact) -> dict:
    """Almgren-Chriss expected shortfall and variance for a trajectory x."""
    X = x[0]
    n = -np.diff(x)                         # shares traded per bucket
    S, V, sig = mkt.price, mkt.adv, mkt.daily_vol
    perm = 0.5 * imp.gamma * S / V * X ** 2  # 1/2 gamma X^2
    spread = imp.eps * S * X                 # eps |X|
    temp = imp.eta * S / V * np.sum(n ** 2 / tau)   # eta/tau * sum n_k^2
    var = (sig * S) ** 2 * np.sum(tau * x[1:] ** 2)
    total = perm + spread + temp
    notional = X * S
    return {
        "expected_cost": total,
        "expected_cost_bps": total / notional * 1e4,
        "permanent": perm, "temporary": temp, "spread": spread,
        "std": math.sqrt(var),
        "std_bps": math.sqrt(var) / notional * 1e4,
    }


def ac_trajectory_numeric(X: float, tau: np.ndarray, eta_dollar: float, lam: float,
                          sig_dollar: float, jump_var: float = 0.0, jump_bucket: int | None = None) -> np.ndarray:
    """Discrete Almgren-Chriss optimum for arbitrary bucket lengths tau_k (volume time) and an
    optional price jump at the start of bucket `jump_bucket` (variance `jump_var` in $^2 per share^2).

    minimise  sum_k eta/tau_k (x_k - x_{k+1})^2 + lam * [ sum_k sig^2 tau_k x_{k+1}^2 + jump_var x_jb^2 ]
    with x_0 = X, x_K = 0.  First-order conditions give a tridiagonal linear system.
    """
    K = len(tau)
    if K == 1:
        return np.array([X, 0.0])
    a = eta_dollar / np.maximum(tau, 1e-12)                       # k = 0..K-1
    b = np.zeros(K + 1)
    b[1:K] = lam * sig_dollar ** 2 * tau[:K - 1]                  # exposure of x_k to bucket k-1's move
    if jump_bucket is not None and 1 <= jump_bucket <= K - 1:
        b[jump_bucket] += lam * jump_var
    n = K - 1
    A = np.zeros((n, n)); rhs = np.zeros(n)
    for i in range(n):
        k = i + 1
        A[i, i] = a[k - 1] + a[k] + b[k]
        if i > 0:
            A[i, i - 1] = -a[k - 1]
        else:
            rhs[i] += a[k - 1] * X
        if i < n - 1:
            A[i, i + 1] = -a[k]
    x_int = np.linalg.solve(A, rhs)
    x = np.concatenate([[X], x_int, [0.0]])
    return np.clip(x, 0.0, X)


def ac_cost_event(x: np.ndarray, tau: np.ndarray, mkt: "Market", imp: "Impact",
                  jump_frac_sd: float = 0.0, jump_bucket: int | None = None) -> dict:
    """ac_cost plus the jump's contribution to variance."""
    c = ac_cost(x, tau, mkt, imp)
    if jump_bucket is not None and 0 < jump_bucket < len(x) and jump_frac_sd > 0:
        extra = (jump_frac_sd * mkt.price * x[jump_bucket]) ** 2
        var = c["std"] ** 2 + extra
        notional = x[0] * mkt.price
        c["std"] = math.sqrt(var)
        c["std_bps"] = c["std"] / notional * 1e4
        c["jump_std_bps"] = math.sqrt(extra) / notional * 1e4
    return c


def kappa_from_urgency(urgency: str, T: float) -> float:
    return URGENCY_KAPPA_T.get(urgency, 1.5) / max(T, 1e-9)


def risk_aversion_lambda(kappa: float, mkt: Market, imp: Impact) -> float:
    """lambda (1/$) implied by kappa: kappa^2 = lambda sigma^2 / eta."""
    eta_dollar = imp.eta * mkt.price / mkt.adv
    return kappa ** 2 * eta_dollar / (mkt.daily_vol * mkt.price) ** 2


def efficient_frontier(X, T, n_buckets, mkt, imp, points=25, profile=None):
    tau = bucket_weights(n_buckets, profile)
    tau = tau * (T / tau.sum())
    out = []
    for kT in np.concatenate([[0.0], np.geomspace(0.05, 12, points - 1)]):
        x = ac_trajectory(X, T, kT / T, n_buckets, profile)
        c = ac_cost(x, tau, mkt, imp)
        out.append({"kappaT": float(kT), "cost_bps": c["expected_cost_bps"],
                    "std_bps": c["std_bps"]})
    return out


# ---------------------------------------------------------------------------
# Monte Carlo simulation of execution algorithms
# ---------------------------------------------------------------------------
@dataclass
class SimConfig:
    n_paths: int = 2000
    max_pov: float = 0.30              # hard cap on participation of any algo
    dark_fill_prob: float = 0.55       # chance resting dark liquidity is actually accessible
    dark_capture: float = 0.5          # share of a stock's ATS volume an algo can realistically access
    adverse_selection: float = 0.5     # dark-fill cost as fraction of half spread
    dark_vol_penalty: float = 0.02     # extra dark-fill adverse selection, x bucket sigma
    ls_leakage: float = 1.25           # permanent-impact multiplier for opportunistic algo (signalling)
    seed: int = 7


def _lognormal(rng, sd, size):
    return np.exp(sd * rng.standard_normal(size) - 0.5 * sd ** 2)


def monte_carlo_paths(K_max: int, mkt: Market, cal: Calibration, n_paths: int, seed: int) -> dict:
    """Simulated market: lognormal daily & bucket volume shocks, Gaussian returns
    with variance proportional to expected volume."""
    rng = np.random.default_rng(seed)
    w = bucket_weights(K_max, cal.profile)
    n_days = math.ceil(K_max / BUCKETS_PER_DAY)
    day_shock = _lognormal(rng, cal.daily_volume_noise, (n_days, n_paths))
    bucket_shock = _lognormal(rng, cal.bucket_volume_noise, (K_max, n_paths))
    vol_act = mkt.adv * w[:, None] * np.repeat(day_shock, BUCKETS_PER_DAY, axis=0)[:K_max] * bucket_shock
    ret = mkt.daily_vol * np.sqrt(w)[:, None] * rng.standard_normal((K_max, n_paths))
    # price level at the START of each bucket, relative to arrival (exclusive cumsum)
    base = np.vstack([np.zeros((1, n_paths)), np.cumsum(ret, axis=0)[:-1]])
    return {"vol_act": vol_act, "base": base, "labels": None}


def replay_paths(grid: dict, K: int, adv_now: float) -> dict | None:
    """Real market paths from history: every complete session is a possible start day.
    Volumes are the actual bucket volumes, rescaled so the stock's volume level matches
    today's ADV (keeps the intraday shape and day-to-day swings, removes level drift);
    prices are actual bucket VWAPs relative to that day's opening print (arrival)."""
    vol, vwap, opn, dates = grid["vol"], grid["vwap"], grid["open"], grid["dates"]
    D = len(dates)
    need_days = math.ceil(K / BUCKETS_PER_DAY)
    extra_days = max(1, need_days)           # room for POV / LS to overrun
    days_per_path = need_days + extra_days
    if D - days_per_path + 1 < 5:            # shrink overrun room before giving up
        days_per_path = max(need_days, D - 4)
    n_paths = D - days_per_path + 1
    if n_paths < 3 or days_per_path < need_days:
        return None
    K_max = days_per_path * BUCKETS_PER_DAY
    level = adv_now / max(vol.sum(axis=1).mean(), 1.0)
    V = np.zeros((K_max, n_paths))
    B = np.zeros((K_max, n_paths))
    for j in range(n_paths):
        v = vol[j:j + days_per_path].reshape(-1) * level
        px = vwap[j:j + days_per_path].reshape(-1)
        V[:, j] = v
        B[:, j] = px / opn[j] - 1.0
    return {"vol_act": V, "base": B, "labels": dates[:n_paths], "K_max": K_max}


ALGOS = ["TWAP", "VWAP", "POV", "LIQUIDITY_SEEKING", "AC_OPTIMAL"]


ALGO_INFO = {
    "TWAP": {
        "name": "TWAP",
        "how": "Slices the order into equal child orders per unit of clock time "
               "(here every 30 minutes) across the horizon, ignoring volume.",
        "best_for": "Illiquid names or thin, erratic volume where a volume "
                    "forecast is unreliable; simple, predictable footprint.",
        "weakness": "Over-trades the quiet midday and under-trades the open/close, "
                    "so participation spikes when liquidity is lowest.",
    },
    "VWAP": {
        "name": "VWAP",
        "how": "Trades in proportion to the historical intraday volume curve "
               "(heavier at the open and close) so fills track the day's VWAP.",
        "best_for": "Orders up to ~10-15% of ADV with a VWAP benchmark and no "
                    "strong alpha; the standard low-impact default.",
        "weakness": "Schedule is fixed in advance - if real volume deviates "
                    "from the curve participation drifts; timing risk over long horizons.",
    },
    "POV": {
        "name": "%POV (Participation)",
        "how": "Trades a fixed percentage of the volume that actually prints, "
               "so it speeds up when the market is busy and slows when it is quiet.",
        "best_for": "Large orders (multi-day) where you want to cap your footprint "
                    "at a set % of the tape regardless of volume surprises.",
        "weakness": "Completion time is uncertain - on low-volume days the order "
                    "runs longer and carries more price risk.",
    },
    "LIQUIDITY_SEEKING": {
        "name": "Liquidity Seeking",
        "how": "Opportunistic: sweeps dark pools / hidden liquidity at mid, "
               "steps up when volume spikes or price moves in your favour, and "
               "backs off when it moves against you.",
        "best_for": "Urgent orders, wide-spread or block-sized trades where "
                    "capturing hidden liquidity beats a passive schedule.",
        "weakness": "Less predictable; adverse selection in dark fills and can "
                    "signal intent if it chases liquidity aggressively.",
    },
    "AC_OPTIMAL": {
        "name": "Almgren-Chriss Optimal (IS)",
        "how": "Implementation-shortfall schedule from the Almgren-Chriss model: "
               "front-loads trading to trade off impact cost against price risk "
               "at your chosen urgency.",
        "best_for": "Arrival-price / implementation-shortfall benchmarks where "
                    "you care about cost and risk together.",
        "weakness": "Higher early participation and impact; relies on the "
                    "impact/volatility calibration.",
    },
}


def simulate_algos(X: float, side: int, T: float, target_pov: float,
                   urgency: str, mkt: Market, imp: Impact,
                   cfg: SimConfig | None = None, cal: Calibration | None = None,
                   paths: dict | None = None, ac_x: np.ndarray | None = None) -> dict:
    """Run every algorithm through the same market paths.

    paths=None  -> Monte Carlo paths from the calibration.
    paths=dict  -> externally supplied paths (historical replay) with keys
                   vol_act (K_max x N) and base (K_max x N, price vs arrival).
    """
    cfg = cfg or SimConfig()
    cal = cal or _CAL
    K = max(1, math.ceil(T * BUCKETS_PER_DAY - 1e-9))
    if paths is None:
        K_max = max(K * 3, K + 2 * BUCKETS_PER_DAY)
        paths = monte_carlo_paths(K_max, mkt, cal, cfg.n_paths, cfg.seed)
    vol_act, base = paths["vol_act"], paths["base"]
    K_max, N = vol_act.shape
    K = min(K, K_max)
    rng = np.random.default_rng(cfg.seed + 1)
    w = bucket_weights(K_max, cal.profile)
    S0, V, sig = mkt.price, mkt.adv, mkt.daily_vol
    eps_k = imp.eps * np.tile(cal.spread_rel, math.ceil(K_max / BUCKETS_PER_DAY))[:K_max]

    # ---- news event overlay: more volume (and so more variance), a jump, wider spreads ----
    ev = cal.event
    event_bucket = None
    if ev is not None:
        M = ev.bucket_multipliers(K_max)
        erng = np.random.default_rng(cfg.seed + 2)
        vol_act = vol_act * M[:, None]
        extra_sd = sig * np.sqrt(w * np.maximum(M - 1.0, 0.0))
        inc = extra_sd[:, None] * erng.standard_normal((K_max, N))
        base = base + np.vstack([np.zeros((1, N)), np.cumsum(inc, axis=0)[:-1]])
        jb = ev.jump_bucket()
        if jb is not None and jb < K_max:
            base = base.copy()
            base[jb:] += (ev.jump_bps_sd / 1e4) * erng.standard_normal(N)[None, :]
        eps_k = eps_k * np.clip(1 + 0.10 * (M - 1.0), 1.0, 2.0)
        event_bucket = min(int(ev.minute // 30), K_max)
    dark_avail = ((rng.random((K_max, N)) < cfg.dark_fill_prob)
                  * vol_act * cal.dark_share * cfg.dark_capture)

    sched = {}
    sched["TWAP"] = np.full(K, X / K)
    wk = w[:K]
    sched["VWAP"] = X * wk / wk.sum()
    if ac_x is not None and len(ac_x) == K + 1:
        x_ac = ac_x
    else:
        kappa = kappa_from_urgency(urgency, T)
        x_ac = ac_trajectory(X, T, kappa, K, cal.profile)
    sched["AC_OPTIMAL"] = -np.diff(x_ac)

    results = {}
    for algo in ALGOS:
        remaining = np.full(N, X, dtype=float)
        mid_perm = np.zeros(N)       # our own permanent impact, fraction of S0
        cost = np.zeros(N)           # realised shortfall (fraction of S0 x shares)
        det_cost = np.zeros(N)       # shortfall excluding the market's own move
        done_at = np.full(N, np.nan)
        rem_path = np.zeros((K_max + 1, N))
        rem_path[0] = remaining
        part_max = np.zeros(N)
        spread_paid = np.zeros(N)
        impact_paid = np.zeros(N)
        k_last = K if algo in sched else K_max
        for k in range(k_last):
            va = vol_act[k]
            mid = base[k] * side + mid_perm   # adverse move for us is positive
            dark_n = np.zeros(N)
            if algo in sched:
                lit_n = np.minimum(remaining, sched[algo][k])
            elif algo == "POV":
                lit_n = np.minimum(remaining, target_pov * va)
            else:  # LIQUIDITY_SEEKING
                surprise = va / (V * w[k])
                tilt = np.clip(1 - mid / (sig * 0.25), 0.6, 1.6)   # buy more when price is favourable
                rate = target_pov * np.clip(surprise, 0.5, 2.0) ** 0.5 * tilt * 1.15
                rate = np.minimum(rate, cfg.max_pov)
                dark_n = np.minimum(remaining, dark_avail[k])
                lit_n = np.minimum(remaining - dark_n, rate * va)
            if k == k_last - 1:  # clean-up: finish whatever is left
                lit_n = remaining - dark_n
            n = lit_n + dark_n
            part = lit_n / np.maximum(va, 1.0)
            temp = eps_k[k] + imp.eta * part
            dark_cost = eps_k[k] * cfg.adverse_selection + cfg.dark_vol_penalty * sig * math.sqrt(w[k])
            cost += mid * n + lit_n * temp + dark_n * dark_cost
            det_cost += mid_perm * n + lit_n * temp + dark_n * dark_cost
            spread_paid += lit_n * eps_k[k] + dark_n * dark_cost
            impact_paid += lit_n * imp.eta * part
            part_max = np.maximum(part_max, np.where(n > 0, n / np.maximum(va, 1.0), 0))
            remaining = remaining - n
            g = imp.gamma * (cfg.ls_leakage if algo == "LIQUIDITY_SEEKING" else 1.0)
            mid_perm = mid_perm + g * n / V
            newly = np.isnan(done_at) & (remaining <= X * 1e-9)
            done_at[newly] = k + 1
            rem_path[k + 1] = remaining
            if np.all(remaining <= X * 1e-9) and k >= K - 1:
                break

        done_at[np.isnan(done_at)] = k_last
        notional = X * S0
        cost_bps = cost / X * 1e4
        cost_usd = cost * S0
        exp_bps = det_cost / X * 1e4
        perm_bps = (det_cost - spread_paid - impact_paid) / X * 1e4
        days = done_at / BUCKETS_PER_DAY
        total_vol_during = np.array([vol_act[: int(d), i].sum() for i, d in enumerate(done_at)])
        avg_pov = X / np.maximum(total_vol_during, 1.0)
        mean_rem = rem_path.mean(axis=1)
        last = int(np.max(done_at))
        hist = np.histogram(cost_bps, bins=min(30, max(5, N // 3)))
        r = {
            **ALGO_INFO[algo],
            "key": algo,
            "n_paths": int(N),
            # expected cost = spread + impact (market's own move has zero mean)
            "mean_cost_bps": float(exp_bps.mean()),
            "mean_cost_usd": float(exp_bps.mean() / 1e4 * notional),
            # realised = including the market move along each path
            "realized_mean_bps": float(cost_bps.mean()),
            "std_cost_bps": float(cost_bps.std()),
            "p5_cost_bps": float(np.percentile(cost_bps, 5)),
            "p95_cost_bps": float(np.percentile(cost_bps, 95)),
            "std_cost_usd": float(cost_usd.std()),
            "spread_bps": float((spread_paid / X * 1e4).mean()),
            "temp_impact_bps": float((impact_paid / X * 1e4).mean()),
            "perm_impact_bps": float(perm_bps.mean()),
            "days_mean": float(days.mean()),
            "days_p95": float(np.percentile(days, 95)),
            "avg_pov": float(avg_pov.mean()),
            "max_pov": float(np.percentile(part_max, 95)),
            "trajectory": {
                "days": (np.arange(last + 1) / BUCKETS_PER_DAY).round(4).tolist(),
                "remaining_pct": (mean_rem[: last + 1] / X * 100).round(3).tolist(),
            },
            "histogram": hist[0].tolist(),
            "hist_edges": hist[1].round(3).tolist(),
        }
        if event_bucket is not None:
            r["pct_remaining_at_event"] = float(rem_path[min(event_bucket, K_max)].mean() / X * 100)
        if paths.get("labels") is not None:
            r["per_day"] = [{"start": lab, "cost_bps": float(c), "impact_bps": float(e), "days": float(dd)}
                            for lab, c, e, dd in zip(paths["labels"], cost_bps, exp_bps, days)]
        results[algo] = r
    return results


# ---------------------------------------------------------------------------
# Recommendation
# ---------------------------------------------------------------------------
def recommend(results: dict, pct_adv: float, spread_bps: float, urgency: str,
              lam: float, notional: float) -> dict:
    """Rank algorithms by the Almgren-Chriss objective  E[cost] + lambda * Var[cost]
    using the same risk aversion lambda that defines the AC-optimal trajectory."""
    scores = {}
    for k, r in results.items():
        e = r["mean_cost_usd"]
        v = r["std_cost_usd"] ** 2
        scores[k] = (e + lam * v) / notional * 1e4   # in bps
    ranked = sorted(scores, key=scores.get)
    best = ranked[0]

    reasons = []
    if pct_adv < 1:
        reasons.append(f"The order is only {pct_adv:.2f}% of ADV, so market impact is "
                       "small and spread/timing risk dominate - finishing quickly is cheap.")
    elif pct_adv < 10:
        reasons.append(f"At {pct_adv:.1f}% of ADV the order is medium-sized: a volume-"
                       "following schedule keeps impact low within about a day.")
    elif pct_adv < 30:
        reasons.append(f"At {pct_adv:.1f}% of ADV the order is large - impact is the "
                       "main cost, so participation should be capped and spread over time.")
    else:
        reasons.append(f"At {pct_adv:.0f}% of ADV this is a block-sized order needing "
                       "several days; consider a block / risk-transfer quote alongside the algo.")
    if spread_bps > 15:
        reasons.append(f"The spread is wide ({spread_bps:.1f} bps), which favours "
                       "capturing mid-point / hidden liquidity.")
    reasons.append(f"Ranking uses the Almgren-Chriss objective E[cost] + \u03bb\u00b7Var[cost] "
                   f"with \u03bb = {lam:.2e} per $ ('{urgency}' urgency).")
    r = results[best]
    reasons.append(f"{r['name']} has the best risk-adjusted cost: "
                   f"{r['mean_cost_bps']:.1f} bps expected, \u00b1{r['std_cost_bps']:.1f} bps (1\u03c3), "
                   f"~{r['days_mean']:.2f} trading days.")
    cheapest = min(results, key=lambda k: results[k]["mean_cost_bps"])
    if cheapest != best:
        c = results[cheapest]
        reasons.append(f"If you only care about expected cost (no risk penalty), "
                       f"{c['name']} is cheapest at {c['mean_cost_bps']:.1f} bps but carries "
                       f"\u00b1{c['std_cost_bps']:.1f} bps of risk.")
    return {
        "best": best,
        "best_name": r["name"],
        "cheapest": cheapest,
        "ranking": [{"key": k, "name": results[k]["name"], "score_bps": scores[k]} for k in ranked],
        "lambda": lam,
        "reasons": reasons,
    }


# ---------------------------------------------------------------------------
# Top-level analysis
# ---------------------------------------------------------------------------
def analyze(quantity: float, side: str, mkt: Market, target_pov: float = 0.10,
            urgency: str = "medium", horizon_days: float | None = None,
            n_paths: int = 2000, cal: Calibration | None = None,
            replay_grid: dict | None = None, impact_override: dict | None = None) -> dict:
    cal = cal or Calibration()
    X = float(quantity)
    sgn = 1 if side.lower() == "buy" else -1
    imp = Impact.calibrate(mkt, p_ref=target_pov)
    impact_generic = asdict(imp)
    for k in ("eps", "eta", "gamma"):
        if impact_override and impact_override.get(k) is not None:
            setattr(imp, k, float(impact_override[k]))
    pct_adv = X / mkt.adv * 100
    days_at_pov = X / (target_pov * mkt.adv)
    T = horizon_days if horizon_days and horizon_days > 0 else days_at_pov
    T = max(T, 2 / BUCKETS_PER_DAY)   # at least one hour so schedules differ
    K = max(1, math.ceil(T * BUCKETS_PER_DAY - 1e-9))
    T_eff = K / BUCKETS_PER_DAY if horizon_days is None else T

    # Almgren-Chriss closed form (in volume time, using the stock's own intraday curve)
    tau = bucket_weights(K, cal.profile)
    tau = tau * (T_eff / tau.sum())
    kappa = kappa_from_urgency(urgency, T_eff)
    lam = risk_aversion_lambda(kappa, mkt, imp)
    ev = cal.event
    event_info = None
    if ev is not None:
        M = ev.bucket_multipliers(K)
        tau_e = tau * M                                   # more volume = more volume time (and variance)
        jb = ev.jump_bucket()
        jsd = ev.jump_bps_sd / 1e4
        x_ac = ac_trajectory_numeric(X, tau_e, imp.eta * mkt.price / mkt.adv, lam,
                                     mkt.daily_vol * mkt.price, (jsd * mkt.price) ** 2, jb)
        ac = ac_cost_event(x_ac, tau_e, mkt, imp, jsd, jb)
        x_plain = ac_trajectory(X, T_eff, kappa, K, cal.profile)
        eb = min(int(ev.minute // 30), K)
        event_info = {**ev.summary(), "event_bucket": int(ev.minute // 30), "jump_bucket": jb,
                      "bucket_multipliers": [round(float(m), 3) for m in ev.bucket_multipliers(max(K, 13))],
                      "ac_pct_remaining_at_event": float(x_ac[eb] / X * 100) if eb <= K else 0.0,
                      "ac_plain_pct_remaining_at_event": float(x_plain[eb] / X * 100) if eb <= K else 0.0,
                      "ac_plain_remaining_pct": (x_plain / X * 100).round(3).tolist(),
                      "in_horizon": ev.minute < K * 30}
    else:
        x_ac = ac_trajectory(X, T_eff, kappa, K, cal.profile)
        ac = ac_cost(x_ac, tau, mkt, imp)
    ac["kappa"] = kappa
    ac["lambda"] = lam
    ac["half_life_days"] = (1 / kappa) if kappa > 0 else None
    ac["trajectory"] = {
        "days": (np.concatenate([[0], np.cumsum(np.full(K, 1 / BUCKETS_PER_DAY))])).round(4).tolist(),
        "remaining_pct": (x_ac / X * 100).round(3).tolist(),
    }
    ac["frontier"] = efficient_frontier(X, T_eff, K, mkt, imp, profile=cal.profile)

    sims = simulate_algos(X, sgn, T_eff, target_pov, urgency, mkt, imp,
                          SimConfig(n_paths=n_paths), cal, ac_x=x_ac)

    replay = None
    if replay_grid is not None:
        rp = replay_paths(replay_grid, K, mkt.adv)
        if rp is not None:
            replay = simulate_algos(X, sgn, T_eff, target_pov, urgency, mkt, imp,
                                    SimConfig(), cal, paths=rp, ac_x=x_ac)

    # Rank on real history when we have enough days, otherwise on Monte Carlo
    basis = replay if (replay and next(iter(replay.values()))["n_paths"] >= 10) else sims
    rec = recommend(basis, pct_adv, mkt.spread_bps, urgency, ac["lambda"], X * mkt.price)
    rec["basis"] = "historical replay" if basis is replay else "Monte Carlo"

    days_table = [{"pov": p, "days": X / (p * mkt.adv)} for p in (0.05, 0.10, 0.15, 0.20, 0.25, 0.30)]
    sqrt_law_bps = 1.0 * mkt.daily_vol * math.sqrt(X / mkt.adv) * 1e4  # Y=1 square-root law check

    return {
        "inputs": {"quantity": X, "side": side, "target_pov": target_pov,
                   "urgency": urgency, "horizon_days": T_eff},
        "market": asdict(mkt),
        "impact_params": asdict(imp),
        "impact_generic": impact_generic,
        "calibration": {
            "profile": cal.profile.tolist(),
            "default_profile": INTRADAY_PROFILE.tolist(),
            "spread_bps_by_bucket": (cal.spread_rel * mkt.spread_bps).tolist(),
            "daily_volume_noise": cal.daily_volume_noise,
            "bucket_volume_noise": cal.bucket_volume_noise,
            "dark_share": cal.dark_share,
            "source": cal.source,
        },
        "summary": {
            "notional": X * mkt.price,
            "pct_adv": pct_adv,
            "days_at_target_pov": days_at_pov,
            "horizon_days": T_eff,
            "sqrt_law_impact_bps": sqrt_law_bps,
        },
        "almgren_chriss": ac,
        "event": event_info,
        "algorithms": sims,
        "replay": replay,
        "recommendation": rec,
        "days_table": days_table,
    }
