import numpy as np, pandas as pd
def synth_day(seed=0, spread=0.02, n_q=40000, n_t=20000, lam=2e-7, start=100.0):
    """Synthetic stock-day: random-walk efficient price with permanent impact of signed trades."""
    rng = np.random.default_rng(seed)
    tq = np.sort(rng.uniform(9*3600+25*60, 16*3600+6*60, n_q))
    tt = np.sort(rng.uniform(9*3600+30*60, 16*3600, n_t))
    side = rng.choice([-1, 1], n_t)
    size = rng.choice([50, 100, 200, 300, 500, 1000], n_t, p=[.25,.3,.2,.1,.1,.05])
    # efficient price path: noise + impact
    allt = np.concatenate([tq, tt]); kind = np.r_[np.zeros(n_q), np.ones(n_t)]
    order = np.argsort(allt, kind="stable"); allt = allt[order]; kind = kind[order]
    eff = np.empty(len(allt)); p = start; ti = 0
    tr_side = side; tr_size = size
    for i in range(len(allt)):
        p *= np.exp(rng.normal(0, 0.00003))
        if kind[i] == 1:
            p *= np.exp(lam * tr_side[ti] * tr_size[ti]); ti += 1
        eff[i] = p
    qmask = kind == 0
    bid = np.round(eff[qmask] - spread/2, 2); ask = np.round(eff[qmask] + spread/2, 2)
    ask = np.maximum(ask, bid + 0.01)
    nbbo = pd.DataFrame({"t": allt[qmask], "bid": bid, "ask": ask,
                         "bidsz": rng.integers(1, 20, n_q)*100.0, "asksz": rng.integers(1, 20, n_q)*100.0})
    # trades execute at the prevailing quote
    qi = np.searchsorted(allt[qmask], tt, side="right") - 1
    qi = np.clip(qi, 0, n_q-1)
    price = np.where(side > 0, ask[qi], bid[qi])
    cond = np.array([""]*n_t, dtype=object); cond[0] = "O"; cond[-1] = "6"
    ex = rng.choice(list("NQPZKVD"), n_t, p=[.12,.15,.1,.1,.08,.05,.4])
    trades = pd.DataFrame({"t": tt, "price": price, "size": size.astype(float), "ex": ex, "cond": cond})
    return trades, nbbo, side
