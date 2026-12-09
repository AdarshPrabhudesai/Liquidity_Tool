"""
Event specification for event-aware execution.

An EventSpec describes news expected (or just released) during an order:
  * when it hits, in trading minutes from the order start (the order starts at
    the 09:30 open of day 1; news before the open counts from the open)
  * how volume reacts: multiple of normal by minutes after the news, a residual
    level for the rest of that session, and a next-session multiple
  * how price reacts: a random jump at the news (standard deviation in bps)
  * whether the jump has already happened (news out before the order starts)

Volume multipliers also raise volatility, because the model's variance is
proportional to volume ("volume time"), and slightly widen spreads.

Profiles come from the pooled event study when available, otherwise from
DEFAULT_PROFILES (round, literature-style numbers, labelled as defaults).
"""
from __future__ import annotations

import math
from dataclasses import dataclass, field

import numpy as np

SESSION_MIN = 390
BUCKET_MIN = 30

# A = peak volume multiple, tau = decay (min), rest = residual multiple for the rest of the
# session, next = next-session multiple, jump = jump s.d. in units of daily volatility
DEFAULT_PROFILES = {
    "earnings":         {"A": 5.0, "tau": 60, "rest": 1.4, "next": 1.5, "jump": 2.5},
    "m&a":              {"A": 6.0, "tau": 90, "rest": 1.6, "next": 2.0, "jump": 3.0},
    "analyst":          {"A": 2.5, "tau": 20, "rest": 1.1, "next": 1.1, "jump": 0.5},
    "legal/regulatory": {"A": 2.5, "tau": 45, "rest": 1.2, "next": 1.2, "jump": 1.0},
    "management":       {"A": 2.0, "tau": 30, "rest": 1.1, "next": 1.1, "jump": 0.7},
    "product":          {"A": 1.8, "tau": 30, "rest": 1.05, "next": 1.05, "jump": 0.4},
    "filing":           {"A": 1.5, "tau": 30, "rest": 1.05, "next": 1.05, "jump": 0.3},
    "other":            {"A": 1.8, "tau": 30, "rest": 1.05, "next": 1.05, "jump": 0.4},
}
SPREAD_SENSITIVITY = 0.10      # spread x (1 + 0.10 x (volume multiple - 1)), capped at 2x


@dataclass
class EventSpec:
    type: str
    minute: float                       # trading minutes from order start (0 = at the open / already out)
    already_out: bool                   # news before the order start: no jump left, volume still elevated
    vol_offsets: np.ndarray             # minutes after news
    vol_mult: np.ndarray                # multiple of normal volume at those offsets
    rest_mult: float                    # residual multiple after the path ends, same session
    next_mult: float                    # next-session multiple
    jump_bps_sd: float
    source: str
    label: str = ""
    meta: dict = field(default_factory=dict)

    # ---------------------------------------------------------------------
    def minute_multiplier(self, total_minutes: int) -> np.ndarray:
        """Volume multiple for every trading minute from the order start."""
        m = np.ones(total_minutes)
        e = int(round(self.minute))
        day_end = (e // SESSION_MIN + 1) * SESSION_MIN
        for t in range(max(e, 0), min(day_end, total_minutes)):
            o = t - e
            if o <= self.vol_offsets[-1]:
                m[t] = float(np.interp(o, self.vol_offsets, self.vol_mult))
            else:
                m[t] = self.rest_mult
        for t in range(day_end, min(day_end + SESSION_MIN, total_minutes)):
            m[t] = self.next_mult
        return np.maximum(m, 0.2)

    def bucket_multipliers(self, n_buckets: int, minute_weights: np.ndarray | None = None) -> np.ndarray:
        """Average multiple per 30-minute bucket (volume-weighted within the bucket if
        minute weights are given)."""
        mm = self.minute_multiplier(n_buckets * BUCKET_MIN).reshape(n_buckets, BUCKET_MIN)
        if minute_weights is None:
            return mm.mean(axis=1)
        w = minute_weights.reshape(n_buckets, BUCKET_MIN)
        return (mm * w).sum(axis=1) / np.maximum(w.sum(axis=1), 1e-12)

    def jump_bucket(self) -> int | None:
        """Bucket from whose START the price already includes the jump (None if no jump left)."""
        if self.already_out or self.jump_bps_sd <= 0:
            return None
        b, r = divmod(int(round(self.minute)), BUCKET_MIN)
        return b if r < BUCKET_MIN / 2 else b + 1

    def summary(self) -> dict:
        return {"type": self.type, "minute": self.minute, "already_out": self.already_out,
                "jump_bps_sd": self.jump_bps_sd, "rest_mult": self.rest_mult, "next_mult": self.next_mult,
                "peak_mult": float(np.max(self.vol_mult)), "source": self.source, "label": self.label,
                "vol_offsets": self.vol_offsets.tolist(), "vol_mult": [round(float(x), 3) for x in self.vol_mult]}


# ---------------------------------------------------------------------------
def event_minute(day: int, hhmm: str | None) -> float:
    """Day (1-based within the order) + clock time -> trading minutes from the order start.
    Pre-market counts from that day's open; after-hours from the next day's open."""
    day = max(1, int(day))
    if not hhmm:
        return (day - 1) * SESSION_MIN
    h, m = (int(x) for x in hhmm.split(":")[:2])
    mins = h * 60 + m - 570
    if mins < 0:
        mins = 0
    elif mins >= SESSION_MIN:
        return day * SESSION_MIN
    return (day - 1) * SESSION_MIN + mins


def default_profile(etype: str, daily_vol: float) -> dict:
    p = DEFAULT_PROFILES.get(etype, DEFAULT_PROFILES["other"])
    offs = np.arange(0, 241, 5, dtype=float)
    mult = p["rest"] + (p["A"] - p["rest"]) * np.exp(-offs / p["tau"])
    return {"vol_offsets": offs, "vol_mult": mult, "rest": p["rest"], "next": p["next"],
            "jump_bps_sd": p["jump"] * daily_vol * 1e4,
            "source": f"default profile ({p['A']:g}x peak volume, {p['tau'] * math.log(2):.0f}-min half-life, "
                      f"jump s.d. {p['jump']:g}x daily vol)"}


def profile_from_study(study_type: dict, offsets: list) -> dict | None:
    """Build a profile from one entry of event_study.run()['by_type']."""
    vp = study_type.get("volume_path", {}).get("mean")
    if not vp:
        return None
    offs = np.array(offsets, dtype=float)
    vals = np.array([np.nan if v is None else v for v in vp], dtype=float)
    keep = (offs >= 0) & np.isfinite(vals)
    if keep.sum() < 3:
        return None
    o, v = offs[keep], vals[keep]
    w = study_type.get("windows", {})
    rest = (w.get("close") or {}).get("median_volume_multiple") or float(v[-1])
    nxt = (w.get("next_day") or {}).get("median_volume_multiple") or 1.0
    rest = float(np.clip(min(rest, v[-1]) if v[-1] > 0 else rest, 0.8, 3.0))
    # jump: typical 30-minute |CAR|; mean |x| = sd * sqrt(2/pi) for a normal
    abs30 = (w.get("30m") or {}).get("mean_abs_return_bps")
    jump = float(abs30) * math.sqrt(math.pi / 2) if abs30 else 0.0
    return {"vol_offsets": o, "vol_mult": v, "rest": rest, "next": float(np.clip(nxt, 0.8, 3.0)),
            "jump_bps_sd": jump,
            "source": f"event study ({study_type.get('n_events', 0)} events across "
                      f"{study_type.get('n_tickers', 0)} tickers)"}


def build(etype: str, day: int, hhmm: str | None, already_out: bool, daily_vol: float,
          study: dict | None = None) -> EventSpec:
    prof = None
    if study and study.get("by_type", {}).get(etype):
        prof = profile_from_study(study["by_type"][etype], study.get("offsets", []))
    if prof is None:
        prof = default_profile(etype, daily_vol)
    minute = 0.0 if already_out else event_minute(day, hhmm)
    label = ("already out before the order starts" if already_out
             else f"day {day} {hhmm or '09:30'}")
    return EventSpec(type=etype, minute=minute, already_out=already_out,
                     vol_offsets=np.asarray(prof["vol_offsets"], float), vol_mult=np.asarray(prof["vol_mult"], float),
                     rest_mult=float(prof["rest"]), next_mult=float(prof["next"]),
                     jump_bps_sd=0.0 if already_out else float(prof["jump_bps_sd"]),
                     source=prof["source"], label=label)
