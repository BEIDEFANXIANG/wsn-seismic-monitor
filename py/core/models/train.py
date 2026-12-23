# -*- coding: utf-8 -*-
"""模型训练编排：切分 → 标准化 → 训练 LSTM / 自编码器 → 评估 → 落盘与入库。"""
import json
import os
import time

import numpy as np

from .. import db, features, stats
from .autoencoder import AutoEncoder
from .lstm import LSTM2Regressor, train as train_lstm

SEQ_LEN = 14          # 14 个 7 天窗口 ≈ 98 天历史
ANOM_START = "2019-06-17T00:00:00"
ANOM_END = "2019-10-31T23:59:59"


def _metrics(y, yhat):
    y = np.asarray(y, dtype=float)
    yhat = np.asarray(yhat, dtype=float)
    err = y - yhat
    rmse = float(np.sqrt(np.mean(err ** 2)))
    mae = float(np.mean(np.abs(err)))
    ss_res = float(np.sum(err ** 2))
    ss_tot = float(np.sum((y - y.mean()) ** 2))
    r2 = 1.0 - ss_res / ss_tot if ss_tot > 0 else 0.0
    # bias = 平均(观测 - 预测)：正值表示系统性低估
    return {"rmse": round(rmse, 4), "mae": round(mae, 4),
            "bias": round(float(np.mean(err)), 4), "r2": round(r2, 4)}


def _seqs(X, yc, ym, seq_len):
    """构造 (样本, seq_len, F) 序列输入。"""
    n = X.shape[0]
    xs, tc, tm = [], [], []
    for i in range(seq_len, n):
        xs.append(X[i - seq_len:i])
        tc.append(yc[i]); tm.append(ym[i])
    return np.array(xs), np.array(tc), np.array(tm)


def _label_anomaly(starts, events, days=30):
    """评估用真值：任一主震后 30 天内的窗口（仅用于事后评估，不参与训练）。"""
    mains = [np.datetime64(e["time_utc"].replace("Z", "")) for e in events
             if e["seq_id"] != 0 and e["is_aftershock"] == 0]
    if not mains:
        return np.zeros(len(starts), dtype=int)
    sd = np.array([np.datetime64(s[:19]) for s in starts])
    lab = np.zeros(len(starts), dtype=int)
    for m in mains:
        lab |= ((sd >= m) & (sd <= m + np.timedelta64(days, "D"))).astype(int)
    return lab


def _smooth(a, k=5):
    """因果滑动平均（消抖）：y[t] = mean(a[max(0,t-k+1):t+1])。"""
    if k <= 1:
        return np.asarray(a, dtype=float)
    a = np.asarray(a, dtype=float)
    c = np.concatenate([[0.0], np.cumsum(a)])
    idx = np.arange(len(a))
    lo = np.maximum(0, idx - k + 1)
    return (c[idx + 1] - c[lo]) / (idx + 1 - lo)


def _prf(true, pred):
    tp = int(np.sum((true == 1) & (pred == 1)))
    fp = int(np.sum((true == 0) & (pred == 1)))
    fn = int(np.sum((true == 1) & (pred == 0)))
    prec = tp / (tp + fp) if tp + fp else 0.0
    rec = tp / (tp + fn) if tp + fn else 0.0
    f1 = 2 * prec * rec / (prec + rec) if prec + rec else 0.0
    return {"precision": round(prec, 4), "recall": round(rec, 4), "f1": round(f1, 4),
            "tp": tp, "fp": fp, "fn": fn}


def run(events, conn, epochs=90, verbose=True):
    t0 = time.time()
    db.ensure_dirs()
    # Mc 口径（T06）：用全目录估计 completeness magnitude，并随模型元数据记录
    all_mags = np.array([float(e["mag"]) for e in events], dtype=float)
    mc_est = stats.mc_maxc(all_mags)
    feats_ver = "%s|mc=%.3f|win=%d|hor=%d" % (
        "-".join(features.F_NAMES), mc_est, features.WIN_DAYS, features.HORIZON_DAYS)
    w = features.build_windows(events, mc=mc_est)
    X, starts, ends = w["X"], w["starts"], w["ends"]
    yc, ym = w["y_count"], w["y_max"]
    ok = w["complete"]
    X, starts, ends = X[ok], list(np.array(starts)[ok]), list(np.array(ends)[ok])
    yc, ym = yc[ok], ym[ok]
    n = X.shape[0]
    if n < 200:
        raise RuntimeError("可用窗口过少（%d），请检查数据范围" % n)

    n_tr = int(n * 0.70)
    n_va = int(n * 0.15)
    tr = slice(0, n_tr)
    va = slice(n_tr, n_tr + n_va)
    te = slice(n_tr + n_va, n)

    # ---- 建模特征变换 + 标准化（仅用训练段拟合）；长尾列先 log1p ----
    Xm = features.model_transform(X)
    x_mean = Xm[tr].mean(axis=0)
    x_std = Xm[tr].std(axis=0)
    x_std[x_std < 1e-8] = 1.0
    Xs = (Xm - x_mean) / x_std

    yc_log = np.log1p(yc)                       # 频次目标：log1p
    y_mean = np.array([yc_log[tr].mean(), ym[tr].mean()])
    y_std = np.array([yc_log[tr].std(), ym[tr].std()])
    y_std[y_std < 1e-8] = 1.0

    # ---- 序列样本 ----
    Xall, Yc, Ym = _seqs(Xs, yc, ym, SEQ_LEN)
    Yc_log = np.log1p(Yc)
    Ys_all = np.stack([(Yc_log - y_mean[0]) / y_std[0],
                       (Ym - y_mean[1]) / y_std[1]], axis=1)

    idx_tr = np.arange(0, max(1, n_tr - SEQ_LEN))
    idx_va = np.arange(max(0, n_tr - SEQ_LEN), max(1, n_tr + n_va - SEQ_LEN))
    idx_te = np.arange(max(0, n_tr + n_va - SEQ_LEN), Xall.shape[0])

    model = LSTM2Regressor(f_dim=X.shape[1], h1=64, h2=32, out_dim=2, dropout=0.2)
    hist, best = train_lstm(model, Xall[idx_tr], Ys_all[idx_tr],
                            Xall[idx_va], Ys_all[idx_va],
                            epochs=epochs, batch=64, lr=1e-3, patience=12,
                            verbose=verbose)

    # ---- 评估（真实量纲）----
    pred_std = model.predict(Xall[idx_te])
    pred_count = np.maximum(0.0, np.expm1(pred_std[:, 0] * y_std[0] + y_mean[0]))
    pred_mag = pred_std[:, 1] * y_std[1] + y_mean[1]
    act_c, act_m = Yc[idx_te], Ym[idx_te]
    lstm_metrics = {"count": _metrics(act_c, pred_count),
                    "max_mag": _metrics(act_m, pred_mag)}

    # 朴素基线：用当前窗口特征直接当作下一窗口
    cur = idx_te + SEQ_LEN - 1
    naive_c = X[cur, 0]
    naive_m = X[cur, 1]
    naive_metrics = {"count": _metrics(act_c, naive_c),
                     "max_mag": _metrics(act_m, naive_m)}

    # 训练集均值基线（最朴素的参照）
    mean_c = float(np.nanmean(yc[tr]))
    mean_m = float(np.nanmean(ym[tr]))
    mean_metrics = {"count": _metrics(act_c, np.full_like(act_c, mean_c)),
                    "max_mag": _metrics(act_m, np.full_like(act_m, mean_m))}

    impr = {}
    for k in ("count", "max_mag"):
        base = naive_metrics[k]["rmse"]
        impr[k] = round((base - lstm_metrics[k]["rmse"]) / base * 100.0, 2) if base else 0.0
    impr_mean = {}
    for k in ("count", "max_mag"):
        base = mean_metrics[k]["rmse"]
        impr_mean[k] = round((base - lstm_metrics[k]["rmse"]) / base * 100.0, 2) if base else 0.0

    # ---- 自编码器（仅用训练段正常窗口训练；阈值只用训练正常段）----
    label = _label_anomaly(starts, events)          # 规则标签（proxy label），非人工标注
    normal_mask = np.zeros(n, dtype=bool)
    normal_mask[tr] = True
    normal_mask &= ~label.astype(bool)          # 排除已知异常期
    normal_mask &= X[:, 0] < 30                 # 排除极端窗口
    ae = AutoEncoder(f_dim=X.shape[1], h=16, latent=8, smooth_k=5)
    ae_hist = ae.fit(Xs[normal_mask], epochs=150, batch=64, lr=1e-3,
                     patience=20, verbose=verbose)

    # 统一口径：raw → 因果平滑 → 与阈值比较（训练/评估/线上同一套）
    # 阈值必须与线上同一口径：先对**整段**序列做因果平滑，再取正常段的 99.7 分位
    from .autoencoder import causal_smooth
    err_raw = ae.score(Xs)
    sm_full = causal_smooth(err_raw, ae.smooth_k)
    thr = float(np.percentile(sm_full[normal_mask], 99.7))
    ae.threshold = thr
    ae.threshold_pct = 99.7
    det_all = ae.detect(Xs)
    err_raw, score, flag_all = det_all["raw"], det_all["smoothed"], det_all["flag"]

    def _split_eval(mask):
        if not mask.any():
            return {"n": 0}
        pos = int(label[mask].sum())
        out = _prf(label[mask], flag_all[mask])
        out.update({"n": int(mask.sum()),
                    "flag_rate": round(float(flag_all[mask].mean()), 4),
                    "label_positive": pos})
        if pos == 0:      # 没正样本时 P/R/F1 无定义，显式标 None 而不是伪造 0
            out.update({"precision": None, "recall": None, "f1": None})
        return out

    def _mask(sl):
        m = np.zeros(n, dtype=bool)
        m[sl] = True
        return m

    split = {"train": _split_eval(_mask(tr)), "val": _split_eval(_mask(va)),
             "test": _split_eval(_mask(te))}
    ae_eval = dict(split["test"])
    ae_eval.update({
        "threshold": round(thr, 6),
        "threshold_pct": 99.7,
        "smooth_k": ae.smooth_k,
        "smooth": "causal",
        "train_flag_rate": round(float(flag_all[normal_mask].mean()), 4),
        "all_flag_rate": round(float(flag_all.mean()), 4),
        "label_kind": "proxy_label",
        "label_rule": "主震后 30 天（规则生成，非人工标注）",
        "splits": split,
        "threshold_sensitivity": {
            str(q): round(float(np.percentile(sm_full[normal_mask], q)), 6)
            for q in (95.0, 97.5, 99.0, 99.5, 99.7)},
        "sensitivity_flags": {
            str(q): round(float((sm_full > np.percentile(sm_full[normal_mask], q)).mean()), 4)
            for q in (95.0, 97.5, 99.0, 99.5, 99.7)},
    })

    # ---- 落盘 ----
    lstm_path = os.path.join(db.MODEL_DIR, "lstm.npz")
    ae_path = os.path.join(db.MODEL_DIR, "ae.npz")
    model.save(lstm_path)
    ae.save(ae_path)
    scaler = {"x_mean": x_mean.tolist(), "x_std": x_std.tolist(),
              "y_mean": y_mean.tolist(), "y_std": y_std.tolist(),
              "seq_len": SEQ_LEN, "f_names": features.F_NAMES,
              "count_transform": "log1p", "feature_transform": "log1p_cols", "log1p_cols": list(features.LOG1P_COLS),
              "mc": round(float(mc_est), 3), "feature_version": feats_ver,
              "ae": {"threshold": round(float(thr), 6), "threshold_pct": 99.7,
                     "smooth_k": ae.smooth_k, "smooth": "causal"},
              "train_range": [starts[tr.start], starts[tr.stop - 1]]}
    with open(os.path.join(db.MODEL_DIR, "scaler.json"), "w", encoding="utf-8") as f:
        json.dump(scaler, f, ensure_ascii=False, indent=2)

    version = "lstm2-64-32/ae-16-8@" + time.strftime("%Y%m%d%H%M")
    metrics = {
        "version": version,
        "trained_at": time.strftime("%Y-%m-%dT%H:%M:%S"),
        "samples": {"train": int(len(idx_tr)), "val": int(len(idx_va)),
                    "test": int(len(idx_te))},
        "lstm": lstm_metrics,
        "naive": naive_metrics,
        "baseline_mean": mean_metrics,
        "improvement_pct": impr,
        "improvement_vs_mean_pct": impr_mean,
        "mc": round(float(mc_est), 3),
        "feature_version": feats_ver,
        "feature_names": features.F_NAMES,
        "labels": "proxy_label(主震后30天)",
        "windows": {"total": int(n), "train": int(n_tr), "val": int(n_va), "test": int(n - n_tr - n_va)},
        "ae": ae_eval,
        "history_tail": hist[-5:],
        "seconds": round(time.time() - t0, 1),
    }
    with open(os.path.join(db.MODEL_DIR, "metrics.json"), "w", encoding="utf-8") as f:
        json.dump(metrics, f, ensure_ascii=False, indent=2)

    # ---- 入库 ----
    db.save_model_meta(conn, version, {"lstm": model.cfg, "ae": ae.cfg}, metrics)

    pred_rows = []
    for k, j in enumerate(idx_te):
        i = int(j) + SEQ_LEN
        pred_rows.append(dict(
            made_at=starts[i], target_start=starts[i], target_end=ends[i],
            pred_count=round(float(pred_count[k]), 3),
            pred_max_mag=round(float(pred_mag[k]), 3),
            actual_count=round(float(act_c[k]), 3),
            actual_max_mag=round(float(act_m[k]), 3),
            model_version=version))
    # 最新窗口的未来预测（无实际值）
    last_i = Xall.shape[0] - 1
    nxt = model.predict(Xall[[last_i]])[0]
    nxt_count = max(0.0, float(np.expm1(nxt[0] * y_std[0] + y_mean[0])))
    nxt_mag = float(nxt[1] * y_std[1] + y_mean[1])
    pred_rows.append(dict(
        made_at=starts[min(last_i + SEQ_LEN, n - 1)],
        target_start=ends[-1], target_end=ends[-1],
        pred_count=round(nxt_count, 3), pred_max_mag=round(nxt_mag, 3),
        actual_count=None, actual_max_mag=None, model_version=version))
    db.replace_predictions(conn, pred_rows)

    db.replace_anomalies(conn, [
        dict(win_start=starts[i], recon_error=round(float(err_raw[i]), 6),
             score_smooth=round(float(score[i]), 6),
             threshold=round(float(thr), 6), is_anomaly=int(flag_all[i]))
        for i in range(n)])

    db.cache_put(conn, "model_metrics", metrics)
    db.cache_put(conn, "scaler", scaler)
    db.cache_put(conn, "history", hist)
    db.checkpoint(conn)
    return metrics, model, ae, scaler
