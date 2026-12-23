# -*- coding: utf-8 -*-
"""地理工具：宜宾三区七县坐标、球面距离、最近县区判定。"""
import math

import numpy as np

# 宜宾市三区七县（区/县政府驻地附近，用于事件归属与节点命名）
COUNTIES = [
    ("翠屏区", 104.62, 28.77),
    ("叙州区", 104.53, 28.69),
    ("南溪区", 104.98, 28.85),
    ("江安县", 105.07, 28.73),
    ("长宁县", 104.92, 28.58),
    ("高县", 104.52, 28.44),
    ("珙县", 104.75, 28.44),
    ("筠连县", 104.51, 28.16),
    ("兴文县", 105.24, 28.30),
    ("屏山县", 104.05, 28.64),
]

# 宜宾市区（预警目标城市，Sink 所在）
CITY_CENTER = (104.63, 28.77)
CITY_NAME = "宜宾市区"

# 周边主要目标城市（用于预警倒计时展示）
TARGET_CITIES = [
    ("宜宾市区", 104.63, 28.77),
    ("成都市", 104.07, 30.57),
    ("重庆市", 106.55, 29.56),
    ("泸州市", 105.44, 28.87),
]

KM_PER_DEG_LAT = 111.2


def km_per_deg_lon(lat_deg):
    return 111.2 * math.cos(math.radians(lat_deg))


def haversine_km(lon1, lat1, lon2, lat2):
    """球面距离（km），支持 numpy 向量化。"""
    lon1, lat1, lon2, lat2 = map(np.radians, (lon1, lat1, lon2, lat2))
    dlon = lon2 - lon1
    dlat = lat2 - lat1
    a = np.sin(dlat / 2.0) ** 2 + np.cos(lat1) * np.cos(lat2) * np.sin(dlon / 2.0) ** 2
    return 6371.0 * 2.0 * np.arcsin(np.sqrt(np.minimum(1.0, a)))


def nearest_county(lon, lat):
    best, best_d = None, 1e18
    for name, clon, clat in COUNTIES:
        d = float(haversine_km(lon, lat, clon, clat))
        if d < best_d:
            best, best_d = name, d
    return best, best_d


def offset_km(lon, lat, dx_km, dy_km):
    """在给定纬度处按 km 偏移经纬度（小范围近似）。"""
    return (lon + dx_km / km_per_deg_lon(lat), lat + dy_km / KM_PER_DEG_LAT)


# 宜宾市行政范围的外接框（略放宽，用于快速剔除明显在外的事件）
YIBIN_BBOX = (103.55, 27.75, 105.45, 29.05)
# 事件到最近县中心的距离上限：10 个县中心平均间距 30~50 km，
# 取 55 km 可覆盖县域主体，同时排除昭通、内江、乐山等邻市事件。
YIBIN_COUNTY_KM = 55.0


def in_yibin(lon, lat, max_km=YIBIN_COUNTY_KM):
    """事件是否落在宜宾地区（外接框 + 最近县中心距离双重判定）。"""
    lon0, lat0, lon1, lat1 = YIBIN_BBOX
    if not (lon0 <= lon <= lon1 and lat0 <= lat <= lat1):
        return False
    _, d = nearest_county(lon, lat)
    return d <= max_km
