# -*- coding: utf-8 -*-
"""WSN 仿真入口：部署 → 多轮分簇/路由/能耗 → 落库快照。"""
import json

import numpy as np

from .. import db
from . import latency, leach, scenario


def _links(snapshot):
    """由簇内成员关系与簇头路径生成连边列表。

    路径为空的簇头表示**当前拓扑下不可达 Sink**（T05 的显式失败），
    这里既不加"直连 Sink"的假边，也不隐藏该事实（由 stats 统计）。
    """
    links = []
    for c in snapshot["clusters"]:
        head = c["head"]
        for m in c["members"]:
            if m != head:
                links.append([m, head])
        path = c.get("path") or []
        if not path:
            continue                      # 不可达：不生成任何到 Sink 的边
        for a, b in zip(path, path[1:]):
            links.append([a, b])
        if path[-1] != "SINK-01":
            links.append([path[-1], "SINK-01"])
    # 去重
    seen, out = set(), []
    for a, b in links:
        k = tuple(sorted([a, b]))
        if k not in seen:
            seen.add(k)
            out.append([a, b])
    return out


def _snapshot(nodes, sink, round_no, res):
    return {
        "round": round_no,
        "sink": sink,
        "nodes": [{k: n[k] for k in ("node_id", "name", "county", "lon", "lat",
                                     "energy_pct", "state", "cluster_id",
                                     "is_head", "hops_to_sink")} for n in nodes],
        "clusters": res["clusters"],
        "links": _links(res),
        "stats": scenario.stats(nodes),
    }


def run(conn, events=None, rounds=48, seed=2024, keep=3):
    rng = np.random.default_rng(seed + 1)
    dep = scenario.deploy(seed)
    nodes, sink = dep["nodes"], dep["sink"]
    history = []

    for r in range(rounds):
        res = leach.cluster_round(nodes, sink, r, rng)
        if r % max(1, rounds // keep) == 0 or r == rounds - 1:
            snap = _snapshot(nodes, sink, r, res)
            history.append(snap)
            db.save_wsn_snapshot(conn, r, snap)

    final = history[-1]
    db.replace_stations(conn, [{k: n[k] for k in db.STATION_COLS} for n in nodes])

    st = scenario.stats(nodes)
    hops = [n["hops_to_sink"] for n in nodes if n["hops_to_sink"] > 0]
    summary = {
        "node_count": st["node_count"],
        "cluster_count": len(final["clusters"]),
        "avg_hops": round(float(np.mean(hops)), 2) if hops else 0.0,
        "max_hops": int(max(hops)) if hops else 0,
        "avg_energy_pct": st["avg_energy_pct"],
        "min_energy_pct": st["min_energy_pct"],
        "online": st["online"],
        "rounds": rounds,
        "round_seconds": 3600,
        "dense_zones": [d[0] for d in scenario.DENSE_ZONES],
        "sink": final["sink"],
        "protocol": {"mac": "802.15.4 / ZigBee",
                     "cluster": "LEACH 改进（剩余能量 + 位置轮换）",
                     "route": "地理贪婪多跳（≤%d 跳，单跳 ≤%d km）"
                              % (leach.MAX_HOPS, leach.MAX_RANGE_KM),
                     "cycle": leach.CYCLE},
    }
    db.cache_put(conn, "wsn_summary", summary)
    db.checkpoint(conn)

    return {"node_count": st["node_count"], "cluster_count": len(final["clusters"]),
            "avg_hops": summary["avg_hops"], "avg_energy_pct": st["avg_energy_pct"],
            "snapshot": final, "summary": summary}


def warning(conn, event=None):
    """基于已入库的节点状态模拟一次预警；未指定事件时取目录中最大震级事件。"""
    stations = db.fetch_stations(conn)
    if not stations:
        raise RuntimeError("尚未生成 WSN 快照，请先运行 pipeline 的 wsn 阶段")
    sink = {"node_id": "SINK-01", "lon": 104.63, "lat": 28.77, "state": "online"}
    if event is None:
        row = conn.execute(
            "SELECT * FROM events ORDER BY mag DESC, time_utc DESC LIMIT 1").fetchone()
        event = dict(row) if row else None
    if event is None:
        raise RuntimeError("目录为空")
    return latency.simulate_warning(event, stations, sink)
