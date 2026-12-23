# -*- coding: utf-8 -*-
"""滑动窗口特征工程：7 天窗口、1 天步长，构建 LSTM/自编码器输入。"""
import math

import numpy as np

from . import stats

F_NAMES = ["freq", "max_mag", "mean_mag", "log_energy",
           "b_value", "gap_days", "n_ge3", "std_mag"]
F_DIM = len(F_NAMES)

WIN_DAYS = 7
STEP_DAYS = 1
HORIZON_DAYS = 7          # 预测下一个 7 天窗口
MAX_GAP_DAYS = 365.0


def _secs(iso):
    return int(np.datetime64(iso.replace("Z", ""), "s").astype("int64"))


def _iso(sec):
    return str(np.datetime64(int(sec), "s"))


LOG1P_COLS = (0, 5, 6)   # freq / gap_days / n_ge3 具有长尾，建模前取 log1p


def model_transform(X):
    """建模用特征变换：对长尾列取 log1p（不改变入库的原始特征）。"""
    Xt = np.array(X, dtype=float, copy=True)
    for j in LOG1P_COLS:
        Xt[:, j] = np.log1p(np.maximum(0.0, Xt[:, j]))
    return Xt


def window_features(mags_seg, gap_days, global_b, mc=None):
    """由窗口内震级序列计算 8 维模型特征。

    口径说明（T06）：
      * ``freq``（第 0 维）是**原始事件数**，不按 Mc 截断；
      * ``b_value``（第 4 维）只用 **M ≥ mc 的完备事件**估计，样本不足时回退 ``global_b``；
        未给 ``mc`` 时退回"用窗口最小震级"的旧行为，保证旧调用可用。
      * 完备事件数由 :func:`build_windows` 单独返回（``complete_count``），不混进 freq。
    """
    n = len(mags_seg)
    if n == 0:
        return np.array([0.0, 0.0, 0.0, 0.0, global_b, min(gap_days, MAX_GAP_DAYS), 0.0, 0.0])
    mags = np.asarray(mags_seg, dtype=float)
    energy = float(np.sum(10.0 ** (1.5 * mags + 11.8)))
    b = None
    if mc is not None:
        complete = mags[mags >= float(mc)]
        if complete.size >= 10:
            b = stats.b_value(complete, float(mc))
    elif n >= 10:
        b = stats.b_value(mags, float(np.min(mags)))
    if b is None or not math.isfinite(b) or b <= 0:
        b = global_b
    return np.array([
        float(n),
        float(mags.max()),
        float(mags.mean()),
        math.log10(energy + 1.0),
        float(b),
        min(float(gap_days), MAX_GAP_DAYS),
        float(np.sum(mags >= 3.0)),
        float(np.std(mags)) if n > 1 else 0.0,
    ])


def build_windows(events, win_days=WIN_DAYS, step_days=STEP_DAYS,
                  horizon_days=HORIZON_DAYS, global_b=0.9, mc=2.0):
    """构建全部可用窗口。

    返回 dict：
      X         (n, 8) 特征
      starts    n 个窗口起点 ISO
      ends      n 个窗口终点 ISO
      y_count   目标窗（下一窗口）频次，未观测到则为 NaN
      y_max     目标窗最大震级，未观测到则为 NaN
      complete  目标窗是否完全落在数据范围内
    """
    if not events:
        return {"X": np.zeros((0, F_DIM)), "starts": [], "ends": [],
                "y_count": np.zeros(0), "y_max": np.zeros(0),
                "complete": np.zeros(0, dtype=bool)}

    times = np.array([_secs(e["time_utc"]) for e in events], dtype="int64")
    mags = np.array([float(e["mag"]) for e in events], dtype=float)
    order = np.argsort(times)
    times, mags = times[order], mags[order]

    win = int(win_days * 86400)
    step = int(step_days * 86400)
    hor = int(horizon_days * 86400)

    t_first, t_last = int(times[0]), int(times[-1])
    # 起点从首事件的整日对齐处开始，保证可复现
    s0 = (t_first // 86400) * 86400
    s_end = t_last - win - hor

    X, starts, ends, yc, ym, complete = [], [], [], [], [], []
    raw_n, comp_n = [], []
    s = s0
    while s <= s_end:
        i0 = int(np.searchsorted(times, s, "left"))
        i1 = int(np.searchsorted(times, s + win, "left"))
        seg = mags[i0:i1]
        prev = times[:i0]
        gap = (s - int(prev[-1])) / 86400.0 if len(prev) else MAX_GAP_DAYS
        X.append(window_features(seg, gap, global_b, mc=mc))
        raw_n.append(float(len(seg)))
        comp_n.append(float(np.sum(seg >= float(mc))) if mc is not None else float(len(seg)))

        j0 = int(np.searchsorted(times, s + win, "left"))
        j1 = int(np.searchsorted(times, s + win + hor, "left"))
        tgt = mags[j0:j1]
        done = (s + win + hor) <= t_last
        yc.append(float(j1 - j0) if done else np.nan)
        ym.append(float(tgt.max()) if (done and len(tgt)) else (0.0 if done else np.nan))

        starts.append(_iso(s))
        ends.append(_iso(s + win))
        complete.append(done)
        s += step

    return {
        "X": np.vstack(X) if X else np.zeros((0, F_DIM)),
        "starts": starts,
        "ends": ends,
        "y_count": np.array(yc, dtype=float),
        "y_max": np.array(ym, dtype=float),
        "complete": np.array(complete, dtype=bool),
        "raw_count": np.array(raw_n, dtype=float),
        "complete_count": np.array(comp_n, dtype=float),
        "mc": float(mc) if mc is not None else None,
    }


def latest_window(events, win_days=WIN_DAYS, global_b=0.9, mc=None):
    """最近一个完整窗口的特征向量（用于在线预测）。"""
    times = np.array([_secs(e["time_utc"]) for e in events], dtype="int64")
    mags = np.array([float(e["mag"]) for e in events], dtype=float)
    order = np.argsort(times)
    times, mags = times[order], mags[order]
    win = int(win_days * 86400)
    t_last = int(times[-1])
    s = t_last - win
    i0 = int(np.searchsorted(times, s, "left"))
    seg = mags[i0:]
    prev = times[:i0]
    gap = (s - int(prev[-1])) / 86400.0 if len(prev) else MAX_GAP_DAYS
    return {
        "start": _iso(s), "end": _iso(t_last),
        "x": window_features(seg, gap, global_b, mc=mc),
        "raw_count": float(len(seg)),
        "complete_count": float(np.sum(seg >= float(mc))) if mc is not None else float(len(seg)),
        "mc": float(mc) if mc is not None else None,
    }


def to_rows(windows, X=None):
    """转成 features 表行（含 raw_count / complete_count / mc 口径字段）。"""
    X = windows["X"] if X is None else X
    raw = windows.get("raw_count")
    comp = windows.get("complete_count")
    mc = windows.get("mc")
    rows = []
    for i, st in enumerate(windows["starts"]):
        r = {"win_start": st, "win_end": windows["ends"][i]}
        for j, name in enumerate(F_NAMES):
            r[name] = round(float(X[i, j]), 6)
        r["raw_count"] = round(float(raw[i]), 3) if raw is not None else round(float(X[i, 0]), 3)
        r["complete_count"] = round(float(comp[i]), 3) if comp is not None else round(float(X[i, 0]), 3)
        r["mc"] = None if mc is None else round(float(mc), 3)
        rows.append(r)
    return rows
