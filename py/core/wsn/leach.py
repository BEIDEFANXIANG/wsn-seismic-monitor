# -*- coding: utf-8 -*-
"""分簇与路由：LEACH 式轮换簇头 + 簇间地理贪婪多跳。"""
import math

import numpy as np

from ..geo import haversine_km

# ---- 能耗参数（LEACH 经典量级，按本课题场景调参）----
E_ELEC = 50e-9          # 收发电路 50 nJ/bit
E_AMP = 10e-12          # 功放 10 pJ/bit/m²（多跳短距）
PKT_DATA_BITS = 1600    # 事件报文 200 B
PKT_CTRL_BITS = 320     # 控制报文 40 B
IDLE_J_PER_ROUND = 18.0     # 每轮（1 小时）监听/采样功耗 ≈ 5 mW
CH_EXTRA_J = 2.5            # 簇头聚合与额外唤醒开销

CH_PROB = 0.12              # 期望簇头比例（每簇约 8~10 个成员）
CYCLE = int(round(1.0 / CH_PROB))   # 约 8 轮一个轮换周期
MAX_HOPS = 6
MAX_RANGE_KM = 34.0         # 单跳最大通信距离


def tx_energy(bits, dist_m):
    return E_ELEC * bits + E_AMP * bits * (dist_m ** 2)


def rx_energy(bits):
    return E_ELEC * bits


def _dist(a, b):
    return float(haversine_km(a["lon"], a["lat"], b["lon"], b["lat"]))


def greedy_path(src, nodes, sink, max_hops=MAX_HOPS, max_range=MAX_RANGE_KM):
    """向后兼容包装：成功返回路径（含 src，不含 sink），**不可达返回空列表**。

    旧实现不可达时返回"已有路径"，调用方会误认为消息已送达；现在失败即空列表，
    需要完整信息（每跳距离/能耗/时延/失败原因）请用 :func:`routing.greedy_route`。
    """
    from .routing import greedy_route
    res = greedy_route(src, nodes, sink, max_hops=max_hops, max_range=max_range)
    if not res.success:
        return []
    return [p for p in res.path if p != sink.get("node_id", "sink")]


def cluster_round(nodes, sink, r, rng):
    """执行一轮：选簇头 → 成簇 → 计算能耗。就地更新 nodes。"""
    online = [n for n in nodes if n["state"] == "online" and n["energy_j"] > 200.0]
    if not online:
        return {"round": r, "heads": [], "clusters": []}

    k = max(3, int(round(CH_PROB * len(online))))
    # 候选：距上次当簇头已满一个轮换周期
    cands = [n for n in online if (r - n["last_head_round"]) >= CYCLE] or online
    # 按剩余能量加权排序（能量越高越可能当选），加入随机扰动实现轮换
    scored = sorted(cands, key=lambda n: -(n["energy_j"] * (0.7 + 0.6 * rng.random())))
    heads = scored[:k]
    for h in heads:
        h["is_head"] = 1
        h["last_head_round"] = r

    # 先把上一轮的簇头标记清空，再按“就近”把每个非簇头节点分配到唯一簇
    for n in online:
        n["is_head"] = 0
    for h in heads:
        h["is_head"] = 1
        h["last_head_round"] = r

    assignment = {}
    for n in online:
        if n["is_head"]:
            continue
        best_j, best_d = 0, float("inf")
        for j, hh in enumerate(heads):
            d = _dist(n, hh)
            if d < best_d:
                best_j, best_d = j, d
        assignment[n["node_id"]] = best_j
        n["cluster_id"] = best_j

    clusters = []
    for i, h in enumerate(heads):
        h["cluster_id"] = i
        members = [h["node_id"]] + [nid for nid, j in assignment.items() if j == i]
        clusters.append({"cluster_id": i, "head": h["node_id"], "members": members})

    # ---- 能耗：成员发送、簇头接收/转发、逐跳中继 ----
    for c in clusters:
        head = next(n for n in nodes if n["node_id"] == c["head"])
        for n in nodes:
            if n["node_id"] not in c["members"] or n["node_id"] == c["head"]:
                continue
            d = _dist(n, head)
            n["energy_j"] -= tx_energy(PKT_DATA_BITS, d * 1000.0) + IDLE_J_PER_ROUND
        head["energy_j"] -= rx_energy(PKT_DATA_BITS) * max(1, len(c["members"]) - 1)
        head["energy_j"] -= (CH_EXTRA_J + IDLE_J_PER_ROUND)
        path = greedy_path(head, nodes, sink)
        c["path"] = path
        c["hops"] = len(path)
        head["hops_to_sink"] = len(path)
        for hop_id in path[1:]:
            relay = next(n for n in nodes if n["node_id"] == hop_id)
            relay["energy_j"] -= (tx_energy(PKT_CTRL_BITS, 5000.0) + rx_energy(PKT_DATA_BITS))

    # ---- 更新状态 ----
    for n in nodes:
        n["energy_pct"] = round(max(0.0, n["energy_j"] / 10000.0 * 100.0), 2)
        if n["energy_pct"] <= 0.5:
            n["state"] = "dead"
        elif n["energy_pct"] < 15.0:
            n["state"] = "low"
        else:
            n["state"] = "online"

    return {"round": r,
            "heads": [h["node_id"] for h in heads],
            "clusters": clusters}
