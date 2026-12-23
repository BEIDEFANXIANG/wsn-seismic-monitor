# -*- coding: utf-8 -*-
"""阶段三（T09）实验脚本：把"可复现"变成可执行的东西。

三组实验，全部输出到 ``data/experiments.json`` 并在终端打印：

1. **AE 阈值敏感性**：95% / 97.5% / 99% / 99.5% / 99.7% 分位阈值下的
   标志率与（规则）标签指标，用来说明"单一 99.7% 不是唯一选择"。
2. **LSTM 多随机种子**：同一数据切分、不同初始化种子，报告均值与标准差，
   并与"上一窗口持久性"和"训练集均值"两个基线对比。
3. **WSN 路由策略对比**：单跳直传 / 最短距离贪婪多跳 / LEACH 分簇，
   统计可达率、平均跳数、平均端到端时延与平均能耗。

**所有数据均为仿真**（合成目录 + 设定波速 + 理想化传播），结果不代表真实台站性能。
用法：
    python py/experiments.py [--seeds 3] [--epochs 40] [--out data/experiments.json]
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import time

import numpy as np

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from core import db, features, stats                       # noqa: E402
from core.models.autoencoder import AutoEncoder            # noqa: E402
from core.models.lstm import LSTM2Regressor, train as train_lstm   # noqa: E402
from core.models.train import SEQ_LEN, _label_anomaly, _metrics, _seqs  # noqa: E402
from core.wsn import leach, routing, scenario              # noqa: E402


# ---------------------------------------------------------------- 1. AE 阈值敏感性
def ae_sensitivity(events, windows, Xs, normal_mask):
    label = _label_anomaly(windows["starts"], events)
    ae = AutoEncoder(f_dim=Xs.shape[1], h=16, latent=8, smooth_k=5)
    ae.fit(Xs[normal_mask], epochs=120, batch=64, lr=1e-3, patience=15, verbose=False)
    det = ae.detect(Xs)
    sm = det["smoothed"]
    rows = []
    for q in (95.0, 97.5, 99.0, 99.5, 99.7):
        thr = float(np.percentile(sm[normal_mask], q))
        flag = sm > thr
        tp = int((flag & label.astype(bool)).sum())
        fp = int((flag & ~label.astype(bool)).sum())
        fn = int((~flag & label.astype(bool)).sum())
        prec = tp / (tp + fp) if tp + fp else None
        rec = tp / (tp + fn) if tp + fn else None
        f1 = (2 * prec * rec / (prec + rec)) if prec and rec else None
        rows.append({"threshold_pct": q, "threshold": round(thr, 6),
                     "flag_rate": round(float(flag.mean()), 4),
                     "tp": tp, "fp": fp, "fn": fn,
                     "precision": None if prec is None else round(prec, 3),
                     "recall": None if rec is None else round(rec, 3),
                     "f1": None if f1 is None else round(f1, 3)})
    return {"smooth": "causal", "smooth_k": ae.smooth_k,
            "label": "proxy_label(主震后30天)", "rows": rows}


# ---------------------------------------------------------------- 2. LSTM 多随机种子
def lstm_seeds(events, windows, seeds):
    X = windows["X"]
    ok = windows["complete"]
    starts = list(np.array(windows["starts"])[ok])
    X = X[ok]
    yc = windows["y_count"][ok]
    ym = windows["y_max"][ok]
    n = X.shape[0]
    n_tr = int(n * 0.70)
    n_va = int(n * 0.15)
    tr = slice(0, n_tr)
    va = slice(n_tr, n_tr + n_va)
    te = slice(n_tr + n_va, n)

    Xm = features.model_transform(X)
    x_mean, x_std = Xm[tr].mean(0), Xm[tr].std(0)
    x_std[x_std < 1e-8] = 1.0
    Xs = (Xm - x_mean) / x_std
    yc_log = np.log1p(yc)
    y_mean = np.array([yc_log[tr].mean(), ym[tr].mean()])
    y_std = np.array([yc_log[tr].std(), ym[tr].std()])
    y_std[y_std < 1e-8] = 1.0
    Xall, Yc, Ym = _seqs(Xs, yc, ym, SEQ_LEN)
    Ys = np.stack([(np.log1p(Yc) - y_mean[0]) / y_std[0], (Ym - y_mean[1]) / y_std[1]], 1)
    idx_tr = np.arange(0, max(1, n_tr - SEQ_LEN))
    idx_va = np.arange(max(0, n_tr - SEQ_LEN), max(1, n_tr + n_va - SEQ_LEN))
    idx_te = np.arange(max(0, n_tr + n_va - SEQ_LEN), Xall.shape[0])

    act_c, act_m = Yc[idx_te], Ym[idx_te]
    cur = idx_te + SEQ_LEN - 1
    base_persist = {"count": _metrics(act_c, X[cur, 0]),
                    "max_mag": _metrics(act_m, X[cur, 1])}
    base_mean = {"count": _metrics(act_c, np.full_like(act_c, yc[tr].mean())),
                 "max_mag": _metrics(act_m, np.full_like(act_m, ym[tr].mean()))}

    runs = []
    for seed in seeds:
        model = LSTM2Regressor(f_dim=X.shape[1], h1=64, h2=32, out_dim=2,
                               dropout=0.2, seed=seed)
        train_lstm(model, Xall[idx_tr], Ys[idx_tr], Xall[idx_va], Ys[idx_va],
                   epochs=ARGS.epochs, batch=64, lr=1e-3, patience=10, verbose=False)
        p = model.predict(Xall[idx_te])
        pc = np.maximum(0.0, np.expm1(p[:, 0] * y_std[0] + y_mean[0]))
        pm = p[:, 1] * y_std[1] + y_mean[1]
        runs.append({"seed": seed,
                     "count": _metrics(act_c, pc),
                     "max_mag": _metrics(act_m, pm)})
    agg = {}
    for k in ("count", "max_mag"):
        for metric in ("rmse", "mae", "bias"):
            vals = [r[k][metric] for r in runs]
            agg[f"{k}.{metric}"] = {"mean": round(float(np.mean(vals)), 4),
                                    "std": round(float(np.std(vals)), 4)}
    return {"seeds": list(seeds), "samples": {"train": int(len(idx_tr)),
                                              "test": int(len(idx_te))},
            "runs": [{k: v for k, v in r.items() if k != "seed"} | {"seed": r["seed"]}
                     for r in runs],
            "aggregate": agg, "baseline_persistence": base_persist,
            "baseline_mean": base_mean}


# ---------------------------------------------------------------- 3. WSN 路由对比
def wsn_protocols(n_sources=30):
    dep = scenario.deploy(2024)
    nodes, sink = dep["nodes"], dep["sink"]
    leach.cluster_round(nodes, sink, 0, np.random.default_rng(7))
    cluster_of = {}
    heads = {}
    for n in nodes:
        if n.get("is_head"):
            heads[int(n.get("cluster_id", -1))] = n["node_id"]
    for n in nodes:
        cid = int(n.get("cluster_id", -1))
        if cid in heads and heads[cid] != n["node_id"]:
            cluster_of[n["node_id"]] = heads[cid]

    rng = np.random.default_rng(11)
    picks = [nodes[i] for i in rng.choice(len(nodes), size=min(n_sources, len(nodes)),
                                          replace=False)]
    out = {}
    for name in ("single_hop", "greedy", "leach"):
        ok, hops, lat, energy, fails = 0, [], [], [], {}
        for src in picks:
            if name == "single_hop":
                d = float(np.hypot((src["lon"] - sink["lon"]) * 96.0,
                                   (src["lat"] - sink["lat"]) * 111.2))
                if d <= routing.MAX_RANGE_KM:
                    res = routing.RouteResult(True, path=[src["node_id"], "SINK-01"],
                                              hop_count=1, link_distances_km=[round(d, 2)],
                                              total_distance_km=round(d, 2),
                                              latency_ms=round(routing._hop_cost(d)[0] * 1000, 1),
                                              energy_j=round(routing._hop_cost(d)[1], 8))
                else:
                    res = routing.RouteResult(False, failure_reason=routing.F_OVER_RANGE)
            elif name == "greedy":
                res = routing.greedy_route(src, nodes, sink)
            else:
                res = routing.leach_route(src["node_id"], nodes, sink, cluster_of=cluster_of)
            if res.success:
                ok += 1
                hops.append(res.hop_count)
                lat.append(res.latency_ms)
                energy.append(res.energy_j)
            else:
                fails[res.failure_reason] = fails.get(res.failure_reason, 0) + 1
        out[name] = {
            "sources": len(picks), "success": ok,
            "success_rate": round(ok / len(picks), 3),
            "avg_hops": round(float(np.mean(hops)), 2) if hops else None,
            "avg_latency_ms": round(float(np.mean(lat)), 1) if lat else None,
            "avg_energy_j": round(float(np.mean(energy)), 8) if energy else None,
            "failures": fails,
        }
    out["params"] = {"max_range_km": routing.MAX_RANGE_KM,
                     "packet_bits": routing.PACKET_BITS,
                     "nodes": len(nodes), "simulation": True}
    return out


def main():
    db.ensure_dirs()
    out_path = ARGS.out
    conn = db.connect(write=False)
    try:
        events = db.fetch_events(conn)
    finally:
        conn.close()
    summary = stats.summary(events)
    mc = summary["mc"]
    windows = features.build_windows(events, mc=mc)
    X = windows["X"]
    ok = windows["complete"]
    X, yc, ym = X[ok], windows["y_count"][ok], windows["y_max"][ok]
    n = X.shape[0]
    n_tr = int(n * 0.70)
    normal = np.zeros(n, dtype=bool)
    normal[:n_tr] = True
    normal &= ~_label_anomaly(list(np.array(windows["starts"])[ok]), events).astype(bool)
    Xm = features.model_transform(X)
    xm, xs = Xm[:n_tr].mean(0), Xm[:n_tr].std(0)
    xs[xs < 1e-8] = 1.0
    Xs = (Xm - xm) / xs

    t0 = time.time()
    res = {
        "generated_at": time.strftime("%Y-%m-%dT%H:%M:%S"),
        "simulation": True,
        "data": {"events": len(events), "windows": int(n), "mc": round(float(mc), 3),
                 "b_value": round(float(summary["b_value"]), 3),
                 "source": "synthetic catalog (Poisson + G-R + Omori)"},
        "ae_threshold_sensitivity": ae_sensitivity(events, windows, Xs, normal),
        "lstm_seeds": lstm_seeds(events, windows, list(range(1, ARGS.seeds + 1))),
        "wsn_protocols": wsn_protocols(),
        "seconds": round(time.time() - t0, 1),
    }
    os.makedirs(os.path.dirname(out_path) or ".", exist_ok=True)
    with open(out_path, "w", encoding="utf-8") as f:
        json.dump(res, f, ensure_ascii=False, indent=2)

    print("== AE 阈值敏感性（因果平滑 k=%d，规则标签）==" % res["ae_threshold_sensitivity"]["smooth_k"])
    for r in res["ae_threshold_sensitivity"]["rows"]:
        print("  %5.1f%%  thr=%.6f  flag=%.3f  P=%s R=%s F1=%s"
              % (r["threshold_pct"], r["threshold"], r["flag_rate"],
                 r["precision"], r["recall"], r["f1"]))
    print("\n== LSTM 多种子（%d 个）==" % len(res["lstm_seeds"]["seeds"]))
    for k, v in res["lstm_seeds"]["aggregate"].items():
        print("  %-14s %.4f ± %.4f" % (k, v["mean"], v["std"]))
    print("  基线(持久性) count RMSE %.3f / mag RMSE %.3f"
          % (res["lstm_seeds"]["baseline_persistence"]["count"]["rmse"],
             res["lstm_seeds"]["baseline_persistence"]["max_mag"]["rmse"]))
    print("\n== WSN 路由策略 ==")
    for name, row in res["wsn_protocols"].items():
        if name == "params":
            continue
        print("  %-11s 可达 %5.1f%%  跳数 %s  时延 %s ms  能耗 %s J  %s"
              % (name, row["success_rate"] * 100, row["avg_hops"],
                 row["avg_latency_ms"], row["avg_energy_j"], row["failures"] or ""))
    print("\n结果已写入 %s（耗时 %.1f s）" % (out_path, res["seconds"]))


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--seeds", type=int, default=3)
    ap.add_argument("--epochs", type=int, default=40)
    ap.add_argument("--out", default="data/experiments.json")
    ARGS = ap.parse_args()
    main()
