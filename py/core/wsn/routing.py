# -*- coding: utf-8 -*-
"""WSN 路由（T05）：逐跳校验、显式成败、能耗与时延可追踪。

原实现 ``greedy_path`` 在找不到更近 Sink 的中继时**返回已有路径**，调用方据此
把消息当作已送达，等于默认存在超出通信距离的直连。本模块把"能不能送到"
变成显式结果：

* 每一跳都校验接收节点状态、链路距离、最大通信范围与最大跳数；
* 找不到下一跳 → ``success=False``、``failure_reason=route_unavailable``；
* 成功路径给出每跳距离、逐跳能耗、逐跳时延与总时延。

能耗模型（与 LEACH 一致）：``E_tx = E_elec·bits + E_amp·bits·d²``，
``E_rx = E_elec·bits``；单位焦耳，距离用米。
"""
from __future__ import annotations

from dataclasses import asdict, dataclass, field

from ..geo import haversine_km
from ..params import (
    E_AMP, E_ELEC, MAX_HOPS, MAX_RANGE_KM, PACKET_BITS,
    SIMULATION, T_AGG_PER_HOP_S, T_RADIO_PER_HOP_S, T_RADIO_PER_KM_S,
)

# 失败原因（稳定枚举）
F_NO_SRC = "source_unavailable"
F_NO_SINK = "sink_unavailable"
F_UNREACHABLE = "route_unavailable"
F_OVER_RANGE = "hop_out_of_range"
F_MAX_HOPS = "max_hops_exceeded"
F_EMPTY = "empty_route"


def tx_energy(bits, dist_m):
    """发送能耗（J）：电路 + 功放。"""
    return E_ELEC * bits + E_AMP * bits * (float(dist_m) ** 2)


def rx_energy(bits):
    """接收能耗（J）。"""
    return E_ELEC * bits


@dataclass
class RouteResult:
    """路由结果（字段对齐需求文档 §7.3）。"""

    success: bool
    path: list = field(default_factory=list)
    hop_count: int = 0
    link_distances_km: list = field(default_factory=list)
    total_distance_km: float = 0.0
    latency_ms: float = 0.0
    energy_j: float = 0.0
    per_hop: list = field(default_factory=list)      # [{from,to,dist_km,latency_ms,energy_j}]
    failure_reason: str | None = None
    topology_version: str | None = None
    max_range_km: float = MAX_RANGE_KM
    simulation: bool = SIMULATION

    def to_dict(self) -> dict:
        d = asdict(self)
        d["path"] = list(self.path)
        d["link_distances_km"] = list(self.link_distances_km)
        return d


def _dist_km(a, b):
    return float(haversine_km(a["lon"], a["lat"], b["lon"], b["lat"]))


def _hop_cost(dist_km):
    """一跳的 (时延秒, 能耗焦耳)。传播时延按距离累加，不是固定常数。"""
    latency = T_RADIO_PER_HOP_S + dist_km * T_RADIO_PER_KM_S + T_AGG_PER_HOP_S
    energy = tx_energy(PACKET_BITS, dist_km * 1000.0) + rx_energy(PACKET_BITS)
    return latency, energy


def greedy_route(src, nodes, sink, max_hops=MAX_HOPS, max_range=MAX_RANGE_KM,
                 topology_version=None):
    """最短距离贪婪多跳：每跳必须更接近 Sink，且严格不超过通信范围。

    ``src`` / ``nodes`` / ``sink`` 均为含 ``node_id``、``lon``、``lat`` 的 dict；
    节点可带 ``state``（online / low / dead）。
    """
    nodes = list(nodes or [])
    if not src:
        return RouteResult(False, failure_reason=F_NO_SRC, topology_version=topology_version)
    if not sink:
        return RouteResult(False, failure_reason=F_NO_SINK, topology_version=topology_version)

    src_obj = next((n for n in nodes if n["node_id"] == src["node_id"]), src)
    if src_obj.get("state") == "dead":
        return RouteResult(False, failure_reason=F_NO_SRC, topology_version=topology_version)

    path = [src_obj["node_id"]]
    dists, per_hop = [], []
    latency_s, energy_j = 0.0, 0.0
    cur = src_obj

    for _ in range(max_hops):
        d_sink = _dist_km(cur, sink)
        if d_sink <= max_range:                     # 可以直达 Sink
            lat, en = _hop_cost(d_sink)
            dists.append(round(d_sink, 2))
            per_hop.append({"from": cur["node_id"], "to": sink.get("node_id", "sink"),
                            "dist_km": round(d_sink, 2), "latency_ms": round(lat * 1000, 2),
                            "energy_j": round(en, 8)})
            latency_s += lat
            energy_j += en
            path.append(sink.get("node_id", "sink"))
            return RouteResult(
                True, path=path, hop_count=len(dists),
                link_distances_km=dists, total_distance_km=round(sum(dists), 2),
                latency_ms=round(latency_s * 1000, 1), energy_j=round(energy_j, 8),
                per_hop=per_hop, topology_version=topology_version, max_range_km=max_range)

        best, best_d = None, None
        for n in nodes:
            if n["node_id"] in path or n.get("state") == "dead":
                continue
            dn = _dist_km(cur, n)
            if dn > max_range:                      # 超距链路直接剔除
                continue
            if _dist_km(n, sink) < d_sink - 1e-9:
                if best_d is None or dn < best_d:
                    best, best_d = n, dn
        if best is None:
            return RouteResult(
                False, path=path, hop_count=len(dists), link_distances_km=dists,
                total_distance_km=round(sum(dists), 2),
                latency_ms=round(latency_s * 1000, 1), energy_j=round(energy_j, 8),
                per_hop=per_hop, failure_reason=F_UNREACHABLE,
                topology_version=topology_version, max_range_km=max_range)

        lat, en = _hop_cost(best_d)
        dists.append(round(best_d, 2))
        per_hop.append({"from": cur["node_id"], "to": best["node_id"],
                        "dist_km": round(best_d, 2), "latency_ms": round(lat * 1000, 2),
                        "energy_j": round(en, 8)})
        latency_s += lat
        energy_j += en
        path.append(best["node_id"])
        cur = best

    return RouteResult(
        False, path=path, hop_count=len(dists), link_distances_km=dists,
        total_distance_km=round(sum(dists), 2), latency_ms=round(latency_s * 1000, 1),
        energy_j=round(energy_j, 8), per_hop=per_hop, failure_reason=F_MAX_HOPS,
        topology_version=topology_version, max_range_km=max_range)


def leach_route(member_id, nodes, sink, cluster_of=None, topology_version=None,
                max_range=MAX_RANGE_KM):
    """LEACH 路径：成员 → 簇头 → （贪婪多跳）→ Sink。

    ``cluster_of``：{成员 node_id: 簇头 node_id}，缺省时退化为从成员直接贪婪路由。
    """
    nodes = list(nodes or [])
    idx = {n["node_id"]: n for n in nodes}
    member = idx.get(member_id)
    if member is None:
        return RouteResult(False, failure_reason=F_NO_SRC, topology_version=topology_version)
    if member.get("state") == "dead":
        return RouteResult(False, failure_reason=F_NO_SRC, topology_version=topology_version)

    head_id = (cluster_of or {}).get(member_id)
    if not head_id or head_id == member_id or head_id not in idx:
        return greedy_route(member, nodes, sink, max_range=max_range,
                            topology_version=topology_version)

    head = idx[head_id]
    d = _dist_km(member, head)
    if head.get("state") == "dead":
        return RouteResult(False, failure_reason="cluster_head_unavailable",
                           topology_version=topology_version)
    if d > max_range:
        return RouteResult(False, path=[member_id], link_distances_km=[round(d, 2)],
                           failure_reason=F_OVER_RANGE, topology_version=topology_version)

    lat, en = _hop_cost(d)
    # 从簇头继续向 Sink 时，禁止再回到该成员（否则会形成 N12→…→N12 的回环）
    relay_nodes = [n for n in nodes if n["node_id"] != member_id]
    tail = greedy_route(head, relay_nodes, sink, max_range=max_range,
                        topology_version=topology_version)
    first = {"from": member_id, "to": head_id, "dist_km": round(d, 2),
             "latency_ms": round(lat * 1000, 2), "energy_j": round(en, 8)}
    if not tail.success:
        return RouteResult(
            False, path=[member_id] + list(tail.path),
            hop_count=1 + tail.hop_count,
            link_distances_km=[round(d, 2)] + list(tail.link_distances_km),
            total_distance_km=round(d + tail.total_distance_km, 2),
            latency_ms=round(lat * 1000 + tail.latency_ms, 1),
            energy_j=round(en + tail.energy_j, 8),
            per_hop=[first] + list(tail.per_hop),
            failure_reason=tail.failure_reason, topology_version=topology_version)

    return RouteResult(
        True, path=[member_id] + list(tail.path), hop_count=1 + tail.hop_count,
        link_distances_km=[round(d, 2)] + list(tail.link_distances_km),
        total_distance_km=round(d + tail.total_distance_km, 2),
        latency_ms=round(lat * 1000 + tail.latency_ms, 1),
        energy_j=round(en + tail.energy_j, 8), per_hop=[first] + list(tail.per_hop),
        topology_version=topology_version)
