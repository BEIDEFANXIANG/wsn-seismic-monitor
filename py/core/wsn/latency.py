# -*- coding: utf-8 -*-
"""预警链路模型：P 波检测 → 震中反演 → LEACH 路径传输 → 目标区倒计时。

T02/T05/P1 改造要点：
* 定位走 :mod:`core.live.locator`（差分走时、结构化结果、失败原因）；
* 传输走 :mod:`core.wsn.routing`（逐跳校验、超出通信范围即失败），不再"假装送达"；
* 每跳时延按实际距离累加，能耗按实际链路累计，并随结果返回；
* 结果带 ``simulation`` 与参数快照，前端可直接标注为仿真。
"""
from __future__ import annotations

import numpy as np

from ..geo import TARGET_CITIES, haversine_km
from ..params import (
    DETECT_RADIUS_KM, LATENCY_BUDGET_MS, P_SPEED_KM_S, SIMULATION,
    S_SPEED_KM_S, T_DETECT_S, T_PUSH_S, T_SERVER_S, snapshot as params_snapshot,
)
from ..live import detection
from .leach import MAX_RANGE_KM
from .routing import F_NO_SRC, F_UNREACHABLE, leach_route

# 兼容旧引用（部分测试/文档直接读 latency.P_SPEED）
P_SPEED = P_SPEED_KM_S
S_SPEED = S_SPEED_KM_S
T_DETECT = T_DETECT_S
T_SERVER = T_SERVER_S
T_PUSH = T_PUSH_S
T_AGG_PER_HOP = 0.05
T_RADIO_PER_HOP = 0.01

# 兼容旧接口：保留 locate_epicenter（内部走新的定位器）
from ..live.locator import locate, locate_epicenter  # noqa: E402  (向后兼容导出)


def _cluster_of(stations):
    """由 stations 的 cluster_id / is_head 生成 {成员: 簇头} 映射。"""
    heads = {}
    for s in stations:
        if s.get("is_head") and int(s.get("cluster_id", -1)) >= 0:
            heads[int(s["cluster_id"])] = s["node_id"]
    mapping = {}
    for s in stations:
        cid = int(s.get("cluster_id", -1))
        if cid >= 0 and cid in heads and heads[cid] != s["node_id"]:
            mapping[s["node_id"]] = heads[cid]
    return mapping


def _event_epoch(event):
    """事件发震时刻（秒）；支持 t 字段或 ISO 字符串。"""
    if event.get("t") is not None:
        return float(event["t"])
    from datetime import datetime
    s = str(event.get("time_utc") or "").replace("Z", "+00:00")
    try:
        return datetime.fromisoformat(s).timestamp()
    except ValueError:
        return 0.0


def _observed_hits(event, stations, rng):
    """生成各台站的观测（到时 = 发震时刻 + 走时；幅值含观测噪声）。"""
    lon, lat, mag = float(event["lon"]), float(event["lat"]), float(event["mag"])
    online = [s for s in stations if s.get("state") in ("online", "low")]
    hits = []
    for s in online:
        d = float(haversine_km(lon, lat, s["lon"], s["lat"]))
        if d > DETECT_RADIUS_KM:
            continue
        travel = d / P_SPEED_KM_S
        amp = float(10 ** detection.attenuation_log10(mag, d) * (1.0 + 0.08 * rng.normal()))
        hits.append({
            "node_id": s["node_id"], "name": s["name"], "county": s["county"],
            "lon": s["lon"], "lat": s["lat"], "dist_km": round(d, 2),
            "arrival": round(travel, 3),
            "amp": max(amp, 1e-12),
        })
    hits.sort(key=lambda h: h["arrival"])
    return hits


def simulate_warning(event, stations, sink, rng=None, max_stations=6):
    """返回一次预警的完整链路信息（供 API 与大屏使用）。"""
    rng = rng or np.random.default_rng(7)
    lon, lat, mag = float(event["lon"]), float(event["lat"]), float(event["mag"])

    hits = _observed_hits(event, stations, rng)
    if len(hits) < 3:
        return {"ok": False, "reason": F_NO_SRC, "simulation": SIMULATION,
                "message": "事件周边可用台站不足 3 个，无法定位"}

    det = hits[:max_stations]
    # 绝对到时（口径显式标注），秒级时间戳
    t_event = _event_epoch(event)
    observations = [{"station_id": h["node_id"], "lon": h["lon"], "lat": h["lat"],
                     "arrival_time": t_event + h["arrival"],
                     "time_reference": "absolute_utc"} for h in det]
    loc = locate(observations, p_speed=P_SPEED_KM_S)
    if not loc.success:
        return {"ok": False, "reason": loc.failure_reason, "simulation": SIMULATION,
                "location": loc.to_dict(),
                "message": "定位失败：%s" % (loc.failure_reason or "unknown")}

    est_lon, est_lat = loc.longitude, loc.latitude
    loc_err = float(haversine_km(est_lon, est_lat, lon, lat))

    # 震级：用与正演自洽的衰减关系逆解，再取均值
    mags = [detection.magnitude_from_amplitude(h["amp"], h["dist_km"]) for h in det]
    mag_est = round(float(np.mean(mags)), 2)

    # 传输：成员 → 簇头 → … → Sink（LEACH 路径）
    first = next((s for s in stations if s["node_id"] == det[0]["node_id"]), stations[0])
    cluster_of = _cluster_of(stations)
    route = leach_route(first["node_id"], stations, sink, cluster_of=cluster_of,
                        max_range=MAX_RANGE_KM)
    if not route.success:
        return {
            "ok": False, "reason": route.failure_reason, "simulation": SIMULATION,
            "location": loc.to_dict(), "route": route.to_dict(),
            "message": "预警消息无法送达 Sink（%s）" % (route.failure_reason or "route_unavailable"),
        }

    t_detect = T_DETECT_S
    t_net = route.latency_ms / 1000.0
    t_total = t_detect + t_net + T_SERVER_S + T_PUSH_S

    cities = []
    for name, clon, clat in TARGET_CITIES:
        d = float(haversine_km(est_lon, est_lat, clon, clat))
        s_arrival = d / S_SPEED_KM_S
        countdown = s_arrival - t_total
        cities.append({"city": name, "dist_km": round(d, 1),
                       "s_arrival_s": round(s_arrival, 1),
                       "countdown_s": round(max(0.0, countdown), 1),
                       "warning": countdown > 0})

    lead = [c for c in cities if c["warning"]]
    if mag_est >= 6.0:
        level = {"code": 1, "name": "红色预警", "color": "#B3352E"}
    elif mag_est >= 5.0:
        level = {"code": 2, "name": "橙色预警", "color": "#C4701A"}
    elif mag_est >= 4.0:
        level = {"code": 3, "name": "黄色预警", "color": "#B8912B"}
    else:
        level = {"code": 4, "name": "蓝色提示", "color": "#12457A"}

    return {
        "ok": True,
        "simulation": True,
        "data_source": "simulated",
        "event": {"id": event.get("id"), "time_utc": event["time_utc"], "lon": lon,
                  "lat": lat, "mag": mag, "depth_km": event.get("depth_km"),
                  "place": event.get("place")},
        "estimated": {"lon": round(est_lon, 3), "lat": round(est_lat, 3),
                      "mag": mag_est, "loc_error_km": round(loc_err, 2),
                      "residual_s": loc.residual_rms_s},
        "location": loc.to_dict(),
        "detected": det,
        "detected_total": len(hits),
        "route": route.to_dict(),
        "path": route.path,
        "hops": route.hop_count,
        "energy_j": route.energy_j,
        "latency_ms": {
            "detect": int(t_detect * 1000),
            "network": round(route.latency_ms, 1),
            "server": int(T_SERVER_S * 1000),
            "push": int(T_PUSH_S * 1000),
            "total": int(t_total * 1000),
            "budget": LATENCY_BUDGET_MS,
            "source": "modeled",          # 设定值，非实测
        },
        "level": level,
        "cities": cities,
        "lead_city": lead[0]["city"] if lead else None,
        "params": params_snapshot(),
        "topology_version": "topology-current",
    }
