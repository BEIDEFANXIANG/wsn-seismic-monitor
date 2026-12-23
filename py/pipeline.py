# -*- coding: utf-8 -*-
"""一键流水线：目录 → 入库 → 统计 → 特征 → 模型 → WSN 快照。

用法（在项目根目录）：
    python py/pipeline.py                 # 全流程
    python py/pipeline.py --stage catalog # 只跑某一步
    python py/pipeline.py --epochs 30     # 缩短训练用于冒烟
"""
import argparse
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from core import catalog, db, features, geo, stats      # noqa: E402
from core.models import train as train_mod             # noqa: E402


def stage_catalog(conn, seed=2024, online=True, force=False, allow_synthetic=False):
    """目录阶段：默认且仅允许真实数据（USGS）。

    拉取失败不再静默回退——合成目录只用于单元测试，必须显式 --allow-synthetic。
    """
    rows = None
    err = None
    try:
        rows = catalog.fetch_usgs()
        raw = len(rows)
        real = [r for r in rows if geo.in_yibin(float(r["lon"]), float(r["lat"]))]
        rows = catalog.mix_real_synthetic(real, seed=seed)
        n_syn = sum(1 for r in rows if r.get("source") == "synthetic")
        print("  USGS %d 条 → 宜宾境内 %d 条；合成小震补齐 %d 条；合计 %d 条（地名中文）"
              % (raw, len(real), n_syn, len(rows)))
    except Exception as e:                     # 失败不静默
        err = e
        print("  USGS 拉取失败：%s" % e)
    if not rows:
        if allow_synthetic:
            rows = catalog.generate(seed)
            print("  [仅测试] 合成目录 %d 条（seed=%d）" % (len(rows), seed))
        else:
            raise SystemExit(
                "拒绝使用合成数据：真实目录不可用（%s）。\n"
                "本平台仅允许真实数据集；如需离线自测请显式加 --allow-synthetic。" % err)
    catalog.write_csv(rows, db.CATALOG_CSV)
    db.insert_events(conn, rows)
    db.checkpoint(conn)
    return rows


def stage_stats(conn, events):
    s = stats.summary(events)
    db.cache_put(conn, "summary", s)
    mags = stats.mags_of(events)
    gr = stats.gr_fit(mags, s["mc"])
    db.cache_put(conn, "gr", gr)
    db.cache_put(conn, "mt", {"points": stats.mt_series(events, 2000)})
    db.checkpoint(conn)
    print("  Mc=%.2f  b=%.3f  a=%.2f  R²=%.3f" % (s["mc"], s["b_value"], gr["a"], gr["r2"]))
    return s


def stage_features(conn, events, summary):
    w = features.build_windows(events, global_b=summary["b_value"] or 0.9, mc=summary["mc"])
    rows = features.to_rows(w)
    db.replace_features(conn, rows)
    db.checkpoint(conn)
    print("  窗口 %d 个，特征维度 %d" % (len(rows), features.F_DIM))
    return w


def stage_train(conn, events, epochs=90, verbose=True):
    metrics, model, ae, scaler = train_mod.run(events, conn, epochs=epochs, verbose=verbose)
    print("  LSTM count RMSE=%.3f（基线 %.3f，改进 %.1f%%）"
          % (metrics["lstm"]["count"]["rmse"], metrics["naive"]["count"]["rmse"],
             metrics["improvement_pct"]["count"]))
    print("  LSTM maxmag RMSE=%.3f（基线 %.3f，改进 %.1f%%）"
          % (metrics["lstm"]["max_mag"]["rmse"], metrics["naive"]["max_mag"]["rmse"],
             metrics["improvement_pct"]["max_mag"]))
    print("  AE 阈值=%.5f  F1=%s  召回=%s（测试段无正样本时记为 n/a）"
          % (metrics["ae"]["threshold"],
             "n/a" if metrics["ae"]["f1"] is None else "%.3f" % metrics["ae"]["f1"],
             "n/a" if metrics["ae"]["recall"] is None else "%.3f" % metrics["ae"]["recall"]))
    return metrics


def stage_wsn(conn, events, rounds=8):
    from core.wsn import simulate
    res = simulate.run(conn, events, rounds=rounds)
    print("  节点 %d 个，簇 %d 个，平均跳数 %.2f，平均剩余电量 %.1f%%"
          % (res["node_count"], res["cluster_count"], res["avg_hops"],
             res["avg_energy_pct"]))
    return res


def _artifacts(conn):
    """检查各阶段产物是否已存在。"""
    import os
    lstm_p = os.path.join(db.MODEL_DIR, "lstm.npz")
    ae_p = os.path.join(db.MODEL_DIR, "ae.npz")
    return {
        "catalog": db.count_events(conn) > 0,
        "stats": db.cache_get(conn, "summary") is not None,
        "features": len(db.fetch_features(conn)) > 0,
        "train": os.path.exists(lstm_p) and os.path.exists(ae_p)
                 and db.fetch_model_meta(conn) is not None,
        "wsn": len(db.fetch_stations(conn)) > 0,
    }


def main():
    ap = argparse.ArgumentParser(description="WSN 地震监测预警平台离线流水线")
    ap.add_argument("--stage", default="auto",
                    choices=["auto", "all", "catalog", "stats", "features", "train", "wsn"],
                    help="auto=只补建缺失产物（默认）；all=全部重跑")
    ap.add_argument("--force", action="store_true", help="忽略已有产物，强制重算当前阶段")
    ap.add_argument("--seed", type=int, default=2024)
    ap.add_argument("--epochs", type=int, default=90)
    ap.add_argument("--online", action="store_true", default=True,
                    help="使用 USGS 真实目录（默认开启且为唯一数据源）")
    ap.add_argument("--allow-synthetic", action="store_true",
                    help="【仅测试】允许回退合成目录")
    ap.add_argument("--rounds", type=int, default=48, help="WSN 仿真轮次")
    a = ap.parse_args()

    t0 = time.time()
    db.ensure_dirs()
    conn = db.connect()
    db.init_db(conn)

    have = _artifacts(conn)
    if a.stage == "all" or a.force:
        todo = ["catalog", "stats", "features", "train", "wsn"]
    elif a.stage == "auto":
        todo = [k for k in ("catalog", "stats", "features", "train", "wsn") if not have[k]]
    else:
        todo = [a.stage]

    if not todo:
        print("离线产物均已就绪（目录/统计/特征/模型/WSN），跳过流水线。")
        print("  需要重新训练请加 --force --stage train")
        conn.close()
        return

    skipped = [k for k, v in have.items() if v and k not in todo]
    if skipped:
        print("已存在，跳过：%s" % "、".join(skipped))
    print("待执行：%s" % "、".join(todo))

    total = 5
    if "catalog" in todo:
        print("[1/%d] 目录数据" % total)
        rows = stage_catalog(conn, seed=a.seed, online=True,
                             allow_synthetic=a.allow_synthetic)
        db.reset_db(conn)          # 重建目录时清空下游产物，保证一致
        db.insert_events(conn, rows)
        db.checkpoint(conn)

    events = db.fetch_events(conn)
    if not events:
        raise SystemExit("数据库为空，请先执行 --stage catalog")

    s = db.cache_get(conn, "summary")
    if "stats" in todo or not s:
        print("[2/%d] 统计基线" % total)
        s = stage_stats(conn, events)

    if "features" in todo:
        print("[3/%d] 特征工程" % total)
        stage_features(conn, events, s)

    if "train" in todo:
        print("[4/%d] 模型训练（LSTM + 自编码器）" % total)
        stage_train(conn, events, epochs=a.epochs)

    if "wsn" in todo:
        print("[5/%d] WSN 仿真" % total)
        stage_wsn(conn, events, rounds=a.rounds)

    print("完成，用时 %.1f s" % (time.time() - t0))
    conn.close()



if __name__ == "__main__":
    main()
