# -*- coding: utf-8 -*-
"""统计地震学基线：完备震级 Mc、b 值、G-R 拟合、M-T 序列。"""
import math

import numpy as np

LOG10E = math.log10(math.e)


def mags_of(events):
    return np.array([e["mag"] for e in events], dtype=float)


def mc_maxc(mags, bin_w=0.05, correction=0.05):
    """最大曲率法（MAXC）估计完备震级 Mc。"""
    if len(mags) == 0:
        return None
    lo, hi = float(np.min(mags)), float(np.max(mags))
    if hi <= lo:
        return round(lo, 2)
    edges = np.arange(lo, hi + bin_w, bin_w)
    counts, edges = np.histogram(mags, bins=edges)
    centers = edges[:-1] + bin_w / 2.0
    peak = centers[int(np.argmax(counts))]
    return round(float(peak) + correction, 2)


def b_value(mags, mc, dmag=0.05, min_n=20):
    """Aki–Utsu 极大似然估计 b 值。"""
    m = mags[mags >= mc]
    if len(m) < min_n:
        return None
    mean = float(np.mean(m))
    denom = mean - (mc - dmag / 2.0)
    if denom <= 1e-6:
        return None
    return float(LOG10E / denom)


def gr_fit(mags, mc, bin_w=0.1):
    """G-R 累积频度拟合 lgN = a - bM（最小二乘）。"""
    m = mags[mags >= mc]
    if len(m) < 10:
        return None
    top = float(np.max(m)) + bin_w
    edges = np.arange(mc, top, bin_w)
    if len(edges) < 3:
        return None
    counts, edges = np.histogram(m, bins=edges)
    cum = np.cumsum(counts[::-1])[::-1]
    centers = edges[:-1] + bin_w / 2.0
    ok = cum > 0
    x, y = centers[ok], np.log10(cum[ok])
    A = np.vstack([np.ones_like(x), x]).T
    coef, *_ = np.linalg.lstsq(A, y, rcond=None)
    a_ls, b_ls = float(coef[0]), float(-coef[1])
    yhat = A @ coef
    ss_res = float(np.sum((y - yhat) ** 2))
    ss_tot = float(np.sum((y - y.mean()) ** 2))
    r2 = 1.0 - ss_res / ss_tot if ss_tot > 0 else 0.0
    return {
        "a": round(a_ls, 3), "b": round(b_ls, 3), "r2": round(r2, 4),
        "mc": float(mc),
        "points": [{"m": round(float(ci), 2), "n": int(ci_n)}
                   for ci, ci_n in zip(centers, cum)],
    }


def mt_series(events, max_points=2000):
    """M-T 序列 [[time, mag, depth]]，点数过多时做等间隔抽稀。"""
    if not events:
        return []
    pts = [[e["time_utc"], float(e["mag"]), float(e["depth_km"])] for e in events]
    if len(pts) <= max_points:
        return pts
    idx = np.linspace(0, len(pts) - 1, max_points).astype(int)
    return [pts[i] for i in np.unique(idx)]


def energy_joules(mag):
    """Gutenberg-Richter 能量—震级关系 log10E = 1.5M + 11.8（尔格→焦耳）。"""
    return float(10 ** (1.5 * float(mag) + 11.8) * 1e-7)


def summary(events):
    if not events:
        return {"count": 0}
    mags = mags_of(events)
    mc = mc_maxc(mags)
    b = b_value(mags, mc) if mc is not None else None
    gr = gr_fit(mags, mc) if mc is not None else None
    times = [e["time_utc"] for e in events]
    last = times[-1]
    from datetime import datetime, timezone

    def _dt(s):
        return datetime.strptime(s, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)

    t_last = _dt(last)
    t_first = _dt(times[0])

    def _rate(days):
        from datetime import timedelta
        edge = t_last - timedelta(days=days)
        n = sum(1 for e in events if _dt(e["time_utc"]) >= edge)
        return round(n / float(days), 3)

    counties = {}
    for e in events:
        counties[e["place"]] = counties.get(e["place"], 0) + 1
    top = sorted(counties.items(), key=lambda kv: -kv[1])[:5]

    return {
        "count": len(events),
        "mc": mc,
        "b_value": round(b, 3) if b else None,
        "a_value": gr["a"] if gr else None,
        "gr_r2": gr["r2"] if gr else None,
        "gr_b": gr["b"] if gr else None,
        "max_mag": round(float(mags.max()), 2),
        "first_event": times[0],
        "last_event": last,
        "span_days": (t_last - t_first).days,
        "rate_7d": _rate(7),
        "rate_30d": _rate(30),
        "aftershock_count": sum(1 for e in events if e.get("is_aftershock")),
        "top_counties": [{"place": k, "count": v} for k, v in top],
        "max_energy_j": round(energy_joules(mags.max()), 1),
    }
