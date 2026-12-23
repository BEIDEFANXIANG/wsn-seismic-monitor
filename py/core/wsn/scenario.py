# -*- coding: utf-8 -*-
"""WSN 部署方案：宜宾三区七县网格化布点 + 活跃区加密。"""
import math

import numpy as np

from ..geo import CITY_CENTER, CITY_NAME, COUNTIES, haversine_km, nearest_county

GRID_KM = 19.0           # 基础网格间距（km）
ROI_RADIUS_KM = 78.0     # 市区服务半径
COUNTY_RADIUS_KM = 26.0  # 县城周边覆盖半径
SINK_NAME = "SINK-01"

# 重点加密区（长宁—双河、珙县、兴文）
DENSE_ZONES = [
    ("长宁县", 104.90, 28.34, 4, 12.0),
    ("珙县", 104.75, 28.30, 4, 12.0),
    ("兴文县", 105.12, 28.20, 4, 14.0),
]


def _in_roi(lon, lat):
    if float(haversine_km(lon, lat, *CITY_CENTER)) <= ROI_RADIUS_KM:
        return True
    for _, clon, clat in COUNTIES:
        if float(haversine_km(lon, lat, clon, clat)) <= COUNTY_RADIUS_KM:
            return True
    return False


def deploy(seed=2024):
    """返回 {'nodes': [...], 'sink': {...}}，节点数约 50 个。"""
    rng = np.random.default_rng(seed)
    pts = []

    # 1) 规则网格（带轻微抖动，避免完全共线）
    lat = 27.65
    while lat <= 29.30:
        lon = 103.70
        while lon <= 105.35:
            jl = lon + rng.normal(0, 0.03)
            jb = lat + rng.normal(0, 0.03)
            if _in_roi(jl, jb):
                pts.append((round(float(jl), 3), round(float(jb), 3)))
            lon += GRID_KM / 88.0
        lat += GRID_KM / 111.2

    # 2) 重点区加密
    for (name, clon, clat, n, radius_km) in DENSE_ZONES:
        for _ in range(n):
            ang = rng.uniform(0, 2 * math.pi)
            rad = radius_km * math.sqrt(rng.random())
            dx, dy = rad * math.cos(ang), rad * math.sin(ang)
            lon = clon + dx / (111.2 * math.cos(math.radians(clat)))
            lat = clat + dy / 111.2
            pts.append((round(float(lon), 3), round(float(lat), 3)))

    # 3) 去重（相距 < 8 km 视为重复）
    kept = []
    for p in pts:
        if all(float(haversine_km(p[0], p[1], q[0], q[1])) >= 9.0 for q in kept):
            kept.append(p)

    kept.sort(key=lambda p: (p[1], p[0]))
    nodes = []
    for i, (lon, lat_) in enumerate(kept, 1):
        county, _ = nearest_county(lon, lat_)
        node = {
            "node_id": "N%02d" % i,
            "name": "%s-%02d" % (county[:3], i),
            "county": county,
            "lon": lon, "lat": lat_,
        }
        # 初始电量：随机 75%~100%，模拟已运行一段时间
        node["energy_pct"] = round(float(rng.uniform(0.75, 1.0)) * 100.0, 1)
        node["energy_j"] = node["energy_pct"] / 100.0 * 10000.0
        node["state"] = "online"
        node["is_head"] = 0
        node["cluster_id"] = -1
        node["hops_to_sink"] = 0
        node["last_head_round"] = -99
        nodes.append(node)

    sink = {"node_id": SINK_NAME, "name": "汇聚节点（宜宾市区）",
            "county": CITY_NAME, "lon": CITY_CENTER[0], "lat": CITY_CENTER[1],
            "energy_pct": 100.0, "state": "online"}
    return {"nodes": nodes, "sink": sink}


def stats(nodes):
    e = [n["energy_pct"] for n in nodes]
    return {"node_count": len(nodes),
            "avg_energy_pct": round(float(np.mean(e)), 2),
            "min_energy_pct": round(float(np.min(e)), 2),
            "max_energy_pct": round(float(np.max(e)), 2),
            "online": int(sum(1 for n in nodes if n["state"] == "online"))}
